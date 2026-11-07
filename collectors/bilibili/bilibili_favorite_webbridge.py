"""B站收藏夹抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli `bilibili favorite-folders` / `bilibili favorite-items` 端点。

设计动机:
  原 autocli 走 Chrome extension YAML DOM evaluate, 受 autocli daemon 浏览器
  tab 状态失效影响 (Chrome DevTools "No tab with id"), flake 频繁。
  WebBridge 直接 navigate www.bilibili.com 拿 SESSDATA cookie context, 在浏览器
  内 fetch B站官方 API:
    - /x/v3/fav/folder/created/list-all  收藏夹列表 (单次返全)
    - /x/v3/fav/resource/list           单收藏夹内容 (支持 pn/ps 翻页)

调用方:
  collectors.bilibili.collector.BilibiliFavoriteCollector.fetch_folders()
  collectors.bilibili.collector.BilibiliFavoriteCollector.fetch_folder_items()

返回字段契约 (跟原 autocli bilibili favorite-folders / favorite-items 对齐):
  folders:
    [{id, title, media_id, count, created_at}, ...]
  items:
    [{id, type, title, url, cover, author, created_at}, ...]
    注: 原 autocli 的 "created_at" 是 Unix seconds (ISO 化), "url" 是构造的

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
WEBBRIDGE_SESSION = "shiji-bilibili-favorites"
WEBBRIDGE_GROUP_TITLE = "Shiji - B站收藏夹"
HTTP_TIMEOUT_S = 60

# B站 /x/v3/fav/resource/list 单页 max=20 (B站限制)
PAGE_SIZE = 20
DEFAULT_POLL_MAX_S = 60


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达"""


class BilibiliApiError(WebBridgeError):
    """B站 favorites API 错误"""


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


def _to_iso(ts) -> str:
    """Unix 秒数 (int/float/str) → ISO 8601 字符串; 失败返空串。

    统一 B站 timestamp 处理: ctime/fav_time/pubdate 都是 Unix 秒。
    """
    if ts is None or ts == "":
        return ""
    try:
        return datetime.fromtimestamp(int(ts), tz=timezone.utc).isoformat().replace("+00:00", "Z")
    except (ValueError, TypeError, OSError):
        return ""


def _construct_url(media_type: int, media_id: int, bvid: str = "") -> str:
    """根据 B站 media type 构造对外 URL。

    type 含义 (B站 /x/v3/fav/resource/list 返回):
      2  = 视频           → /video/{bvid}
      12 = 音频           → /audio/au{media_id}
      21 = 视频合集       → /video/{bvid} (合集入口)
    未知类型: 空字符串
    """
    if media_type == 2 and bvid:
        return f"https://www.bilibili.com/video/{bvid}"
    if media_type == 12 and media_id:
        return f"https://www.bilibili.com/audio/au{media_id}"
    if media_type == 21 and bvid:
        return f"https://www.bilibili.com/video/{bvid}"
    return ""


# ════════════════════════════════════════════════════════════════════════════════
# fetch_folders — 收藏夹列表 (单次调用, 无翻页)
# ════════════════════════════════════════════════════════════════════════════════

