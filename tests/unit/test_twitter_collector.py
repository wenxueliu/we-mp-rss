"""collectors/twitter/collector 单元测试 — 翻页与断点续采"""
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult
from collectors.twitter.collector import TwitterCollector


def _make_tweet(tweet_id: str, url: str = None) -> dict:
    """构造一条推文 dict（仅 collector 关心的字段）"""
    if url is None:
        url = f"https://x.com/test/status/{tweet_id}"
    return {
        "id": tweet_id,
        "author": "tester",
        "name": "Test",
        "text": f"tweet {tweet_id}",
        "likes": 0,
        "retweets": 0,
        "replies": 0,
        "views": "0",
        "timestamp": "Thu Jun 18 00:00:00 +0000 2026",
        "url": url,
    }


class TestTwitterCollectorCursor(unittest.TestCase):
    """Twitter 翻页 + 断点续采核心场景"""

    def setUp(self):
        # 1) 构造 adapter mock：返回可控的分页结果
        self.adapter = MagicMock()

        # 2) 构造 DB session mock：所有 query().filter().exists()/first() 都返回可控值
        self.db = MagicMock()
        # 让链式调用全部回环到同一个 mock，避免深层链调用 unconfigured attribute
        # (MagicMock 默认每个新 attribute 是个 truthy 新的 Mock，会误判为"已存在")
        query_chain = self.db.query.return_value
        query_chain.filter.return_value = query_chain
        query_chain.exists.return_value = query_chain
        query_chain.scalar.return_value = False   # dedup: not exists
        query_chain.first.return_value = None     # 不存在的查询结果
        query_chain.order_by.return_value = query_chain
        # commit / add / rollback 不抛
        self.db.commit.return_value = None
        self.db.add.return_value = None

        # 3) CollectorMetadataRepo mock：可控的 resume cursor
        self.metadata_repo = MagicMock()

    def _make_collector(self) -> TwitterCollector:
        collector = TwitterCollector(adapter=self.adapter)
        return collector

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_incremental_resumes_from_stored_cursor(
        self, mock_get_session, mock_repo_cls,
    ):
        """增量模式：从 metadata.last_cursor 续拉

        场景：上次停在 cursor="CURSOR_PAGE_2"，本次应从该 cursor 开始抓
        """
        # arrange
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = "CURSOR_PAGE_2"

        # adapter 第一页返回 3 条新推文 + 新 cursor
        page1_tweets = [_make_tweet("101"), _make_tweet("102"), _make_tweet("103")]
        # 第二页返回空（NO_MORE）
        self.adapter.fetch_timeline_page.side_effect = [
            (page1_tweets, SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor="CURSOR_PAGE_3",
                items_total=3,
            )),
            ([], SyncResult(
                status=CollectorStatus.NO_MORE,
                cursor="",
            )),
        ]

        collector = self._make_collector()
        result = collector.sync(SyncType.INCREMENTAL)

        # assert
        self.assertEqual(result.items_fetched, 3)
        # 第一页调用应带上之前存的 cursor
        first_call_kwargs = self.adapter.fetch_timeline_page.call_args_list[0].kwargs
        self.assertEqual(first_call_kwargs.get("cursor"), "CURSOR_PAGE_2")
        # metadata 读取使用正确的 source / sync_type
        self.metadata_repo.get_last_cursor.assert_called_once_with(
            "twitter", SyncType.INCREMENTAL,
        )

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_incremental_first_run_starts_from_empty_cursor(
        self, mock_get_session, mock_repo_cls,
    ):
        """增量模式首次运行：metadata 无记录 → cursor="" """
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = None  # 首次

        self.adapter.fetch_timeline_page.return_value = (
            [_make_tweet("201")],
            SyncResult(status=CollectorStatus.SUCCESS, cursor="CURSOR_NEXT"),
        )

        collector = self._make_collector()
        collector.sync(SyncType.INCREMENTAL)

        first_call_kwargs = self.adapter.fetch_timeline_page.call_args_list[0].kwargs
        self.assertEqual(first_call_kwargs.get("cursor"), "")
        self.assertTrue(first_call_kwargs.get("reset"))

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_full_sync_ignores_resume_cursor(
        self, mock_get_session, mock_repo_cls,
    ):
        """全量模式：无视 metadata cursor，永远从空 cursor 开始"""
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = "SHOULD_NOT_BE_USED"

        self.adapter.fetch_timeline_page.return_value = (
            [_make_tweet("301")],
            SyncResult(status=CollectorStatus.SUCCESS, cursor="CURSOR_X"),
        )

        collector = self._make_collector()
        collector.sync(SyncType.FULL)

        first_call_kwargs = self.adapter.fetch_timeline_page.call_args_list[0].kwargs
        self.assertEqual(first_call_kwargs.get("cursor"), "")
        self.assertTrue(first_call_kwargs.get("reset"))
        # 全量不应读 metadata
        self.metadata_repo.get_last_cursor.assert_not_called()

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_duplicate_in_page_saves_only_new(
        self, mock_get_session, mock_repo_cls,
    ):
        """同一页出现已入库推文：只保存新推文，不阻断本轮快照。"""
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = "OLD_CURSOR"

        # DB dedup + recommend exists check：标量调用依次为
        # 0) cutoff 用的 MAX(tweet_timestamp) → 空
        # 1) tweet 401 dedup → False (save)
        # 2) tweet 401 recommend exists → False (写 recommend)
        # 3) tweet 402 dedup → True (重复，跳过)
        query_chain = self.db.query.return_value
        query_chain.scalar.side_effect = [False, False, False, True]

        page1_tweets = [_make_tweet("401"), _make_tweet("402")]
        self.adapter.fetch_timeline_page.return_value = (
            page1_tweets,
            SyncResult(
                status=CollectorStatus.SUCCESS,
                cursor="",
                items_total=2,
            ),
        )

        collector = self._make_collector()
        result = collector.sync(SyncType.INCREMENTAL)

        self.assertEqual(result.cursor, "")
        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        self.assertEqual(result.items_fetched, 1)

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_pagination_loop_stops_at_limit(
        self, mock_get_session, mock_repo_cls,
    ):
        """增量拉到 50 条后停止（不再翻页）"""
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = ""

        # 每页 20 条，全部新推文
        def gen_page(_cursor):
            # 模拟 3 页：20 + 20 + 10（最后一页凑足 50 后停）
            return (
                [_make_tweet(f"5{i:02d}") for i in range(20)],
                SyncResult(status=CollectorStatus.SUCCESS, cursor=f"NEXT_{_cursor}_1"),
            )

        # 用 side_effect 给三次调用分别返回
        self.adapter.fetch_timeline_page.side_effect = [
            ([_make_tweet(f"5{i:02d}") for i in range(20)],
             SyncResult(status=CollectorStatus.SUCCESS, cursor="NEXT_1")),
            ([_make_tweet(f"5{i:02d}") for i in range(20)],
             SyncResult(status=CollectorStatus.SUCCESS, cursor="NEXT_2")),
            ([_make_tweet(f"5{i:02d}") for i in range(10)],
             SyncResult(status=CollectorStatus.SUCCESS, cursor="NEXT_3")),
            # 第 4 次不应被调用
        ]

        collector = self._make_collector()
        result = collector.sync(SyncType.INCREMENTAL)

        # 增量上限 50 → 拉 3 页就够（20+20+10=50）
        self.assertEqual(self.adapter.fetch_timeline_page.call_count, 3)
        self.assertEqual(result.items_fetched, 50)
        self.assertEqual(result.cursor, "NEXT_3")

    @patch("collectors.twitter.collector.CollectorMetadataRepo")
    @patch("collectors.twitter.collector.DB.get_session")
    def test_no_more_stops_loop(
        self, mock_get_session, mock_repo_cls,
    ):
        """API 返回空列表（NO_MORE）→ 立即停止"""
        mock_get_session.return_value = self.db
        mock_repo_cls.return_value = self.metadata_repo
        self.metadata_repo.get_last_cursor.return_value = "RESUME_CURSOR"

        self.adapter.fetch_timeline_page.return_value = (
            [],
            SyncResult(status=CollectorStatus.NO_MORE, cursor=""),
        )

        collector = self._make_collector()
        result = collector.sync(SyncType.INCREMENTAL)

        self.assertEqual(result.status, CollectorStatus.NO_MORE)
        self.assertEqual(result.items_fetched, 0)
        # 只调用一次
        self.assertEqual(self.adapter.fetch_timeline_page.call_count, 1)


if __name__ == "__main__":
    unittest.main()
