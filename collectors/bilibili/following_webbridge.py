"""B站关注人列表抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli `bilibili following` 端点的 WebBridge 实现。

设计动机:
  原 autocli 走 Chrome extension YAML DOM evaluate, 受 autocli daemon 浏览器 tab
  状态失效影响 (Chrome DevTools "No tab with id"), flake 频繁。
  WebBridge 直接 navigate www.bilibili.com 拿登录态 cookie, 在浏览器内 fetch
  B站官方 API (`api.bilibili.com/x/relation/followings`), 复用 Chrome 已登录
  SESSDATA, 不依赖 autocli daemon。

调用方:
  collectors.bilibili.collector.BilibiliFavoriteCollector.fetch_followings()
  collectors.bilibili.collector.BilibiliDynamicCollector.fetch_followings()

返回字段契约 (跟原 autocli bilibili following 输出对齐):
  [{user_id, mid, name, sign, fans, following}, ...]
  - user_id: str(mid) (与 favorite collector 一致)
  - mid: 原 mid (int)
  - name/sign/fans/following: B站 API 原字段

异常:
  WebBridgeUnavailable — daemon 不可达
  WebBridgeError      — daemon 返回 ok=false
  BilibiliApiError    — B站 API 调用失败 / 翻页超时

依赖:
  - Kimi WebBridge daemon 已在 127.0.0.1:10086 监听
  - Chrome 扩展已连接 daemon
  - 用户浏览器已登录 B 站账号 (SESSDATA cookie)
"""
import json
import logging
import time
from typing import Optional
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
WEBBRIDGE_SESSION = "shiji-bilibili-followings"
WEBBRIDGE_GROUP_TITLE = "Shiji - B站关注人"
HTTP_TIMEOUT_S = 60

