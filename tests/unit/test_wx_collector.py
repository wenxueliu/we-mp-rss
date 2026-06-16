"""collectors/wx/collector.py 单元测试

覆盖:
  - fetch_followings:  返回 wechat_accounts 全部记录
  - _resolve_start_url: 优先 account.url；为空时回退到 wechat_articles
                       最新 publish_time 的 url
  - _url_exists:        recommend_contents / wechat_articles 双查
  - _save_one:          写 wechat_articles + recommend_contents, dup 命中跳过
  - _ensure_recommend_source: 同名 source 复用
  - _update_account_bookmark: 更新 url + last_collected_at
  - fetch_articles integration:
      - 正常 walk 写两表,返回 SUCCESS
      - 全 dup 命中返回 DUPLICATE
      - 空 walk 返回 NO_MORE
      - 账号不存在返回 ERROR
      - account.url + last_collected_at 在 walk 结束后被更新
"""
import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
os.chdir(REPO_ROOT)

from collectors.framework.base import SyncResult
from collectors.framework.enums import CollectorStatus
from collectors.wx.collector import WxCollector
from core.db import DB
from core.models import WechatAccount, WechatArticle  # noqa: F401
from core.models.base import Base
from core.recommend.models import RecommendContent, RecommendSource


# 标准公众号 URL — 含 cur_album_id 让 walk_via_album 路径可走
SAMPLE_URL = (
    "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337605"
    "&idx=1&sn=6bb469cefe5873f8b2b8855ebfad4599&chksm=80ba979c"
    "&cur_album_id=4541775438192525322#wechat_redirect"
)
SAMPLE_URL2 = (
    "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337470"
    "&idx=1&sn=1e0b85655d734b57b6a6714d54195e7d&chksm=80ba96e7"
)
NORMALIZED_URL = (
    "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337605"
    "&idx=1&sn=6bb469cefe5873f8b2b8855ebfad4599&chksm=80ba979c#rd"
)
NORMALIZED_URL2 = (
    "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337470"
    "&idx=1&sn=1e0b85655d734b57b6a6714d54195e7d&chksm=80ba96e7#rd"
)


def _make_chain() -> tuple[list[dict], list[dict]]:
    """模拟 walk_via_album / walk_via_click 的输出:
    prev_chain = [older, current], next_chain = [current, newer]"""
    prev = [
        {"title": "old article", "url": NORMALIZED_URL2},
        {"title": "current article", "url": NORMALIZED_URL},
    ]
    nxt = [
        {"title": "current article", "url": NORMALIZED_URL},
        {"title": "newer article", "url": NORMALIZED_URL2},
    ]
    return prev, nxt


def _patch_register_url():
    """Mock scripts.wechat_register.register_url — 不连 WebBridge。

    register_url 在 wx_collector 内部调用，写 wechat_articles 表。
    测试里我们直接插入 wechat_articles 行模拟 register_url 已工作，
    避免重复实现 register_url 的全套逻辑。
    """
    def fake_register_url(url, *, db_session=None, db_url=None, session="test"):
        # 从 url 抽 biz
        import urllib.parse
        from datetime import datetime
        from core.models import WechatAccount, WechatArticle

        qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
        biz_raw = (qs.get("__biz") or [""])[0]
        # 解码
        import base64
        try:
            biz_decoded = base64.b64decode(
                biz_raw + "=" * (-len(biz_raw) % 4)
            ).decode("utf-8", errors="replace")
        except Exception:
            biz_decoded = biz_raw

        # upsert account
        acct = db_session.query(WechatAccount).filter_by(id=biz_decoded).one_or_none()
        if acct is None:
            acct = WechatAccount(
                id=biz_decoded, name="Agentic AI研习社", biz=biz_raw,
                created_at=datetime.now(),
            )
            db_session.add(acct)
            db_session.flush()

        # upsert article
        existing = db_session.query(WechatArticle).filter_by(url=url).one_or_none()
        if existing is None:
            mid = (qs.get("mid") or [""])[0] or url
            art = WechatArticle(
                id=mid, account_id=acct.id, title="",
                url=url, description=None,
                publish_time=datetime(2026, 6, 12, 8, 0),
                author="Leon",
                created_at=datetime.now(),
                updated_at=datetime.now(),
            )
            db_session.add(art)
            db_session.commit()
        return {"ok": True, "article_inserted": existing is None}
    return patch(
        "scripts.wechat_register.register_url",
        side_effect=fake_register_url,
    )


