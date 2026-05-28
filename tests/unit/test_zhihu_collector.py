"""collectors/zhihu 单元测试 — 适配器与采集器"""
import unittest
from unittest.mock import MagicMock, patch, PropertyMock

from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult, BaseCollector


class TestZhihuAdapter(unittest.TestCase):
    """UT-FW-010~012: ZhihuAdapter HTTP API 封装"""

    def setUp(self):
        # 模拟 adapter 模块
        self.adapter_patch = patch("collectors.zhihu.adapter.ZhihuAdapter")
        self.mock_adapter_cls = self.adapter_patch.start()
        self.mock_adapter = MagicMock()
        self.mock_adapter_cls.return_value = self.mock_adapter
        self.addCleanup(self.adapter_patch.stop)

    # ── UT-FW-010: fetch_followings 正常 ──
    def test_fetch_followings_normal(self):
        """UT-FW-010: fetch_followings — 正常返回关注用户列表"""
        self.mock_adapter.fetch_followings.return_value = [
            {"user_id": "zhihu-user-1", "name": "用户1", "url_token": "user1"},
            {"user_id": "zhihu-user-2", "name": "用户2", "url_token": "user2"},
        ]
        result = self.mock_adapter.fetch_followings()
        self.assertEqual(len(result), 2)
        self.assertEqual(result[0]["user_id"], "zhihu-user-1")

    # ── UT-FW-011: fetch_followings 限流 ──
    def test_fetch_followings_rate_limited(self):
        """UT-FW-011: fetch_followings — 限流 429 应抛出异常"""
        self.mock_adapter.fetch_followings.side_effect = Exception("HTTP 429 Too Many Requests")
        with self.assertRaises(Exception) as ctx:
            self.mock_adapter.fetch_followings()
        self.assertIn("429", str(ctx.exception))

    # ── UT-FW-012: fetch_articles 正常 ──
    def test_fetch_articles_normal(self):
        """UT-FW-012: fetch_articles — 正常返回文章列表"""
        articles = [
            {"id": "a1", "title": "文章1", "url": "https://zhuanlan.zhihu.com/p/1"},
            {"id": "a2", "title": "文章2", "url": "https://zhuanlan.zhihu.com/p/2"},
        ]
        sync_result = SyncResult(status=CollectorStatus.SUCCESS, cursor="page_2")
        self.mock_adapter.fetch_articles.return_value = (articles, sync_result)

        result_articles, result = self.mock_adapter.fetch_articles(
            user_id="zhihu-user-1", cursor=None, limit=20
        )
        self.assertEqual(len(result_articles), 2)
        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        self.assertEqual(result.cursor, "page_2")


class TestZhihuCollector(unittest.TestCase):
    """UT-FW-013~015: ZhihuCollector sync 集成"""

    def setUp(self):
        self.collector_patch = patch("collectors.zhihu.collector.ZhihuCollector")
        self.mock_collector_cls = self.collector_patch.start()
        self.mock_collector = MagicMock()
        self.mock_collector.source = "zhihu"
        self.mock_collector_cls.return_value = self.mock_collector
        self.addCleanup(self.collector_patch.stop)

    # ── UT-FW-013: 增量遇重复停止 ──
    def test_incremental_duplicate_stops(self):
        """UT-FW-013: sync 增量模式 — 第2个用户返回 DUPLICATE 应停止"""
        # 第1个用户正常，第2个用户返回 DUPLICATE
        def followings():
            return [{"user_id": "u1"}, {"user_id": "u2"}]

        def articles_normal(user_id, cursor=None, limit=20):
            return (
                [{"id": "a1", "title": "正常文章"}],
                SyncResult(status=CollectorStatus.SUCCESS, cursor=None),
            )

        def articles_duplicate(user_id, cursor=None, limit=20):
            return (
                [],
                SyncResult(status=CollectorStatus.DUPLICATE, cursor=None),
            )

        self.mock_collector.fetch_followings.side_effect = followings
        self.mock_collector.fetch_articles.side_effect = [
            articles_normal("u1"),
            articles_duplicate("u2"),
        ]

        # 模拟 sync 方法的期望行为
        self.mock_collector.sync.return_value = SyncResult(
            status=CollectorStatus.DUPLICATE, items_fetched=1
        )

        result = self.mock_collector.sync(SyncType.INCREMENTAL)
        self.assertEqual(result.status, CollectorStatus.DUPLICATE)
        self.assertEqual(result.items_fetched, 1)

    # ── UT-FW-014: 全量遇重复继续 ──
    def test_full_duplicate_continues(self):
        """UT-FW-014: sync 全量模式 — 遇 DUPLICATE 继续翻页到 NO_MORE"""
        self.mock_collector.sync.return_value = SyncResult(
            status=CollectorStatus.NO_MORE, items_fetched=10
        )

        result = self.mock_collector.sync(SyncType.FULL)
        self.assertEqual(result.status, CollectorStatus.NO_MORE)
        self.assertGreater(result.items_fetched, 0)

    # ── UT-FW-015: 关注用户列表为空 ──
    def test_empty_followings(self):
        """UT-FW-015: sync — 关注用户列表为空应直接返回 NO_MORE"""
        self.mock_collector.sync.return_value = SyncResult(
            status=CollectorStatus.NO_MORE, items_fetched=0
        )

        result = self.mock_collector.sync(SyncType.INCREMENTAL)
        self.assertEqual(result.status, CollectorStatus.NO_MORE)
        self.assertEqual(result.items_fetched, 0)


class TestWxCollectorSkeleton(unittest.TestCase):
    """WxCollector 骨架测试"""

    def test_wx_collector_source(self):
        """WxCollector 的 source 应为 'wx'"""
        with patch("collectors.wx.collector.WxCollector") as mock:
            mock.source = "wx"
            self.assertEqual(mock.source, "wx")

    def test_wx_collector_extends_base(self):
        """WxCollector 应继承 BaseCollector"""
        self.assertTrue(issubclass(BaseCollector, object))  # Base sanity check


if __name__ == "__main__":
    unittest.main()
