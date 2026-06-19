"""知乎关注列表抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli adapter (adapters/zhihu/following.yaml) 的 DOM 抓取方案。

设计动机 (2026-06-10 复测):
  原 autocli 走 DOM evaluate 抓 https://www.zhihu.com/people/{token}/following 页面,
  但前端用 IntersectionObserver 触发 lazy load, DOM evaluate 抓完首屏 20 个就停了,
  next page fetch 从未被触发。知乎 API 服务端**正常支持** offset 翻页, 但前端
  没让它发请求, 所以 autocli 端永远只拿到 20 个。

本模块用 WebBridge navigate 拿登录态 cookie context, 浏览器内直接 fetch
`/api/v4/members/{token}/followees?offset=N&limit=20`, 绕开 DOM lazy load,
paging.is_end=true 自动停。一次拿全所有关注用户。

调用方:
  collectors.zhihu.collector.ZhihuCollector.fetch_followings()

返回字段契约 (跟原 autocli zhihu following 输出对齐, 避免 collector 改动):
  {user_id, name, url_token, avatar, headline}

异常:
  WebBridgeUnavailable — daemon 未启动 / extension 未连接 / HTTP 连接失败
  WebBridgeError      — daemon 返回 ok=false
  ZhihuApiError       — followees API 返非 200 / 翻页超时

依赖:
  - Kimi WebBridge daemon 已在 127.0.0.1:10086 监听
  - Chrome 扩展已连接 daemon
  - 用户浏览器已登录知乎账号

健康检查命令 (运维侧):
  ~/.kimi-webbridge/bin/kimi-webbridge status
"""
import json
import logging
import time
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
WEBBRIDGE_SESSION = "shiji-zhihu-followings"
WEBBRIDGE_GROUP_TITLE = "Shiji - 知乎关注列表"
HTTP_TIMEOUT_S = 60

