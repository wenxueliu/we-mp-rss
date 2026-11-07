"""B站关注人最新投稿抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli `bilibili user-videos` 端点的 WebBridge 实现。

设计动机:
  原 autocli 走 Chrome extension YAML DOM evaluate, 受 autocli daemon 浏览器
  tab 状态失效影响 (Chrome DevTools "No tab with id"), flake 频繁。
  WebBridge 直接 navigate www.bilibili.com 拿登录态 cookie, 在浏览器内 fetch
  B站官方 API (`api.bilibili.com/x/space/arc/search`), 复用 Chrome 已登录
  SESSDATA, 不依赖 autocli daemon。

调用方:
  collectors.bilibili.collector.BilibiliDynamicCollector.fetch_user_videos()

返回字段契约 (跟原 autocli bilibili user-videos 输出对齐):
  [{date, likes, plays, title, url}, ...]
  - date:  YYYY-MM-DD 字符串 (从 pubdate Unix 秒转换)
  - likes: int (B站 like 字段)
  - plays: int (B站 play 字段)
  - title: str
  - url:   构造的 https://www.bilibili.com/video/{bvid}

端点选择:
  选 `/x/space/arc/search` 而不是 `/x/space/wbi/arc/search`:
  - 老端点不带 wbi 签名, 浏览器内 fetch 不需要 wbi 计算
  - 新 wbi 端点 (`/x/space/wbi/arc/search`) 需服务端 w_rid 签名, 浏览器 JS
    计算 wbi 复杂且易过时 (mixin key 定期轮换), 故避开
  - 老端点风控阈值略高, 但个人小规模 (<500 UP) 翻页足够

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
from datetime import datetime, timezone
from typing import Optional
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
WEBBRIDGE_SESSION = "shiji-bilibili-dynamic"
WEBBRIDGE_GROUP_TITLE = "Shiji - B站关注人投稿"
HTTP_TIMEOUT_S = 60

# B站 /x/space/arc/search 单页 max=50 (老端点; 新 wbi 端点 max=100)
PAGE_SIZE = 50
DEFAULT_POLL_MAX_S = 60


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达"""


class BilibiliApiError(WebBridgeError):
    """B站 user-videos API 错误"""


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


def _to_yyyymmdd(ts) -> str:
    """Unix 秒数 (int/float/str) → YYYY-MM-DD 字符串 (UTC); 失败返空串。

    user-videos 端点的 date 字段对齐 autocli 输出: YYYY-MM-DD 格式 (非 ISO)。
    """
    if ts is None or ts == "":
        return ""
    try:
        dt = datetime.fromtimestamp(int(ts), tz=timezone.utc)
        return dt.strftime("%Y-%m-%d")
    except (ValueError, TypeError, OSError):
        return ""


