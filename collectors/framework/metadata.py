"""采集元数据 CRUD 仓库"""
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from .enums import SyncType, CollectorStatus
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

    def get_last_cursor(
        self,
        source: str,
        sync_type: SyncType,
    ) -> Optional[str]:
        """获取指定 (source, sync_type) 最近一次成功完成的 cursor

        用于断点续采：增量模式下，从上次停止位置继续翻页。

        Returns:
            最近一次非 RUNNING 记录的 last_cursor。
            无记录 / 记录中无 cursor → 返回 None（表示从首页开始）
        """
        record = (
            self.db.query(CollectorSyncMetadata)
            .filter(
                CollectorSyncMetadata.source == source,
                CollectorSyncMetadata.sync_type == sync_type.value,
                CollectorSyncMetadata.last_status
                    != CollectorStatus.RUNNING.value,
            )
            .order_by(CollectorSyncMetadata.id.desc())
            .first()
        )
        if record is None:
            return None
        cursor = (record.last_cursor or "").strip()
        return cursor or None

    def get_last_sync_date(
        self,
        source: str,
        sync_type: SyncType,
    ) -> Optional[str]:
        """获取指定 (source, sync_type) 最近一次成功完成的同步日期

        实现说明：复用 last_cursor 字段存 YYYY-MM-DD 字符串，避免新增列。
        B站 timeline 端点（favorite-items / user-videos）按日期降序返回，
        增量模式下遇到 date <= last_sync_date 即视为"上次已采"并停止。

        与 get_last_cursor 的差别：本方法只接受 YYYY-MM-DD 格式的 cursor
        （用于按时间增量），其它值视为"未设置"返回 None。

        Returns:
            YYYY-MM-DD 字符串；无记录 / 字段为空 / 格式不符 → 返回 None
        """
        import re
        cursor = self.get_last_cursor(source, sync_type)
        if cursor is None:
            return None
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", cursor):
            return cursor
        # 非日期格式 → 视为未设置（兼容旧数据 / 其它语义共用字段）
        return None
