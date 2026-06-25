"""collectors/bilibili 单元测试 — BilibiliDynamicCollector

覆盖新增的"关注人最新投稿"采集器契约：

- get_last_sync_date: 复用 last_cursor 字段解析 YYYY-MM-DD
- fetch_followings: 与 favorite collector 一致的字段映射
- fetch_articles: no-op
- fetch_user_videos: 单页 user-videos 端点
- _fetch_all_followings: 翻页到短页停
- _fetch_user_videos_for_mid:
    - 增量遇 date <= last_sync_date → break 该 mid
    - 全量遇短页 → break
    - 单 mid 达到 limit → break
    - 同 URL 本批次去重
- sync: 主流程
    - 无关注人 → NO_MORE + cursor=今天
    - 多关注人: 每人失败不中断整体
    - cursor 写入今天日期（poller 后续持久化）
"""
import json
import unittest
from datetime import date
from unittest.mock import patch, MagicMock

from collectors.bilibili.collector import BilibiliDynamicCollector
from collectors.framework.enums import CollectorStatus, SyncType


def _make_user_videos(date_str: str, url: str, title: str = "T") -> dict:
    """构造单条 user-videos 响应"""
    return {
        "date": date_str,
        "likes": 0,
        "plays": 0,
        "rank": 1,
        "title": title,
        "url": url,
    }


# ──────────────────────────────────────────────────────────────────────────────
# CollectorMetadataRepo.get_last_sync_date
# ──────────────────────────────────────────────────────────────────────────────

class TestGetLastSyncDate(unittest.TestCase):
    """get_last_sync_date 复用 last_cursor 字段，校验 YYYY-MM-DD 格式"""

    def setUp(self):
        self.mock_db = MagicMock()
        self.repo_module = __import__(
            "collectors.framework.metadata", fromlist=["CollectorMetadataRepo"],
        )
        self.repo = self.repo_module.CollectorMetadataRepo(self.mock_db)

    def test_get_last_sync_date_with_valid_date(self):
        """last_cursor 为 YYYY-MM-DD → 返回该字符串"""
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value="2026-06-19") as mock_inner:
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertEqual(result, "2026-06-19")
        mock_inner.assert_called_once_with("bilibili_dynamic", SyncType.INCREMENTAL)

    def test_get_last_sync_date_no_record(self):
        """无记录 → 返回 None（首次运行）"""
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value=None):
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertIsNone(result)

    def test_get_last_sync_date_empty_string(self):
        """last_cursor 为空 → 返回 None"""
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value=None):  # get_last_cursor 已把空字符串转 None
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertIsNone(result)

    def test_get_last_sync_date_invalid_format(self):
        """last_cursor 非 YYYY-MM-DD (如 bilibili favorite 的真实 cursor) → 视为未设置返回 None

        关键边界：bilibili favorite 的 last_cursor 是 BV 视频 cursor 字符串，
        误读到 bilibili_dynamic 必须识别为"未设置"，否则增量会用错误的截止时间。
        """
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value="BV1E3jv66E3U_some_cursor"):
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertIsNone(result)

    def test_get_last_sync_date_partial_date(self):
        """部分日期格式 (如 "2026-06") → 返回 None（避免误判）"""
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value="2026-06"):
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertIsNone(result)

    def test_get_last_sync_date_iso_datetime_not_matched(self):
        """完整 ISO datetime (含 T) → 视为非纯日期格式返回 None"""
        with patch.object(self.repo_module.CollectorMetadataRepo, "get_last_cursor",
                          return_value="2026-06-19T10:00:00"):
            result = self.repo.get_last_sync_date("bilibili_dynamic", SyncType.INCREMENTAL)
        self.assertIsNone(result)


# ──────────────────────────────────────────────────────────────────────────────
# BilibiliDynamicCollector 基础契约
# ──────────────────────────────────────────────────────────────────────────────

