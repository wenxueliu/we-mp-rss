"""微信读书「我的笔记」抓取 — 通过 Kimi WebBridge 控制本地浏览器

设计动机（与 collectors/zhihu/recommend_webbridge.py 同源）:
  autocli YAML pipeline 的 DOM evaluate 在 daemon 失稳 / extension tab 状态
  失效时返回 returncode=0 + stdout=[]，shiji 误判为 NO_MORE 漏数据。
  Kimi WebBridge 走独立 daemon + 独立 extension 通道，每次 navigate 用 newTab=true
  开新 tab，与 autocli 互不干扰，规避 tab 复用 flake。
  详见项目记忆 project_webbridge_replace_autocli_pattern.md。

调用方（待 collectors.weread.collector.WereadCollector 实现）:
  fetch_my_notes(limit=N) → list[dict]

返回字段契约:
  {book_id, title, author, cover, highlights_count, notes_count,
   review_count, url, _cursor, _is_end}
  - book_id: weread book id（与 URL /web/book/<id> 对应）
  - highlights_count: 划线数
  - notes_count: 公开笔记数
  - review_count: 书评数
  - url: 跳转链接（绝对 URL）

异常分层:
  WebBridgeUnavailable — daemon 未启动 / 端口未监听 / extension 未连接
  WebBridgeError      — daemon 返回 ok=false / 响应格式异常
  WeReadPageError     — 页面加载失败 / DOM 结构无法解析

依赖:
  - Kimi WebBridge daemon 已在 127.0.0.1:10086 监听
  - Chrome 扩展已连接 daemon
  - 用户浏览器已登录微信读书账号（weread.qq.com）

健康检查命令（运维侧）:
  ~/.kimi-webbridge/bin/kimi-webbridge status

第二阶段路线（占位,本文件不实现）:
  per-book 笔记详情页抓取（在 fetch_my_notes 返回的 book 上二次 navigate
  https://weread.qq.com/web/book/<book_id>/notes），单本书 highlight + note
  全量翻页。当前只做 book-level 元数据列表,保持单次采集简单可控。
"""
import json
import logging
import time
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
WEBBRIDGE_SESSION = "shiji-weread-notes"
WEBBRIDGE_GROUP_TITLE = "Shiji - 微信读书笔记"
HTTP_TIMEOUT_S = 60
RENDER_WAIT_S = 5  # 笔记总览页 SSR + 懒加载完成时间

