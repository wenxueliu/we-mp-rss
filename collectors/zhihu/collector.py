"""知乎采集器 — BaseCollector 实现"""
import logging
from typing import Optional

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus
from .adapter import ZhihuAdapter

logger = logging.getLogger(__name__)


class ZhihuCollector(BaseCollector):
    """知乎数据采集器

    通过 ZhihuAdapter 拉取知乎关注用户的专栏文章。
    """

    source = "zhihu"

    def __init__(self, adapter: Optional[ZhihuAdapter] = None):
        self._adapter = adapter or ZhihuAdapter()

    def fetch_followings(self) -> list[dict]:
        """返回当前关注的所有知乎用户"""
        return self._adapter.fetch_followings()

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """获取单个用户的知乎文章"""
        return self._adapter.fetch_articles(user_id, cursor=cursor, limit=limit)
