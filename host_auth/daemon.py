#!/usr/bin/env python3
"""宿主机微信授权 daemon（kimi-webbridge 版，无 playwright）

通过 kimi-webbridge（http://127.0.0.1:10086）驱动用户真实浏览器完成
微信公众平台授权。真实浏览器可正常加载微信静态资源 CDN，且自带已有
登录会话——若浏览器已登录则直接注入登录态，无需扫码。

流程：
1. 在浏览器中打开 mp.weixin.qq.com（页面归入标签组「微信授权」）
2. 截取二维码元素 → static/wx_qrcode.png（bind-mount 进容器，前端可见）
3. 轮询页面状态：二维码过期自动刷新重出；扫码确认后页面跳转到 home
4. 通过 CDP 读取 cookies，连同 token 写入 test/data/host_wx_login.json，
   由容器内后端 driver/host_auth_bridge.py 轮询注入登录态
5. 保活：定期用 fetch 访问 cgi-bin/home 刷新会话，失效则自动重新出码

环境变量：
    HOST_AUTH_QR_PATH      二维码输出路径（默认 ../static/wx_qrcode.png）
    HOST_AUTH_LOGIN_FILE   登录态共享文件（默认 ../test/data/host_wx_login.json）
    HOST_AUTH_QR_TTL       二维码最长等待秒数，超时自动重新出码（默认 300）
    HOST_AUTH_SCAN_POLL    扫码状态轮询间隔秒（默认 2）
    HOST_AUTH_KEEPALIVE    保活间隔秒（默认 1800）
    WEBBRIDGE_URL          webbridge 地址（默认 http://127.0.0.1:10086/command）
"""
import json
import os
import signal
import subprocess
import sys
import time
import uuid as uuidlib
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

BASE = Path(__file__).resolve().parent.parent
QR_PATH = Path(os.environ.get("HOST_AUTH_QR_PATH", BASE / "static" / "wx_qrcode.png"))
LOGIN_FILE = Path(os.environ.get(
    "HOST_AUTH_LOGIN_FILE", BASE / "test" / "data" / "host_wx_login.json"))
PID_FILE = Path(os.environ.get("HOST_AUTH_PID_FILE", Path(__file__).parent / "daemon.pid"))
QR_TTL = int(os.environ.get("HOST_AUTH_QR_TTL", "300"))
SCAN_POLL = float(os.environ.get("HOST_AUTH_SCAN_POLL", "2"))
KEEPALIVE = int(os.environ.get("HOST_AUTH_KEEPALIVE", "1800"))

WEBBRIDGE_URL = os.environ.get(
    "WEBBRIDGE_URL", "http://127.0.0.1:10086/command")
WB_BIN = os.path.expanduser("~/.kimi-webbridge/bin/kimi-webbridge")
WB_SESSION = "shiji-wechat-auth"   # 一个任务一个 session = 一个标签组
GROUP_TITLE = "微信授权"

MP_URL = "https://mp.weixin.qq.com"
HOME_URL = f"{MP_URL}/cgi-bin/home"

QR_SELECTORS = [
    ".login__type__container__scan",              # 登录二维码卡片（截图完整清晰）
    "img.login__type__container__scan__qrcode",
    ".login__type__container__scan img",
]

# 二维码是否已过期（登录页出现刷新提示文案）
QR_EXPIRED_JS = ("(() => { const t = document.body ? document.body.innerText : '';"
                 " return t.includes('已过期') || t.includes('已失效'); })()")
# 提取公众号信息（字段与后端 _extract_wechat_data 对齐，best-effort）
EXT_DATA_JS = """(() => {
  const sels = {
    wx_app_name: ['.weui-desktop_name', '.acount_box-nickname', '.account_box-panel-head__nickname'],
    wx_logo: ['.weui-desktop-account__img', '.weui-desktop-account__thumb', '.account_box-panel-head__thumb']
  };
  const out = {};
  for (const [k, list] of Object.entries(sels)) {
    out[k] = '';
    for (const s of list) {
      const el = document.querySelector(s);
      if (el) {
        out[k] = (k === 'wx_logo' ? (el.getAttribute('src') || '') : (el.innerText || '')).trim();
        if (out[k]) break;
      }
    }
  }
  return JSON.stringify(out);
})()"""


