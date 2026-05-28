"""collectors/framework/scheduler 单元测试 — 采集器调度管理"""
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.enums import SyncType
from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.scheduler import CollectorScheduler


class MockCollector(BaseCollector):
    """模拟采集器用于测试"""
    source = "test_source"

    def fetch_followings(self) -> list[dict]:
        return [{"user_id": "u1", "name": "Test User"}]

    def fetch_articles(self, user_id, cursor=None, limit=20):
        return ([], SyncResult(status="SUCCESS", items_fetched=0))


class TestCollectorScheduler(unittest.TestCase):
    """UT-FW-008~009: CollectorScheduler 注册/移除/触发"""

    def setUp(self):
        self.scheduler = CollectorScheduler()
        self.collector = MockCollector()

    # ── UT-FW-008: 注册采集器成功 ──
    def test_register_collector(self):
        """UT-FW-008: register_collector — 注册采集器应添加到 registry"""
        self.scheduler.register_collector(
            self.collector,
            full_sync_cron="0 3 * * 0",
            incremental_sync_cron="*/15 * * * *",
        )
        self.assertIn("test_source", self.scheduler.list_collectors())
        info = self.scheduler.list_collectors()["test_source"]
        self.assertEqual(info["name"], "test_source")
        self.assertEqual(info["status"], "idle")

    # ── UT-FW-008b: 注册重复采集器 ──
    def test_register_duplicate_collector(self):
        """UT-FW-008: 重复注册同一采集器应更新配置而非报错"""
        self.scheduler.register_collector(self.collector, full_sync_cron="0 3 * * 0")
        self.scheduler.register_collector(self.collector, full_sync_cron="0 4 * * 0")
        self.assertIn("test_source", self.scheduler.list_collectors())

    # ── UT-FW-009: 移除采集器 ──
    def test_unregister_collector(self):
        """UT-FW-009: unregister_collector — 移除后 registry 不应包含"""
        self.scheduler.register_collector(self.collector, full_sync_cron="0 3 * * 0")
        self.scheduler.unregister_collector("test_source")
        self.assertNotIn("test_source", self.scheduler.list_collectors())

    # ── UT-FW-009b: 移除不存在的采集器 ──
    def test_unregister_nonexistent(self):
        """UT-FW-009: 移除不存在的采集器应返回 False"""
        result = self.scheduler.unregister_collector("nonexistent")
        self.assertFalse(result)

    # ── 获取采集器状态 ──
    def test_get_collector_status(self):
        """获取采集器状态应返回完整信息"""
        self.scheduler.register_collector(
            self.collector,
            full_sync_cron="0 3 * * 0",
        )
        status = self.scheduler.get_collector_status("test_source")
        self.assertIsNotNone(status)
        self.assertEqual(status["name"], "test_source")
        self.assertIn("status", status)
        self.assertIn("last_sync", status)

    def test_get_collector_status_nonexistent(self):
        """不存在的采集器应返回 None"""
        status = self.scheduler.get_collector_status("nonexistent")
        self.assertIsNone(status)


if __name__ == "__main__":
    unittest.main()