class TestBilibiliDynamicBasic(unittest.TestCase):
    """类属性、no-op 契约、字段映射"""

    def setUp(self):
        self.collector = BilibiliDynamicCollector()

    def test_source_name(self):
        """source 必须是 'bilibili_dynamic' (与 favorite 的 'bilibili' 区分)"""
        self.assertEqual(self.collector.source, "bilibili_dynamic")

    def test_fetch_articles_noop(self):
        """fetch_articles 永远返回 ([], NO_MORE)，不调用 autocli

        与 BilibiliFavoriteCollector 一致：sync() 走自定义流程，不走默认 fetch_articles 链路。
        """
        with patch.object(self.collector, "_run_autocli") as mock_run:
            articles, result = self.collector.fetch_articles(user_id="any_user")
        self.assertEqual(articles, [])
        self.assertEqual(result.status, CollectorStatus.NO_MORE)
        mock_run.assert_not_called()

    def test_fetch_followings_field_mapping(self):
        """fetch_followings 字段映射与 favorite collector 一致"""
        sample = [
            {"mid": 477848842, "name": "高维实验室", "sign": "s", "fans": 0, "following": "已关注"},
        ]
        with patch.object(self.collector, "_run_autocli", return_value=sample):
            result = self.collector.fetch_followings()
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]["user_id"], "477848842")
        self.assertEqual(result[0]["mid"], 477848842)
        self.assertEqual(result[0]["name"], "高维实验室")

    def test_fetch_followings_passes_uid_positional(self):
        """uid 参数作为 positional arg 紧跟 'following' 子命令"""
        with patch.object(self.collector, "_run_autocli", return_value=[]) as mock_run:
            self.collector.fetch_followings(uid="12345", page=2, limit=10)
        args = mock_run.call_args[0][0]
        self.assertEqual(args[0], "bilibili")
        self.assertEqual(args[1], "following")
        self.assertEqual(args[2], "12345")
        self.assertEqual(args[3], "-f")

    def test_fetch_user_videos_basic(self):
        """fetch_user_videos 调 autocli bilibili user-videos <mid> -f json"""
        sample = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2026-06-18", "https://www.bilibili.com/video/BV2"),
        ]
        with patch.object(self.collector, "_run_autocli", return_value=sample) as mock_run:
            result = self.collector.fetch_user_videos(mid="477848842", page=1, limit=20)

        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["date"], "2026-06-19")
        self.assertEqual(result[0]["url"], "https://www.bilibili.com/video/BV1")

        # 校验 autocli 命令格式
        args = mock_run.call_args[0][0]
        self.assertEqual(args, [
            "bilibili", "user-videos", "477848842",
            "-f", "json",
            "--limit", "20",
            "--page", "1",
            "--order", "pubdate",
        ])

    def test_fetch_user_videos_filters_empty_url(self):
        """缺 url 的条目被过滤"""
        sample = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            {"date": "2026-06-18", "title": "no_url"},  # 缺 url
        ]
        with patch.object(self.collector, "_run_autocli", return_value=sample):
            result = self.collector.fetch_user_videos(mid="1")
        self.assertEqual(len(result), 1)

    def test_fetch_user_videos_non_list_response(self):
        """非 list 响应 → 返回 []"""
        for bad in [None, {}, "str"]:
            with patch.object(self.collector, "_run_autocli", return_value=bad):
                result = self.collector.fetch_user_videos(mid="1")
            self.assertEqual(result, [])


# ──────────────────────────────────────────────────────────────────────────────
# _fetch_all_followings
# ──────────────────────────────────────────────────────────────────────────────

class TestFetchAllFollowings(unittest.TestCase):
    """_fetch_all_followings: 翻页到短页停"""

    def setUp(self):
        self.collector = BilibiliDynamicCollector()

    def test_single_page(self):
        """单页填满 → 不翻第二页"""
        sample = [
            {"mid": 1, "name": "A", "sign": "", "fans": 0, "following": 0},
            {"mid": 2, "name": "B", "sign": "", "fans": 0, "following": 0},
        ]
        with patch.object(self.collector, "fetch_followings", return_value=sample) as mock:
            result = self.collector._fetch_all_followings()
        self.assertEqual(len(result), 2)
        # 只调一次 page=1
        mock.assert_called_once()
        self.assertEqual(mock.call_args.kwargs["page"], 1)

    def test_multi_page_then_short(self):
        """多页 + 最后短页 → 翻到短页停"""
        page1 = [{"mid": i, "name": f"U{i}", "sign": "", "fans": 0, "following": 0}
                 for i in range(1, 51)]
        page2 = [{"mid": 51, "name": "U51", "sign": "", "fans": 0, "following": 0}]  # 短页

        with patch.object(self.collector, "fetch_followings",
                          side_effect=[page1, page2]) as mock:
            with patch("collectors.bilibili.collector.time.sleep") as mock_sleep:
                result = self.collector._fetch_all_followings()

        self.assertEqual(len(result), 51)
        self.assertEqual(mock.call_count, 2)
        self.assertEqual(mock.call_args_list[0].kwargs["page"], 1)
        self.assertEqual(mock.call_args_list[1].kwargs["page"], 2)
        # 翻页间 sleep 一次
        self.assertEqual(mock_sleep.call_count, 1)

    def test_empty(self):
        """空关注人 → 返 []"""
        with patch.object(self.collector, "fetch_followings", return_value=[]):
            result = self.collector._fetch_all_followings()
        self.assertEqual(result, [])