class WxCollectorTestBase(unittest.TestCase):
    """每个测试用临时 SQLite 隔离。"""

    def setUp(self):
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db_url = f"sqlite:///{self.db_path}"
        self._init_db()

    def tearDown(self):
        try:
            DB.engine.dispose()
        except Exception:
            pass
        if getattr(DB, "Session", None) is not None:
            try:
                DB.Session.remove()
            except Exception:
                pass
            DB.Session = None
        os.unlink(self.db_path)
        for ext in ("-wal", "-shm"):
            p = self.db_path + ext
            if os.path.exists(p):
                os.unlink(p)

    def _init_db(self):
        # 清掉之前测试可能留的 wechat_accounts 行（针对跨 test 重用 url）
        try:
            DB.engine.dispose()
        except Exception:
            pass
        if getattr(DB, "Session", None) is not None:
            try:
                DB.Session.remove()
            except Exception:
                pass
            DB.Session = None
        DB.init(self.db_url)
        Base.metadata.create_all(DB.engine)
        # recommend tables 来自不同 Base (declarative_base 各 module 独立),
        # 需要单独 create_all,否则 _url_exists / _save_one 会报 "no such table"
        from core.recommend.models import (
            Base as RecommendBase,
            create_recommend_tables,
        )
        create_recommend_tables(DB.engine)

    def _make_account(self, account_id="3011113846", name="Agentic AI研习社",
                      biz="MzAxMTExMzg0Ng==", url=None) -> str:
        """插入账号行,返回 account.id。返回 id 而非 ORM 对象
        以避免跨 session 访问触发 DetachedInstanceError。"""
        db = DB.get_session()
        try:
            acct = WechatAccount(
                id=account_id, name=name, biz=biz, url=url,
                created_at=datetime.now(), updated_at=datetime.now(),
            )
            db.add(acct)
            db.commit()
            return acct.id
        finally:
            db.close()

    def _get_account(self, account_id) -> WechatAccount:
        """在 caller 的 session 内重新加载 account 对象,保持 active 状态。"""
        db = DB.get_session()
        try:
            return db.query(WechatAccount).filter_by(id=account_id).one()
        finally:
            db.close()


# ──────────────────────────────────────────────────────────────────── #
# fetch_followings
# ──────────────────────────────────────────────────────────────────── #

class TestFetchFollowings(WxCollectorTestBase):

    def test_empty_db(self):
        c = WxCollector()
        self.assertEqual(c.fetch_followings(), [])

    def test_returns_all_accounts(self):
        self._make_account("111", "账号A", "YWE=")
        self._make_account("222", "账号B", "YWI=")
        c = WxCollector()
        out = c.fetch_followings()
        ids = {a["user_id"] for a in out}
        self.assertEqual(ids, {"111", "222"})
        for a in out:
            self.assertIn("name", a)
            self.assertIn("biz", a)
            self.assertIn("url", a)


# ──────────────────────────────────────────────────────────────────── #
# _resolve_start_url
# ──────────────────────────────────────────────────────────────────── #

class TestResolveStartUrl(WxCollectorTestBase):

    def test_prefers_account_url(self):
        self._make_account(url=SAMPLE_URL)
        a = self._get_account("3011113846")
        c = WxCollector()
        self.assertEqual(c._resolve_start_url(a), SAMPLE_URL)

    def test_falls_back_to_latest_article(self):
        self._make_account(url=None)
        # 插 2 篇文章
        db = DB.get_session()
        try:
            db.add(WechatArticle(
                id="2651337000", account_id="3011113846", title="older",
                url=NORMALIZED_URL2,
                publish_time=datetime(2026, 5, 1, 0, 0),
                created_at=datetime.now(),
            ))
            db.add(WechatArticle(
                id="2651337605", account_id="3011113846", title="newer",
                url=NORMALIZED_URL,
                publish_time=datetime(2026, 6, 12, 8, 0),
                created_at=datetime.now(),
            ))
            db.commit()
        finally:
            db.close()
        a = self._get_account("3011113846")
        c = WxCollector()
        # 没 account.url, 应回退到 publish_time 最大的 url
        self.assertEqual(c._resolve_start_url(a), NORMALIZED_URL)

    def test_no_articles_returns_none(self):
        self._make_account(url=None)
        a = self._get_account("3011113846")
        c = WxCollector()
        self.assertIsNone(c._resolve_start_url(a))


