"""
Unit tests for scripts/wechat_register.py and scripts/wechat_walk.py helpers.

Covers:
  - decode_biz()                — base64 biz → numeric ID
  - normalize_url()             — strip tracking params, force https
  - parse_publish_time_text()   — "2026年6月12日 08:00" → datetime
  - register_url()              — idempotent upsert semantics against a temp SQLite

Pure-function tests run without any external dependency. DB-touching tests use
a throwaway SQLite file so they don't touch the project DBs.
"""

import os
import sys
import tempfile
import unittest
from datetime import datetime
from pathlib import Path
from unittest.mock import patch

# Make the shiji package importable AND ensure config.yaml is found.
# core/config.py reads config.yaml from CWD; running tests from any other
# directory makes cfg.get('db') return None, which breaks `core.db` import.
REPO_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(REPO_ROOT))
os.chdir(REPO_ROOT)

from scripts.wechat_register import (
    normalize_url,
    parse_publish_time_text,
    register_url,
)
from scripts.wechat_walk import decode_biz


class TestDecodeBiz(unittest.TestCase):
    """UT-WX-REG-001~003: decode_biz — base64 → numeric ID"""

    def test_valid_biz(self):
        # Sample biz from the conversation: "MzAxMTExMzg0Ng=="
        self.assertEqual(decode_biz("MzAxMTExMzg0Ng=="), "3011113846")

    def test_empty_returns_empty(self):
        self.assertEqual(decode_biz(""), "")

    def test_invalid_falls_back_to_raw(self):
        # b64decode on non-base64 chars raises; we should return the raw input
        # rather than crashing so the caller can spot the bad URL elsewhere.
        self.assertEqual(decode_biz("not!base64!@#"), "not!base64!@#")


class TestNormalizeUrl(unittest.TestCase):
    """UT-WX-REG-004~005: normalize_url — strip tracking, force https"""

    def test_keeps_five_essential_params(self):
        url = (
            "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337605"
            "&idx=1&sn=6bb469cefe5873f8b2b8855ebfad4599&chksm=80ba979c"
            "&cur_album_id=4541775438192525322&scene=189#wechat_redirect"
        )
        out = normalize_url(url)
        self.assertTrue(out.startswith("https://mp.weixin.qq.com/s?"))
        self.assertIn("__biz=MzAxMTExMzg0Ng==", out)
        self.assertIn("mid=2651337605", out)
        self.assertIn("idx=1", out)
        self.assertIn("sn=6bb469cefe5873f8b2b8855ebfad4599", out)
        self.assertIn("chksm=80ba979c", out)
        # Tracking params stripped
        self.assertNotIn("cur_album_id", out)
        self.assertNotIn("scene=", out)
        # Fragment replaced with #rd (canonical)
        self.assertTrue(out.endswith("#rd"))

    def test_decodes_html_amp(self):
        url = (
            "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&amp;mid=1"
            "&amp;idx=1&amp;sn=x&amp;chksm=y"
        )
        out = normalize_url(url)
        self.assertNotIn("&amp;", out)
        self.assertIn("mid=1", out)


class TestParsePublishTimeText(unittest.TestCase):
    """UT-WX-REG-006~009: parse_publish_time_text"""

    def test_full_format(self):
        self.assertEqual(
            parse_publish_time_text("2026年6月12日 08:00"),
            datetime(2026, 6, 12, 8, 0),
        )

    def test_single_digit_month_day(self):
        self.assertEqual(
            parse_publish_time_text("2026年1月2日 09:30"),
            datetime(2026, 1, 2, 9, 30),
        )

    def test_empty_returns_none(self):
        self.assertIsNone(parse_publish_time_text(""))

    def test_garbage_returns_none(self):
        self.assertIsNone(parse_publish_time_text("yesterday"))

    def test_out_of_range_returns_none(self):
        # Month 13 doesn't exist
        self.assertIsNone(parse_publish_time_text("2026年13月12日 08:00"))
        # Hour 25 doesn't exist
        self.assertIsNone(parse_publish_time_text("2026年6月12日 25:00"))