# ──────────────────────────────────────────────────────────────────────────────
# _fetch_user_videos_for_mid — 核心逻辑
# ──────────────────────────────────────────────────────────────────────────────

class TestFetchUserVideosForMid(unittest.TestCase):
    """单 UP 主翻页 + 增量截止 + limit + dedup"""

    def setUp(self):
        self.collector = BilibiliDynamicCollector()
        self.mock_db = MagicMock()

    def test_incremental_stops_on_old_date(self):
        """增量模式: 遇 date <= last_sync_date 立即 break

        关键测试：这是与 favorite collector 的去重策略对齐 (项目记忆:
        增量遇重复立即停止)，验证停在第一个旧日期处。
        """
        page_items = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2026-06-18", "https://www.bilibili.com/video/BV2"),
            _make_user_videos("2026-06-15", "https://www.bilibili.com/video/BV3"),  # last_sync=06-15, 应当停
        ]
        with patch.object(self.collector, "fetch_user_videos", return_value=page_items), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.INCREMENTAL, last_sync_date="2026-06-15", limit=50,
            )
        # 只采到 06-18（06-15 触发停止条件）
        self.assertEqual(len(items), 2)
        self.assertTrue(stopped)

    def test_incremental_no_last_sync(self):
        """增量模式但无 last_sync_date → 不触发停止，全翻"""
        page_items = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2020-01-01", "https://www.bilibili.com/video/BV2"),
        ]
        with patch.object(self.collector, "fetch_user_videos",
                          side_effect=[page_items, []]), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.INCREMENTAL, last_sync_date=None, limit=50,
            )
        self.assertEqual(len(items), 2)
        self.assertFalse(stopped)

    def test_full_mode_stops_on_short_page(self):
        """全量模式: 短页停（last_sync_date 在全量下被忽略）

        page1 满 20 条 → 翻到 page2 (1 条) → 短页停
        """
        from collectors.bilibili.collector import USER_VIDEOS_PAGE_SIZE
        page1 = [_make_user_videos(f"2026-06-{(i % 28) + 1:02d}", f"https://www.bilibili.com/video/BV{i}")
                 for i in range(USER_VIDEOS_PAGE_SIZE)]
        page2 = [_make_user_videos("2026-06-10", "https://www.bilibili.com/video/BV99")]  # 短页

        with patch.object(self.collector, "fetch_user_videos",
                          side_effect=[page1, page2]), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.FULL, last_sync_date="2020-01-01", limit=50,
            )
        self.assertEqual(len(items), USER_VIDEOS_PAGE_SIZE + 1)  # 20 + 1 = 21
        self.assertFalse(stopped)

    def test_limit_caps_items(self):
        """limit=2: 即使页面返回 3 条也只取 2 条"""
        page_items = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2026-06-18", "https://www.bilibili.com/video/BV2"),
            _make_user_videos("2026-06-17", "https://www.bilibili.com/video/BV3"),
        ]
        with patch.object(self.collector, "fetch_user_videos", return_value=page_items), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.FULL, last_sync_date=None, limit=2,
            )
        self.assertEqual(len(items), 2)
        self.assertEqual(items[0]["url"], "https://www.bilibili.com/video/BV1")
        self.assertEqual(items[1]["url"], "https://www.bilibili.com/video/BV2")

    def test_save_failure_excluded(self):
        """_save_item 返 False 的条目不计入 items"""
        page_items = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2026-06-18", "https://www.bilibili.com/video/BV2"),
        ]
        with patch.object(self.collector, "fetch_user_videos", return_value=page_items), \
             patch.object(self.collector, "_save_item", side_effect=[True, False]):
            items, _ = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.FULL, last_sync_date=None, limit=50,
            )
        self.assertEqual(len(items), 1)

    def test_incremental_equal_date_stops(self):
        """增量模式: date == last_sync_date 也视为已采 (边界 <=)"""
        page_items = [
            _make_user_videos("2026-06-19", "https://www.bilibili.com/video/BV1"),
            _make_user_videos("2026-06-15", "https://www.bilibili.com/video/BV2"),  # 触发 <=
        ]
        with patch.object(self.collector, "fetch_user_videos", return_value=page_items), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.INCREMENTAL, last_sync_date="2026-06-15", limit=50,
            )
        self.assertEqual(len(items), 1)
        self.assertTrue(stopped)

    def test_empty_page_breaks(self):
        """空页 → 立即 break"""
        with patch.object(self.collector, "fetch_user_videos", return_value=[]), \
             patch.object(self.collector, "_save_item", return_value=True):
            items, stopped = self.collector._fetch_user_videos_for_mid(
                self.mock_db, source_id=1, mid="100", name="UP",
                sync_type=SyncType.FULL, last_sync_date=None, limit=50,
            )
        self.assertEqual(items, [])
        self.assertFalse(stopped)


