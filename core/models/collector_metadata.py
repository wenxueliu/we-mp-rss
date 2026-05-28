"""采集元数据 ORM 模型"""
from sqlalchemy import Column, Integer, String, DateTime, Text, func

from core.models.base import Base


class CollectorSyncMetadata(Base):
    """采集同步元数据表"""
    from_attributes = True
    __tablename__ = "collector_sync_metadata"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(50), nullable=False, index=True)
    sync_type = Column(String(20), nullable=False)
    last_status = Column(String(20), nullable=False)
    last_cursor = Column(String(255), nullable=True)
    items_fetched = Column(Integer, nullable=False, default=0)
    items_total = Column(Integer, nullable=False, default=0)
    error_message = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=False)
    completed_at = Column(DateTime, nullable=False)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
