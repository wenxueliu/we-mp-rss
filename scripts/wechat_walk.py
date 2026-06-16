#!/usr/bin/env python3
"""
wechat_walk.py — Walk a WeChat public-account article chain via Kimi WebBridge.

Usage:
    python3 wechat_walk.py [--mode MODE] <wechat_url>... [-o output_dir] [-n name] [-m max] [-v]
                            [--register] [--db DB_URL]

Modes:
    album   按专辑获取 — fetch the full album listing via mp/appmsgalbum
                      (fast, 1 round trip + pagination for large albums).
                      Requires the URL to carry __biz and cur_album_id.

    click   全量路径获取 — actually click 下一篇/上一篇 in the browser,
                          walking the chain page by page (thorough, no API).
                          Works for any article that has prev/next buttons.

    auto    Smart default: try album first, fall back to click on failure
            or when the URL has no album context.

Output:
    {公众号名字}.json containing prev_chain and next_chain (both include
    the start article as the first entry).

--register   Additionally upsert every walked article into the new
             wechat_accounts / wechat_articles tables (uses wechat_register.register_url).

Requires: Kimi WebBridge daemon running + browser extension connected.
"""

import argparse
import json
import re
import sys
import time
import urllib.parse
import urllib.request
from pathlib import Path

WB_URL = "http://127.0.0.1:10086/command"
SESSION = "wechat-walk"
GROUP = "微信文章遍历"
PAGE_WAIT = 2.0


# --------------------------------------------------------------------------- #
# WebBridge helpers
# --------------------------------------------------------------------------- #

def wb(action, args, session=SESSION):
    body = json.dumps({"action": action, "args": args, "session": session}).encode()
    req = urllib.request.Request(
        WB_URL, body, {"Content-Type": "application/json"}, method="POST"
    )
    with urllib.request.urlopen(req, timeout=30) as r:
        out = json.loads(r.read())
    if not out.get("ok"):
        raise RuntimeError(out.get("error", "webbridge failed"))
    return out["data"]


def check_daemon():
    try:
        urllib.request.urlopen(
            urllib.request.Request(
                WB_URL,
                b'{"action":"list_tabs","args":{},"session":"_"}',
                {"Content-Type": "application/json"},
                method="POST",
            ),
            timeout=3,
        ).read()
    except Exception as e:
        sys.exit(
            f"❌ WebBridge not reachable: {e}\n"
            f"   Run: ~/.kimi-webbridge/bin/kimi-webbridge status"
        )


def navigate(url, new_tab=True):
    wb("navigate", {"url": url, "newTab": new_tab, "group_title": GROUP})


def wait(s=PAGE_WAIT):
    time.sleep(s)


def js(code, session: str = SESSION):
    return wb("evaluate", {"code": code}, session=session).get("value")


def click(sel):
    wb("click", {"selector": sel})


# --------------------------------------------------------------------------- #
# URL helpers
# --------------------------------------------------------------------------- #

ESSENTIAL_PARAMS = ["__biz", "mid", "idx", "sn", "chksm"]


def normalize(url):
    """Canonicalize a WeChat article URL: keep only the 5 identifying params,
    force https, drop any fragment. This makes URLs from the album API and
    from real browser navigation compare equal."""
    url = url.replace("&amp;", "&")
    parsed = urllib.parse.urlparse(url)
    qs = urllib.parse.parse_qs(parsed.query)
    parts = [f"{k}={qs[k][0]}" for k in ESSENTIAL_PARAMS if k in qs and qs[k]]
    scheme = "https" if parsed.scheme in ("http", "https") else parsed.scheme
    return f"{scheme}://{parsed.netloc}{parsed.path}?{'&'.join(parts)}#rd"


def parse_qs(url):
    return urllib.parse.parse_qs(urllib.parse.urlparse(url).query)


# --------------------------------------------------------------------------- #
# Page extraction
# --------------------------------------------------------------------------- #

def get_nick_name():
    return js(
        """(() => {
      const sels = ['#js_name', '.rich_media_meta_nick_name', '.profile_nickname'];
      for (const s of sels) {
        const el = document.querySelector(s);
        if (el && el.textContent.trim()) return el.textContent.trim();
      }
      return '';
    })()"""
    ) or ""


