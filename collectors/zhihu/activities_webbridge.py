"""知乎用户动态抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli adapter (adapters/zhihu/activities.yaml) 的 DOM 抓取方案。

设计动机 (2026-06-10 复测):
  原 autocli 走 DOM evaluate 抓 https://www.zhihu.com/people/{token}/activities
  页面, 同样受 IntersectionObserver lazy load 影响, 翻页不可靠。probe 显示:
    /api/v4/members/{token}/activities?limit=N  返 {"data":[]} (空, 接口可能下线)
  但 3 个独立 API 全部 200 OK 且支持 offset 翻页:
    /api/v4/members/{token}/answers  — 回答
    /api/v4/members/{token}/articles — 文章
    /api/v4/members/{token}/pins     — 想法

本模块用 WebBridge navigate 拿登录态 cookie context, 浏览器内并发 fetch
这 3 个 API (按时间倒序), 合并去重后按 created_time 降序, 截取前 limit 条。

调用方:
  collectors.zhihu.collector.ZhihuCollector.fetch_activities()

返回字段契约 (跟原 autocli zhihu activities 输出对齐):
  {id, type, title, url, excerpt, voteup_count, comment_count, created_time,
   _cursor, _is_end}

  其中:
    type:    ANSWER_CREATED / ARTICLE_CREATED / PIN_CREATED
    id:      "<type_prefix>:<id>"  (避免跨类型冲突, 例 "answer:12345")
    title:   回答=question.title, 文章=title, 想法=content 截取
    excerpt: 回答/文章=excerpt, 想法=content 截取

异常:
  WebBridgeUnavailable — daemon 不可达 / extension 未连接 / HTTP 连接失败
  WebBridgeError      — daemon 返回 ok=false
  ZhihuApiError       — 3 个 API 全部失败 / 翻页超时

依赖:
  - Kimi WebBridge daemon 已在 127.0.0.1:10086 监听
  - Chrome 扩展已连接 daemon
  - 用户浏览器已登录知乎账号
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
WEBBRIDGE_SESSION = "shiji-zhihu-activities"
WEBBRIDGE_GROUP_TITLE = "Shiji - 知乎用户动态"
HTTP_TIMEOUT_S = 60

# 知乎 3 个动态 API 都限 20 条/页
PAGE_SIZE = 20
# 每个 API 最多翻 3 页 (60 条/类型) — 知乎 /api/v4 单 endpoint 有 rate limit
# (~2s/fetch), 3 类型 × 3 页 = 9 fetch, ~18s 内完成, 配 60s 轮询兜底。
# 全量 FULL 模式 (limit=1000) 不需要按用户拉那么多, 最新 60 条/类型 = 180 条
# 已经覆盖关注流. 调大可拉到 10 页/类型 = 200 条/类型 = 600 条/用户, 但要
# 配合调大 poll_max_s 防 timeout。
DEFAULT_MAX_PAGES_PER_TYPE = 3
DEFAULT_POLL_MAX_S = 120  # 拉全量 (max_pages_per_type=None) 时 60s 不够, 实测高产用户 ~70-90s

INCLUDE_ANSWERS = "data[*].is_normal,is_sticky,collapsed_by,suggest_edit,comment_count,can_comment,content,editable_content,voteup_count,reshipment_settings,comment_permission,created_time,updated_time,review_info,relevant_info,question.title,question.id,question.type,question.answer_count,question.comment_count,question.follower_count,question.relationship.is_following,question.relationship.is_following_creator,question.relationship.is_followed,question.relationship.can_cover,question.relationship.followers_count_v2,question.detail,question.excerpt,question.created_time,question.updated_time,question.badge,question.labels,question.label_info,question.topics,question.author.name,question.author.url_token,question.author.avatar_url,question.author.gender,question.author.user_type,question.author.follower_count"
INCLUDE_ARTICLES = "data[*].comment_count,content,voteup_count,title,created,updated,excerpt,url,image_url,type,author.name,author.url_token,author.avatar_url,author.gender,author.user_type,author.follower_count"
INCLUDE_PINS = "data[*].content,excerpt,comment_count,like_count,created,updated,reaction_count,voteup_count,url,author.name,author.url_token,author.avatar_url,author.gender,author.user_type"


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达"""


