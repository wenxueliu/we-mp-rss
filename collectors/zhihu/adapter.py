"""知乎 HTTP API 适配器

封装对知乎接口的 HTTP 调用，处理限流重试和错误转换。
"""
import time
import logging
from typing import Optional

from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult

logger = logging.getLogger(__name__)


class ZhihuAdapter:
    """知乎 API 适配器

    封装对知乎（zhuanlan.zhihu.com 等）的 HTTP 请求。
    支持限流自动重试（最多 3 次）。
    """

    BASE_URL = "https://www.zhihu.com/api/v4"
    MAX_RETRIES = 3
    RETRY_BACKOFF_SECONDS = 2

    def __init__(self, session=None):
        """初始化适配器

        Args:
            session: 可选，用于注入 mock session 进行测试
        """
        self._session = session

    def _request(self, method: str, url: str, **kwargs) -> dict:
        """发送 HTTP 请求，带限流重试

        Args:
            method: HTTP 方法
            url: 请求 URL
            **kwargs: 传递给请求的其他参数

        Returns:
            dict: 解析后的 JSON 响应

        Raises:
            Exception: 请求失败或超过最大重试次数
        """
        last_error = None
        for attempt in range(self.MAX_RETRIES):
            try:
                if self._session:
                    resp = self._session.request(method, url, **kwargs)
                else:
                    import requests
                    resp = requests.request(method, url, **kwargs)

                if resp.status_code == 429:
                    wait = self.RETRY_BACKOFF_SECONDS * (2 ** attempt)
                    logger.warning(
                        "Rate limited (429) on %s, retrying in %ds (attempt %d/%d)",
                        url, wait, attempt + 1, self.MAX_RETRIES,
                    )
                    time.sleep(wait)
                    last_error = Exception(f"HTTP 429 Too Many Requests on {url}")
                    continue

                resp.raise_for_status()
                return resp.json()

            except Exception as e:
                last_error = e
                if "429" in str(e):
                    wait = self.RETRY_BACKOFF_SECONDS * (2 ** attempt)
                    time.sleep(wait)
                    continue
                if attempt < self.MAX_RETRIES - 1:
                    time.sleep(self.RETRY_BACKOFF_SECONDS)
                    continue
                raise

        raise last_error  # type: ignore[misc]

    def fetch_followings(self) -> list[dict]:
        """获取当前用户关注的所有知乎用户

        Returns:
            list[dict]: 关注用户列表，每项含 {user_id, name, url_token, ...}
        """
        url = f"{self.BASE_URL}/members/me/followees"
        try:
            data = self._request("GET", url, params={"limit": 20, "offset": 0})
            return [
                {
                    "user_id": item.get("id", ""),
                    "name": item.get("name", ""),
                    "url_token": item.get("url_token", ""),
                    "avatar": item.get("avatar_url", ""),
                    "headline": item.get("headline", ""),
                }
                for item in data.get("data", [])
            ]
        except Exception as e:
            logger.error("Failed to fetch followings: %s", e)
            raise

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取指定用户的知乎文章列表

        知乎专栏 API: /api/v4/members/{user_id}/articles

        Args:
            user_id: 知乎用户 ID
            cursor: 翻页游标（知乎使用 offset 分页）
            limit: 每页数量

        Returns:
            (articles, SyncResult): 文章列表和采集结果
        """
        url = f"{self.BASE_URL}/members/{user_id}/articles"
        params = {"limit": limit}
        if cursor:
            params["offset"] = cursor

        try:
            data = self._request("GET", url, params=params)
            items = data.get("data", [])

            if not items:
                return [], SyncResult(status=CollectorStatus.NO_MORE)

            articles = [
                {
                    "id": item.get("id", ""),
                    "title": item.get("title", ""),
                    "url": item.get("url", ""),
                    "excerpt": item.get("excerpt", ""),
                    "created_at": item.get("created", 0),
                    "updated_at": item.get("updated", 0),
                    "voteup_count": item.get("voteup_count", 0),
                    "comment_count": item.get("comment_count", 0),
                }
                for item in items
            ]

            total = data.get("total", len(items))
            is_end = data.get("paging", {}).get("is_end", True)

            if is_end:
                return articles, SyncResult(status=CollectorStatus.NO_MORE)
            else:
                next_offset = str(int(cursor or 0) + limit)
                return articles, SyncResult(
                    status=CollectorStatus.SUCCESS,
                    cursor=next_offset,
                    items_total=total,
                )

        except Exception as e:
            logger.error("Failed to fetch articles for user %s: %s", user_id, e)
            return [], SyncResult(
                status=CollectorStatus.ERROR,
                error_message=str(e),
            )
