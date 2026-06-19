"""知乎首页推荐流抓取 — 通过 Kimi WebBridge 控制本地浏览器

替代原 autocli adapter (adapters/zhihu/recommend.yaml) 的 DOM 抓取方案。

设计动机：
  autocli daemon 通过 Chrome extension 接管浏览器，YAML pipeline 的 DOM
  evaluate 在 daemon 失稳/extension tab 状态失效时会返回 returncode=0 +
  stdout=[]，shiji 误判为 NO_MORE 从而漏数据。Kimi WebBridge 走独立 daemon
  + 独立 extension 通道，与 autocli 互不干扰，对登录态 zhihu.com tab 直接
  evaluate，规避 autocli 的 tab 复用 flake。

调用方：
  collectors.zhihu.collector.ZhihuCollector.fetch_homepage_recommend()

返回字段契约（与原 autocli zhihu recommend 输出完全一致，避免 collector
改动）:
  {id, type, title, url, excerpt, voteup_count, comment_count,
   created_time, _cursor, _is_end}

异常：
  WebBridgeUnavailable — daemon 未启动 / extension 未连接 / HTTP 连接失败
  WebBridgeError      — daemon 返回 ok=false
  ZhihuPageError      — 页面加载失败 / 页面结构无法解析

依赖：
  - Kimi WebBridge daemon 已在 127.0.0.1:10086 监听
  - Chrome 扩展已连接 daemon
  - 用户浏览器已登录知乎账号（未登录则推荐流是公共热门，依然合法）

健康检查命令（运维侧）：
  ~/.kimi-webbridge/bin/kimi-webbridge status
"""
import json
import logging
import time
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
WEBBRIDGE_SESSION = "shiji-zhihu-recommend"
WEBBRIDGE_GROUP_TITLE = "Shiji - 知乎首页推荐"
HTTP_TIMEOUT_S = 60
RENDER_WAIT_S = 5  # 推荐流懒加载需要等 SSR + 客户端渲染完


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达（未启动 / 端口未监听 / 网络异常）"""


class ZhihuPageError(WebBridgeError):
    """知乎页面加载或结构解析失败"""


def _post(action: str, args: dict, session: str | None = None) -> dict:
    """POST /command 到 WebBridge daemon，返回 data 字段。

    Args:
        session: 可选, 覆盖默认 WEBBRIDGE_SESSION。推荐用每调用唯一 session
                 (time_ns 或 uuid 后缀) 避免并发调用撞 session 互相覆盖 tab。

    Raises:
        WebBridgeUnavailable: daemon 不可达
        WebBridgeError:       daemon 返回 ok=false 或响应格式异常
    """
    payload = json.dumps({
        "action": action,
        "args": args,
        "session": session or WEBBRIDGE_SESSION,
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


# JS 抓取逻辑：移植自 adapters/zhihu/recommend.yaml 的 evaluate 块。
#
# 关键修复 vs 原 YAML：
#   protocol-relative URL 处理 — 原 YAML 对 href 形如 `//zhuanlan.zhihu.com/p/xx`
#   的情况会拼出 `https://www.zhihu.com//zhuanlan.zhihu.com/p/xx`（host 之间多了
#   一个 /），点开 404。collector._normalize_zhihu_url 在保存时已经兜底，但抓取
#   端就修了更干净，少一次告警日志。
#
# 占位符 __LIMIT__ 由 Python 端 replace 注入（避免 f-string 转义 {}）。
RECOMMEND_JS = r"""
(() => {
  const limit = __LIMIT__;
  const seen = new Set();
  const result = [];
  const anchors = document.querySelectorAll(
    'a[href*="/question/"], a[href*="/answer/"], a[href*="/p/"]'
  );
  const NOISE_HREF_RE = /plugcb=|utm_source=|recommend_feed|recommend_users/i;
  const NOISE_TITLE_RE = /^(创作中心|推荐关注|为你推荐|广告|赞助)$/;

  for (const link of anchors) {
    const href = link.getAttribute('href') || '';
    if (!href) continue;
    if (NOISE_HREF_RE.test(href)) continue;
    // URL 归一：
    //   绝对 (http/https) → 保留
    //   protocol-relative (//host/path) → 补 https:
    //   相对 (/question/123) → 加 host
    let url;
    if (href.startsWith('http')) url = href;
    else if (href.startsWith('//')) url = 'https:' + href;
    else url = 'https://www.zhihu.com' + href;

    let actType = 'unknown', id = '';
    const qm = href.match(/\/question\/(\d+)/);
    const am = href.match(/\/answer\/(\d+)/);
    const pm = href.match(/\/p\/(\d+)/);
    if (qm) { actType = 'QUESTION_CREATED'; id = qm[1]; }
    else if (am) { actType = 'ANSWER_CREATED'; id = am[1]; }
    else if (pm) { actType = 'ARTICLE_CREATED'; id = pm[1]; }
    if (!id) continue;
    if (seen.has(id)) continue;
    seen.add(id);

    // 标题：title 属性 → 链接文本 → 向上找最近的 h1/h2/h3 / [class*=Title]
    const linkText = (link.textContent || '').trim();
    const linkTitle = (link.getAttribute('title') || '').trim();
    let title = '';
    if (linkTitle && linkTitle.length > 3) title = linkTitle;
    else if (linkText && linkText.length > 3) title = linkText;
    else {
      let p = link.parentElement;
      for (let i = 0; i < 5 && p && p !== document.body; i++) {
        p = p.parentElement;
        const heading = p && p.querySelector(
          'h1, h2, h3, [class*="title"], [class*="Title"]'
        );
        if (heading) {
          const t = (heading.textContent || '').trim();
          if (t && t.length > 3) { title = t; break; }
        }
      }
    }
    if (NOISE_TITLE_RE.test(title)) continue;
    if (!title) title = '[' + actType + ':' + id + ']';

    // 摘要：链接最近祖先里的 <p> / [class*=excerpt]
    let excerpt = '';
    let p1 = link.parentElement;
    for (let i = 0; i < 4 && p1 && p1 !== document.body; i++) {
      p1 = p1.parentElement;
      if (p1) {
        const ps = p1.querySelectorAll(
          'p, [class*="excerpt"], [class*="Excerpt"], [class*="RichText"]'
        );
        excerpt = Array.from(ps)
          .map(el => (el.textContent || '').trim())
          .filter(Boolean)
          .join(' ')
          .substring(0, 300);
        if (excerpt) break;
      }
    }

    // 时间：链接祖先内的 time / datetime
    let createdTime = '';
    let pt = link.parentElement;
    for (let i = 0; i < 4 && pt && pt !== document.body; i++) {
      pt = pt.parentElement;
      if (!pt) break;
      const timeEl = pt.querySelector('time, [class*="time"], [class*="Time"]');
      if (timeEl) {
        const dt = timeEl.getAttribute('datetime')
          || timeEl.getAttribute('title')
          || (timeEl.textContent || '').trim();
        const parsed = Date.parse(dt);
        createdTime = !isNaN(parsed)
          ? new Date(parsed).toISOString()
          : dt;
        break;
      }
    }

    result.push({
      id: String(id),
      type: actType,
      title: title.substring(0, 200),
      url,
      excerpt,
      voteup_count: 0,
      comment_count: 0,
      created_time: createdTime,
    });
    if (result.length >= limit) break;
  }

  // 首页推荐流是单次快照，不分页
  if (result.length > 0) {
    result[result.length - 1]._cursor = '';
    result[result.length - 1]._is_end = true;
  }
  return JSON.stringify(result);
})()
""".strip()


def fetch_recommend(
    limit: int = 50,
    render_wait_s: float = RENDER_WAIT_S,
) -> list[dict]:
    """通过 Kimi WebBridge 抓取知乎首页推荐流。

    流程：
      1. navigate https://www.zhihu.com/ (newTab=true，独立 session group)
      2. sleep render_wait_s 等首页推荐流懒加载完成
      3. evaluate RECOMMEND_JS 抽取卡片
      4. close_tab 清理（无论成败）

    Args:
        limit:         最多返回多少条
        render_wait_s: 等待页面渲染的秒数；默认 5s。秒数过短会丢卡片。

    Returns:
        list[dict]，字段同 autocli zhihu recommend 输出：
          {id, type, title, url, excerpt, voteup_count, comment_count,
           created_time, _cursor, _is_end}
        空列表表示推荐流确实没数据（NO_MORE，合法状态）。

    Raises:
        WebBridgeUnavailable: daemon 未启动 / extension 未连接
        WebBridgeError:       navigate / evaluate 返回 ok=false
        ZhihuPageError:       evaluate 返回值结构异常 / JSON 解析失败
    """
    # per-call session: 原常量 WEBBRIDGE_SESSION 在并发调用时会撞, 推荐流的
    # tab / __followeesAll 这种 window-level state 也会互相覆盖。time_ns 精度
    # 足够, 不需要上 uuid。
    session = f"{WEBBRIDGE_SESSION}-{time.time_ns()}"

    # 提前置 True：daemon 在 navigate 半成功（已开 tab 但返 success=false）时
    # 也走 finally 关 tab。close_tab 内部 try/except，daemon 不通也安全。
    tab_opened = True
    try:
        nav = _post("navigate", {
            "url": "https://www.zhihu.com/",
            "newTab": True,
            "group_title": WEBBRIDGE_GROUP_TITLE,
        }, session=session)
        if not nav.get("success"):
            raise ZhihuPageError(f"navigate 知乎首页失败: {nav}")
        logger.info(
            "知乎首页 tab 已打开: tabId=%s, url=%s",
            nav.get("tabId"), nav.get("url"),
        )

        time.sleep(render_wait_s)

        js = RECOMMEND_JS.replace("__LIMIT__", str(int(limit)))
        ev = _post("evaluate", {"code": js}, session=session)
        if ev.get("type") != "string":
            raise ZhihuPageError(f"evaluate 返回类型异常: {ev}")

        raw_value = ev.get("value") or "[]"
        try:
            items = json.loads(raw_value)
        except json.JSONDecodeError as e:
            raise ZhihuPageError(
                f"evaluate value 不是合法 JSON: {raw_value[:200]!r}"
            ) from e
        if not isinstance(items, list):
            raise ZhihuPageError(
                f"evaluate value 不是 list: {type(items).__name__}"
            )

        logger.info(
            "知乎首页推荐流抓取: %d 条 (limit=%d)",
            len(items), limit,
        )
        return items
    finally:
        # 无论成败都关 tab，避免堆积。失败不影响主返回值。
        if tab_opened:
            try:
                _post("close_tab", {}, session=session)
            except Exception as e:
                # 留 session 信息便于排查"哪个 tab 漏了"
                logger.warning("close_tab 失败 (session=%s): %s", session, e)