class WebBridgeError(Exception):
    pass


_running = True


def log(msg: str):
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {msg}", flush=True)


def _stop(signum, frame):
    global _running
    _running = False


signal.signal(signal.SIGTERM, _stop)
signal.signal(signal.SIGINT, _stop)


def check_single_instance():
    if PID_FILE.exists():
        try:
            old_pid = int(PID_FILE.read_text().strip())
            os.kill(old_pid, 0)  # 探活
            log(f"daemon 已在运行 (pid={old_pid})，退出")
            sys.exit(0)
        except (ValueError, ProcessLookupError, PermissionError):
            pass  # 残留 pid 文件
    PID_FILE.parent.mkdir(parents=True, exist_ok=True)
    PID_FILE.write_text(str(os.getpid()))


def atomic_write(path: Path, data: bytes):
    """原子写入，避免容器端读到半个文件"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + f".tmp.{os.getpid()}")
    tmp.write_bytes(data)
    os.replace(tmp, path)


def remove_qr():
    try:
        QR_PATH.unlink(missing_ok=True)
    except Exception as e:
        log(f"删除二维码文件失败: {e}")


# ---------------- kimi-webbridge 封装 ----------------

def wb(action: str, args: dict = None, timeout: int = 60) -> dict:
    """调用 webbridge 工具，返回 data 部分；失败抛 WebBridgeError"""
    try:
        resp = requests.post(
            WEBBRIDGE_URL,
            json={"action": action, "args": args or {}, "session": WB_SESSION},
            timeout=timeout,
        )
        resp.raise_for_status()
        body = resp.json()
    except requests.RequestException as e:
        raise WebBridgeError(f"webbridge 请求失败: {e}")
    if isinstance(body, dict) and body.get("error"):
        raise WebBridgeError(f"webbridge 错误: {body['error']}")
    data = body.get("data", body) if isinstance(body, dict) else body
    if isinstance(data, dict) and data.get("success") is False:
        raise WebBridgeError(f"webbridge 工具失败: {json.dumps(data, ensure_ascii=False)[:200]}")
    return data


def ensure_browser():
    """确保 webbridge daemon 可用（未运行则自动启动，启动失败抛异常）"""
    try:
        wb("list_tabs", timeout=5)
        return
    except WebBridgeError:
        pass
    log("webbridge 未响应，尝试自动启动...")
    try:
        subprocess.run([WB_BIN, "start"], capture_output=True, timeout=30)
    except Exception as e:
        raise WebBridgeError(f"webbridge 启动失败: {e}")
    time.sleep(3)
    wb("list_tabs", timeout=10)


def select_tab():
    """在会话内选中微信标签页；没有则新开一个（首个 navigate 设置标签组标题）"""
    tabs = wb("list_tabs", timeout=15).get("tabs", [])
    for t in tabs:
        url = str(t.get("url", ""))
        # 跳过小程序（wxamp）页签：其 URL 带 token 但不是公众号会话
        if url.startswith(MP_URL) and "/wxamp/" not in url:
            try:
                wb("find_tab", {"url": url}, timeout=15)
                return
            except WebBridgeError:
                continue
    # webbridge v2.0.23 起可直接 navigate 真实页面（实测 mp.weixin.qq.com 可在
    # 超时内完成 load 确认）；about:blank 在 v2 下无法完成内容脚本握手，必超时，
    # 不再作为中转。若仍超时，标签页通常已打开，重新选中即可。
    try:
        wb("navigate", {"url": MP_URL + "/", "newTab": True,
                        "group_title": GROUP_TITLE}, timeout=30)
    except WebBridgeError:
        time.sleep(2)
        try:
            wb("find_tab", {"url": MP_URL}, timeout=15)
        except WebBridgeError:
            pass  # 留给下一轮循环重试


def wait_page_settled(wait: int = 30) -> str:
    """等待当前标签页跳出加载状态，返回最终 URL（拿不到返回空串）"""
    deadline = time.time() + wait
    while time.time() < deadline and _running:
        try:
            url = current_url()
            if url.startswith("http"):
                ready = str(eval_js("document.readyState") or "")
                if ready != "loading":
                    return url
        except WebBridgeError:
            pass  # 页面跳转中，执行环境暂时不可用
        time.sleep(2)
    return ""


def eval_js(code: str, timeout: int = 30):
    """在当前标签页执行 JS，返回 value（执行失败抛 WebBridgeError，如标签页被关闭）"""
    return wb("evaluate", {"code": code}, timeout=timeout).get("value")


def current_url() -> str:
    return str(eval_js("location.href") or "")


def is_logged_in_url(url: str) -> bool:
    return "token=" in url or "/cgi-bin/home" in url


def qr_expired() -> bool:
    try:
        return bool(eval_js(QR_EXPIRED_JS))
    except WebBridgeError:
        return False


def save_qr_when_ready(wait: int = 30) -> bool:
    """等待二维码元素渲染后截取元素图片到共享静态目录"""
    deadline = time.time() + wait
    while time.time() < deadline and _running:
        for selector in QR_SELECTORS:
            try:
                r = wb("screenshot", {"selector": selector,
                                      "path": str(QR_PATH) + ".tmp"}, timeout=30)
                path = r.get("path")
                if path and os.path.getsize(path) > 500:
                    os.replace(path, QR_PATH)
                    log(f"二维码已更新: {QR_PATH}")
                    return True
            except WebBridgeError:
                continue
        time.sleep(2)
    return False


def get_cookies() -> list:
    """通过 CDP 读取微信域 cookies（playwright 风格字段，对齐后端 Store/expire）"""
    r = wb("cdp", {"method": "Network.getCookies",
                   "params": {"urls": [MP_URL]}}, timeout=30)
    return [
        {
            "name": c.get("name", ""),
            "value": c.get("value", ""),
            "domain": c.get("domain", ""),
            "path": c.get("path", "/"),
            "expires": c.get("expires", -1),
            "secure": bool(c.get("secure")),
            "httpOnly": bool(c.get("httpOnly")),
        }
        for c in r.get("cookies", [])
    ]


def token_from_cookies() -> str:
    for c in get_cookies():
        if c["name"] == "token":
            return c["value"] or ""
    return ""


def extract_ext_data() -> dict:
    try:
        raw = eval_js(EXT_DATA_JS)
        return json.loads(raw) if raw else {}
    except (WebBridgeError, ValueError):
        return {}


def build_payload(token: str) -> dict:
    """组装登录态（expiry 由容器端 driver/cookies.expire 统一计算）"""
    cookies = get_cookies()
    return {
        "type": "login",
        "token": token,
        "cookies": cookies,
        "cookies_str": "; ".join(f"{c['name']}={c['value']}" for c in cookies),
        "fingerprint": uuidlib.uuid4().hex,
        "ext_data": extract_ext_data(),
        "ts": int(time.time()),
    }


def mp_session_valid(token: str) -> bool:
    """校验公众号后台会话有效性。

    小程序会话打开 /cgi-bin/home 时不跳登录页，而是同 URL 渲染
    「系统错误(200002)」错误页——只看 URL 会误判为已登录。
    """
    code = (f"(async () => {{ try {{ const r = await fetch("
            f"'/cgi-bin/home?t=home/index&lang=zh_CN&token={token}',"
            f" {{redirect:'follow'}}); return await r.text(); }}"
            f" catch(e) {{ return 'ERR:' + e.message; }} }})()")
    body = str(eval_js(code, timeout=30) or "")
    if not body or body.startswith("ERR:"):
        return False
    return "系统错误" not in body and "200002" not in body


def logout_mp(token: str):
    """登出当前微信平台会话，回到登录页（navigate 可能超时但通常已生效）"""
    url = f"{MP_URL}/cgi-bin/logout?t=wxm2_logout&lang=zh_CN&token={token}"
    try:
        wb("navigate", {"url": url}, timeout=30)
    except WebBridgeError:
        time.sleep(2)
        try:
            eval_js(f"location.href = '{url}'")
        except WebBridgeError:
            pass


def keepalive_alive(token: str) -> bool:
    """用同源 fetch 访问 home 判断会话是否有效（不打断用户浏览页面）"""
    return mp_session_valid(token)


def wait_scan_token() -> str:
    """出码并等待扫码确认；返回 token，未成功返回空串"""
    while _running:
        if not save_qr_when_ready():
            log("二维码元素未出现，刷新页面重试")
            try:
                eval_js("location.reload()")
            except WebBridgeError:
                select_tab()
            time.sleep(5)
            continue
        deadline = time.time() + QR_TTL
        while _running and time.time() < deadline:
            try:
                url = current_url()
            except WebBridgeError:      # 标签页被用户关闭，重开
                select_tab()
                time.sleep(3)
                continue
            if is_logged_in_url(url):
                token = parse_qs(urlparse(url).query).get("token", [""])[0] \
                    or token_from_cookies()
                if token and not mp_session_valid(token):
                    log("登录落点为小程序会话（公众号后台 200002），"
                        "已登出；请重新扫码并在账号选择页选公众号")
                    logout_mp(token)
                    break
                return token
            if qr_expired():
                log("二维码已过期，自动刷新重新出码")
                break
            time.sleep(SCAN_POLL)
        if not _running:
            return ""
        log("等待扫码超时，重新出码")
        try:
            eval_js("location.reload()")
        except WebBridgeError:
            select_tab()
        time.sleep(3)
    return ""


def run_login_cycle():
    """一次授权周期：出码/复用会话 → 回传 → 保活，直到会话失效返回"""
    ensure_browser()
    select_tab()
    url = wait_page_settled()  # 已登录时微信会自动跳到 home
    if is_logged_in_url(url):
        token = parse_qs(urlparse(url).query).get("token", [""])[0] \
            or token_from_cookies()
        if token and mp_session_valid(token):
            log("浏览器已有微信登录态，直接注入，无需扫码")
        else:
            log("已有登录态为小程序会话（公众号后台 200002），登出重新出码")
            logout_mp(token)
            token = wait_scan_token()
    else:
        token = wait_scan_token()
    if not _running:
        return
    if not token:
        log("本周期未获取到 token，重新开始")
        return

    atomic_write(LOGIN_FILE,
                 json.dumps(build_payload(token), ensure_ascii=False).encode("utf-8"))
    remove_qr()
    log(f"登录态已写入 {LOGIN_FILE} (token={token})")

    # ---- 保活：定期刷新会话，失效则退出本周期自动重新出码 ----
    while _running:
        time.sleep(KEEPALIVE)
        try:
            if keepalive_alive(token):
                atomic_write(LOGIN_FILE, json.dumps(
                    build_payload(token), ensure_ascii=False).encode("utf-8"))
                log("会话保活成功，登录态已刷新")
                continue
            # fetch 失败可能只是标签页被关了，重开再试一次
            select_tab()
            time.sleep(3)
            if keepalive_alive(token):
                atomic_write(LOGIN_FILE, json.dumps(
                    build_payload(token), ensure_ascii=False).encode("utf-8"))
                log("会话保活成功（重开标签页后），登录态已刷新")
                continue
            log("登录态已失效，将重新生成二维码")
            return
        except WebBridgeError as e:
            log(f"保活异常: {e}，将重新生成二维码")
            return


def main():
    check_single_instance()
    log(f"宿主机微信授权 daemon 启动 pid={os.getpid()} "
        f"(kimi-webbridge) qr={QR_PATH} login_file={LOGIN_FILE}")
    while _running:
        try:
            run_login_cycle()
        except WebBridgeError as e:
            log(f"webbridge 异常: {e}")
            remove_qr()
            time.sleep(15)
        except Exception as e:
            log(f"授权流程异常: {e}")
            remove_qr()
            time.sleep(10)
    remove_qr()
    log("daemon 已停止")


if __name__ == "__main__":
    main()
