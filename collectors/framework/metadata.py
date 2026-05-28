"""采集元数据 CRUD 仓库"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .enums import SyncType
from .base import SyncResult
from core.models.collector_metadata import CollectorSyncMetadata


class CollectorMetadataRepo:
    """采集元数据 CRUD 操作"""

    def __init__(self, db: Session):
        self.db = db

    def save_metadata(
        self,
        source: str,
        sync_type: SyncType,
        result: SyncResult,
        started_at: Optional[datetime] = None,
    ) -> int:
        """保存一次采集的元数据记录

        Returns:
            新记录的 ID
        """
        now = datetime.now(timezone.utc)
        record = CollectorSyncMetadata(
            source=source,
            sync_type=sync_type.value,
            last_status=result.status.value,
            last_cursor=result.cursor,
            items_fetched=result.items_fetched,
            items_total=result.items_total,
            error_message=result.error_message,
            started_at=started_at or now,
            completed_at=now,
        )
        self.db.add(record)
        try:
            self.db.commit()
            self.db.refresh(record)
            return record.id
        except SQLAlchemyError:
            self.db.rollback()
            raise

    def query_metadata(
        self,
        source: str,
        limit: int = 10,
    ) -> list[CollectorSyncMetadata]:
        """查询指定数据源的采集元数据，按时间倒序"""
        return (
            self.db.query(CollectorSyncMetadata)
            .filter(CollectorSyncMetadata.source == source)
            .order_by(CollectorSyncMetadata.id.desc())
            .limit(limit)
            .all()
        )