# ──────────────────────────────────────────────────────────────────── #
# _url_exists / _ensure_recommend_source
# ──────────────────────────────────────────────────────────────────── #

class TestUrlExists(WxCollectorTestBase):

    def test_false_when_empty(self):
        db = DB.get_session()
        try:
            c = WxCollector()
            self.assertFalse(c._url_exists(db, NORMALIZED_URL))
        finally:
            db.close()

    def test_true_when_in_recommend(self):
        db = DB.get_session()
        try:
            # 先建 source 行
            src = RecommendSource(
                name="t", source_type="wechat", url="wechat://x",
            )
            db.add(src)
            db.commit()
            db.add(RecommendContent(
                source_id=src.id, source_type="wechat", source_name="t",
                title="x", url=NORMALIZED_URL,
            ))
            db.commit()
            c = WxCollector()
            self.assertTrue(c._url_exists(db, NORMALIZED_URL))
        finally:
            db.close()

    def test_true_when_in_wechat_articles(self):
        self._make_account()
        db = DB.get_session()
        try:
            db.add(WechatArticle(
                id="2651337605", account_id="3011113846", title="x",
                url=NORMALIZED_URL, publish_time=datetime.now(),
                created_at=datetime.now(),
            ))
            db.commit()
            c = WxCollector()
            self.assertTrue(c._url_exists(db, NORMALIZED_URL))
        finally:
            db.close()


class TestEnsureRecommendSource(WxCollectorTestBase):

    def test_creates_new(self):
        db = DB.get_session()
        try:
            c = WxCollector()
            sid = c._ensure_recommend_source(
                db, source_type="wechat", name="账号A", url="wechat://a",
            )
            self.assertGreater(sid, 0)
            row = db.query(RecommendSource).filter_by(id=sid).one()
            self.assertEqual(row.source_type, "wechat")
            self.assertEqual(row.name, "账号A")
        finally:
            db.close()

    def test_reuses_existing(self):
        db = DB.get_session()
        try:
            c = WxCollector()
            sid1 = c._ensure_recommend_source(
                db, source_type="wechat", name="账号A", url="wechat://a",
            )
            sid2 = c._ensure_recommend_source(
                db, source_type="wechat", name="账号A", url="wechat://a",
            )
            self.assertEqual(sid1, sid2)
        finally:
            db.close()


# ──────────────────────────────────────────────────────────────────── #
# _update_account_bookmark
# ──────────────────────────────────────────────────────────────────── #

class TestUpdateBookmark(WxCollectorTestBase):

    def test_updates_url_and_timestamp(self):
        self._make_account()
        c = WxCollector()
        c._update_account_bookmark(
            "3011113846", NORMALIZED_URL, datetime(2026, 6, 12, 8, 0),
        )
        db = DB.get_session()
        try:
            row = db.query(WechatAccount).filter_by(id="3011113846").one()
            self.assertEqual(row.url, NORMALIZED_URL)
            self.assertIsNotNone(row.last_collected_at)
        finally:
            db.close()

    def test_silently_skips_missing_account(self):
        c = WxCollector()
        # 不应抛异常
        c._update_account_bookmark("ghost", NORMALIZED_URL, None)


# ──────────────────────────────────────────────────────────────────── #
# _walk 分流（统一走 click，忽略 cur_album_id）
# ──────────────────────────────────────────────────────────────────── #

