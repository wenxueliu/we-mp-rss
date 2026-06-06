"""采集任务队列表 — 记录手动触发的采集请求"""
from sqlalchemy import Column, Integer, String, DateTime, Text, func

from core.models.base import Base


class CollectorTask(Base):
    """采集任务表

    存储手动触发的采集请求（来自页面点击或 API 调用）。
    采集器进程轮询此表，取出 pending 状态的任务执行。
    """
    from_attributes = True
    __tablename__ = "collector_tasks"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(50), nullable=False, index=True)
    sync_type = Column(String(20), nullable=False)
    status = Column(String(20), nullable=False, default="pending")  # pending / processing / completed / failed
    error_message = Column(Text, nullable=True)
    started_at = Column(DateTime, nullable=True)
    completed_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "sync_type": self.sync_type,
            "status": self.status,
            "error_message": self.error_message,
            "started_at": self.started_at.isoformat() if self.started_at else None,
            "completed_at": self.completed_at.isoformat() if self.completed_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
        }