# 20 条/页是知乎 followees API 硬上限 (服务端限定)
PAGE_SIZE = 20
# 20 页 = 400 用户兜底, 大账号可调大
DEFAULT_MAX_PAGES = 20
DEFAULT_POLL_MAX_S = 30


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达 (未启动 / 端口未监听 / 网络异常)"""


class ZhihuApiError(WebBridgeError):
    """知乎 followees API 错误 (HTTP 非 200 / 翻页超时)"""


def _post(action: str, args: dict, session: str = WEBBRIDGE_SESSION) -> dict:
    """POST /command 到 WebBridge daemon, 返回 data 字段。

    Raises:
        WebBridgeUnavailable: daemon 不可达
        WebBridgeError:       daemon 返回 ok=false 或响应格式异常
    """
    payload = json.dumps({
        "action": action,
        "args": args,
        "session": session,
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


# 启动 fetch — 异步 IIFE 写结果到 window, 同步立即 return "started"。
# WebBridge evaluate 不 await Promise, 所以用 "start + 轮询" 模式。
START_FETCH_JS_TMPL = r"""
(() => {
  if (window.__followeesAll !== undefined || window.__followeesInFlight) {
    return "already-running";
  }
  window.__followeesInFlight = true;
  window.__followeesAll = null;
  window.__followeesErr = null;
  window.__followeesMeta = { total: 0, pages: 0, status_log: [] };

  (async () => {
    const ownerToken = __OWNER__;
    const all = [];
    let offset = 0;
    try {
      for (let page = 0; page < __MAX_PAGES__; page++) {
        const url = `https://www.zhihu.com/api/v4/members/${ownerToken}/followees`
          + `?include=data[*].answer_count,articles_count,gender,follower_count,is_followed,is_following,headline,badge[?(type=best_answerer)].topics`
          + `&offset=${offset}&limit=20`;
        const r = await fetch(url, { credentials: 'include' });
        if (!r.ok) {
          window.__followeesErr = `HTTP ${r.status} at offset=${offset}`;
          window.__followeesMeta.status_log.push(`page ${page} HTTP ${r.status}`);
          break;
        }
        const d = await r.json();
        const items = (d && d.data) || [];
        if (items.length === 0) {
          window.__followeesMeta.status_log.push(`page ${page} empty, stop`);
          break;
        }
        for (const u of items) {
          all.push({
            url_token: u.url_token || '',
            name: u.name || '',
            headline: u.headline || '',
            avatar_url: (u.avatar_url) || (u.avatar_url_template && u.avatar_url_template.replace('_{size}', '_xl')) || '',
            id: u.id || u.url_token || '',
            follower_count: u.follower_count || 0,
            answer_count: u.answer_count || 0,
            articles_count: u.articles_count || 0,
            gender: u.gender || 0,
          });
        }
        window.__followeesMeta.pages = page + 1;
        window.__followeesMeta.total = all.length;
        window.__followeesMeta.status_log.push(`page ${page}: ${items.length} items (cum=${all.length})`);
        if (d.paging && d.paging.is_end) {
          window.__followeesMeta.status_log.push(`is_end=true at page ${page}`);
          break;
        }
        offset += 20;
      }
      window.__followeesAll = all;
    } catch (e) {
      window.__followeesErr = String(e);
    } finally {
      window.__followeesInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


# 轮询 — 读 window 上的结果
POLL_JS = r"""
(() => {
  if (window.__followeesErr) {
    return JSON.stringify({ready: false, error: window.__followeesErr, meta: window.__followeesMeta || {}});
  }
  if (window.__followeesAll) {
    return JSON.stringify({ready: true, users: window.__followeesAll, meta: window.__followeesMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__followeesInFlight, meta: window.__followeesMeta || {}});
})()
""".strip()


def _api_user_to_collector_item(u: dict) -> dict:
    """API 字段 → collector 接口契约

    原 collector 期望字段: user_id, name, url_token, avatar, headline
    API 字段:            id,    name, url_token, avatar_url, headline
    """
    return {
        "user_id": str(u.get("id") or u.get("url_token") or ""),
        "name": u.get("name") or "",
        "url_token": u.get("url_token") or "",
        "avatar": u.get("avatar_url") or "",
        "headline": u.get("headline") or "",
    }


def fetch_followings(
    owner_token: str,
    max_pages: int = DEFAULT_MAX_PAGES,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
) -> list[dict]:
    """通过 Kimi WebBridge 抓取知乎关注列表。

    流程:
      1. navigate https://www.zhihu.com/ (newTab=true, 拿登录态 cookie context)
      2. 启动 JS 异步 fetch followees API 翻页, 结果写到 window.__followeesAll
      3. 轮询 window.__followeesAll / __followeesErr, 1s 一次
      4. close_tab 清理 (无论成败)

    Args:
        owner_token: 知乎 url_token (个人主页 /people/ 后面的标识, 如 liu-wen-xue)
        max_pages:   最大翻页数 (20/页, 兜底 400 用户)
        poll_max_s:  轮询超时秒

    Returns:
        list[dict]，字段同原 autocli zhihu following 输出:
          {user_id, name, url_token, avatar, headline}
        空列表表示: 当前账号没关注任何人 / 翻页未跑通 / API 全 401。

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        ZhihuApiError:        followees API 返非 200 / 翻页超时
    """
    if not owner_token:
        raise ZhihuApiError("owner_token 不能为空")

    # per-call session: owner_token 区分不同被采用户, time_ns() 避免同 owner
    # 1 秒内重试(失败重跑 / 增量 + 全量相邻触发)session 碰撞导致 daemon
    # tabId 互相覆盖、close_tab 关错 tab。纳秒精度同进程内单调递增。
    session = f"{WEBBRIDGE_SESSION}-{owner_token}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} ({owner_token})"

    # 提前置 True：daemon 在 navigate 半成功（已开 tab 但返 success=false）时
    # 也走 finally 关 tab。close_tab 内部 try/except，daemon 不通也安全。
    tab_opened = True
    try:
        # 1. navigate 拿 cookie context
        nav = _post("navigate", {
            "url": "https://www.zhihu.com/",
            "newTab": True,
            "group_title": group_title,
        }, session=session)
        if not nav.get("success"):
            raise WebBridgeError(f"navigate zhihu 失败: {nav}")
        logger.info(
            "知乎关注列表 tab 已打开: tabId=%s, owner=%s",
            nav.get("tabId"), owner_token,
        )

        # 等 cookie context 稳定
        time.sleep(3)

        # 2. 启动 fetch
        start_js = (START_FETCH_JS_TMPL
                    .replace("__OWNER__", json.dumps(owner_token))
                    .replace("__MAX_PAGES__", str(max_pages)))
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("followees fetch 启动: %s", ev.get("value"))

        # 3. 轮询
        result = None
        meta = {}
        for i in range(poll_max_s):
            time.sleep(1)
            ev = _post("evaluate", {"code": POLL_JS}, session=session)
            if ev.get("type") != "string":
                continue
            r = json.loads(ev["value"])
            if r.get("error"):
                raise ZhihuApiError(
                    f"followees API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if i % 3 == 0:
                last_log = meta.get("status_log", [])[-1] if meta.get("status_log") else "(none)"
                logger.info(
                    "followees 轮询 [%ds] pages=%s total=%s | %s",
                    i + 1, meta.get("pages", "?"), meta.get("total", "?"), last_log,
                )
            if r.get("ready"):
                result = r
                break
        if result is None:
            raise ZhihuApiError(
                f"{poll_max_s}s 内未拿到结果, meta={json.dumps(meta, ensure_ascii=False)}"
            )

        users = result.get("users") or []
        logger.info(
            "知乎关注列表抓取完成: %d 个 (pages=%s)",
            len(users), meta.get("pages"),
        )
        return [_api_user_to_collector_item(u) for u in users]
    finally:
        # 4. 无论成败都关 tab
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                # 留 session 信息便于排查"哪个 tab 漏了"
                logger.warning("close_tab 失败 (session=%s): %s", session, e)
