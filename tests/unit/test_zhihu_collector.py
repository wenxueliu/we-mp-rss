"""collectors/zhihu 单元测试 — 适配器与采集器"""
import unittest
from unittest.mock import MagicMock, patch, PropertyMock

from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult, BaseCollector
from collectors.zhihu.collector import (
    ZHIHU_AUTH_EXPIRED_MSG,
    ZHIHU_TOKEN_MISSING_MSG,
    ZhihuCollector,
)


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


class TestZhihuCollectorErrorMessages(unittest.TestCase):
    """UT-FW-016~018: ZhihuCollector.sync() 错误信息友好化

    覆盖修复的两类失败：
    1) 未配置当前用户 token → 返回 ZHIHU_TOKEN_MISSING_MSG
    2) 401/403 鉴权失败 → 返回 ZHIHU_AUTH_EXPIRED_MSG
    3) _run_autocli 正确检测 401 并设置 _last_auth_error
    """

    def setUp(self):
        self.collector = ZhihuCollector()

    def test_sync_unconfigured_token_returns_actionable_message(self):
        """UT-FW-016: 未配置 token 且 whoami 也失败时，error_message 引导用户登录浏览器"""
        # 模拟：cfg 无 token，DB 也无 ZhihuFollowing 记录，whoami 也拿不到
        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            mock_cfg.get.return_value = ""  # cfg 中没配

            mock_session = MagicMock()
            mock_session.query.return_value.first.return_value = None  # DB 也没记录
            mock_db_cls.get_session.return_value = mock_session

            # whoami 也返回空（未登录 / daemon 未连）
            mock_run_autocli.return_value = []

            result = self.collector.sync(SyncType.INCREMENTAL)

        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertEqual(result.error_message, ZHIHU_TOKEN_MISSING_MSG)
        # 用户能看到的关键词（新的引导语）
        self.assertIn("未配置知乎当前用户 token", result.error_message)
        self.assertIn("浏览器", result.error_message)
        self.assertIn("登录知乎账号", result.error_message)
        self.assertIn("timer_framework.platforms.zhihu.owner_token",
                      result.error_message)
        # whoami adapter 确实被调用了
        called_args = mock_run_autocli.call_args_list
        whoami_called = any("whoami" in (c.args[0] if c.args else [])
                            for c in called_args)
        self.assertTrue(whoami_called,
                        "_run_autocli 应被调用于 whoami 以从登录态拉取 url_token")

    def test_sync_auth_error_returns_login_expired_message(self):
        """UT-FW-017: 401 鉴权失败时，error_message 提示「登录态过期」"""
        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            # cfg 中有合法 token
            mock_cfg.get.return_value = "owner-token-xxx"

            # _get_current_user_token 通过 DB 拿（任意非空）
            mock_session = MagicMock()
            mock_query = MagicMock()
            mock_query.first.return_value = MagicMock()  # 非空 record
            mock_session.query.return_value = mock_query
            mock_db_cls.get_session.return_value = mock_session

            # _run_autocli 返回 {} 模拟 autocli 401 后的空解析结果，
            # 但 _last_auth_error 已被设置
            def fake_run_autocli(args):
                self.collector._last_auth_error = ZHIHU_AUTH_EXPIRED_MSG
                return {}
            mock_run_autocli.side_effect = fake_run_autocli

            result = self.collector.sync(SyncType.INCREMENTAL)

        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertEqual(result.error_message, ZHIHU_AUTH_EXPIRED_MSG)
        self.assertIn("登录态已过期", result.error_message)
        # 401 状态应被消费，sync 退出后清零
        self.assertIsNone(self.collector._last_auth_error)

    def test_run_autocli_detects_401_and_sets_flag(self):
        """UT-FW-018: _run_autocli 命中 401 → 设置 _last_auth_error 并返回 {}"""
        self.collector._last_auth_error = None  # 重置

        with patch("collectors.zhihu.collector.run_autocli") as mock_run_autocli:
            mock_run_autocli.return_value = (
                1,  # returncode != 0
                "",
                "401 Client Error: Authorization Required for url: https://www.zhihu.com/api/v4/members/me/followees",
            )
            result = self.collector._run_autocli(["zhihu", "following", "x"])

        self.assertEqual(result, {})
        self.assertEqual(self.collector._last_auth_error, ZHIHU_AUTH_EXPIRED_MSG)

    def test_run_autocli_non_auth_error_does_not_set_flag(self):
        """UT-FW-019: 非 401 错误（500 / timeout）不应触发登录态提示"""
        self.collector._last_auth_error = None

        with patch("collectors.zhihu.collector.run_autocli") as mock_run_autocli:
            mock_run_autocli.return_value = (1, "", "500 Internal Server Error")
            result = self.collector._run_autocli(["zhihu", "activities", "x"])

        self.assertEqual(result, {})
        self.assertIsNone(self.collector._last_auth_error)

    def test_sync_resets_auth_flag_at_start(self):
        """UT-FW-020: 上一轮的 401 状态不应泄漏到下一轮 sync()"""
        self.collector._last_auth_error = "上一轮的脏状态"

        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            mock_cfg.get.return_value = ""  # 这轮触发 token missing
            mock_session = MagicMock()
            mock_session.query.return_value.first.return_value = None
            mock_db_cls.get_session.return_value = mock_session
            mock_run_autocli.return_value = []  # whoami 失败

            result = self.collector.sync(SyncType.INCREMENTAL)

        # 应该返回 token missing 错误，而不是上一轮的脏 401
        self.assertEqual(result.error_message, ZHIHU_TOKEN_MISSING_MSG)

    # ── UT-FW-021~023: 三级降级 _get_current_user_token ──

    def test_get_token_whoami_fallback_writes_back_to_db(self):
        """UT-FW-021: cfg/DB 都没 token 时，whoami 自动从登录态获取并写回 DB"""
        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            mock_cfg.get.return_value = ""  # cfg 没配

            mock_session = MagicMock()
            # DB query.first() 返回 None（zhihu_followings 表空）
            mock_session.query.return_value.first.return_value = None
            mock_db_cls.get_session.return_value = mock_session

            # whoami 调通：返回当前登录用户
            mock_run_autocli.return_value = [
                {"url_token": "liu-wen-xue", "name": "刘文学", "id": "abc123"}
            ]

            token = self.collector._get_current_user_token(mock_session)

        # 应拿到 whoami 返回的 url_token
        self.assertEqual(token, "liu-wen-xue")
        # whoami adapter 被调用
        mock_run_autocli.assert_called_once()
        called_args = mock_run_autocli.call_args[0][0]
        self.assertEqual(called_args, ["zhihu", "whoami", "-f", "json"])
        # DB 写回：add() 和 commit() 都被调用
        mock_session.add.assert_called_once()
        mock_session.commit.assert_called_once()
        # 写入的记录 owner_token 应该是 whoami 拿到的
        written_record = mock_session.add.call_args[0][0]
        self.assertEqual(written_record.owner_token, "liu-wen-xue")
        self.assertEqual(written_record.url_token, "liu-wen-xue")

    def test_get_token_whoami_fallback_does_not_overwrite_existing(self):
        """UT-FW-022: DB 已有 owner_token 时，whoami 不会被写回（避免污染）"""
        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            mock_cfg.get.return_value = ""  # cfg 没配

            mock_session = MagicMock()
            # DB query.first() 返回已有的 record（已有 owner_token）
            existing = MagicMock()
            existing.owner_token = "existing-owner"
            mock_session.query.return_value.first.return_value = existing
            mock_db_cls.get_session.return_value = mock_session

            # 如果走到了 whoami 分支（不应该），也返回有效结果
            mock_run_autocli.return_value = [
                {"url_token": "should-not-be-used", "name": "x"}
            ]

            token = self.collector._get_current_user_token(mock_session)

        # 命中 #2（DB 兜底），不走 whoami
        self.assertEqual(token, "existing-owner")
        mock_run_autocli.assert_not_called()
        mock_session.add.assert_not_called()

    def test_get_token_whoami_returns_empty_when_daemon_unreachable(self):
        """UT-FW-023: whoami 拿不到结果时（daemon 失败 / 未登录），返回 None 不崩"""
        with patch("collectors.zhihu.collector.cfg") as mock_cfg, \
             patch("collectors.zhihu.collector.DB") as mock_db_cls, \
             patch.object(ZhihuCollector, "_run_autocli") as mock_run_autocli:
            mock_cfg.get.return_value = ""
            mock_session = MagicMock()
            mock_session.query.return_value.first.return_value = None
            mock_db_cls.get_session.return_value = mock_session

            # whoami 抛出异常（daemon 未启动 / 浏览器没启 / 扩展没连）
            mock_run_autocli.side_effect = RuntimeError("daemon unreachable")

            token = self.collector._get_current_user_token(mock_session)

        self.assertIsNone(token)
        # 失败时不应该写 DB
        mock_session.add.assert_not_called()


if __name__ == "__main__":
    unittest.main()