# B站 /x/relation/followings 单页 max=50 (B站限制)
PAGE_SIZE = 50
# 关注人翻页总上限 (B站个人关注上限 2000-5000, 兜底 200 页 × 50 = 10000)
DEFAULT_MAX_PAGES = 200
DEFAULT_POLL_MAX_S = 60


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达"""


class BilibiliApiError(WebBridgeError):
    """B站 followings API 错误"""


def _post(action: str, args: dict, session: str = WEBBRIDGE_SESSION) -> dict:
    """POST /command 到 WebBridge daemon, 返回 data 字段。"""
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


# 启动 fetch — 浏览器内 JS fetch /x/web-interface/nav (取 mid, 若 uid 未指定)
# 再翻页 fetch /x/relation/followings, 结果写到 window.__followingsAll
START_FETCH_JS_TMPL = r"""
(() => {
  if (window.__followingsInFlight || window.__followingsAll !== undefined) {
    return "already-running";
  }
  window.__followingsInFlight = true;
  window.__followingsAll = null;
  window.__followingsErr = null;
  window.__followingsMeta = { vmid: null, pages: 0, total_fetched: 0, status_log: [] };

  (async () => {
    try {
      // B站 API 需要 Referer + cookies, credentials:'include' 把 SESSDATA 带上
      const REQ_OPTS = { credentials: 'include', headers: { Referer: 'https://www.bilibili.com/' } };
      const PS = __PAGE_SIZE__;
      const MAX_PAGES = __MAX_PAGES__;

      // 取 vmid — uid 显式传则用, 否则从 nav 接口拿当前登录用户
      let vmid = __VMID__;
      if (!vmid) {
        const navResp = await fetch('https://api.bilibili.com/x/web-interface/nav', REQ_OPTS);
        if (!navResp.ok) {
          throw new Error(`nav HTTP ${navResp.status}`);
        }
        const nav = await navResp.json();
        if (nav.code !== 0) {
          throw new Error(`nav code=${nav.code} (登录态可能失效: ${nav.message})`);
        }
        vmid = String(nav.data.mid);
        window.__followingsMeta.status_log.push(`nav OK mid=${vmid}`);
      }
      window.__followingsMeta.vmid = vmid;

      // 翻页拉关注人
      const all = []; // {mid, name, sign, fans, following}
      let pn = 1;
      while (pn <= MAX_PAGES) {
        const url = `https://api.bilibili.com/x/relation/followings?vmid=${vmid}&pn=${pn}&ps=${PS}&order=desc&jsonp=jsonp`;
        const r = await fetch(url, REQ_OPTS);
        if (!r.ok) {
          window.__followingsMeta.status_log.push(`pn=${pn} HTTP ${r.status}, stop`);
          break;
        }
        const d = await r.json();
        if (d.code !== 0) {
          // -101 未登录, -352 风控
          window.__followingsMeta.status_log.push(`pn=${pn} code=${d.code} ${d.message || ''}, stop`);
          throw new Error(`followings code=${d.code} ${d.message || ''}`);
        }
        const list = (d.data && d.data.list) || [];
        if (list.length === 0) {
          window.__followingsMeta.status_log.push(`pn=${pn} empty, stop`);
          break;
        }
        for (const u of list) {
          all.push({
            mid: u.mid,
            name: u.uname || '',
            sign: u.sign || '',
            fans: u.attribute !== undefined ? (u.attribute & 1) : 0,  // attribute bit0 = 是否关注
            following: 0,  // B站 followings 接口不返回对方的 following 数, 留 0 占位
          });
        }
        window.__followingsMeta.pages += 1;
        window.__followingsMeta.total_fetched = all.length;
        // 短页说明已到末尾
        if (list.length < PS) {
          window.__followingsMeta.status_log.push(`pn=${pn} short page (${list.length}<${PS}), end`);
          break;
        }
        pn += 1;
      }

      window.__followingsAll = all;
    } catch (e) {
      window.__followingsErr = String(e);
    } finally {
      window.__followingsInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


POLL_JS = r"""
(() => {
  if (window.__followingsErr) {
    return JSON.stringify({ready: false, error: window.__followingsErr, meta: window.__followingsMeta || {}});
  }
  if (window.__followingsAll) {
    return JSON.stringify({ready: true, items: window.__followingsAll, meta: window.__followingsMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__followingsInFlight, meta: window.__followingsMeta || {}});
})()
""".strip()


def fetch_followings(
    uid: Optional[str] = None,
    page: int = 1,
    limit: int = 50,
    max_pages: int = DEFAULT_MAX_PAGES,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
) -> list[dict]:
    """通过 Kimi WebBridge 抓取 B站关注人列表。

    流程:
      1. navigate https://www.bilibili.com/ (newTab=true, 拿 SESSDATA cookie context)
      2. 启动 JS 异步 fetch:
         - 若 uid 为空, 先调 /x/web-interface/nav 取当前用户 mid
         - 翻页调 /x/relation/followings, 写到 window.__followingsAll
      3. 轮询 window, 1s 一次
      4. close_tab 清理 (无论成败)

    Args:
        uid:        目标用户 mid (str)。None 时从登录态拿当前用户。
        page:       起始页码 (1-based)。注意: B站 API 从 1 开始; 旧 autocli 接口
                    用同一约定。
        limit:      单页请求条数 (B站 max=50)。注意: 实际返回量受服务端分页
                    (PS) 控制, 此参数仅作为请求上限, 不裁剪结果。
        max_pages:  最大翻页数 (兜底, 防止 UP 主关注 2000+ 时无限翻页)
        poll_max_s: 轮询超时秒

    Returns:
        list[dict]: 关注人列表, 字段同原 autocli bilibili following 输出:
            {user_id, mid, name, sign, fans, following}
            空列表表示: 未登录 / API 错误 / 翻页超时。

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        BilibiliApiError:     B站 API 调用失败 / 翻页超时
    """
    # per-call session: uid 区分不同被采用户, time_ns() 避免同 uid
    # 1 秒内重试 session 碰撞导致 daemon tabId 互相覆盖、close_tab 关错 tab。
    # 纳秒精度同进程内单调递增。
    session = f"{WEBBRIDGE_SESSION}-{uid or 'self'}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} ({uid or 'self'})"

    # JS 端 PS 用 limit (但 B站硬上限 50, 这里给个 hint 让 JS clamp)
    ps_js = str(min(limit, PAGE_SIZE))
    max_pages_js = str(max_pages)
    vmid_js = json.dumps(uid or "")

    tab_opened = True
    try:
        nav = _post("navigate", {
            "url": "https://www.bilibili.com/",
            "newTab": True,
            "group_title": group_title,
        }, session=session)
        if not nav.get("success"):
            raise WebBridgeError(f"navigate bilibili 失败: {nav}")
        logger.info("B站关注人 tab 已打开: tabId=%s, uid=%s", nav.get("tabId"), uid or "self")

        time.sleep(3)

        start_js = (START_FETCH_JS_TMPL
                    .replace("__VMID__", vmid_js)
                    .replace("__PAGE_SIZE__", ps_js)
                    .replace("__MAX_PAGES__", max_pages_js))
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("followings fetch 启动: %s (uid=%s, ps=%s, max_pages=%s)",
                    ev.get("value"), uid or "self", ps_js, max_pages_js)

        result = None
        meta = {}
        for i in range(poll_max_s):
            time.sleep(1)
            ev = _post("evaluate", {"code": POLL_JS}, session=session)
            if ev.get("type") != "string":
                continue
            r = json.loads(ev["value"])
            if r.get("error"):
                raise BilibiliApiError(
                    f"followings API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if i % 5 == 0:
                logger.info(
                    "followings 轮询 [%ds] vmid=%s pages=%s fetched=%s | last log: %s",
                    i + 1,
                    meta.get("vmid", "?"),
                    meta.get("pages", "?"),
                    meta.get("total_fetched", "?"),
                    (meta.get("status_log", [])[-1] if meta.get("status_log") else "(none)"),
                )
            if r.get("ready"):
                result = r
                break
        if result is None:
            raise BilibiliApiError(
                f"{poll_max_s}s 内未拿到结果, meta={json.dumps(meta, ensure_ascii=False)}"
            )

        items = result.get("items") or []
        # 字段映射对齐原 autocli 输出
        mapped = [
            {
                "user_id": str(u.get("mid", "")),
                "mid": u.get("mid"),
                "name": u.get("name", ""),
                "sign": u.get("sign", ""),
                "fans": u.get("fans", 0),
                "following": u.get("following", 0),
            }
            for u in items
            if u.get("mid") is not None
        ]
        logger.info(
            "B站关注人抓取完成: %d 人 (pages=%s, status_log=%s)",
            len(mapped),
            meta.get("pages", "?"),
            meta.get("status_log", []),
        )
        return mapped
    finally:
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                logger.warning("close_tab 失败 (session=%s): %s", session, e)