def decode_biz(biz_b64: str) -> str:
    """Decode WeChat's base64-encoded __biz to the public account's numeric ID.

    WeChat pads the biz string with '=' so it's safe to feed to base64 decoder.
    On any decode error the raw value is returned untouched.
    """
    import base64

    if not biz_b64:
        return ""
    try:
        return base64.b64decode(biz_b64 + "=" * (-len(biz_b64) % 4)).decode(
            "utf-8", errors="replace"
        )
    except Exception:
        return biz_b64


def fetch_account_meta(
    url: str,
    navigate_first: bool = True,
    session: str = SESSION,
) -> dict:
    """Fetch public-account metadata for a WeChat article URL.

    Returns a dict with:
      - biz_raw:    the original base64 __biz from the URL
      - biz_decoded: the decoded numeric public-account ID
      - nick:       the public account's display name (Chinese)
      - normalized_url: URL with only the 5 identifying params kept

    Requires the WebBridge daemon; navigates the current tab to `url` first
    unless `navigate_first=False` (e.g. when the page is already loaded).
    `session` lets the caller reuse an existing WebBridge session so that any
    follow-up `evaluate` calls land on the same tab.
    """
    qs = parse_qs(url)
    biz_raw = (qs.get("__biz") or [""])[0]
    if not biz_raw:
        raise ValueError("URL is missing __biz")
    biz_decoded = decode_biz(biz_raw)

    if navigate_first:
        # Open in current tab of `session` so subsequent evaluate calls see
        # the new page rather than a stale tab from a different session.
        wb("navigate", {"url": url, "newTab": False}, session=session)
        wait()

    nick = js(
        """(() => {
      const sels = ['#js_name', '.rich_media_meta_nick_name', '.profile_nickname'];
      for (const s of sels) {
        const el = document.querySelector(s);
        if (el && el.textContent.trim()) return el.textContent.trim();
      }
      return '';
    })()""",
        session=session,
    ) or ""
    return {
        "biz_raw": biz_raw,
        "biz_decoded": biz_decoded,
        "nick": nick,
        "normalized_url": normalize(url),
        "session": session,
    }


def get_page_title():
    return (
        js(
            "document.querySelector('#activity-name, .rich_media_title')"
            "?.textContent?.trim() || document.title || ''"
        )
        or ""
    )


# --------------------------------------------------------------------------- #
# Path 1: 按专辑获取 — album API
# --------------------------------------------------------------------------- #

def fetch_album_page(biz, album_id, begin_msgid="", begin_idx=""):
    url = (
        f"https://mp.weixin.qq.com/mp/appmsgalbum"
        f"?action=getalbum&__biz={biz}&album_id={album_id}&count=20"
    )
    if begin_msgid:
        url += f"&begin_msgid={begin_msgid}&begin_idx={begin_idx}"
    navigate(url, new_tab=False)
    wait(2.0)
    val = js(
        """(() => {
      const d = window.cgiData;
      if (!d) return null;
      return JSON.stringify({
        nick: d.nick_name || '',
        more: d.continue_flag || 0,
        articles: (d.articleList || []).map(a => ({
          t: a.title, m: a.msgid, u: a.url
        }))
      });
    })()"""
    )
    return json.loads(val) if val else None


def collect_album(biz, album_id, max_pages=20):
    """Walk the album API paginated until continue_flag is 0."""
    nick, all_articles, last_mid, last_idx = "", [], "", ""
    for _ in range(max_pages):
        page = fetch_album_page(biz, album_id, last_mid, last_idx)
        if not page or not page.get("articles"):
            break
        nick = nick or page.get("nick", "")
        all_articles.extend(page["articles"])
        if not page.get("more") or not page["articles"]:
            break
        last = page["articles"][-1]
        last_mid, last_idx = last["m"], "1"
    return nick, all_articles


def build_chains(articles, input_url, nick):
    """Split the album listing into prev/next chains around input URL."""
    input_mid = (parse_qs(input_url).get("mid") or [""])[0]
    items = [{"title": a["t"], "url": normalize(a["u"])} for a in articles]
    idx = next((i for i, a in enumerate(articles) if a["m"] == input_mid), -1)
    if idx < 0:
        return nick, [{"title": "", "url": normalize(input_url)}], []
    next_chain = items[idx:]                              # [current, nxt1, nxt2, ...]
    prev_chain = list(reversed(items[: idx + 1]))         # [current, prv1, ..., oldest]
    return nick, prev_chain, next_chain


