#!/usr/bin/env python3
"""
wechat_register.py — Register a WeChat article URL into the new
wechat_accounts + wechat_articles tables.

Flow:
  1. Decode __biz + read the public account's display name from the article
     page via wechat_walk.fetch_account_meta() (Kimi WebBridge required).
  2. Upsert into wechat_accounts keyed by the decoded biz.
  3. Insert into wechat_articles; skip silently if the URL already exists.

Library:
    register_url(url) -> dict
        Returns the resulting account + article records. Raises on hard errors.

CLI:
    python3 wechat_register.py <wechat_url> [<wechat_url> ...]
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.parse
from datetime import datetime
from pathlib import Path

# Allow running from the repo root
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from core.db import DB
from core.models import WechatAccount, WechatArticle
from scripts.wechat_walk import fetch_account_meta, check_daemon  # noqa: E402

ESSENTIAL_PARAMS = ["__biz", "mid", "idx", "sn", "chksm"]


def normalize_url(url: str) -> str:
    """Mirror wechat_walk.normalize() without importing it (keeps import cheap)."""
    url = url.replace("&amp;", "&")
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    parts = [f"{k}={qs[k][0]}" for k in ESSENTIAL_PARAMS if k in qs and qs[k]]
    scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme
    return f"{scheme}://{parsed.netloc}{parsed.path}?{'&'.join(parts)}#rd"


def _read_extra_meta(session: str = "wechat-register") -> dict:
    """Pull title / publish_time / author / description from the current page.

    Reuses the browser tab that fetch_account_meta() already navigated to.
    Returns a dict with whatever fields could be extracted; missing fields
    fall back to None so callers can persist partial data.
    """
    import urllib.request

    code = r"""
    (() => {
      const out = {};
      const get = sel => {
        const el = document.querySelector(sel);
        return el ? (el.getAttribute('content') || el.textContent || '').trim() : '';
      };
      out.title = get('#activity-name, .rich_media_title') || document.title || '';
      out.author = get('meta[name="author"]') || get('meta[property="og:article:author"]') || '';
      out.description = get('meta[name="description"]') || get('meta[property="og:description"]') || '';
      const pubEl = document.getElementById('publish_time')
                 || document.querySelector('.js_publish_time')
                 || document.querySelector('[id*="publish_time"]');
      out.publish_time_text = pubEl ? (pubEl.textContent || '').trim() : '';
      return JSON.stringify(out);
    })()
    """
    body = json.dumps(
        {"action": "evaluate", "args": {"code": code}, "session": session}
    ).encode()
    req = urllib.request.Request(
        "http://127.0.0.1:10086/command",
        body,
        {"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            resp = json.loads(r.read())
        val = (resp.get("data") or {}).get("value") or "{}"
    except Exception:
        return {}

    try:
        raw = json.loads(val)
    except Exception:
        return {}

    text = raw.get("publish_time_text") or ""
    publish_time = None
    if text:
        # Examples: "2026年6月12日 08:00"  →  2026-06-12 08:00
        import re

        m = re.match(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{1,2})", text)
        if m:
            y, mo, d, hh, mm = (int(x) for x in m.groups())
            try:
                publish_time = datetime(y, mo, d, hh, mm)
            except ValueError:
                publish_time = None

    return {
        "title": raw.get("title") or None,
        "author": raw.get("author") or None,
        "description": raw.get("description") or None,
        "publish_time": publish_time,
    }


_PUBLISH_TIME_RE = re.compile(r"(\d{4})年(\d{1,2})月(\d{1,2})日\s*(\d{1,2}):(\d{1,2})")


def parse_publish_time_text(text: str):
    """Parse WeChat's display date string into a `datetime`, or `None`.

    Examples:
        "2026年6月12日 08:00"  →  datetime(2026, 6, 12, 8, 0)
        ""                     →  None
        "garbage"              →  None
        "2026年13月40日 25:99" →  None  (out-of-range components)
    """
    if not text:
        return None
    m = _PUBLISH_TIME_RE.match(text)
    if not m:
        return None
    y, mo, d, hh, mm = (int(x) for x in m.groups())
    try:
        return datetime(y, mo, d, hh, mm)
    except ValueError:
        return None


def register_url(
    url: str,
    *,
    db_session=None,
    db_url: str | None = None,
    session: str = "wechat-register",
) -> dict:
    """Register one WeChat URL.

    Idempotent:
      - Account row is upserted by `id == biz_decoded`; existing rows keep
        their created_at and only refresh name / biz / updated_at.
      - Article row is inserted; if the URL already exists, the call returns
        the existing record with `inserted=False`.

    Returns a dict describing the outcome, suitable for JSON serialization.
    """
    if db_url:
        # Re-init the global engine so subsequent queries hit the requested DB.
        # Done BEFORE fetching metadata so we don't accidentally touch the
        # default production DB if the caller passes --db.
        DB.init(db_url)

    meta = fetch_account_meta(url, session=session)
    extra = _read_extra_meta(session=session)
    normalized = meta["normalized_url"]
    biz_decoded = meta["biz_decoded"]
    if not biz_decoded:
        raise ValueError("Could not decode __biz from URL")

    qs = urllib.parse.parse_qs(urllib.parse.urlparse(url).query)
    article_id = (qs.get("mid") or [""])[0] or normalized

    owns_session = False
    if db_session is None:
        db_session = DB.get_session()
        owns_session = True

    try:
        # --- account ---
        account = (
            db_session.query(WechatAccount).filter_by(id=biz_decoded).one_or_none()
        )
        account_inserted = False
        if account is None:
            account = WechatAccount(
                id=biz_decoded,
                name=meta["nick"] or "(unknown)",
                biz=meta["biz_raw"],
                created_at=datetime.now(),
            )
            account_inserted = True
        else:
            # refresh name / biz if a richer value is now available
            if meta["nick"] and meta["nick"] != account.name:
                account.name = meta["nick"]
            if meta["biz_raw"] and meta["biz_raw"] != account.biz:
                account.biz = meta["biz_raw"]
        account.updated_at = datetime.now()
        db_session.add(account)
        db_session.flush()  # ensure FK target exists before inserting article

        # --- article ---
        existing = (
            db_session.query(WechatArticle).filter_by(url=normalized).one_or_none()
        )
        if existing is not None:
            db_session.commit()
            return {
                "ok": True,
                "account": account.to_dict(),
                "account_inserted": account_inserted,
                "article": existing.to_dict(),
                "article_inserted": False,
                "url": normalized,
            }

        article = WechatArticle(
            id=article_id,
            account_id=account.id,
            title=extra.get("title"),
            url=normalized,
            description=extra.get("description"),
            publish_time=extra.get("publish_time"),
            author=extra.get("author") or meta["nick"] or None,
            created_at=datetime.now(),
            updated_at=datetime.now(),
        )
        db_session.add(article)
        db_session.commit()

        return {
            "ok": True,
            "account": account.to_dict(),
            "account_inserted": account_inserted,
            "article": article.to_dict(),
            "article_inserted": True,
            "url": normalized,
        }
    except Exception:
        db_session.rollback()
        raise
    finally:
        if owns_session:
            db_session.close()


def _ensure_tables() -> None:
    """Create the new tables if they don't yet exist (idempotent)."""
    from core.models.base import Base

    Base.metadata.create_all(DB.engine)


def main():
    ap = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    ap.add_argument("urls", nargs="+", help="WeChat article URL(s)")
    ap.add_argument(
        "--ensure-tables", action="store_true",
        help="Create the new tables before registering",
    )
    ap.add_argument(
        "--db",
        help="Override DB connection (e.g. sqlite:///test/data/db_test.db)",
    )
    args = ap.parse_args()

    check_daemon()
    if args.db:
        DB.init(args.db)
    if args.ensure_tables:
        _ensure_tables()

    for url in args.urls:
        try:
            result = register_url(url)
        except Exception as e:
            print(f"❌ {url}: {e}", file=sys.stderr)
            continue
        flags = []
        if result["account_inserted"]:
            flags.append("account+")
        else:
            flags.append("account=")
        flags.append("article+" if result["article_inserted"] else "article=")
        print(
            f"✅ {result['account']['name']} (biz={result['account']['id']}) "
            f"[{' '.join(flags)}] → {result['url']}"
        )


if __name__ == "__main__":
    main()