class ZhihuApiError(WebBridgeError):
    """知乎 activities APIs 错误"""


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


# 启动 fetch — 浏览器内并发拉 3 个 API, 合并去重 + 时间排序
# 3 个 API 都按时间倒序返回, 直接 concat 再 sort 即可。
START_FETCH_JS_TMPL = r"""
(() => {
  if (window.__activitiesAll !== undefined || window.__activitiesInFlight) {
    return "already-running";
  }
  window.__activitiesInFlight = true;
  window.__activitiesAll = null;
  window.__activitiesErr = null;
  window.__activitiesMeta = { per_type: { answers: 0, articles: 0, pins: 0 }, pages: 0, status_log: [] };

  (async () => {
    const userToken = __USER__;
    const all = []; // {id, type, title, url, excerpt, voteup_count, comment_count, created_time, _ts_ms}

    // 知乎 API 的 content/excerpt 字段类型不固定:
    //   - 字符串 (最常见, 含 HTML 标签)
    //   - 数组 (富文本结构, 每项 {type, content, url}... — 主要出现在 pins)
    //   - 对象 (偶发, 含 content/text 子字段)
    // 直接 .replace() 会在非 string 上 TypeError, 先统一 coerce 成纯文本。
    const toText = (v) => {
      if (v == null) return '';
      if (typeof v === 'string') return v;
      if (Array.isArray(v)) {
        return v.map(x => {
          if (x == null) return '';
          if (typeof x === 'string') return x;
          if (typeof x === 'object') {
            // 常见富文本段: {type:'text', content:'...'} / {type:'link', url:'...', text:'...'}
            return String(x.content || x.text || x.url || '');
          }
          return String(x);
        }).join('');
      }
      if (typeof v === 'object') return String(v.content || v.text || '');
      return String(v);
    };

    // 统一 created_time → ISO 字符串 (不带毫秒)。
    // 知乎 3 个 API created_time 字段类型不统一:
    //   - answers: u.created_time 是 Unix 秒数 (number) — 必须 *1000 + toISOString
    //   - articles: u.created 是 Unix 秒数 (number)
    //   - pins: u.created 是 Unix 秒数 (number)
    // 字段都统一转 ISO, 让 cursor (created_time 比较) 和 sort (Date.parse) 跨 type 一致。
    const toIsoTime = (ts) => {
      if (ts == null || ts === '') return '';
      if (typeof ts === 'number') {
        return new Date(ts * 1000).toISOString().replace(/\.\d+Z$/, 'Z');
      }
      // 字符串: 假设是 ISO, 但剥掉毫秒保持一致
      const d = new Date(ts);
      if (isNaN(d.getTime())) return '';
      return d.toISOString().replace(/\.\d+Z$/, 'Z');
    };

    const apiConfigs = [
      {
        kind: 'answers',
        type: 'ANSWER_CREATED',
        url: `https://www.zhihu.com/api/v4/members/${userToken}/answers?limit=${__PAGE_SIZE__}&include=` + encodeURIComponent(__INCLUDE_ANSWERS__),
        extract: (u) => ({
          id: `answer:${u.id}`,
          type: 'ANSWER_CREATED',
          title: (u.question && u.question.title) || '',
          url: u.url || '',
          excerpt: toText(u.excerpt || u.content).replace(/<[^>]+>/g, '').substring(0, 300),
          voteup_count: u.voteup_count || 0,
          comment_count: u.comment_count || 0,
          created_time: toIsoTime(u.created_time),
        }),
      },
      {
        kind: 'articles',
        type: 'ARTICLE_CREATED',
        url: `https://www.zhihu.com/api/v4/members/${userToken}/articles?limit=${__PAGE_SIZE__}&include=` + encodeURIComponent(__INCLUDE_ARTICLES__),
        extract: (u) => ({
          id: `article:${u.id}`,
          type: 'ARTICLE_CREATED',
          title: u.title || '',
          url: u.url || '',
          excerpt: toText(u.excerpt || u.content).replace(/<[^>]+>/g, '').substring(0, 300),
          voteup_count: u.voteup_count || 0,
          comment_count: u.comment_count || 0,
          created_time: toIsoTime(u.created),
        }),
      },
      {
        kind: 'pins',
        type: 'PIN_CREATED',
        url: `https://www.zhihu.com/api/v4/members/${userToken}/pins?limit=${__PAGE_SIZE__}&include=` + encodeURIComponent(__INCLUDE_PINS__),
        extract: (u) => {
          const content = toText(u.content || u.excerpt).replace(/<[^>]+>/g, '').trim();
          return {
            id: `pin:${u.id}`,
            type: 'PIN_CREATED',
            title: content.substring(0, 60) || '[想法]',
            url: u.url || '',
            excerpt: content.substring(0, 300),
            voteup_count: u.like_count || u.reaction_count || u.voteup_count || 0,
            comment_count: u.comment_count || 0,
            created_time: toIsoTime(u.created),
          };
        },
      },
    ];

    try {
      // cursor 翻页: 拿"比 cursor_time 更老"的活动(ISO 字符串, 空=不限制)
      const cursorTime = __CURSOR_TIME__;
      const cursorMs = cursorTime ? (Date.parse(cursorTime) || 0) : 0;
      window.__activitiesMeta.cursor_time = cursorTime || null;

      // 并发拉每种类型的第一页, 然后按 is_end 决定是否继续
      for (const cfg of apiConfigs) {
        let offset = 0;
        for (let page = 0; page < __MAX_PAGES__; page++) {
          const url = cfg.url + (page === 0 ? '' : `&offset=${offset}`);
          const r = await fetch(url, { credentials: 'include' });
          if (!r.ok) {
            window.__activitiesMeta.status_log.push(`${cfg.kind} p${page} HTTP ${r.status}, stop`);
            break;
          }
          const d = await r.json();
          const items = (d && d.data) || [];
          if (items.length === 0) {
            window.__activitiesMeta.status_log.push(`${cfg.kind} p${page} empty, stop`);
            break;
          }
          let pushedInThisPage = 0;
          let filteredByCursor = 0;
          for (const u of items) {
            const item = cfg.extract(u);
            // 计算 _ts_ms 用于排序 (created_time 可能是 ISO 字符串或空)
            item._ts_ms = item.created_time ? Date.parse(item.created_time) || 0 : 0;
            // cursor 过滤: 跳过 created_time >= cursor_time 的 (只看更老的)
            if (cursorMs && item._ts_ms >= cursorMs) {
              filteredByCursor += 1;
              continue;
            }
            all.push(item);
            pushedInThisPage += 1;
          }
          window.__activitiesMeta.per_type[cfg.kind] = (window.__activitiesMeta.per_type[cfg.kind] || 0) + pushedInThisPage;
          window.__activitiesMeta.pages += 1;
          // 当 cursor 模式下某 page 全部条目都被 cursor 过滤掉,
          // 说明已经翻到 cursor_time 之前, 此 type 提前"翻完"了 (避免拉空 page)
          if (cursorMs && filteredByCursor === items.length) {
            window.__activitiesMeta.status_log.push(`${cfg.kind} all ${items.length} filtered by cursor at p${page}, end`);
            break;
          }
          if (d.paging && d.paging.is_end) {
            window.__activitiesMeta.status_log.push(`${cfg.kind} is_end at p${page}`);
            break;
          }
          offset += __PAGE_SIZE__;
        }
      }

      // 按时间倒序排序
      all.sort((a, b) => b._ts_ms - a._ts_ms);
      // 去掉内部 _ts_ms 字段
      for (const it of all) delete it._ts_ms;
      // is_end 判定: 翻完所有 type 都见到"翻完"标记 → 真正翻完
      // "翻完" 3 种合法标记 (任何一种):
      //   - 'is_end at pN'           服务端 paging.is_end=true
      //   - 'filtered by cursor'    cursor 翻页时该 page 全部被 cursor 过滤
      //   - 'empty, stop'           page 0 就空 (该 type 0 条数据, 合法 NO_MORE)
      // 'HTTP xxx, stop' 算 API 错误,**不**算 is_end
      const statusLog = window.__activitiesMeta.status_log || [];
      const isEnd = apiConfigs.every(cfg => {
        return statusLog.some(s =>
          s.startsWith(cfg.kind) && (
            s.includes('is_end') ||
            s.includes('filtered by cursor') ||
            s.includes('empty, stop')
          )
        );
      });
      window.__activitiesMeta.is_end = isEnd;
      // 标记最后一条的 _is_end (在调用方截断后再设置, 这里先标整体)
      window.__activitiesAll = all;
    } catch (e) {
      window.__activitiesErr = String(e);
    } finally {
      window.__activitiesInFlight = false;
    }
  })();
  return "started";
})()
""".strip()