# ──────────────────────────────────────────────────────────────────────────────
# sync 主流程
# ──────────────────────────────────────────────────────────────────────────────

class TestBilibiliDynamicSync(unittest.TestCase):
    """sync(): 主流程、cursor 写入、单 mid 失败容错"""

    def setUp(self):
        self.collector = BilibiliDynamicCollector()

    def test_sync_no_followings_returns_no_more(self):
        """无关注人 → NO_MORE + cursor=今天"""
        with patch.object(self.collector, "_fetch_all_followings", return_value=[]), \
             patch("collectors.bilibili.collector.DB.get_session") as mock_db_factory, \
             patch("collectors.bilibili.collector.CollectorMetadataRepo") as mock_repo_cls:
            mock_db = MagicMock()
            mock_db_factory.return_value = mock_db
            mock_repo = MagicMock()
            mock_repo.get_last_sync_date.return_value = None
            mock_repo_cls.return_value = mock_repo

            result = self.collector.sync(SyncType.INCREMENTAL)

        self.assertEqual(result.status, CollectorStatus.NO_MORE)
        self.assertEqual(result.items_fetched, 0)
        # cursor 必须是今天 (poller 会写入 last_cursor)
        self.assertEqual(result.cursor, date.today().isoformat())

    def test_sync_collects_all_mids(self):
        """多关注人: 逐人采，全部计数累加"""
        followings = [
            {"mid": "100", "name": "UP_A"},
            {"mid": "200", "name": "UP_B"},
        ]
        with patch.object(self.collector, "_fetch_all_followings", return_value=followings), \
             patch.object(self.collector, "_fetch_user_videos_for_mid",
                          return_value=([{"url": "x"}], False)) as mock_fetch, \
             patch("collectors.bilibili.collector.DB.get_session") as mock_db_factory, \
             patch("collectors.bilibili.collector.CollectorMetadataRepo") as mock_repo_cls, \
             patch("collectors.bilibili.collector.time.sleep"):
            mock_db = MagicMock()
            mock_db_factory.return_value = mock_db
            mock_repo = MagicMock()
            mock_repo.get_last_sync_date.return_value = None
            mock_repo_cls.return_value = mock_repo

            result = self.collector.sync(SyncType.FULL)

        # 两个 mid 都被采
        self.assertEqual(mock_fetch.call_count, 2)
        self.assertEqual(result.items_fetched, 2)
        self.assertEqual(result.cursor, date.today().isoformat())
        self.assertEqual(result.status, CollectorStatus.SUCCESS)

    def test_sync_continues_on_mid_failure(self):
        """单 mid 失败不影响整体 (用户选择 4a: log warning 继续)"""
        followings = [
            {"mid": "100", "name": "UP_A"},
            {"mid": "200", "name": "UP_B"},  # 这个会失败
            {"mid": "300", "name": "UP_C"},
        ]

        def fetch_side_effect(db, source_id, mid, name, sync_type, last_sync, limit):
            if mid == "200":
                raise RuntimeError("autocli 模拟失败")
            return ([{"url": f"https://b/{mid}"}], False)

        with patch.object(self.collector, "_fetch_all_followings", return_value=followings), \
             patch.object(self.collector, "_fetch_user_videos_for_mid",
                          side_effect=fetch_side_effect) as mock_fetch, \
             patch("collectors.bilibili.collector.DB.get_session") as mock_db_factory, \
             patch("collectors.bilibili.collector.CollectorMetadataRepo") as mock_repo_cls, \
             patch("collectors.bilibili.collector.time.sleep"):
            mock_db = MagicMock()
            mock_db_factory.return_value = mock_db
            mock_repo = MagicMock()
            mock_repo.get_last_sync_date.return_value = None
            mock_repo_cls.return_value = mock_repo

            result = self.collector.sync(SyncType.FULL)

        # 三个 mid 都尝试过 (失败的也调到了)
        self.assertEqual(mock_fetch.call_count, 3)
        # 只有成功的 2 个计入 items_fetched
        self.assertEqual(result.items_fetched, 2)
        # 整体 SUCCESS，不是 ERROR
        self.assertEqual(result.status, CollectorStatus.SUCCESS)

    def test_sync_uses_different_limit_for_incremental_vs_full(self):
        """增量用 INCREMENTAL_LIMIT，全量用 FULL_LIMIT

        通过 _fetch_user_videos_for_mid 的 limit 参数间接验证。
        """
        followings = [{"mid": "100", "name": "UP_A"}]
        with patch.object(self.collector, "_fetch_all_followings", return_value=followings), \
             patch.object(self.collector, "_fetch_user_videos_for_mid",
                          return_value=([], False)) as mock_fetch, \
             patch("collectors.bilibili.collector.DB.get_session") as mock_db_factory, \
             patch("collectors.bilibili.collector.CollectorMetadataRepo") as mock_repo_cls, \
             patch("collectors.bilibili.collector.time.sleep"):
            mock_db = MagicMock()
            mock_db_factory.return_value = mock_db
            mock_repo = MagicMock()
            mock_repo.get_last_sync_date.return_value = None
            mock_repo_cls.return_value = mock_repo

            # 增量 — _fetch_user_videos_for_mid(db, source_id, mid, name, sync_type, last_sync, limit)
            self.collector.sync(SyncType.INCREMENTAL)
            inc_limit = mock_fetch.call_args.args[6]  # 第 7 个位置参数
            # 全量
            self.collector.sync(SyncType.FULL)
            full_limit = mock_fetch.call_args.args[6]

        from collectors.bilibili.collector import (
            DYNAMIC_INCREMENTAL_LIMIT, DYNAMIC_FULL_LIMIT,
        )
        self.assertEqual(inc_limit, DYNAMIC_INCREMENTAL_LIMIT)
        self.assertEqual(full_limit, DYNAMIC_FULL_LIMIT)
        self.assertLess(inc_limit, full_limit)  # 增量 < 全量

    def test_sync_passes_last_sync_date(self):
        """last_sync_date 透传到 _fetch_user_videos_for_mid

        _fetch_user_videos_for_mid 签名: (db, source_id, mid, name, sync_type, last_sync_date, limit)
        """
        followings = [{"mid": "100", "name": "UP_A"}]
        with patch.object(self.collector, "_fetch_all_followings", return_value=followings), \
             patch.object(self.collector, "_fetch_user_videos_for_mid",
                          return_value=([], False)) as mock_fetch, \
             patch("collectors.bilibili.collector.DB.get_session") as mock_db_factory, \
             patch("collectors.bilibili.collector.CollectorMetadataRepo") as mock_repo_cls, \
             patch("collectors.bilibili.collector.time.sleep"):
            mock_db = MagicMock()
            mock_db_factory.return_value = mock_db
            mock_repo = MagicMock()
            mock_repo.get_last_sync_date.return_value = "2026-06-15"  # 模拟已有同步记录
            mock_repo_cls.return_value = mock_repo

            self.collector.sync(SyncType.INCREMENTAL)

        # last_sync_date 是第 6 个位置参数
        self.assertEqual(mock_fetch.call_args.args[5], "2026-06-15")


if __name__ == "__main__":
    unittest.main()
