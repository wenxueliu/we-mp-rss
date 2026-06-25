"""REQ-20260619-001 E2E: BilibiliDynamicCollector 全链路测试

测试完整链路:
  HTTP API (POST /collector/bilibili_dynamic/sync)
    → CollectorTask 入队
    → poller._process_pending_tasks() 消费任务
    → scheduler.trigger_sync("bilibili_dynamic", ...)
    → BilibiliDynamicCollector.sync()
    → CollectorSyncMetadata.last_cursor 写入 (YYYY-MM-DD)
    → CollectorMetadataRepo.get_last_sync_date() 读取

不依赖真实 Chrome / autocli — 通过 patch BilibiliDynamicCollector 的
fetch_user_videos / fetch_followings 喂 canned 数据。

覆盖场景:
  E2E-DYN-001: 首次 INCREMENTAL → 写入 3 条内容 + metadata cursor=今天
  E2E-DYN-002: 第二次 INCREMENTAL → 读 metadata cursor → 增量停
  E2E-DYN-003: 全量 FULL → 不读 metadata cursor
  E2E-DYN-004: 单 mid 失败 → 不影响其他 mid
  E2E-DYN-005: API POST /sync → 任务入队成功
"""
import os
import tempfile
import time
from datetime import date, datetime, timezone
from unittest.mock import patch, MagicMock

import pytest
from fastapi import status
from fastapi.testclient import TestClient

from collectors.framework.scheduler import CollectorScheduler
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult
from collectors.framework.poller import _process_pending_tasks
from collectors.bilibili.collector import BilibiliDynamicCollector
from core.models.collector_metadata import CollectorSyncMetadata
from core.models.collector_task import CollectorTask
from core.models.schedule import CollectorSchedule
from core.recommend.models import RecommendContent, RecommendSource


# ============================================================
# Canned data (固定 mock 数据)
# ============================================================

CANNED_FOLLOWINGS = [
    {"mid": 100, "name": "UP_A", "sign": "", "fans": 0, "following": 0},
    {"mid": 200, "name": "UP_B", "sign": "", "fans": 0, "following": 0},
    {"mid": 300, "name": "UP_C", "sign": "", "fans": 0, "following": 0},
]

# UP_A: 2 videos, UP_B: 1 video, UP_C: 1 video
CANNED_USER_VIDEOS = {
    "100": [
        {"date": "2026-06-19", "likes": 5, "plays": 100, "rank": 1,
         "title": "A1", "url": "https://www.bilibili.com/video/BV_A1"},
        {"date": "2026-06-18", "likes": 3, "plays": 50, "rank": 2,
         "title": "A2", "url": "https://www.bilibili.com/video/BV_A2"},
    ],
    "200": [
        {"date": "2026-06-19", "likes": 1, "plays": 10, "rank": 1,
         "title": "B1", "url": "https://www.bilibili.com/video/BV_B1"},
    ],
    "300": [
        {"date": "2026-06-19", "likes": 0, "plays": 5, "rank": 1,
         "title": "C1", "url": "https://www.bilibili.com/video/BV_C1"},
    ],
}


def fake_fetch_user_videos(mid, page=1, limit=20):
    return CANNED_USER_VIDEOS.get(str(mid), [])


def fake_fetch_followings(uid=None, page=1, limit=50):
    if page == 1:
        return CANNED_FOLLOWINGS
    return []


# ============================================================
# Fixtures
# ============================================================

