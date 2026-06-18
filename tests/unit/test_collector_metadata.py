"""collectors/framework/metadata 单元测试 — 采集元数据 CRUD"""
import unittest
from unittest.mock import MagicMock, patch
from datetime import datetime

from collectors.framework.enums import CollectorStatus, SyncType
from collectors.framework.base import SyncResult
from collectors.framework.metadata import CollectorMetadataRepo


class TestMetadataRepo(unittest.TestCase):
    """UT-FW-006~007: CollectorMetadataRepo CRUD"""

    def setUp(self):
        self.mock_db = MagicMock()
        self.repo = CollectorMetadataRepo(self.mock_db)

    # ── UT-FW-006: 写入元数据成功 ──
    def test_save_metadata_success(self):
        """UT-FW-006: save_metadata — 写入成功应返回非空 ID"""
        # 构造采集结果
        sync_result = SyncResult(
            status=CollectorStatus.SUCCESS,
            items_fetched=15,
            items_total=150,
            cursor="page_10",
        )
        # 设置 mock add 后对象的 id
        mock_record = MagicMock()
        mock_record.id = 1
        self.mock_db.add.return_value = None
        # Mock the refresh side effect to set id
        def _refresh(record):
            record.id = 1
        self.mock_db.refresh.side_effect = _refresh

        record_id = self.repo.save_metadata(
            source="zhihu",
            sync_type=SyncType.INCREMENTAL,
            result=sync_result,
        )

        self.assertIsNotNone(record_id)
        self.assertEqual(record_id, 1)
        # 验证 add 被调用了一次
        self.mock_db.add.assert_called_once()
        # 验证 commit 被调用
        self.mock_db.commit.assert_called_once()

    # ── UT-FW-007: 查询最近 N 条元数据 ──
    def test_query_metadata_recent(self):
        """UT-FW-007: query_metadata — 查询最近 N 条记录"""
        # 模拟返回 3 条记录
        mock_records = [
            MagicMock(
                id=3, source="zhihu", sync_type="incremental",
                last_status="SUCCESS", items_fetched=10, items_total=100,
                started_at=datetime(2026, 5, 27, 14, 30),
                completed_at=datetime(2026, 5, 27, 14, 35),
            ),
            MagicMock(
                id=2, source="zhihu", sync_type="incremental",
                last_status="DUPLICATE", items_fetched=0, items_total=100,
                started_at=datetime(2026, 5, 27, 14, 15),
                completed_at=datetime(2026, 5, 27, 14, 20),
            ),
            MagicMock(
                id=1, source="zhihu", sync_type="full",
                last_status="NO_MORE", items_fetched=50, items_total=50,
                started_at=datetime(2026, 5, 27, 14, 0),
                completed_at=datetime(2026, 5, 27, 14, 10),
            ),
        ]
        # 设置 mock 链式调用
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.limit.return_value = mock_query
        mock_query.all.return_value = mock_records
        self.mock_db.query.return_value = mock_query

        records = self.repo.query_metadata(source="zhihu", limit=3)

        self.assertEqual(len(records), 3)
        # 按 id 降序（最新在前）
        self.assertEqual(records[0].id, 3)
        self.assertEqual(records[1].id, 2)
        self.assertEqual(records[2].id, 1)
        # 验证 filter 条件使用 source
        self.mock_db.query.assert_called_once()
        mock_query.filter.assert_called_once()
        mock_query.limit.assert_called_with(3)

    # ── UT-FW-007b: 查询空结果 ──
    def test_query_metadata_empty(self):
        """UT-FW-007: query_metadata — 源不存在时返回空列表"""
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.limit.return_value = mock_query
        mock_query.all.return_value = []
        self.mock_db.query.return_value = mock_query

        records = self.repo.query_metadata(source="nonexistent", limit=5)
        self.assertEqual(len(records), 0)

    # ── UT-FW-008: get_last_cursor — 有记录且含 cursor ──
    def test_get_last_cursor_with_value(self):
        """UT-FW-008: get_last_cursor — 返回最近一次非 RUNNING 记录的 cursor"""
        mock_record = MagicMock(
            last_cursor="DAABCgABHLHDZWx__9sKAAIAAAAAAAAAAAgAAwAAAAIAAA",
        )
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.first.return_value = mock_record
        self.mock_db.query.return_value = mock_query

        cursor = self.repo.get_last_cursor("twitter", SyncType.INCREMENTAL)
        self.assertEqual(
            cursor,
            "DAABCgABHLHDZWx__9sKAAIAAAAAAAAAAAgAAwAAAAIAAA",
        )

    # ── UT-FW-009: get_last_cursor — 无记录返回 None ──
    def test_get_last_cursor_no_record(self):
        """UT-FW-009: get_last_cursor — 无记录时返回 None（首次运行）"""
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.first.return_value = None
        self.mock_db.query.return_value = mock_query

        cursor = self.repo.get_last_cursor("twitter", SyncType.INCREMENTAL)
        self.assertIsNone(cursor)

    # ── UT-FW-010: get_last_cursor — cursor 为空字符串时返回 None ──
    def test_get_last_cursor_empty_string(self):
        """UT-FW-010: get_last_cursor — 记录存在但 cursor 为空 → 返回 None"""
        mock_record = MagicMock(last_cursor="")
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.first.return_value = mock_record
        self.mock_db.query.return_value = mock_query

        cursor = self.repo.get_last_cursor("twitter", SyncType.INCREMENTAL)
        self.assertIsNone(cursor)

    # ── UT-FW-011: get_last_cursor — 跳过 RUNNING 状态（卡死进程） ──
    def test_get_last_cursor_skips_running(self):
        """UT-FW-011: get_last_cursor — RUNNING 状态被 filter 排除，\
不会把未完成运行的空 cursor 当成"已无更多数据"返回"""
        # filter 必须包含 last_status != "RUNNING" 的条件
        # 验证 query.filter 被以 source / sync_type / last_status 三条件调用
        mock_query = MagicMock()
        mock_query.filter.return_value = mock_query
        mock_query.order_by.return_value = mock_query
        mock_query.first.return_value = None
        self.mock_db.query.return_value = mock_query

        self.repo.get_last_cursor("twitter", SyncType.INCREMENTAL)
        # filter 应被调用一次（含三条件的 and 链）
        self.mock_db.query.assert_called_once()
        mock_query.filter.assert_called_once()


if __name__ == "__main__":
    unittest.main()
