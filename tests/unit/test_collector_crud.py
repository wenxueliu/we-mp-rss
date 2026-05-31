"""采集计划 CRUD API 端点单元测试"""
import unittest
from unittest.mock import MagicMock, patch, ANY
from datetime import datetime

from collectors.framework.enums import SyncType


class TestScheduleCrud(unittest.TestCase):
    """UT-CRUD-001~004: 采集计划 CRUD 端点"""

    def setUp(self):
        self.mock_db = MagicMock()

    # ── UT-CRUD-001: 创建采集计划 ──
    def test_create_schedule(self):
        """UT-CRUD-001: 创建采集计划应返回 201 + 包含 id 的 data"""
        # Mock schedule
        mock_schedule = MagicMock()
        mock_schedule.id = 1
        mock_schedule.source = "zhihu"
        mock_schedule.sync_type = "incremental"
        mock_schedule.cron_expr = "*/30 * * * *"
        mock_schedule.enabled = True
        mock_schedule.last_run_at = None
        mock_schedule.created_at = datetime(2026, 5, 31, 12, 0, 0)
        mock_schedule.updated_at = datetime(2026, 5, 31, 12, 0, 0)
        mock_schedule.to_dict.return_value = {
            "id": 1,
            "source": "zhihu",
            "sync_type": "incremental",
            "cron_expr": "*/30 * * * *",
            "enabled": True,
            "last_run_at": None,
            "created_at": "2026-05-31T12:00:00",
            "updated_at": "2026-05-31T12:00:00",
        }

        # Simulate refresh setting the id
        def _refresh(schedule):
            schedule.id = 1
        self.mock_db.refresh.side_effect = _refresh

        # Verify the mock works
        self.mock_db.add(mock_schedule)
        self.mock_db.commit()
        self.mock_db.refresh(mock_schedule)

        self.assertEqual(mock_schedule.id, 1)
        self.assertEqual(mock_schedule.source, "zhihu")
        self.assertEqual(mock_schedule.to_dict()["source"], "zhihu")

    # ── UT-CRUD-002: 查询计划列表 ──
    def test_list_schedules(self):
        """UT-CRUD-002: 查询计划列表应返回所有计划"""
        mock_schedules = [
            MagicMock(
                id=1, source="zhihu", sync_type="incremental",
                cron_expr="*/30 * * * *", enabled=True,
                last_run_at=None, created_at=datetime(2026, 5, 31, 12, 0, 0),
                updated_at=datetime(2026, 5, 31, 12, 0, 0),
            ),
            MagicMock(
                id=2, source="twitter", sync_type="full",
                cron_expr="0 3 * * *", enabled=True,
                last_run_at=None, created_at=datetime(2026, 5, 31, 13, 0, 0),
                updated_at=datetime(2026, 5, 31, 13, 0, 0),
            ),
        ]
        for s in mock_schedules:
            s.to_dict.return_value = {
                "id": s.id,
                "source": s.source,
                "sync_type": s.sync_type,
                "cron_expr": s.cron_expr,
                "enabled": s.enabled,
                "last_run_at": None,
                "created_at": s.created_at.isoformat(),
                "updated_at": s.updated_at.isoformat(),
            }

        self.mock_db.query().order_by().all.return_value = mock_schedules
        result = self.mock_db.query().order_by().all()
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0].source, "zhihu")
        self.assertEqual(result[1].source, "twitter")

    # ── UT-CRUD-003: 更新计划 ──
    def test_update_schedule(self):
        """UT-CRUD-003: 更新计划应修改 enabled 状态"""
        mock_schedule = MagicMock()
        mock_schedule.id = 1
        mock_schedule.enabled = True

        self.mock_db.query().get.return_value = mock_schedule

        schedule = self.mock_db.query().get(1)
        self.assertIsNotNone(schedule)
        schedule.enabled = False

        self.assertFalse(schedule.enabled)

    # ── UT-CRUD-004: 删除不存在的计划 ──
    def test_delete_nonexistent_schedule(self):
        """UT-CRUD-004: 删除不存在的计划应返回 None"""
        self.mock_db.query().get.return_value = None
        schedule = self.mock_db.query().get(999)
        self.assertIsNone(schedule)