def walk_via_album(url, args):
    """按专辑获取: 1 round trip to read cgiData.articleList, return chains."""
    qs = parse_qs(url)
    biz = (qs.get("__biz") or [""])[0]
    album_id = (qs.get("cur_album_id") or [""])[0]
    if not biz:
        raise ValueError("URL is missing __biz")
    if not album_id:
        raise ValueError("URL is missing cur_album_id; cannot use album mode")
    nick, articles = collect_album(biz, album_id)
    if not articles:
        raise ValueError(f"album API returned no articles (album_id={album_id})")
    nick, prev_chain, next_chain = build_chains(articles, url, nick)
    return nick, prev_chain, next_chain


# --------------------------------------------------------------------------- #
# Path 2: 全量路径获取 — click-based walking
# --------------------------------------------------------------------------- #

def walk_via_click(url, args, verbose=False):
    """全量路径获取: open article, click 下一篇 until gone, then 上一篇 until gone."""
    navigate(url, new_tab=True)
    wait()
    nick = get_nick_name()
    if verbose:
        print(f"   Public account: {nick}")

    # Next chain (下一篇)
    next_chain = [{"title": get_page_title(), "url": normalize(url)}]
    for i in range(1, args.max):
        if not js("!!document.querySelector('.album_read_nav_next')"):
            if verbose:
                print(f"   ↳ no more next after {i - 1} steps")
            break
        click(".album_read_nav_next")
        wait()
        cur_url = js("location.href") or ""
        next_chain.append(
            {"title": get_page_title(), "url": normalize(cur_url)}
        )
        if verbose:
            print(f"   ↳ next #{i}: {next_chain[-1]['title'][:50]}")

    # Reset to start URL, then walk prev (上一篇)
    navigate(url, new_tab=False)
    wait()
    prev_chain = [{"title": get_page_title(), "url": normalize(url)}]
    for i in range(1, args.max):
        if not js("!!document.querySelector('.album_read_nav_prev')"):
            if verbose:
                print(f"   ↳ no more prev after {i - 1} steps")
            break
        click(".album_read_nav_prev")
        wait()
        cur_url = js("location.href") or ""
        prev_chain.append(
            {"title": get_page_title(), "url": normalize(cur_url)}
        )
        if verbose:
            print(f"   ↳ prev #{i}: {prev_chain[-1]['title'][:50]}")

    return nick, prev_chain, next_chain


# --------------------------------------------------------------------------- #
# Mode dispatch
# --------------------------------------------------------------------------- #

def walk_auto(url, args):
    """auto: try album, fall back to click. Returns (used_mode, nick, prev, next)."""
    qs = parse_qs(url)
    if (qs.get("cur_album_id") or [""])[0]:
        try:
            return ("album",) + walk_via_album(url, args)
        except Exception as e:
            if args.verbose:
                print(f"⚠️  album path failed: {e}; falling back to click")
    return ("click",) + walk_via_click(url, args, args.verbose)


# --------------------------------------------------------------------------- #
# Main
# --------------------------------------------------------------------------- #