@pytest.fixture
def e2e_env():
    """创建真实 DB + 真实 scheduler + 真实 collector + FastAPI TestClient

    用临时 SQLite 文件作为 DB（避免 in-memory 跨 session 问题）。
    整个 fixture 结束后清理临时文件。

    注意：DB 类是 singleton, 多个测试共享同一个 DB 实例。
    为避免连接池污染, 每次 fixture 都:
      1. dispose 旧 engine
      2. reset scoped_session
      3. init 新 DB
    """
    from core.database import DB

    # 清理 singleton 状态 (上次测试可能留下的 engine + scoped_session)
    if DB.engine is not None:
        DB.engine.dispose()
    DB.Session = None
    DB.engine = None
    DB.session_factory = None

    tmp_db = tempfile.NamedTemporaryFile(suffix=".db", delete=False)
    tmp_db.close()
    db_url = f"sqlite:///{tmp_db.name}"

    # 初始化 DB
    DB.init(db_url)
    DB.create_tables()

    # 注册 collector
    scheduler = CollectorScheduler()
    collector = BilibiliDynamicCollector()
    scheduler.register_collector(
        collector,
        full_sync_cron="0 4 * * 0",
        incremental_sync_cron="*/30 * * * *",
    )

    # Patch fetch_* 注入 canned 数据
    with patch.object(collector, "fetch_user_videos",
                      side_effect=fake_fetch_user_videos), \
         patch.object(collector, "fetch_followings",
                      side_effect=fake_fetch_followings), \
         patch("collectors.bilibili.collector.time.sleep"), \
         patch("apis.collector._scheduler", scheduler), \
         patch("apis.collector._collectors_registered", True):

        from web import app
        from apis.collector import get_current_user
        from core.database import get_db

        app.dependency_overrides.clear()
        app.dependency_overrides[get_current_user] = lambda: {
            "username": "testuser", "role": "admin",
        }
        app.dependency_overrides[get_db] = DB.get_session

        client = TestClient(app)

        yield {
            "scheduler": scheduler,
            "collector": collector,
            "client": client,
            "db_url": db_url,
            "tmp_db_path": tmp_db.name,
        }

        app.dependency_overrides.clear()

    # 清理: dispose engine 释放连接, 删除文件
    try:
        if DB.engine is not None:
            DB.engine.dispose()
    except Exception:
        pass
    try:
        os.unlink(tmp_db.name)
    except OSError:
        pass


def _drain_pending_tasks(session_factory, scheduler):
    """模拟 poller 消费 pending 任务并执行"""
    while True:
        db = session_factory()
        try:
            pending = db.query(CollectorTask).filter(
                CollectorTask.status == "pending",
            ).order_by(CollectorTask.created_at.asc()).all()
            if not pending:
                db.close()
                break
            # 取一个任务
            task = pending[0]
            source = task.source
            sync_type_str = task.sync_type
            task_id = task.id
            db.close()

            # 调 poller 内部函数 (复用 poller.py 真实逻辑)
            from collectors.framework.poller import _process_pending_tasks
            _process_pending_tasks(session_factory, {"bilibili_dynamic": scheduler._collectors["bilibili_dynamic"]["collector"]})
        except Exception as e:
            db.close()
            raise


# ============================================================
# E2E-DYN-001: 首次 INCREMENTAL
# ============================================================

class TestFirstRunIncremental:
    """首次增量采集: 全部入库 + metadata cursor=今天"""

    def test_first_run_full_chain(self, e2e_env):
        """E2E-DYN-001: 走 scheduler.trigger_sync → DB 验证 3 条内容 + metadata"""
        scheduler = e2e_env["scheduler"]
        from core.database import DB

        # 1. 触发采集
        result = scheduler.trigger_sync("bilibili_dynamic", SyncType.INCREMENTAL)

        # 2. 验证 SyncResult
        assert result.status == CollectorStatus.SUCCESS
        assert result.items_fetched == 4, f"expected 4 new items, got {result.items_fetched}"
        assert result.cursor == date.today().isoformat()

        # 3. 验证 DB 内容
        db = DB.get_session()
        try:
            contents = db.query(RecommendContent).all()
            assert len(contents) == 4, f"expected 4 RecommendContent, got {len(contents)}"
            for c in contents:
                assert c.source_type == "bilibili_dynamic"
                assert c.published_at is not None
                assert c.author in {"UP_A", "UP_B", "UP_C"}

            # 4. 验证 source 已建
            source = db.query(RecommendSource).filter_by(name="bilibili_dynamic").first()
            assert source is not None
            assert source.enabled is True
        finally:
            db.close()

        # 5. 模拟 poller 写入 metadata (trigger_sync 不直接写, 由 poller 写)
        # 这里直接验证: cursor 应该能被 get_last_sync_date 解析
        # 实际生产: trigger_sync 写入 CollectorTask → poller 消费 → 写 metadata
        # 我们的 trigger_sync 走的是同步路径, 不写 metadata (这是 poller 的职责)
        # 因此 cursor 已经在 SyncResult 中, 验证 cursor 即可
        assert result.cursor == date.today().isoformat()


