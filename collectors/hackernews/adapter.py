"""Hacker News 适配器 — 通过 OmniHub 读取首页前 200 条

OmniHub 的命令：

    omnihub read https://news.ycombinator.com/news --platform hackernews \
        --param limit=200 --param include_article=false --param comments=0

OmniHub 超过 30 条时会把 news.ycombinator.com/news 的 HTML 分页
（?p=2、?p=3 ...）串起来，最多返回 200 条。本适配器只负责解析
OmniHub 的统一 JSON envelope 并转换成 collector 需要的 dict。
"""

import json
import logging
import shutil
import subprocess
import time
from pathlib import Path
from typing import Optional

from collectors.framework.base import SyncResult
from collectors.framework.enums import CollectorStatus

logger = logging.getLogger(__name__)


def _resolve_omnihub(configured: Optional[str] = None) -> str:
    """定位 omnihub 可执行文件（systemd 的 PATH 可能没有 ~/.local/bin）。"""
    if configured:
        return configured
    found = shutil.which("omnihub")
    if found:
        return found
    return str(Path.home() / ".local" / "bin" / "omnihub")


class HackerNewsAdapter:
    """OmniHub hackernews 平台适配器"""

    def __init__(
        self,
        omnihub_path: Optional[str] = None,
        target_url: str = "https://news.ycombinator.com/news",
        limit: int = 200,
        max_retries: int = 2,
        retry_delay: int = 5,
        timeout: int = 120,
    ):
        self._omnihub_path = _resolve_omnihub(omnihub_path)
        self._target_url = target_url
        self._limit = max(1, min(int(limit), 200))
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._timeout = timeout

    def fetch_front_page(
        self, limit: Optional[int] = None,
    ) -> tuple[list[dict], SyncResult]:
        """读取 HN news 页面前 limit 条（默认 200）。"""
        limit_n = self._limit if limit is None else max(1, min(int(limit), 200))
        cmd = [
            self._omnihub_path,
            "read",
            self._target_url,
            "--platform", "hackernews",
            "--param", f"limit={limit_n}",
            "--param", "include_article=false",
            "--param", "comments=0",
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
                    "omnihub hackernews timeout (attempt %d/%d)",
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
                    "omnihub hackernews read failed (attempt %d/%d): %s",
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
                    or "OmniHub hackernews read failed"
                )
                logger.warning(
                    "omnihub hackernews read error %s (attempt %d/%d): %s",
                    code,
                    attempt,
                    self._max_retries,
                    message,
                )
                if code not in ("TIMEOUT", "BUSY", "UPSTREAM_BROKEN") or attempt >= self._max_retries:
                    return [], SyncResult(
                        status=CollectorStatus.ERROR,
                        error_message=f"OmniHub hackernews {code}: {message}"[:500],
                    )
                time.sleep(self._retry_delay * (2 ** (attempt - 1)))
                continue

            items = self._convert_items(envelope.get("items") or [])
            if items:
                return items, SyncResult(
                    status=CollectorStatus.SUCCESS,
                    cursor="",
                    items_total=len(items),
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
        text = stdout.strip()
        if not text:
            return None
        try:
            value = json.loads(text)
        except json.JSONDecodeError:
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
        """OmniHub item -> collector/DB 字段，同时过滤重复 URL。"""
        stories: list[dict] = []
        seen_urls: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            raw = item.get("raw") or {}
            title = str(item.get("title") or "").strip()
            url = str(item.get("url") or raw.get("hn_url") or "").strip()
            if not title or not url or url in seen_urls:
                continue
            seen_urls.add(url)
            stories.append({
                "title": title,
                "url": url,
                "article_url": str(raw.get("article_url") or ""),
                "author": str(item.get("author") or ""),
                "text": str(item.get("text") or ""),
                "timestamp": str(item.get("published_at") or ""),
                "points": raw.get("points"),
                "num_comments": raw.get("num_comments"),
            })
        return stories
