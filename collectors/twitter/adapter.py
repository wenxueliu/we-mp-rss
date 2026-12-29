"""Twitter 适配器 — 通过 OmniHub 读取 X 首页 For You 推荐流

OmniHub 的 twitter 平台提供：

    omnihub read https://x.com/home --platform twitter

脚本会复用浏览器里的 X 登录态，切到 For You 标签、滚动收集推文，
并通过 x.com localStorage 里的 coordinate 标记上次已读位置。本
collector 每轮传 reset=True，使用 ``https://x.com/home#omnihub-reset``
清空该状态并重新扫描当前推荐流顶部窗口，新增与否交给 tweets 表 URL
去重判断（推荐流排序会变化，按 coordinate 停在旧位置会漏掉大量推文）。

注意：For You 是快照式推荐流，没有稳定的时间序/翻页游标；
``limit`` 参数仅保留接口兼容，实际返回条数由 OmniHub 脚本决定。
"""

import json
import logging
import re
import shutil
import subprocess
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlparse

from collectors.framework.base import SyncResult
from collectors.framework.enums import CollectorStatus

logger = logging.getLogger(__name__)

_TWEET_URL_RE = re.compile(r"^/([^/]+)/status/(\d+)/?$")
_TWITTER_EPOCH_MS = 1288834974657  # X Snowflake epoch (2010-11-04)


def _resolve_omnihub(configured: Optional[str] = None) -> str:
    """定位 omnihub 可执行文件。

    systemd 服务进程的 PATH 不一定包含 ~/.local/bin，因此当 PATH 里
    找不到时再回退到用户目录下的 pip --user 安装位置。
    """
    if configured:
        return configured
    found = shutil.which("omnihub")
    if found:
        return found
    fallback = Path.home() / ".local" / "bin" / "omnihub"
    return str(fallback)


def _parse_tweet(url: str) -> tuple[str, str]:
    """从推文 URL 中取 (handle, tweet_id)。"""
    try:
        path = urlparse(url).path
    except Exception:
        path = ""
    match = _TWEET_URL_RE.match(path)
    if not match:
        return "", ""
    return match.group(1), match.group(2)


def _tweet_timestamp(tweet_id: str, published_at: str = "") -> str:
    """由 X Snowflake ID 还原发布时间（UTC，ISO 8601 带偏移）。

    OmniHub 返回的 published_at 是 ``17h`` 这类相对时间，不能用于
    增量时间窗口判断；Snowflake ID 的高位携带毫秒时间戳，可精确还原。
    ID 非法时退回原始 published_at（可能为空）。
    """
    try:
        millis = (int(tweet_id) >> 22) + _TWITTER_EPOCH_MS
        dt = datetime.fromtimestamp(millis / 1000, tz=timezone.utc)
        return dt.strftime("%Y-%m-%dT%H:%M:%S%z")
    except (TypeError, ValueError, OverflowError, OSError):
        return (published_at or "").strip()


