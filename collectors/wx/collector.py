"""微信公众号采集器骨架

预留实现，后续接入微信公众号图文采集。
"""
import logging
from typing import Optional

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus

logger = logging.getLogger(__name__)


class WxCollector(BaseCollector):
    """微信公众号数据采集器（骨架）

    当前仅返回空数据，等待后续接入微信公众号采集逻辑。
    """

    source = "wx"

    def fetch_followings(self) -> list[dict]:
        """WxCollector 骨架：返回空列表"""
        logger.info("WxCollector.fetch_followings: skeleton, returning empty")
        return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """WxCollector 骨架：返回空列表"""
        return [], SyncResult(status=CollectorStatus.NO_MORE)
