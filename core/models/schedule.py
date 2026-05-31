"""采集计划 ORM 模型"""
from sqlalchemy import Column, Integer, String, Boolean, DateTime, func

from core.models.base import Base


class CollectorSchedule(Base):
    """采集计划表

    存储采集器的定时调度配置。采集器进程轮询此表决定何时执行采集。
    """
    from_attributes = True
    __tablename__ = "collector_schedules"

    id = Column(Integer, primary_key=True, autoincrement=True)
    source = Column(String(50), nullable=False, index=True)
    sync_type = Column(String(20), nullable=False)
    cron_expr = Column(String(100), nullable=False)
    enabled = Column(Boolean, nullable=False, default=True)
    last_run_at = Column(DateTime, nullable=True)
    created_at = Column(DateTime, nullable=False, server_default=func.now())
    updated_at = Column(DateTime, nullable=False, server_default=func.now(), onupdate=func.now())

    def to_dict(self) -> dict:
        return {
            "id": self.id,
            "source": self.source,
            "sync_type": self.sync_type,
            "cron_expr": self.cron_expr,
            "enabled": self.enabled,
            "last_run_at": self.last_run_at.isoformat() if self.last_run_at else None,
            "created_at": self.created_at.isoformat() if self.created_at else None,
            "updated_at": self.updated_at.isoformat() if self.updated_at else None,
        }