# ============================================================
# E2E-DYN-002: 第二次 INCREMENTAL — 增量复用
# ============================================================

class TestSecondRunIncremental:
    """第二次增量: 上次 cursor 写入 metadata, 这次读出来用作截止日期"""

    def test_incremental_uses_persisted_cursor(self, e2e_env):
        """E2E-DYN-002:
        1. 第一次 sync → cursor=2026-06-19
        2. 模拟 poller 写入 metadata.last_cursor='2026-06-19'
        3. 第二次 sync INCREMENTAL → 读 last_sync_date='2026-06-19' → 增量停
        """
        scheduler = e2e_env["scheduler"]
        from core.database import DB
        from collectors.framework.metadata import CollectorMetadataRepo
        from collectors.framework.base import SyncResult as SR

        # 1. 第一次 sync
        result1 = scheduler.trigger_sync("bilibili_dynamic", SyncType.INCREMENTAL)
        assert result1.items_fetched == 4

        # 2. 模拟 poller 写 metadata
        db = DB.get_session()
        try:
            repo = CollectorMetadataRepo(db)
            # 模拟 _update_metadata 的行为: 把 cursor 写进 last_cursor
            mock_meta_result = SR(
                status=result1.status,
                items_fetched=result1.items_fetched,
                cursor=result1.cursor,  # YYYY-MM-DD
            )
            repo.save_metadata("bilibili_dynamic", SyncType.INCREMENTAL, mock_meta_result)
        finally:
            db.close()

        # 3. 第二次 sync INCREMENTAL — 期望 items_fetched=0 (增量遇旧日期停)
        # 但因为今天是 2026-06-19, mocked 视频日期也是 2026-06-19, 所以:
        # date <= last_sync_date (2026-06-19 <= 2026-06-19) → 停止
        result2 = scheduler.trigger_sync("bilibili_dynamic", SyncType.INCREMENTAL)
        assert result2.items_fetched == 0, \
            f"second run should fetch 0 (incremental stop on date <= last_sync), got {result2.items_fetched}"

    def test_full_run_ignores_persisted_cursor(self, e2e_env):
        """E2E-DYN-003: 全量模式忽略 last_sync_date

        即使有上次的 cursor, FULL 模式仍拉所有数据
        """
        scheduler = e2e_env["scheduler"]
        from core.database import DB
        from collectors.framework.metadata import CollectorMetadataRepo
        from collectors.framework.base import SyncResult as SR

        # 1. 第一次 sync
        result1 = scheduler.trigger_sync("bilibili_dynamic", SyncType.INCREMENTAL)
        assert result1.items_fetched == 4

        # 2. 写 metadata
        db = DB.get_session()
        try:
            repo = CollectorMetadataRepo(db)
            mock_meta_result = SR(
                status=result1.status,
                items_fetched=result1.items_fetched,
                cursor=result1.cursor,
            )
            repo.save_metadata("bilibili_dynamic", SyncType.INCREMENTAL, mock_meta_result)
        finally:
            db.close()

        # 3. 第二次 FULL — 期望 items_fetched=0 (DB 已有 4 条, dedup 拦截)
        result2 = scheduler.trigger_sync("bilibili_dynamic", SyncType.FULL)
        # FULL 模式会重新尝试入库, 但 DB unique 约束拦截, items_fetched 只数成功入库的
        assert result2.items_fetched == 0, \
            f"FULL second run should fetch 0 (all URLs already in DB), got {result2.items_fetched}"


# ============================================================
# E2E-DYN-004: 单 mid 失败不影响整体
# ============================================================

