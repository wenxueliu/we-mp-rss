"""collector API 端到端测试 — SH-001~010"""
from datetime import datetime, timezone
from unittest.mock import MagicMock, PropertyMock, patch

from fastapi import status
from fastapi.testclient import TestClient

from collectors.framework.enums import CollectorStatus
from collectors.framework.base import SyncResult


def _make_mock_task():
    """创建一个模拟的 CollectorTask 实例"""
    task = MagicMock()
    task.id = 1
    task.source = "zhihu"
    task.sync_type = "incremental"
    task.status = "pending"
    task.error_message = None
    task.started_at = None
    task.completed_at = None
    task.created_at = datetime.now(timezone.utc).isoformat()
    task.to_dict.return_value = {
        "id": task.id,
        "source": task.source,
        "sync_type": task.sync_type,
        "status": task.status,
        "error_message": task.error_message,
        "started_at": task.started_at,
        "completed_at": task.completed_at,
        "created_at": task.created_at,
    }
    return task


class TestCollectorAPI:
    """API-SH-001~010: 采集管理 API 端点"""

    @classmethod
    def setup_class(cls):
        """One-time setup: mock scheduler before web import"""
        cls._scheduler_patch = patch("apis.collector._scheduler")
        cls.mock_scheduler = cls._scheduler_patch.start()
        patch("apis.collector._collectors_registered", True).start()
        # Mock CollectorTask in the API module
        cls._task_patch = patch("apis.collector.CollectorTask")
        cls.mock_task_cls = cls._task_patch.start()

    @classmethod
    def teardown_class(cls):
        patch.stopall()

    def setup_method(self):
        from web import app

        app.dependency_overrides.clear()
        self._auth_override = lambda: {"username": "testuser"}

        def _make_db():
            db = MagicMock()
            # 跨进程锁检查: query().filter().order_by().first() → None (未在运行)
            db.query.return_value.filter.return_value.order_by.return_value.first.return_value = None
            # 待处理任务检查: query().filter().first() → None (无等待任务)
            db.query.return_value.filter.return_value.first.return_value = None
            return db
        self._db_override = _make_db

        from apis.collector import get_current_user
        from core.database import get_db

        app.dependency_overrides[get_current_user] = self._auth_override
        app.dependency_overrides[get_db] = self._db_override

        self.client = TestClient(app)
        self.mock_scheduler.reset_mock()
        self.mock_task_cls.reset_mock()

        # 默认: CollectorTask() 返回模拟实例
        self.mock_task = _make_mock_task()
        self.mock_task_cls.return_value = self.mock_task

    # ── API-SH-001: GET /collector/sources ──
    def test_list_sources(self):
        """API-SH-001: GET /collector/sources — 列出采集源"""
        self.mock_scheduler.list_collectors.return_value = {
            "zhihu": {
                "name": "zhihu",
                "status": "idle",
                "last_sync": None,
                "full_sync_cron": "0 3 * * 0",
                "incremental_sync_cron": "*/30 * * * *",
            },
            "wx": {
                "name": "wx",
                "status": "idle",
                "last_sync": None,
                "full_sync_cron": "",
                "incremental_sync_cron": "",
            },
        }
        resp = self.client.get("/api/v1/wx/collector/sources")
        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["code"] == 0
        assert "zhihu" in data["data"]
        assert "wx" in data["data"]

    # ── API-SH-002: POST /collector/zhihu/sync?type=incremental ──
    def test_trigger_incremental_sync(self):
        """API-SH-002: POST /collector/zhihu/sync?type=incremental — 写入任务队列"""
        self.mock_scheduler.get_collector_status.return_value = {
            "name": "zhihu", "status": "idle",
        }

        resp = self.client.post(
            "/api/v1/wx/collector/zhihu/sync",
            params={"sync_type": "incremental"},
        )

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["code"] == 0
        assert data["data"]["status"] == "pending"
        assert data["data"]["sync_type"] == "incremental"
        assert data["data"]["task_id"] > 0
        assert "队列" in data["data"]["message"]

    # ── API-SH-003: POST /collector/zhihu/sync?type=full ──
    def test_trigger_full_sync(self):
        """API-SH-003: POST /collector/zhihu/sync?type=full — 写入任务队列"""
        self.mock_scheduler.get_collector_status.return_value = {
            "name": "zhihu", "status": "idle",
        }

        resp = self.client.post(
            "/api/v1/wx/collector/zhihu/sync",
            params={"sync_type": "full"},
        )

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["data"]["sync_type"] == "full"
        assert data["data"]["status"] == "pending"

    # ── API-SH-004: POST /collector/zhihu/sync — 重复触发(409) ──
    def test_trigger_while_running(self):
        """API-SH-004: POST /collector/zhihu/sync — DB 跨进程锁占用返回 409"""
        def _make_db_locked():
            db = MagicMock()
            # 模拟跨进程锁: collector_sync_metadata 中有 RUNNING 记录
            running_record = MagicMock()
            running_record.started_at = datetime.now(timezone.utc)
            db.query.return_value.filter.return_value.order_by.return_value.first.return_value = running_record
            return db
        self._db_override = _make_db_locked

        from apis.collector import get_db
        from web import app
        app.dependency_overrides[get_db] = self._db_override

        self.mock_scheduler.get_collector_status.return_value = {
            "name": "zhihu", "status": "idle",
        }

        resp = self.client.post(
            "/api/v1/wx/collector/zhihu/sync",
            params={"sync_type": "incremental"},
        )

        assert resp.status_code == status.HTTP_409_CONFLICT
        data = resp.json()
        assert "正在运行" in data["detail"]["message"]

    # ── API-SH-005: POST /collector/invalid/sync — 源不存在(404) ──
    def test_sync_nonexistent_source(self):
        """API-SH-005: POST /collector/invalid/sync — 源不存在 404"""
        self.mock_scheduler.get_collector_status.return_value = None

        resp = self.client.post(
            "/api/v1/wx/collector/invalid/sync",
            params={"sync_type": "incremental"},
        )

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        data = resp.json()
        assert "不存在" in data["detail"]["message"]

    # ── API-SH-006: POST /collector/zhihu/sync?type=unknown — 非法参数(400) ──
    def test_sync_invalid_type(self):
        """API-SH-006: POST /collector/zhihu/sync?type=unknown — 400"""
        resp = self.client.post(
            "/api/v1/wx/collector/zhihu/sync",
            params={"sync_type": "unknown"},
        )

        assert resp.status_code == status.HTTP_400_BAD_REQUEST
        data = resp.json()
        assert "无效" in data["detail"]["message"]

    # ── API-SH-007: POST /collector/zhihu/sync — 未认证(401) ──
    def test_sync_unauthorized(self):
        """API-SH-007: POST /collector/zhihu/sync — 未认证 401"""
        from web import app

        app.dependency_overrides.clear()

        resp = self.client.post(
            "/api/v1/wx/collector/zhihu/sync",
            params={"sync_type": "incremental"},
        )

        assert resp.status_code == status.HTTP_401_UNAUTHORIZED

    # ── API-SH-008: GET /collector/zhihu/metadata — 查询元数据 ──
    @patch("apis.collector.CollectorMetadataRepo")
    def test_query_metadata(self, MockRepo):
        """API-SH-008: GET /collector/zhihu/metadata — 查询元数据"""
        self.mock_scheduler.get_collector_status.return_value = {
            "name": "zhihu", "status": "idle",
        }
        mock_repo = MagicMock()
        MockRepo.return_value = mock_repo
        now = datetime.now(timezone.utc)
        mock_record = MagicMock()
        mock_record.id = 1
        mock_record.source = "zhihu"
        mock_record.sync_type = "incremental"
        mock_record.last_status = "SUCCESS"
        mock_record.items_fetched = 5
        mock_record.items_total = 5
        mock_record.error_message = None
        mock_record.started_at = now
        mock_record.completed_at = now
        mock_record.created_at = now
        mock_repo.query_metadata.return_value = [mock_record]

        resp = self.client.get(
            "/api/v1/wx/collector/zhihu/metadata",
            params={"limit": 5},
        )

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["code"] == 0
        assert len(data["data"]) == 1
        assert data["data"][0]["source"] == "zhihu"
        assert data["data"][0]["last_status"] == "SUCCESS"

    # ── API-SH-009: GET /collector/zhihu/metadata — 源不存在(404) ──
    def test_metadata_nonexistent_source(self):
        """API-SH-009: GET /collector/zhihu/metadata — 源不存在 404"""
        self.mock_scheduler.get_collector_status.return_value = None

        resp = self.client.get(
            "/api/v1/wx/collector/zhihu/metadata",
        )

        assert resp.status_code == status.HTTP_404_NOT_FOUND
        data = resp.json()
        assert "不存在" in data["detail"]["message"]

    # ── API-SH-010: GET /collector/zhihu/status — 查询状态 ──
    def test_get_status(self):
        """API-SH-010: GET /collector/zhihu/status — 查询状态"""
        self.mock_scheduler.get_collector_status.return_value = {
            "name": "zhihu",
            "status": "idle",
            "last_sync": None,
            "full_sync_cron": "0 3 * * 0",
            "incremental_sync_cron": "*/30 * * * *",
        }

        resp = self.client.get(
            "/api/v1/wx/collector/zhihu/status",
        )

        assert resp.status_code == status.HTTP_200_OK
        data = resp.json()
        assert data["code"] == 0
        assert data["data"]["name"] == "zhihu"
        assert data["data"]["status"] == "idle"