def process_one(url, args):
    qs = parse_qs(url)
    biz = (qs.get("__biz") or [""])[0]
    album_id = (qs.get("cur_album_id") or [""])[0]
    if not biz:
        print(f"⚠️  Skip (no __biz): {url}", file=sys.stderr)
        return None

    if args.mode == "album":
        if args.verbose:
            print(f"⚡ Mode=album: album_id={album_id}")
        mode_used, nick, prev_chain, next_chain = ("album",) + walk_via_album(url, args)
    elif args.mode == "click":
        if args.verbose:
            print(f"🐢 Mode=click: walking by clicking prev/next")
        mode_used, nick, prev_chain, next_chain = ("click",) + walk_via_click(url, args, args.verbose)
    else:  # auto
        mode_used, nick, prev_chain, next_chain = walk_auto(url, args)
        if args.verbose:
            print(f"🔀 Mode=auto → used {mode_used}")

    if not nick:
        nick = "unknown"
    safe = re.sub(r'[\\/:*?"<>|\s]+', '_', nick).strip('_') or "unknown"
    out_path = Path(args.output_dir) / f"{args.name or safe}.json"
    out_path.parent.mkdir(parents=True, exist_ok=True)

    payload = {
        "mode": mode_used,            # album | click
        "public_account": nick,
        "album_id": album_id or None,
        "start_url": normalize(url),
        "prev_chain": prev_chain,     # walking 上一篇
        "next_chain": next_chain,     # walking 下一篇
    }
    out_path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(
        f"✅ {nick} | mode={mode_used} | prev={len(prev_chain)} next={len(next_chain)} | {out_path}"
    )

    # Optionally upsert every walked article into wechat_accounts / wechat_articles.
    # Chains are deduped by normalized URL, so the same article appearing in both
    # prev_chain and next_chain (the start article) is only registered once.
    if getattr(args, "register", False):
        _register_chain(
            nick=nick,
            prev_chain=prev_chain,
            next_chain=next_chain,
            db_url=getattr(args, "db", None),
            session_tag=f"wechat-walk-{biz or 'unknown'}",
            verbose=args.verbose,
        )

    return out_path


def _register_chain(
    nick: str,
    prev_chain: list,
    next_chain: list,
    db_url: str | None,
    session_tag: str,
    verbose: bool = False,
) -> None:
    """Upsert every walked article into the new wechat_* tables.

    Imported lazily so `wechat_walk` keeps working without the SQLAlchemy stack
    for users who don't pass `--register`. We use a single WebBridge session
    for all registrations so the daemon doesn't fragment them into separate
    tab groups.
    """
    from scripts.wechat_register import register_url

    seen: set[str] = set()
    articles: list[dict] = []
    for entry in prev_chain + next_chain:
        url = entry.get("url")
        if not url or url in seen:
            continue
        seen.add(url)
        articles.append(entry)

    inserted_articles = 0
    inserted_account = False
    for i, entry in enumerate(articles, 1):
        try:
            result = register_url(entry["url"], session=session_tag, db_url=db_url)
        except Exception as e:
            print(f"   ⚠️  register failed for {entry['url']}: {e}", file=sys.stderr)
            continue
        if result["account_inserted"]:
            inserted_account = True
        if result["article_inserted"]:
            inserted_articles += 1
        if verbose:
            print(
                f"   ↳ register #{i}: {result['account']['name']} "
                f"({'account+' if result['account_inserted'] else 'account='} "
                f"{'article+' if result['article_inserted'] else 'article='})"
            )

    print(
        f"   📥 registered {inserted_articles}/{len(articles)} articles"
        + (" (new account)" if inserted_account else " (existing account)")
    )


def main():
    ap = argparse.ArgumentParser(
        description=__doc__,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    # NOTE: mode used to be a positional `nargs="?"`, but that broke argparse
    # because the required `urls` (nargs="+") greedily consumed the first
    # positional, swallowing `mode` even when the user passed it. Promoting
    # mode to a `--mode` flag fixes the conflict; `mode` keeps default 'auto'.
    ap.add_argument(
        "--mode", default="auto",
        choices=["album", "click", "auto"],
        help="Traversal mode (default: auto — try album, fall back to click)",
    )
    ap.add_argument("urls", nargs="+", help="WeChat article URL(s)")
    ap.add_argument("-o", "--output-dir", default=".", help="Output directory (default: cwd)")
    ap.add_argument("-n", "--name", help="Override output filename (without .json)")
    ap.add_argument("-m", "--max", type=int, default=200, help="Max articles per direction (default: 200, click mode only)")
    ap.add_argument("-v", "--verbose", action="store_true", help="Verbose progress")
    ap.add_argument(
        "--register", action="store_true",
        help="Upsert every walked article into wechat_accounts / wechat_articles tables",
    )
    ap.add_argument(
        "--db",
        help="DB connection for --register (e.g. sqlite:///test/data/db_test.db); "
             "defaults to cfg.get('db')",
    )
    args = ap.parse_args()

    check_daemon()
    for url in args.urls:
        try:
            process_one(url, args)
        except Exception as e:
            print(f"❌ Failed for {url}: {e}", file=sys.stderr)
            continue


if __name__ == "__main__":
    main()