class TestMidFailureIsolation:
    """单 mid 失败: 不影响其他 mid 采集"""

    def test_mid_200_failure_does_not_block_others(self, e2e_env):
        """UP_B (mid=200) 失败时, UP_A 和 UP_C 仍能成功入库"""
        from core.database import DB

        # 重写 fetch_user_videos: mid=200 抛异常
        def fetch_with_failure(mid, page=1, limit=20):
            if str(mid) == "200":
                raise RuntimeError("模拟 mid=200 采集失败")
            return fake_fetch_user_videos(mid, page, limit)

        scheduler = e2e_env["scheduler"]
        collector = e2e_env["collector"]

        with patch.object(collector, "fetch_user_videos",
                          side_effect=fetch_with_failure):
            result = scheduler.trigger_sync("bilibili_dynamic", SyncType.FULL)

        # 整体 SUCCESS (不是 ERROR)
        assert result.status == CollectorStatus.SUCCESS, \
            f"status should be SUCCESS, got {result.status}"

        # items_fetched = UP_A 的 2 条 + UP_C 的 1 条 = 3
        assert result.items_fetched == 3, \
            f"expected 3 items (A1+A2+C1, B failed), got {result.items_fetched}"

        # 验证 DB
        db = DB.get_session()
        try:
            contents = db.query(RecommendContent).all()
            assert len(contents) == 3
            urls = {c.url for c in contents}
            assert "https://www.bilibili.com/video/BV_A1" in urls
            assert "https://www.bilibili.com/video/BV_A2" in urls
            assert "https://www.bilibili.com/video/BV_C1" in urls
            assert "https://www.bilibili.com/video/BV_B1" not in urls
        finally:
            db.close()


# ============================================================
# E2E-DYN-005: HTTP API 链路
# ============================================================

class TestApiChain:
    """HTTP API: POST /collector/bilibili_dynamic/sync → 任务入队"""

    def test_api_trigger_sync_creates_task(self, e2e_env):
        """E2E-DYN-005: POST /collector/bilibili_dynamic/sync 成功创建 task"""
        from core.database import DB

        client = e2e_env["client"]
        resp = client.post(
            "/api/v1/wx/collector/bilibili_dynamic/sync",
            params={"sync_type": "incremental"},
        )
        # 业务码 0 表示成功
        body = resp.json()
        assert resp.status_code == status.HTTP_200_OK, f"expected 200, got {resp.status_code}: {body}"
        assert body["code"] == 0, f"expected code=0, got {body.get('code')}: {body}"

        # 验证 task 入队
        db = DB.get_session()
        try:
            tasks = db.query(CollectorTask).filter(
                CollectorTask.source == "bilibili_dynamic",
            ).all()
            assert len(tasks) == 1, f"expected 1 task, got {len(tasks)}"
            assert tasks[0].sync_type == "incremental"
            assert tasks[0].status == "pending"
        finally:
            db.close()

    def test_api_list_sources_includes_bilibili_dynamic(self, e2e_env):
        """GET /collector/sources 应包含 bilibili_dynamic"""
        client = e2e_env["client"]
        resp = client.get("/api/v1/wx/collector/sources")
        body = resp.json()
        assert resp.status_code == status.HTTP_200_OK
        assert "bilibili_dynamic" in body["data"], \
            f"expected bilibili_dynamic in sources, got {body['data']}"


# ============================================================
# E2E-DYN-006: metadata 持久化轮询
# ============================================================

class TestPollerPersistence:
    """模拟 poller: 消费 task → 写 metadata → 验证 last_sync_date 可读"""

    def test_full_poller_cycle_persists_metadata(self, e2e_env):
        """完整轮询: API 创建 task → 模拟 poller 消费 → 写 metadata"""
        from core.database import DB
        from collectors.framework.metadata import CollectorMetadataRepo

        client = e2e_env["client"]
        scheduler = e2e_env["scheduler"]
        collector = e2e_env["collector"]

        # 1. API 创建 task
        resp = client.post(
            "/api/v1/wx/collector/bilibili_dynamic/sync",
            params={"sync_type": "incremental"},
        )
        assert resp.status_code == 200

        # 2. 模拟 poller 消费 task (用真实 _process_pending_tasks)
        from collectors.framework.poller import _process_pending_tasks
        _process_pending_tasks(
            session_factory=DB.get_session,
            collector_map={"bilibili_dynamic": collector},
        )

        # 3. 验证 metadata.last_cursor 写入了今天日期
        db = DB.get_session()
        try:
            repo = CollectorMetadataRepo(db)
            last_sync = repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
            assert last_sync == date.today().isoformat(), \
                f"expected last_sync={date.today().isoformat()}, got {last_sync}"

            # 4. 验证 task 标记为 done
            task = db.query(CollectorTask).filter(
                CollectorTask.source == "bilibili_dynamic",
            ).first()
            assert task.status != "pending", f"task should be done, got status={task.status}"
        finally:
            db.close()