START_FOLDERS_JS_TMPL = r"""
(() => {
  if (window.__foldersInFlight || window.__foldersAll !== undefined) {
    return "already-running";
  }
  window.__foldersInFlight = true;
  window.__foldersAll = null;
  window.__foldersErr = null;
  window.__foldersMeta = { vmid: null, total: 0, status_log: [] };

  (async () => {
    try {
      const REQ_OPTS = { credentials: 'include', headers: { Referer: 'https://www.bilibili.com/' } };

      // 取 mid — 调用方显式传则用, 否则 nav 取当前登录用户
      let vmid = __VMID__;
      if (!vmid) {
        const navResp = await fetch('https://api.bilibili.com/x/web-interface/nav', REQ_OPTS);
        if (!navResp.ok) throw new Error(`nav HTTP ${navResp.status}`);
        const nav = await navResp.json();
        if (nav.code !== 0) {
          throw new Error(`nav code=${nav.code} (登录态可能失效: ${nav.message})`);
        }
        vmid = String(nav.data.mid);
        window.__foldersMeta.status_log.push(`nav OK mid=${vmid}`);
      }
      window.__foldersMeta.vmid = vmid;

      // created/list-all 单次返全部 created folders (含默认收藏夹)
      const url = `https://api.bilibili.com/x/v3/fav/folder/created/list-all?up_mid=${vmid}`;
      const r = await fetch(url, REQ_OPTS);
      if (!r.ok) {
        throw new Error(`folder/created/list-all HTTP ${r.status}`);
      }
      const d = await r.json();
      if (d.code !== 0) {
        throw new Error(`folder/created/list-all code=${d.code} ${d.message || ''}`);
      }
      const list = (d.data && d.data.list) || [];
      const all = list.map(f => ({
        id: f.id,
        title: f.title || '',
        media_id: f.id,  // created folder 的 id == media_id
        count: f.count || 0,
        ctime: f.ctime || 0,
        mtime: f.mtime || 0,
        attr: f.attr || 0,
      }));
      window.__foldersMeta.total = all.length;
      window.__foldersMeta.status_log.push(`OK count=${all.length}`);
      window.__foldersAll = all;
    } catch (e) {
      window.__foldersErr = String(e);
    } finally {
      window.__foldersInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


POLL_FOLDERS_JS = r"""
(() => {
  if (window.__foldersErr) {
    return JSON.stringify({ready: false, error: window.__foldersErr, meta: window.__foldersMeta || {}});
  }
  if (window.__foldersAll) {
    return JSON.stringify({ready: true, items: window.__foldersAll, meta: window.__foldersMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__foldersInFlight, meta: window.__foldersMeta || {}});
})()
""".strip()


def fetch_folders(
    uid: Optional[str] = None,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
) -> list[dict]:
    """通过 Kimi WebBridge 获取 B站当前用户的收藏夹列表。

    Args:
        uid: 目标用户 mid (str)。None 时从登录态拿当前用户。
        poll_max_s: 轮询超时秒

    Returns:
        list[dict]: 收藏夹列表, 字段同原 autocli 输出:
            {id, title, media_id, count, created_at}
            created_at 是 ISO 字符串 (从 ctime Unix 秒转换)
            空列表表示: 未登录 / API 错误 / 翻页超时。
    """
    session = f"{WEBBRIDGE_SESSION}-folders-{uid or 'self'}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} - folders ({uid or 'self'})"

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
        logger.info("B站收藏夹列表 tab 已打开: tabId=%s, uid=%s", nav.get("tabId"), uid or "self")

        time.sleep(3)

        start_js = START_FOLDERS_JS_TMPL.replace("__VMID__", vmid_js)
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("folders fetch 启动: %s", ev.get("value"))

        result = None
        meta = {}
        for i in range(poll_max_s):
            time.sleep(1)
            ev = _post("evaluate", {"code": POLL_FOLDERS_JS}, session=session)
            if ev.get("type") != "string":
                continue
            r = json.loads(ev["value"])
            if r.get("error"):
                raise BilibiliApiError(
                    f"folders API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if r.get("ready"):
                result = r
                break
        if result is None:
            raise BilibiliApiError(
                f"{poll_max_s}s 内未拿到 folders, meta={json.dumps(meta, ensure_ascii=False)}"
            )

        items = result.get("items") or []
        mapped = [
            {
                "id": it.get("id"),
                "title": it.get("title", ""),
                "media_id": it.get("media_id"),
                "count": it.get("count", 0),
                "created_at": _to_iso(it.get("ctime")),
            }
            for it in items
            if it.get("id")
        ]
        logger.info("B站收藏夹列表完成: %d 个 (status=%s)",
                    len(mapped), meta.get("status_log", []))
        return mapped
    finally:
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                logger.warning("close_tab 失败 (session=%s): %s", session, e)


# ════════════════════════════════════════════════════════════════════════════════
# fetch_folder_items — 单收藏夹内容 (支持 pn 翻页)
# ════════════════════════════════════════════════════════════════════════════════

START_ITEMS_JS_TMPL = r"""
(() => {
  if (window.__itemsInFlight || window.__itemsAll !== undefined) {
    return "already-running";
  }
  window.__itemsInFlight = true;
  window.__itemsAll = null;
  window.__itemsErr = null;
  window.__itemsMeta = { media_id: null, pn: 0, total_fetched: 0, has_more: false, status_log: [] };

  (async () => {
    try {
      const REQ_OPTS = { credentials: 'include', headers: { Referer: 'https://www.bilibili.com/' } };
      const MEDIA_ID = __MEDIA_ID__;
      const PN = __PN__;
      const PS = __PS__;

      const url = `https://api.bilibili.com/x/v3/fav/resource/list?media_id=${MEDIA_ID}&pn=${PN}&ps=${PS}&order=mtime&type=0&tid=0&platform=web&jsonp=jsonp`;
      const r = await fetch(url, REQ_OPTS);
      if (!r.ok) {
        throw new Error(`resource/list HTTP ${r.status}`);
      }
      const d = await r.json();
      if (d.code !== 0) {
        throw new Error(`resource/list code=${d.code} ${d.message || ''}`);
      }
      const data = d.data || {};
      const medias = data.medias || [];
      const all = medias.map(m => ({
        id: m.id,
        type: m.type,
        title: m.title || '',
        cover: m.cover || '',
        intro: m.intro || '',
        page: m.page || 1,
        duration: m.duration || 0,
        upper: m.upper || {},
        fav_time: m.fav_time || 0,
        bvid: m.bvid || '',
        bv_id: m.bvid || '',  // 别名, 兼容 autocli 输出
        link: m.link || '',
      }));
      window.__itemsMeta.media_id = MEDIA_ID;
      window.__itemsMeta.pn = PN;
      window.__itemsMeta.total_fetched = all.length;
      // has_more 字段: true/false 或 undefined (=false)
      window.__itemsMeta.has_more = !!data.has_more;
      window.__itemsMeta.status_log.push(`OK pn=${PN} got=${all.length} has_more=${!!data.has_more}`);
      window.__itemsAll = all;
    } catch (e) {
      window.__itemsErr = String(e);
    } finally {
      window.__itemsInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


POLL_ITEMS_JS = r"""
(() => {
  if (window.__itemsErr) {
    return JSON.stringify({ready: false, error: window.__itemsErr, meta: window.__itemsMeta || {}});
  }
  if (window.__itemsAll) {
    return JSON.stringify({ready: true, items: window.__itemsAll, meta: window.__itemsMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__itemsInFlight, meta: window.__itemsMeta || {}});
})()
""".strip()


def fetch_folder_items(
    folder_id: str,
    cursor: Optional[str] = None,
    limit: int = 20,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
) -> tuple[list[dict], dict]:
    """通过 Kimi WebBridge 获取 B站单收藏夹的内容 (单页)。

    Args:
        folder_id: 收藏夹 media_id (str)
        cursor:    页码 (1-based)。None/0/"0" 视作 1。
                   实际是 pn (page number), 跟 autocli 端点的 _cursor 约定一致。
        limit:     单页请求条数 (B站硬上限 20)。仅作请求上限, 不裁剪结果。
        poll_max_s: 轮询超时秒

    Returns:
        (items, meta) tuple:
          - items: list[dict], 字段同原 autocli bilibili favorite-items 输出:
              {id, type, title, url, cover, author, created_at}
            created_at 是 ISO 字符串 (从 fav_time Unix 秒转换)
          - meta: dict, 含 has_more / pn / status_log / cursor / is_end
            - has_more: B站 API 原字段
            - cursor: 下一页 pn (str), 当 has_more=True 时给 None 让 collector 终止
            - is_end: not has_more

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        BilibiliApiError:     B站 API 调用失败 / 翻页超时
    """
    if not folder_id:
        raise BilibiliApiError("folder_id 不能为空")

    # cursor → pn (默认 1)
    try:
        pn = int(cursor) if cursor else 1
    except (ValueError, TypeError):
        pn = 1
    if pn < 1:
        pn = 1

    session = f"{WEBBRIDGE_SESSION}-items-{folder_id}-{pn}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} - items ({folder_id} p{pn})"

    ps_js = str(min(limit, PAGE_SIZE))

    tab_opened = True
    try:
        nav = _post("navigate", {
            "url": "https://www.bilibili.com/",
            "newTab": True,
            "group_title": group_title,
        }, session=session)
        if not nav.get("success"):
            raise WebBridgeError(f"navigate bilibili 失败: {nav}")
        logger.info("B站收藏夹内容 tab 已打开: tabId=%s, folder=%s pn=%s",
                    nav.get("tabId"), folder_id, pn)

        time.sleep(3)

        start_js = (START_ITEMS_JS_TMPL
                    .replace("__MEDIA_ID__", json.dumps(str(folder_id)))
                    .replace("__PN__", str(pn))
                    .replace("__PS__", ps_js))
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("items fetch 启动: %s (folder=%s pn=%s)", ev.get("value"), folder_id, pn)

        result = None
        meta = {}
        for i in range(poll_max_s):
            time.sleep(1)
            ev = _post("evaluate", {"code": POLL_ITEMS_JS}, session=session)
            if ev.get("type") != "string":
                continue
            r = json.loads(ev["value"])
            if r.get("error"):
                raise BilibiliApiError(
                    f"items API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if r.get("ready"):
                result = r
                break
        if result is None:
            raise BilibiliApiError(
                f"{poll_max_s}s 内未拿到 items, meta={json.dumps(meta, ensure_ascii=False)}"
            )

        items = result.get("items") or []
        mapped = []
        for it in items:
            mid = it.get("id")
            mtype = it.get("type", 2)
            bvid = it.get("bvid") or it.get("bv_id") or ""
            url = _construct_url(mtype, mid or 0, bvid)
            upper = it.get("upper") or {}
            mapped.append({
                "id": str(mid) if mid else "",
                "type": str(mtype),
                "title": it.get("title", ""),
                "url": url,
                "cover": it.get("cover", ""),
                "author": upper.get("name", "") if isinstance(upper, dict) else "",
                "created_at": _to_iso(it.get("fav_time")),
                # 额外字段 (collector 用不到, 但保留便于调试)
                "_bvid": bvid,
                "_upper_mid": upper.get("mid") if isinstance(upper, dict) else None,
                "_duration": it.get("duration", 0),
            })

        has_more = bool(meta.get("has_more"))
        next_cursor = str(pn + 1) if has_more else None
        meta_out = {
            "pn": pn,
            "has_more": has_more,
            "cursor": next_cursor,
            "is_end": not has_more,
            "status_log": meta.get("status_log", []),
            "total_fetched": len(mapped),
        }
        logger.info(
            "B站收藏夹内容完成: folder=%s pn=%s got=%d has_more=%s",
            folder_id, pn, len(mapped), has_more,
        )
        return mapped, meta_out
    finally:
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                logger.warning("close_tab 失败 (session=%s): %s", session, e)