"""宿主机授权桥接

宿主机上的 host_auth/daemon.py 负责用浏览器获取微信登录二维码并完成扫码，
把登录态写入共享文件（bind-mount 进容器）；本模块轮询该文件，把
cookies/token 注入后端登录状态，复刻 driver/wx.py Call_Success 的存储路径。

启用条件：环境变量 HOST_WX_LOGIN_FILE 指向共享文件（见 test/docker-compose.test.yaml）。
共享文件为一次性凭证：注入成功后立即删除，由 daemon 在保活/重新授权时重写。
"""
import json
import os
import threading
import time

HOST_LOGIN_FILE = os.environ.get("HOST_WX_LOGIN_FILE", "")
POLL_INTERVAL = 5

_last_mtime = 0
_lock = threading.Lock()


def _print_warning(msg):
    try:
        from core.print import print_warning
        print_warning(msg)
    except Exception:
        print(f"[host-auth-bridge] {msg}", flush=True)


def _print_success(msg):
    try:
        from core.print import print_success
        print_success(msg)
    except Exception:
        print(f"[host-auth-bridge] {msg}", flush=True)


def _ingest(data: dict):
    """把共享文件中的登录态注入后端（对齐 wx.py Call_Success 的存储逻辑）"""
    from driver.wx import WX_API
    from driver.store import Store
    from driver.token import set_token
    from driver.cookies import expire
    from driver.success import setStatus

    cookies = data.get("cookies") or []
    token = data.get("token") or ""
    if not cookies or not token:
        _print_warning("共享文件缺少 cookies 或 token，忽略")
        return

    session = {
        "cookies": cookies,
        "cookies_str": data.get("cookies_str") or "; ".join(
            f"{c.get('name')}={c.get('value')}" for c in cookies),
        "token": token,
        "wx_login_url": getattr(WX_API, "wx_login_url", "static/wx_qrcode.png"),
        "expiry": data.get("expiry") or expire(cookies),
    }
    if data.get("fingerprint"):
        session["fingerprint"] = data["fingerprint"]

    Store.save(cookies)
    set_token(session, data.get("ext_data"))

    # 翻转登录状态，使 /auth/qr/status 与文章抓取感知登录成功
    with getattr(WX_API, "_login_lock", threading.Lock()):
        WX_API._haslogin = True
    setStatus(True)

    # 登录成功后二维码不再需要
    try:
        qr = getattr(WX_API, "wx_login_url", "")
        if qr and os.path.exists(qr):
            os.remove(qr)
    except Exception:
        pass

    _print_success(f"已注入宿主机登录态 (token={token})")


def _poll_loop():
    global _last_mtime
    while True:
        try:
            if os.path.exists(HOST_LOGIN_FILE):
                mtime = os.path.getmtime(HOST_LOGIN_FILE)
                if mtime > _last_mtime:
                    with _lock:
                        with open(HOST_LOGIN_FILE, encoding="utf-8") as f:
                            data = json.load(f)
                        _last_mtime = mtime
                    if data.get("type") == "login":
                        _ingest(data)
                    else:
                        _print_warning(f"未知共享文件类型: {data.get('type')}")
                    try:
                        os.remove(HOST_LOGIN_FILE)  # 一次性凭证，消费后删除
                    except Exception:
                        pass
        except json.JSONDecodeError as e:
            _print_warning(f"共享文件尚未写完整，等待下次轮询: {e}")
        except Exception as e:
            _print_warning(f"宿主机登录态处理失败: {e}")
        time.sleep(POLL_INTERVAL)


def start_bridge():
    """启动轮询线程（web.py startup 事件调用；未配置 HOST_WX_LOGIN_FILE 时不启用）"""
    global _last_mtime
    if not HOST_LOGIN_FILE:
        return
    _last_mtime = 0  # 启动时消费已存在的共享文件（注入后即删除，不会重复）
    threading.Thread(target=_poll_loop, daemon=True,
                     name="host-auth-bridge").start()
    _print_success(f"宿主机授权桥接已启动，监听 {HOST_LOGIN_FILE}")