class TestWalkDispatch(WxCollectorTestBase):
    """验证 _walk 永远走 walk_via_click — 增量和全量统一覆盖全账号

    旧逻辑：URL 带 cur_album_id 就走 walk_via_album（单专辑，~6-7 篇）
    新逻辑：不论 URL 有没有 cur_album_id，都走 walk_via_click（覆盖全账号）
    """

    def test_walk_uses_click_when_url_has_album_id(self):
        """URL 带 cur_album_id 也走 click（不被专辑锁死）"""
        from unittest.mock import MagicMock
        c = WxCollector()
        with patch("scripts.wechat_walk.walk_via_click",
                   return_value=("Agentic AI研习社", [{"url": "x"}], [{"url": "y"}])) as mock_click, \
             patch("scripts.wechat_walk.walk_via_album") as mock_album:
            nick, prev, nxt, mode = c._walk(SAMPLE_URL)
        mock_click.assert_called_once()
        mock_album.assert_not_called()
        self.assertEqual(mode, "click")

    def test_walk_uses_click_when_url_has_no_album_id(self):
        """URL 不带 cur_album_id 也走 click（统一行为）"""
        from unittest.mock import MagicMock
        c = WxCollector()
        # 不带 cur_album_id 的 URL
        url_no_album = (
            "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng=="
            "&mid=2651337605&idx=1&sn=abc&chksm=80ba979c"
        )
        with patch("scripts.wechat_walk.walk_via_click",
                   return_value=("Agentic AI研习社", [{"url": "x"}], [{"url": "y"}])) as mock_click, \
             patch("scripts.wechat_walk.walk_via_album") as mock_album:
            nick, prev, nxt, mode = c._walk(url_no_album)
        mock_click.assert_called_once()
        mock_album.assert_not_called()
        self.assertEqual(mode, "click")

    def test_walk_passes_max_to_click(self):
        """walk_via_click 收到 max=DEFAULT_MAX_PER_WALK"""
        from collectors.wx.collector import DEFAULT_MAX_PER_WALK
        c = WxCollector()
        with patch("scripts.wechat_walk.walk_via_click",
                   return_value=("", [], [])) as mock_click:
            c._walk(NORMALIZED_URL)
        # 第一个位置参数是 url，第二个是 args
        args_passed = mock_click.call_args[0][1]
        self.assertEqual(args_passed.max, DEFAULT_MAX_PER_WALK)


# ──────────────────────────────────────────────────────────────────── #
# fetch_articles integration
# ──────────────────────────────────────────────────────────────────── #

class TestFetchArticlesIntegration(WxCollectorTestBase):
    """端到端 fetch_articles — 模拟 walk 输出"""

    def _patch_walk(self, prev_chain, next_chain, mode="click"):
        return patch.object(
            WxCollector, "_walk",
            return_value=("Agentic AI研习社", prev_chain, next_chain, mode),
        )

    def test_unknown_account_returns_error(self):
        c = WxCollector()
        saved, result = c.fetch_articles("ghost")
        self.assertEqual(saved, [])
        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertIn("不存在", result.error_message or "")

    def test_account_without_url_and_no_history_returns_no_more(self):
        self._make_account(url=None)
        c = WxCollector()
        saved, result = c.fetch_articles("3011113846")
        self.assertEqual(saved, [])
        self.assertEqual(result.status, CollectorStatus.NO_MORE)

    def test_walk_writes_both_tables(self):
        """正常 walk: 两表都被写,状态 SUCCESS,account.url 被更新"""
        self._make_account(url=SAMPLE_URL)
        prev, nxt = _make_chain()
        c = WxCollector()
        with self._patch_walk(prev, nxt), _patch_register_url():
            saved, result = c.fetch_articles("3011113846")
        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        # 2 个 unique url, 都被写入
        self.assertEqual(len(saved), 2)
        # wechat_articles 应有 2 行
        db = DB.get_session()
        try:
            self.assertEqual(
                db.query(WechatArticle).filter_by(account_id="3011113846").count(),
                2,
            )
            # recommend_contents 应有 2 行
            self.assertEqual(
                db.query(RecommendContent).count(),
                2,
            )
            # wechat_accounts.url 已被更新
            row = db.query(WechatAccount).filter_by(id="3011113846").one()
            self.assertIsNotNone(row.url)
            self.assertIsNotNone(row.last_collected_at)
        finally:
            db.close()

    def test_all_duplicates_returns_duplicate_status(self):
        """全 dup 命中 → DUPLICATE 状态（增量模式会基于此停止）"""
        self._make_account(url=SAMPLE_URL)
        # 预插两篇文章让它们变成 dup
        db = DB.get_session()
        try:
            for u, mid in [(NORMALIZED_URL, "2651337605"), (NORMALIZED_URL2, "2651337470")]:
                db.add(WechatArticle(
                    id=mid, account_id="3011113846", title="pre",
                    url=u, publish_time=datetime(2026, 6, 12, 8, 0),
                    created_at=datetime.now(),
                ))
            db.commit()
        finally:
            db.close()

        prev, nxt = _make_chain()
        c = WxCollector()
        with self._patch_walk(prev, nxt):
            saved, result = c.fetch_articles("3011113846")
        self.assertEqual(result.status, CollectorStatus.DUPLICATE)
        self.assertEqual(saved, [])

    def test_walk_exception_returns_error(self):
        self._make_account(url=SAMPLE_URL)
        c = WxCollector()
        with patch.object(
            WxCollector, "_walk",
            side_effect=RuntimeError("webbridge daemon down"),
        ):
            saved, result = c.fetch_articles("3011113846")
        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertIn("webbridge daemon down", result.error_message or "")


