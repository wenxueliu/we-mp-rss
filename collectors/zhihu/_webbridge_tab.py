"""共享的 webbridge 标签页管理 — 三个 zhihu webbridge 模块复用同一个浏览器标签页

设计动机:
  原三个模块 (following/activities/recommend) 每次调用都 newTab=True 开新标签页,
  close_tab 失败时只记 warning 不重试,导致浏览器标签页堆积。单次 sync() 调用串行
  执行这三个模块,处理 200 个关注用户时可能开 200+ 个标签页。

  本模块提供一个"sticky tab":打开一次后所有后续调用复用,window 全局变量在每次
  调用前清理,标签页在采集器生命周期结束时由 close_tab() 显式关闭。

用法:
  from collectors.zhihu._webbridge_tab import get_or_open_tab, cleanup_window_state, close_tab

  session = get_or_open_tab(need_fresh_page=False)  # following/activities 不需要刷新页面
  # 或
  session = get_or_open_tab(need_fresh_page=True)    # recommend 需要刷新 DOM
  cleanup_window_state()
  # ... evaluate / poll 用这个 session ...
  # 不要在 finally 里 close_tab()
"""

import json
import logging
from typing import Optional
from urllib.request import Request, urlopen
from urllib.error import URLError

logger = logging.getLogger(__name__)

WEBBRIDGE_ENDPOINT = "http://127.0.0.1:10086/command"
STICKY_SESSION = "shiji-zhihu-sticky"
GROUP_TITLE = "Shiji - 知乎采集"
HTTP_TIMEOUT_S = 60

_sticky_session: Optional[str] = None
_tab_opened: bool = False


class WebBridgeError(Exception):
    """通用 WebBridge 异常"""


class WebBridgeUnavailable(WebBridgeError):
    """WebBridge daemon 不可达"""


def _post(action: str, args: dict, session: str = STICKY_SESSION) -> dict:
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
        with urlopen(req, timeout=HTTP_TIMEOUT_S) as resp:  # noqa: S310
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


def get_or_open_tab(need_fresh_page: bool = False) -> tuple[str, bool]:
    """获取或创建共享的 zhihu webbridge 标签页。

    首次调用: navigate newTab=True 打开新标签页。
    后续调用 need_fresh_page=False: 直接复用 (页面内容无关,只要 cookie)。
    后续调用 need_fresh_page=True: refresh 页面 (recommend 需要新 DOM)。
    如果标签页丢失 (用户关闭/浏览器崩溃): 自动重新打开。

    Args:
        need_fresh_page: True=需要刷新页面内容 (如 recommend 刮 DOM),
                         False=只需 cookie context (如 following/activities 调 API)

    Returns:
        (session, navigated) — session 名称用于后续 evaluate/poll 调用;
        navigated=True 表示发生了页面导航 (首次打开或刷新),调用方需等待页面就绪。

    Raises:
        WebBridgeUnavailable: daemon 不可达
        WebBridgeError:       navigate 失败
    """
    global _sticky_session, _tab_opened

    if _tab_opened and _sticky_session is not None:
        if need_fresh_page:
            # recommend 模块需要新的页面内容,原地刷新
            try:
                nav = _post("navigate", {
                    "url": "https://www.zhihu.com/",
                    "newTab": False,
                }, session=_sticky_session)
                if nav.get("success"):
                    logger.debug("sticky tab refreshed: tabId=%s", nav.get("tabId"))
                    return _sticky_session, True
            except Exception as e:
                logger.warning("sticky tab refresh 失败,将重新打开: %s", e)
            # Tab 可能已死,重新打开
            _tab_opened = False
            _sticky_session = None
        else:
            # following/activities: 页面内容无关,直接复用
            return _sticky_session, False

    # 打开新标签页
    nav = _post("navigate", {
        "url": "https://www.zhihu.com/",
        "newTab": True,
        "group_title": GROUP_TITLE,
    }, session=STICKY_SESSION)

    if not nav.get("success"):
        raise WebBridgeError(f"navigate zhihu 失败: {nav}")

    _sticky_session = STICKY_SESSION
    _tab_opened = True
    logger.info("zhihu sticky tab 已打开: tabId=%s, session=%s",
                nav.get("tabId"), STICKY_SESSION)
    return _sticky_session, True


def cleanup_window_state() -> None:
    """清理上一轮调用的 window 全局变量,避免 'already-running' 误判。

    三个 webbridge 模块通过 window 全局变量传递异步 fetch 结果,
    复用标签页时上一轮的残留变量会让 JS 守卫误判为 "already-running"。
    此函数在每次模块调用前执行,删除所有已知全局变量。
    """
    if not _tab_opened or _sticky_session is None:
        return

    js = """
    (() => {
      delete window.__followeesAll;
      delete window.__followeesInFlight;
      delete window.__followeesErr;
      delete window.__followeesMeta;
      delete window.__activitiesAll;
      delete window.__activitiesInFlight;
      delete window.__activitiesErr;
      delete window.__activitiesMeta;
      return "cleaned";
    })()
    """.strip()
    try:
        _post("evaluate", {"code": js}, session=_sticky_session)
    except Exception:
        # best effort — tab 可能还没打开或已被关闭,调用方会在 get_or_open_tab 时重试
        pass


def close_tab() -> None:
    """关闭共享的 sticky tab (采集器关闭时调用)。"""
    global _sticky_session, _tab_opened
    if _sticky_session is not None and _tab_opened:
        try:
            _post("close_tab", {}, session=_sticky_session)
            logger.info("zhihu sticky tab 已关闭: session=%s", _sticky_session)
        except Exception as e:
            logger.warning("关闭 sticky tab 失败: %s", e)
    _sticky_session = None
    _tab_opened = False