# 启动 fetch — 浏览器内 JS fetch /x/space/arc/search, 结果写到 window.__userVideosAll
START_FETCH_JS_TMPL = r"""
(() => {
  if (window.__userVideosInFlight || window.__userVideosAll !== undefined) {
    return "already-running";
  }
  window.__userVideosInFlight = true;
  window.__userVideosAll = null;
  window.__userVideosErr = null;
  window.__userVideosMeta = { mid: null, pn: 0, total_fetched: 0, status_log: [] };

  (async () => {
    try {
      // B站 API 需要 Referer + cookies, credentials:'include' 把 SESSDATA 带上
      const REQ_OPTS = { credentials: 'include', headers: { Referer: 'https://www.bilibili.com/' } };
      const MID = __MID__;
      const PN = __PN__;
      const PS = __PS__;

      const url = `https://api.bilibili.com/x/space/arc/search?mid=${MID}&pn=${PN}&ps=${PS}&order=pubdate&jsonp=jsonp`;
      const r = await fetch(url, REQ_OPTS);
      if (!r.ok) {
        throw new Error(`space/arc/search HTTP ${r.status}`);
      }
      const d = await r.json();
      if (d.code !== 0) {
        throw new Error(`space/arc/search code=${d.code} ${d.message || ''}`);
      }
      const list = (d.data && d.data.list && d.data.list.vlist) || [];
      const all = list.map(v => ({
        aid: v.aid,
        bvid: v.bvid || '',
        title: v.title || '',
        pubdate: v.pubdate || 0,
        play: v.play || 0,
        like: v.like || 0,
        length: v.length || '',
        description: v.description || '',
      }));
      window.__userVideosMeta.mid = MID;
      window.__userVideosMeta.pn = PN;
      window.__userVideosMeta.total_fetched = all.length;
      window.__userVideosMeta.status_log.push(`OK pn=${PN} got=${all.length}`);
      window.__userVideosAll = all;
    } catch (e) {
      window.__userVideosErr = String(e);
    } finally {
      window.__userVideosInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


POLL_JS = r"""
(() => {
  if (window.__userVideosErr) {
    return JSON.stringify({ready: false, error: window.__userVideosErr, meta: window.__userVideosMeta || {}});
  }
  if (window.__userVideosAll) {
    return JSON.stringify({ready: true, items: window.__userVideosAll, meta: window.__userVideosMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__userVideosInFlight, meta: window.__userVideosMeta || {}});
})()
""".strip()


def fetch_user_videos(
    mid: str,
    page: int = 1,
    limit: int = 20,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
) -> list[dict]:
    """通过 Kimi WebBridge 抓取 B站 UP 主最新投稿 (单页)。

    端点: `https://api.bilibili.com/x/space/arc/search?mid=<mid>&pn=<pn>&ps=<ps>&order=pubdate`
    老端点无 wbi 签名, 浏览器内 fetch 直接可用。

    流程:
      1. navigate https://www.bilibili.com/ (newTab=true, 拿 SESSDATA cookie context)
      2. 启动 JS 异步 fetch:
         - 调用 /x/space/arc/search 单页, 写到 window.__userVideosAll
      3. 轮询 window, 1s 一次
      4. close_tab 清理 (无论成败)

    Args:
        mid:       目标 UP 主 mid (str)
        page:      页码 (1-based)
        limit:     单页请求条数 (B站 max=50, 老端点; 仅作请求上限, 不裁剪结果)
        poll_max_s: 轮询超时秒

    Returns:
        list[dict]: UP 主投稿列表, 字段同原 autocli bilibili user-videos 输出:
            {date, likes, plays, title, url}
            - date:  YYYY-MM-DD (从 pubdate Unix 秒转换)
            - url:   构造的 https://www.bilibili.com/video/{bvid}
            空列表表示: API 错误 / 翻页超时 / 无数据。

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        BilibiliApiError:     B站 API 调用失败 / 翻页超时
    """
    if not mid:
        raise BilibiliApiError("mid 不能为空")

    # page 兜底
    if page < 1:
        page = 1

    # per-call session: mid 区分不同 UP, time_ns() 避免同 UP 1s 内重试碰撞。
    # 纳秒精度同进程内单调递增。
    session = f"{WEBBRIDGE_SESSION}-{mid}-p{page}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} - {mid} p{page}"

    ps_js = str(min(limit, PAGE_SIZE))
    mid_js = json.dumps(str(mid))

    tab_opened = True
    try:
        nav = _post("navigate", {
            "url": "https://www.bilibili.com/",
            "newTab": True,
            "group_title": group_title,
        }, session=session)
        if not nav.get("success"):
            raise WebBridgeError(f"navigate bilibili 失败: {nav}")
        logger.info("B站 user-videos tab 已打开: tabId=%s, mid=%s pn=%s",
                    nav.get("tabId"), mid, page)

        time.sleep(3)

        start_js = (START_FETCH_JS_TMPL
                    .replace("__MID__", mid_js)
                    .replace("__PN__", str(page))
                    .replace("__PS__", ps_js))
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("user-videos fetch 启动: %s (mid=%s pn=%s ps=%s)",
                    ev.get("value"), mid, page, ps_js)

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
                    f"user-videos API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if i % 5 == 0:
                logger.info(
                    "user-videos 轮询 [%ds] mid=%s pn=%s fetched=%s | last log: %s",
                    i + 1,
                    meta.get("mid", "?"),
                    meta.get("pn", "?"),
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
        mapped = []
        for v in items:
            bvid = v.get("bvid", "")
            url = f"https://www.bilibili.com/video/{bvid}" if bvid else ""
            mapped.append({
                "date": _to_yyyymmdd(v.get("pubdate")),
                "likes": v.get("like", 0),
                "plays": v.get("play", 0),
                "title": v.get("title", ""),
                "url": url,
                # 额外字段 (collector 用不到, 但保留便于调试)
                "_bvid": bvid,
                "_aid": v.get("aid"),
                "_length": v.get("length", ""),
                "_description": v.get("description", ""),
            })

        logger.info(
            "B站 user-videos 完成: mid=%s pn=%s got=%d (status=%s)",
            mid, page, len(mapped), meta.get("status_log", []),
        )
        return mapped
    finally:
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                logger.warning("close_tab 失败 (session=%s): %s", session, e)