# ──────────────────────────────────────────────────────────────────── #
# BaseCollector.sync() 分流（增量 vs 全量）
# ──────────────────────────────────────────────────────────────────── #

class TestSyncModeDispatch(WxCollectorTestBase):
    """验证 sync() 主循环在增量模式遇 DUPLICATE 停止；全量模式遇 DUPLICATE 继续。

    用 MagicMock 替换 fetch_followings / fetch_articles 验证 BaseCollector 模板
    方法与 WxCollector 返回的 SyncResult 状态协作正常。
    """

    def test_incremental_stops_at_duplicate(self):
        from collectors.framework.enums import SyncType
        c = WxCollector()
        # 2 个账号: a1 SUCCESS (取一次就 break inner while), a2 永远返 DUPLICATE
        # 注意: BaseCollector 框架在 SUCCESS + cursor=None 时不会 break,
        #       会再 fetch 一次取 cursor. 所以要给够 side_effect。
        with patch.object(c, "fetch_followings", return_value=[
            {"user_id": "a1", "name": "A1"},
            {"user_id": "a2", "name": "A2"},
        ]), patch.object(c, "fetch_articles", side_effect=[
            # a1 第一次: SUCCESS + 有文章
            (["x"], SyncResult(status=CollectorStatus.SUCCESS)),
            # a1 第二次: SUCCESS + 空 articles (cursor=None → break)
            ([], SyncResult(status=CollectorStatus.SUCCESS)),
            # a2 第一次: DUPLICATE → 增量模式停止
            ([], SyncResult(status=CollectorStatus.DUPLICATE)),
        ]):
            result = c.sync(SyncType.INCREMENTAL)
        self.assertEqual(result.status, CollectorStatus.DUPLICATE)

    def test_full_continues_past_duplicate(self):
        from collectors.framework.enums import SyncType
        c = WxCollector()
        with patch.object(c, "fetch_followings", return_value=[
            {"user_id": "a1", "name": "A1"},
            {"user_id": "a2", "name": "A2"},
        ]), patch.object(c, "fetch_articles", side_effect=[
            # a1: 第一次 SUCCESS+有内容, 第二次 SUCCESS+空 → 跳出 a1
            (["x"], SyncResult(status=CollectorStatus.SUCCESS)),
            ([], SyncResult(status=CollectorStatus.SUCCESS)),
            # a2: 第一次 DUPLICATE (全量模式继续), 第二次 SUCCESS+有内容
            (["dup"], SyncResult(status=CollectorStatus.DUPLICATE)),
            (["y"], SyncResult(status=CollectorStatus.SUCCESS)),
            # a2 第三次: SUCCESS+空 → 跳出 a2
            ([], SyncResult(status=CollectorStatus.SUCCESS)),
        ]):
            result = c.sync(SyncType.FULL)
        # 全量模式: 第二个账号 SUCCESS, 主循环跑完
        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        # items_fetched = ["x"] + ["dup"] + ["y"] = 3
        self.assertEqual(result.items_fetched, 3)


if __name__ == "__main__":
    unittest.main()