# WeRead「我的笔记」总览页 URL（用户已登录态下访问）
WEREAD_NOTES_URL = "https://weread.qq.com/web/notes"


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达（未启动 / 端口未监听 / 网络异常）"""


class WeReadPageError(WebBridgeError):
    """微信读书页面加载或结构解析失败"""


def _post(action: str, args: dict) -> dict:
    """POST /command 到 WebBridge daemon，返回 data 字段。

    Raises:
        WebBridgeUnavailable: daemon 不可达 / 超时
        WebBridgeError:       daemon 返回 ok=false 或响应格式异常
    """
    payload = json.dumps({
        "action": action,
        "args": args,
        "session": WEBBRIDGE_SESSION,
    }).encode("utf-8")
    req = Request(
        WEBBRIDGE_ENDPOINT,
        data=payload,
        headers={"Content-Type": "application/json"},
        method="POST",
    )
    try:
        with urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310 (本地 daemon)
            body = resp.read()
    except URLError as e:
        raise WebBridgeUnavailable(
            f"WebBridge daemon 不可达 ({WEBBRIDGE_ENDPOINT}): {e}. "
            "请确认 ~/.kimi-webbridge/bin/kimi-webbridge status 显示 "
            "running=true + extension_connected=true"
        ) from e
    except TimeoutError as e:
        raise WebBridgeUnavailable(
            f"WebBridge daemon 响应超时 ({HTTP_TIMEOUT_S}s)"
        ) from e

    try:
        data = json.loads(body.decode("utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise WebBridgeError(f"WebBridge 返回非 JSON: {body[:200]!r}") from e

    if not data.get("ok"):
        raise WebBridgeError(f"WebBridge action={action} 失败: {data}")
    return data.get("data") or {}


# JS 抓取块：抽取「我的笔记」总览页每本书的元数据。
#
# 关键设计点：
#   1. WeRead 前端是 CSS Modules 风格,类名带哈希后缀（如 "title_abc123"）,
#      用 [class*=title] / [class*=Title] 这种 substring 选择器兜底。
#   2. 链接相对路径 /web/book/<id> → 补 host 成绝对 URL,避免后续 caller
#      拼接时和 zhihu 一样遇到 double-slash 问题。
#   3. 数字字段（划线/笔记/书评数）容错:非数字文本 → 0。
#   4. 任何字段缺失 → 跳过该卡片,绝不返半残数据（与 recommend_webbridge
#      一致的"宁少勿脏"原则）。
#
# 占位符 __LIMIT__ 由 Python 端 replace 注入（避免 f-string 转义 {}）。
NOTES_JS = r"""
(() => {
  const limit = __LIMIT__;
  const HOST = 'https://weread.qq.com';
  const result = [];

  // 笔记总览页每本书一个卡片。className 带 hash, 用 substring 兜底。
  const cards = document.querySelectorAll(
    '[class*="noteItem"], [class*="note_item"], [class*="NoteItem"], ' +
    '[class*="bookItem"], [class*="book_item"], [class*="BookItem"]'
  );

  for (const card of cards) {
    // 标题: 优先 [class*=title] / h2/h3, 退路取第一个非空文本节点
    let title = '';
    const titleEl = card.querySelector(
      '[class*="title"]:not([class*="subtitle"]):not([class*="SubTitle"]), ' +
      'h2, h3'
    );
    if (titleEl) {
      title = (titleEl.textContent || '').trim();
    }

    // 作者: [class*=author] 或 [class*=writer]
    let author = '';
    const authorEl = card.querySelector('[class*="author"], [class*="writer"]');
    if (authorEl) {
      author = (authorEl.textContent || '').trim();
    }

    // 封面: img 标签 src / data-src
    let cover = '';
    const imgEl = card.querySelector('img');
    if (imgEl) {
      cover = (imgEl.getAttribute('src') || imgEl.getAttribute('data-src') || '').trim();
    }

    // 链接: a[href*="/web/book/"] → book_id
    let bookId = '';
    let url = '';
    const linkEl = card.querySelector('a[href*="/web/book/"]');
    if (linkEl) {
      const href = linkEl.getAttribute('href') || '';
      const m = href.match(/\/web\/book\/([A-Za-z0-9_-]+)/);
      if (m) {
        bookId = m[1];
        url = href.startsWith('http') ? href : (HOST + href);
      }
    }

    // 划线/笔记/书评数: WeRead 总览页显示在卡片底部的小徽标
    // class 名含 highlight/note/review/count 之一
    let highlightsCount = 0;
    let notesCount = 0;
    let reviewCount = 0;
    const numEls = card.querySelectorAll(
      '[class*="highlight"], [class*="note"], [class*="review"], ' +
      '[class*="count"], [class*="Count"]'
    );
    for (const el of numEls) {
      const txt = (el.textContent || '').trim();
      const m = txt.match(/(\d+)/);
      if (!m) continue;
      const n = parseInt(m[1], 10);
      const cls = (el.className || '').toLowerCase();
      if (cls.includes('highlight') || cls.includes('划线')) highlightsCount = n;
      else if (cls.includes('review') || cls.includes('书评') || cls.includes('想法')) reviewCount = n;
      else if (cls.includes('note') || cls.includes('笔记')) notesCount = n;
    }

    // 必填字段缺失 → 跳过,绝不返半残数据
    if (!bookId || !title) continue;

    result.push({
      book_id: bookId,
      title: title.substring(0, 200),
      author: author.substring(0, 100),
      cover,
      highlights_count: highlightsCount,
      notes_count: notesCount,
      review_count: reviewCount,
      url,
    });
    if (result.length >= limit) break;
  }

  // 笔记总览页是一次性快照(单页/内部滚动加载,但 WebBridge 视角下是单次
  // DOM evaluate),不分页,直接标 is_end=true。
  if (result.length > 0) {
    result[result.length - 1]._cursor = '';
    result[result.length - 1]._is_end = true;
  }
  return JSON.stringify(result);
})()
""".strip()


def fetch_my_notes(
    limit: int = 200,
    render_wait_s: float = RENDER_WAIT_S,
) -> list[dict]:
    """通过 Kimi WebBridge 抓取微信读书「我的笔记」总览页。

    流程：
      1. navigate https://weread.qq.com/web/notes (newTab=true, 独立 session group)
      2. sleep render_wait_s 等笔记列表懒加载完成
      3. evaluate NOTES_JS 抽取 book-level 卡片
      4. close_tab 清理（无论成败）

    Args:
        limit:         最多返回多少本书
        render_wait_s: 等待页面渲染的秒数；默认 5s。秒数过短会丢卡片。

    Returns:
        list[dict]，字段：
          {book_id, title, author, cover, highlights_count, notes_count,
           review_count, url, _cursor, _is_end}
        空列表表示账号确实没笔记/没划线（NO_MORE，合法状态）。

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        WeReadPageError:      页面 navigate 失败 / evaluate 返回值结构异常
    """
    tab_opened = False
    try:
        nav = _post("navigate", {
            "url": WEREAD_NOTES_URL,
            "newTab": True,
            "group_title": WEBBRIDGE_GROUP_TITLE,
        })
        if not nav.get("success"):
            raise WeReadPageError(f"navigate 微信读书笔记页失败: {nav}")
        tab_opened = True
        logger.info(
            "微信读书笔记 tab 已打开: tabId=%s, url=%s",
            nav.get("tabId"), nav.get("url"),
        )

        time.sleep(render_wait_s)

        js = NOTES_JS.replace("__LIMIT__", str(int(limit)))
        ev = _post("evaluate", {"code": js})
        if ev.get("type") != "string":
            raise WeReadPageError(f"evaluate 返回类型异常: {ev}")

        raw_value = ev.get("value") or "[]"
        try:
            items = json.loads(raw_value)
        except json.JSONDecodeError as e:
            raise WeReadPageError(
                f"evaluate value 不是合法 JSON: {raw_value[:200]!r}"
            ) from e
        if not isinstance(items, list):
            raise WeReadPageError(
                f"evaluate value 不是 list: {type(items).__name__}"
            )

        logger.info(
            "微信读书笔记抓取: %d 本书 (limit=%d)",
            len(items), limit,
        )
        return items
    finally:
        # 无论成败都关 tab,避免堆积。失败不影响主返回值。
        if tab_opened:
            try:
                _post("close_tab", {})
            except Exception as e:
                logger.warning("close_tab 失败: %s", e)