class TestRegisterUrlUpsert(unittest.TestCase):
    """UT-WX-REG-010~014: register_url — idempotent upsert semantics.

    Mocks fetch_account_meta and _read_extra_meta so no WebBridge daemon is
    needed. Each test gets a fresh temp SQLite so DB state is isolated.
    """

    URL = (
        "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337605"
        "&idx=1&sn=6bb469cefe5873f8b2b8855ebfad4599&chksm=80ba979c"
    )
    URL2_SAME_ACCT = (
        "https://mp.weixin.qq.com/s?__biz=MzAxMTExMzg0Ng==&mid=2651337470"
        "&idx=1&sn=1e0b85655d734b57b6a6714d54195e7d&chksm=80ba96e7"
    )

    def setUp(self):
        # Fresh temp DB per test.
        fd, self.db_path = tempfile.mkstemp(suffix=".db")
        os.close(fd)
        self.db_url = f"sqlite:///{self.db_path}"
        self._init_db()

    def tearDown(self):
        os.unlink(self.db_path)
        # Also wipe the WAL/SHM files SQLite leaves behind.
        for ext in ("-wal", "-shm"):
            p = self.db_path + ext
            if os.path.exists(p):
                os.unlink(p)

    def _init_db(self):
        # Lazy import so unit-test discovery doesn't fail on systems missing
        # SQLAlchemy before setUp runs.
        from core.db import DB
        from core.models import WechatAccount, WechatArticle  # noqa: F401
        from core.models.base import Base

        # Dispose cached connections from a prior test (the global DB
        # singleton is shared; without dispose() + Session.reset() the
        # second test's UPDATE hits a connection bound to the previous DB).
        try:
            DB.engine.dispose()
        except Exception:
            pass
        # Drop any leftover scoped session from a previous test so its
        # connection doesn't get reused against the new file.
        if getattr(DB, "Session", None) is not None:
            try:
                DB.Session.remove()
            except Exception:
                pass
            DB.Session = None
        DB.init(self.db_url)
        Base.metadata.create_all(DB.engine)

    def _patch_meta(
        self,
        biz_decoded="3011113846",
        biz_raw="MzAxMTExMzg0Ng==",
        nick="Agentic AI研习社",
        title="评测挂了？先别判死刑，可能是评测Agent走错了路",
        author="Leon",
        description="DiagEval 的核心思路是...",
        publish_text="2026年6月12日 08:00",
    ):
        """Patch both fetch_account_meta and _read_extra_meta in the
        wechat_register module so the test never hits WebBridge."""
        account_meta = {
            "biz_raw": biz_raw,
            "biz_decoded": biz_decoded,
            "nick": nick,
            "normalized_url": normalize_url(self.URL),
            "session": "test",
        }
        extra = {
            "title": title,
            "author": author,
            "description": description,
            "publish_time": parse_publish_time_text(publish_text),
        }
        return patch.multiple(
            "scripts.wechat_register",
            fetch_account_meta=lambda url, session="test": account_meta,
            _read_extra_meta=lambda session="test": extra,
        )

    # ── UT-WX-REG-010: first insert — both new ──
    def test_first_insert_creates_account_and_article(self):
        with self._patch_meta():
            result = register_url(self.URL, db_url=self.db_url)
        self.assertTrue(result["ok"])
        self.assertTrue(result["account_inserted"])
        self.assertTrue(result["article_inserted"])
        self.assertEqual(result["account"]["id"], "3011113846")
        self.assertEqual(result["account"]["name"], "Agentic AI研习社")
        # to_dict() serializes datetime → ISO string; check the value not type.
        self.assertEqual(result["article"]["publish_time"], "2026-06-12T08:00:00")

    # ── UT-WX-REG-011: re-register same URL — no-op ──
    def test_same_url_is_idempotent(self):
        with self._patch_meta():
            register_url(self.URL, db_url=self.db_url)
            result = register_url(self.URL, db_url=self.db_url)
        self.assertFalse(result["account_inserted"])
        self.assertFalse(result["article_inserted"])

    # ── UT-WX-REG-012: different URL, same account — only article new ──
    def test_second_article_under_same_account(self):
        # Patch the second URL's normalized_url too
        account_meta_2 = {
            "biz_raw": "MzAxMTExMzg0Ng==",
            "biz_decoded": "3011113846",
            "nick": "Agentic AI研习社",
            "normalized_url": normalize_url(self.URL2_SAME_ACCT),
            "session": "test",
        }
        extra_2 = {
            "title": "你的Agent上线了...",
            "author": "Leon",
            "description": "...",
            "publish_time": datetime(2026, 6, 3, 8, 0),
        }

        def fake_meta(url, session="test"):
            return account_meta_2 if "2651337470" in url else {
                "biz_raw": "MzAxMTExMzg0Ng==",
                "biz_decoded": "3011113846",
                "nick": "Agentic AI研习社",
                "normalized_url": normalize_url(url),
                "session": "test",
            }

        with patch("scripts.wechat_register.fetch_account_meta", side_effect=fake_meta), \
             patch("scripts.wechat_register._read_extra_meta", side_effect=lambda session="test": extra_2):
            r1 = register_url(self.URL, db_url=self.db_url)
            r2 = register_url(self.URL2_SAME_ACCT, db_url=self.db_url)

        self.assertTrue(r1["account_inserted"])
        self.assertTrue(r1["article_inserted"])
        self.assertFalse(r2["account_inserted"], "account should be reused")
        self.assertTrue(r2["article_inserted"], "second article should be inserted")

    # ── UT-WX-REG-013: missing __biz raises ──
    def test_missing_biz_raises(self):
        bad_url = "https://example.com/no-biz"
        with patch(
            "scripts.wechat_register.fetch_account_meta",
            side_effect=ValueError("URL is missing __biz"),
        ):
            with self.assertRaises(ValueError):
                register_url(bad_url, db_url=self.db_url)


if __name__ == "__main__":
    unittest.main()