POLL_JS = r"""
(() => {
  if (window.__activitiesErr) {
    return JSON.stringify({ready: false, error: window.__activitiesErr, meta: window.__activitiesMeta || {}});
  }
  if (window.__activitiesAll) {
    return JSON.stringify({ready: true, items: window.__activitiesAll, meta: window.__activitiesMeta || {}});
  }
  return JSON.stringify({ready: false, in_flight: !!window.__activitiesInFlight, meta: window.__activitiesMeta || {}});
})()
""".strip()


def fetch_activities(
    user_token: str,
    cursor: str = None,  # noqa: ARG001 兼容原接口, 暂未用
    limit: int = 20,
    max_pages_per_type: Optional[int] = DEFAULT_MAX_PAGES_PER_TYPE,
    poll_max_s: int = DEFAULT_POLL_MAX_S,
    cursor_time: Optional[str] = None,
) -> tuple[list[dict], dict]:
    """通过 Kimi WebBridge 抓取知乎用户动态 (answers + articles + pins 合并)。

    流程:
      1. navigate https://www.zhihu.com/ (newTab=true, 拿登录态 cookie context)
      2. 启动 JS 异步 fetch 3 个 API, 合并按时间倒序, 写到 window.__activitiesAll
         - cursor_time 非空时,过滤掉 created_time >= cursor_time 的 (只看更老)
      3. 轮询 window, 1s 一次
      4. close_tab 清理 (无论成败)

    Args:
        user_token:         知乎 url_token (被采集的用户, 不是 owner)
        cursor:             兼容原接口, 暂未用
        limit:              最多返回多少条 (前 N 条)
        max_pages_per_type: 每个 API 类型最大翻页数 (20/页)。
                            None = 不限, 拉全量到 is_end (用于 FULL 模式真翻页)。
        poll_max_s:         轮询超时秒
        cursor_time:        ISO 时间字符串, 非空时只拿 created_time < cursor_time 的
                            活动 (用于 cursor 翻页拿"上一页")。

    Returns:
        (items, meta) tuple:
          - items: list[dict],字段同原 autocli zhihu activities 输出 (约定见模块 docstring):
              {id, type, title, url, excerpt, voteup_count, comment_count, created_time,
               _cursor, _is_end}
            空列表表示: 该用户没活动 / 3 个 API 全失败 / 翻页超时。
          - meta: dict, 含 is_end / per_type / pages / status_log / cursor_time
            - is_end: 三个 API 全部翻到 is_end (or cursor 过滤) 才 True

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        ZhihuApiError:        3 个 API 全部失败 / 翻页超时
    """
    if not user_token:
        raise ZhihuApiError("user_token 不能为空")

    # per-call session: user_token 区分不同被采用户, time_ns() 避免同 user
    # 1 秒内重试(失败重跑 / 增量 + 全量相邻触发)session 碰撞导致 daemon
    # tabId 互相覆盖、close_tab 关错 tab。纳秒精度同进程内单调递增。
    session = f"{WEBBRIDGE_SESSION}-{user_token}-{time.time_ns()}"
    group_title = f"{WEBBRIDGE_GROUP_TITLE} ({user_token})"

    # max_pages_per_type=None → JS 用 Infinity 跑(直到 is_end / cursor 过滤停)
    max_pages_js = "Infinity" if max_pages_per_type is None else str(max_pages_per_type)

    # 提前置 True：daemon 在 navigate 半成功（已开 tab 但返 success=false）时
    # 也走 finally 关 tab。close_tab 内部 try/except，daemon 不通也安全。
    tab_opened = True
    try:
        nav = _post("navigate", {
            "url": "https://www.zhihu.com/",
            "newTab": True,
            "group_title": group_title,
        }, session=session)
        if not nav.get("success"):
            raise WebBridgeError(f"navigate zhihu 失败: {nav}")
        logger.info("知乎用户动态 tab 已打开: tabId=%s, user=%s", nav.get("tabId"), user_token)

        time.sleep(3)

        start_js = (START_FETCH_JS_TMPL
                    .replace("__USER__", json.dumps(user_token))
                    .replace("__PAGE_SIZE__", str(PAGE_SIZE))
                    .replace("__MAX_PAGES__", max_pages_js)
                    .replace("__CURSOR_TIME__", json.dumps(cursor_time or ""))
                    # include 是 JSONPath 字符串, 需保留外层双引号作为合法 JS string literal
                    # (不能 [1:-1] 去引号, 否则 JS 解析器扫到 data[*] 的 * 报 SyntaxError)
                    .replace("__INCLUDE_ANSWERS__", json.dumps(INCLUDE_ANSWERS))
                    .replace("__INCLUDE_ARTICLES__", json.dumps(INCLUDE_ARTICLES))
                    .replace("__INCLUDE_PINS__", json.dumps(INCLUDE_PINS)))
        ev = _post("evaluate", {"code": start_js}, session=session)
        if ev.get("type") != "string":
            raise WebBridgeError(f"start evaluate 类型异常: {ev}")
        logger.info("activities fetch 启动: %s (cursor_time=%s, max_pages=%s)",
                    ev.get("value"), cursor_time or "null", max_pages_js)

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
                    f"activities API 错误: {r['error']} (meta={json.dumps(r.get('meta', {}), ensure_ascii=False)})"
                )
            meta = r.get("meta", {})
            if i % 3 == 0:
                logger.info(
                    "activities 轮询 [%ds] per_type=%s pages=%s is_end=%s | last log: %s",
                    i + 1,
                    json.dumps(meta.get("per_type", {}), ensure_ascii=False),
                    meta.get("pages", "?"),
                    meta.get("is_end", "?"),
                    (meta.get("status_log", [])[-1] if meta.get("status_log") else "(none)"),
                )
            if r.get("ready"):
                result = r
                break
        if result is None:
            raise ZhihuApiError(
                f"{poll_max_s}s 内未拿到结果, meta={json.dumps(meta, ensure_ascii=False)}"
            )

        items = result.get("items") or []
        # 截取前 limit 条
        items = items[:limit]
        is_end = bool(meta.get("is_end"))
        # 标记最后一条的 _cursor / _is_end (跟原 collector 框架兼容)
        if items:
            last = items[-1]
            last["_cursor"] = f"{last.get('id', '')}|{last.get('created_time', '')}"
            last["_is_end"] = is_end
        logger.info(
            "知乎用户动态抓取完成: 返回 %d / 累计 %d (per_type=%s, is_end=%s, cursor_time=%s)",
            len(items),
            len(result.get("items") or []),
            json.dumps(meta.get("per_type", {}), ensure_ascii=False),
            is_end,
            cursor_time or "null",
        )
        return items, meta
    finally:
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                # 留 session 信息便于排查"哪个 tab 漏了"
                logger.warning("close_tab 失败 (session=%s): %s", session, e)