class TwitterAdapter:
    """OmniHub twitter 平台适配器

    封装 ``omnihub read https://x.com/home --platform twitter`` 的
    subprocess 调用，负责解析统一 JSON envelope、转换推文字段和
    过滤 OmniHub 返回的“上次位置”边界条目。
    """

    def __init__(
        self,
        omnihub_path: Optional[str] = None,
        target_url: str = "https://x.com/home",
        max_retries: int = 2,
        retry_delay: int = 5,
        timeout: int = 240,
    ):
        self._omnihub_path = _resolve_omnihub(omnihub_path)
        self._target_url = target_url
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._timeout = timeout

    def fetch_timeline_page(
        self,
        limit: int = 20,
        cursor: str = "",
        reset: bool = False,
    ) -> tuple[list[dict], SyncResult]:
        """读取当前 For You 推荐流中“上次调用之后”的新推文。

        Args:
            limit: 兼容旧接口；For You 快照不受此参数限制。
            cursor: 兼容旧接口；OmniHub 用浏览器 localStorage 维持位置。
            reset: True 时清除 OmniHub 记录的 For You 位置并重新扫描。

        Returns:
            (tweets, SyncResult):
            - tweets: 推文 dict 列表，字段与现 collector 保持一致
            - SyncResult: SUCCESS（有新推文）/ NO_MORE（无新推文）/ ERROR
        """
        del limit, cursor  # OmniHub For You 不提供正式分页参数

        target = self._target_url
        if reset:
            target = f"{target}#omnihub-reset"

        cmd = [
            self._omnihub_path,
            "read",
            target,
            "--platform", "twitter",
        ]

        for attempt in range(1, self._max_retries + 1):
            try:
                proc = subprocess.run(
                    cmd,
                    capture_output=True,
                    text=True,
                    timeout=self._timeout,
                )
            except subprocess.TimeoutExpired:
                logger.warning(
                    "omnihub twitter For You timeout (attempt %d/%d)",
                    attempt,
                    self._max_retries,
                )
                if attempt < self._max_retries:
                    time.sleep(self._retry_delay * (2 ** (attempt - 1)))
                    continue
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=f"OmniHub timeout after {self._timeout}s",
                )
            except FileNotFoundError:
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=(
                        f"omnihub executable not found: {self._omnihub_path}. "
                        "Install OmniHub or set PATH for the collector service."
                    ),
                )
            except OSError as exc:
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=f"Failed to start omnihub: {exc}",
                )

            envelope = self._parse_envelope(proc.stdout or "")
            if envelope is None:
                stderr = (proc.stderr or "").strip()
                message = stderr[:500] if stderr else (
                    f"exit code {proc.returncode}, non-JSON output"
                )
                logger.warning(
                    "omnihub twitter read failed (attempt %d/%d): %s",
                    attempt,
                    self._max_retries,
                    message,
                )
                if attempt < self._max_retries:
                    time.sleep(self._retry_delay * (2 ** (attempt - 1)))
                    continue
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=message,
                )

            if not envelope.get("ok"):
                error = envelope.get("error") or {}
                code = str(error.get("code") or "UNKNOWN")
                message = str(
                    error.get("message")
                    or error.get("hint")
                    or "OmniHub twitter read failed"
                )
                logger.warning(
                    "omnihub twitter read error %s (attempt %d/%d): %s",
                    code,
                    attempt,
                    self._max_retries,
                    message,
                )
                # 登录态/风控/参数类错误重试无意义，直接上报
                if code not in ("TIMEOUT", "BUSY", "UPSTREAM_BROKEN") or attempt >= self._max_retries:
                    return [], SyncResult(
                        status=CollectorStatus.ERROR,
                        error_message=f"OmniHub twitter {code}: {message}"[:500],
                    )
                time.sleep(self._retry_delay * (2 ** (attempt - 1)))
                continue

            items = envelope.get("items") or []
            tweets = self._convert_items(items)
            if tweets:
                return tweets, SyncResult(
                    status=CollectorStatus.SUCCESS,
                    cursor="",
                    items_total=len(tweets),
                )
            return [], SyncResult(
                status=CollectorStatus.NO_MORE,
                cursor="",
            )

        return [], SyncResult(
            status=CollectorStatus.ERROR,
            error_message=f"Failed after {self._max_retries} attempts",
        )

    @staticmethod
    def _parse_envelope(stdout: str) -> Optional[dict]:
        """解析 OmniHub 的 JSON envelope，容忍流程日志混入。"""
        text = stdout.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
            # CLI 偶尔可能先输出日志；尝试截取最后一个 JSON 对象
            start = text.find("{")
            if start < 0:
                return None
            try:
                value = json.loads(text[start:])
            except json.JSONDecodeError:
                return None
        if not isinstance(value, dict) or "ok" not in value:
            return None
        return value

    @staticmethod
    def _convert_items(items: list[dict]) -> list[dict]:
        """OmniHub item -> 现有 collector/DB 字段。"""
        tweets: list[dict] = []
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = item.get("raw") or {}
            if raw.get("previous_position"):
                # OmniHub 用这条边界条目表示“上次已读到此处”，不是新推文
                continue

            url = str(item.get("url") or "").strip()
            handle, tweet_id = _parse_tweet(url)
            if not url or not tweet_id:
                continue

            tweets.append({
                "id": tweet_id,
                "author": handle,
                "name": str(item.get("author") or handle),
                "text": str(item.get("text") or ""),
                "likes": 0,
                "retweets": 0,
                "replies": 0,
                "views": "",
                "timestamp": _tweet_timestamp(
                    tweet_id, str(item.get("published_at") or ""),
                ),
                "url": url,
                "cursor": "",
            })
        return tweets

    # 兼容旧 API，内部委托到新方法
    def fetch_timeline(
        self,
        limit: int = 20,
        cursor: str = "",
    ) -> tuple[list[dict], SyncResult]:
        """DEPRECATED: 旧接口，保留以防其他调用方。"""
        return self.fetch_timeline_page(limit=limit, cursor=cursor)
