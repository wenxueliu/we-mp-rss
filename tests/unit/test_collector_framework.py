"""collectors/framework 单元测试 — 停止条件引擎"""
import unittest
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult, should_continue


class TestShouldContinue(unittest.TestCase):
    """UT-FW-001~005: should_continue 停止条件判断"""

    # ── UT-FW-001: 增量+DUPLICATE→停止 ──
    def test_incremental_duplicate_stops(self):
        """UT-FW-001: 增量模式遇 DUPLICATE 应返回 False"""
        result = SyncResult(status=CollectorStatus.DUPLICATE, items_fetched=0)
        self.assertFalse(should_continue(result, SyncType.INCREMENTAL))

    # ── UT-FW-002: 全量+DUPLICATE→继续 ──
    def test_full_duplicate_continues(self):
        """UT-FW-002: 全量模式遇 DUPLICATE 应返回 True"""
        result = SyncResult(status=CollectorStatus.DUPLICATE, items_fetched=10)
        self.assertTrue(should_continue(result, SyncType.FULL))

    # ── UT-FW-003: SUCCESS→继续 ──
    def test_success_continues(self):
        """UT-FW-003: SUCCESS 应返回 True（无论何种模式）"""
        result = SyncResult(status=CollectorStatus.SUCCESS, items_fetched=20)
        self.assertTrue(should_continue(result, SyncType.INCREMENTAL))
        self.assertTrue(should_continue(result, SyncType.FULL))

    # ── UT-FW-004: NO_MORE→停止 ──
    def test_no_more_stops(self):
        """UT-FW-004: NO_MORE 应返回 False（无论何种模式）"""
        result = SyncResult(status=CollectorStatus.NO_MORE, items_fetched=15)
        self.assertFalse(should_continue(result, SyncType.FULL))
        self.assertFalse(should_continue(result, SyncType.INCREMENTAL))

    # ── UT-FW-005: ERROR→停止 ──
    def test_error_stops(self):
        """UT-FW-005: ERROR 应返回 False（无论何种模式）"""
        result = SyncResult(
            status=CollectorStatus.ERROR,
            items_fetched=0,
            error_message="API rate limited",
        )
        self.assertFalse(should_continue(result, SyncType.INCREMENTAL))
        self.assertFalse(should_continue(result, SyncType.FULL))


class TestSyncResultModel(unittest.TestCase):
    """SyncResult 数据模型测试"""

    def test_default_values(self):
        """SyncResult 默认值正确"""
        result = SyncResult(status=CollectorStatus.SUCCESS)
        self.assertEqual(result.items_fetched, 0)
        self.assertEqual(result.items_total, 0)
        self.assertIsNone(result.cursor)
        self.assertIsNone(result.error_message)

    def test_full_construction(self):
        """SyncResult 全参构造"""
        result = SyncResult(
            status=CollectorStatus.DUPLICATE,
            items_fetched=5,
            items_total=100,
            cursor="page_2",
            error_message=None,
        )
        self.assertEqual(result.status, CollectorStatus.DUPLICATE)
        self.assertEqual(result.items_fetched, 5)
        self.assertEqual(result.items_total, 100)
        self.assertEqual(result.cursor, "page_2")


if __name__ == "__main__":
    unittest.main()
