"""Twitter API 适配器 — 封装 scripts/twitter_get_timeline.py 的 subprocess 调用

单页抓取：每次调用只拉一页（≤ limit 条），翻页由调用方（TwitterCollector）控制。
"""

import json
import logging
import subprocess
import time
from typing import Optional

from collectors.framework.base import SyncResult
from collectors.framework.enums import CollectorStatus

logger = logging.getLogger(__name__)


class TwitterAdapter:
    """Twitter 适配器

    封装对 scripts/twitter_get_timeline.py 的 subprocess 调用。
    每次调用只拉一页；多页 / 断点续采由 collector 负责。

    支持超时重试和错误转换。
    """

    def __init__(
        self,
        script_path: str = "scripts/twitter_get_timeline.py",
        autocli_path: str = "autocli",
        max_retries: int = 3,
        retry_delay: int = 10,
        timeout: int = 120,
    ):
        self._script_path = script_path
        self._autocli_path = autocli_path
        self._max_retries = max_retries
        self._retry_delay = retry_delay
        self._timeout = timeout

    def fetch_timeline_page(
        self,
        limit: int = 20,
        cursor: str = "",
    ) -> tuple[list[dict], SyncResult]:
        """单页抓取：调用 twitter_get_timeline.py 拉一页推文

        翻页由调用方控制：每次传入上一次的 cursor，得到新的一页 + 下一页 cursor。
        失败时按指数退避策略重试。

        Args:
            limit: 本页最多拉多少条
            cursor: 上一页返回的 cursor（空字符串表示第一页）

        Returns:
            (tweets, SyncResult):
            - tweets: 推文 dict 列表（可能为空）
            - SyncResult: 状态（SUCCESS / NO_MORE / ERROR）+ 下一页 cursor
        """
        cmd = [
            "python3",
            self._script_path,
            "--limit", str(limit),
            "--format", "json",
            "--autocli-path", self._autocli_path,
        ]
        if cursor:
            cmd.extend(["--cursor", cursor])

        for attempt in range(1, self._max_retries + 1):
            try:
                result = subprocess.run(
                    cmd, capture_output=True, text=True,
                    timeout=self._timeout,
                )

                if result.returncode != 0:
                    stderr = result.stderr.strip()
                    logger.warning(
                        "twitter_get_timeline.py exited %d (attempt %d/%d): %s",
                        result.returncode, attempt, self._max_retries,
                        stderr[:200] if stderr else "(no stderr)",
                    )
                    if attempt < self._max_retries:
                        time.sleep(self._retry_delay)
                        continue
                    return [], SyncResult(
                        status=CollectorStatus.ERROR,
                        error_message=(
                            stderr[:500] if stderr
                            else f"exit code {result.returncode}"
                        ),
                    )

                tweets = json.loads(result.stdout)
                if not isinstance(tweets, list):
                    return [], SyncResult(
                        status=CollectorStatus.ERROR,
                        error_message=f"Expected JSON array, got {type(tweets).__name__}",
                    )

                # 提取最后一个 tweet 的 cursor 作为下一页起点
                last_cursor = tweets[-1].get("cursor", "") if tweets else ""

                status = (
                    CollectorStatus.SUCCESS if tweets
                    else CollectorStatus.NO_MORE
                )
                return tweets, SyncResult(
                    status=status,
                    cursor=last_cursor,
                    items_total=len(tweets),
                )

            except subprocess.TimeoutExpired:
                logger.warning(
                    "twitter_get_timeline.py timeout (attempt %d/%d)",
                    attempt, self._max_retries,
                )
                if attempt < self._max_retries:
                    time.sleep(self._retry_delay * (2 ** (attempt - 1)))
                    continue
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=f"Timeout after {self._timeout}s (retried {self._max_retries}x)",
                )

            except FileNotFoundError:
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=(
                        f"Script not found: {self._script_path}. "
                        f"Is the script in the correct path?"
                    ),
                )

            except json.JSONDecodeError as e:
                logger.error("JSON parse error: %s", e)
                return [], SyncResult(
                    status=CollectorStatus.ERROR,
                    error_message=f"JSON parse error: {e}",
                )

        return [], SyncResult(
            status=CollectorStatus.ERROR,
            error_message=f"Failed after {self._max_retries} attempts",
        )

    # 兼容旧 API，内部委托到新方法
    def fetch_timeline(
        self,
        limit: int = 20,
        cursor: str = "",
    ) -> tuple[list[dict], SyncResult]:
        """DEPRECATED: 旧接口，保留以防其他调用方。内部委托 fetch_timeline_page。"""
        return self.fetch_timeline_page(limit=limit, cursor=cursor)
