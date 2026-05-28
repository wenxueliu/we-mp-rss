"""采集调度器 — 管理采集器的注册、调度和触发"""
import threading
from datetime import datetime, timezone
from typing import Optional

from collectors.framework.base import BaseCollector
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult


class CollectorScheduler:
    """采集器调度器

    管理多个采集器的注册、生命周期和运行状态。
    使用 threading.Lock 确保同一采集器同一时间只有一个实例运行。
    """

    def __init__(self):
        self._lock = threading.Lock()
        self._collectors: dict[str, dict] = {}  # source -> collector info
        self._running: dict[str, bool] = {}  # source -> is_running
        self._last_sync: dict[str, Optional[dict]] = {}  # source -> last sync info

    def register_collector(
        self,
        collector: BaseCollector,
        full_sync_cron: str = "",
        incremental_sync_cron: str = "",
    ) -> None:
        """注册采集器

        Args:
            collector: BaseCollector 实例
            full_sync_cron: 全量更新 cron 表达式 (空=不启用)
            incremental_sync_cron: 增量更新 cron 表达式 (空=不启用)
        """
        with self._lock:
            self._collectors[collector.source] = {
                "collector": collector,
                "full_sync_cron": full_sync_cron,
                "incremental_sync_cron": incremental_sync_cron,
                "registered_at": datetime.now(timezone.utc),
            }
            if collector.source not in self._running:
                self._running[collector.source] = False
            if collector.source not in self._last_sync:
                self._last_sync[collector.source] = None

    def unregister_collector(self, source: str) -> bool:
        """移除采集器

        Returns:
            True 如果成功移除，False 如果采集器不存在
        """
        with self._lock:
            if source not in self._collectors:
                return False
            del self._collectors[source]
            self._running.pop(source, None)
            self._last_sync.pop(source, None)
            return True

    def list_collectors(self) -> dict[str, dict]:
        """列出所有已注册采集器及其状态"""
        with self._lock:
            result = {}
            for source, info in self._collectors.items():
                result[source] = {
                    "name": source,
                    "status": "running" if self._running.get(source) else "idle",
                    "last_sync": self._last_sync.get(source),
                    "full_sync_cron": info["full_sync_cron"],
                    "incremental_sync_cron": info["incremental_sync_cron"],
                }
            return result

    def get_collector_status(self, source: str) -> Optional[dict]:
        """获取单个采集器状态"""
        with self._lock:
            if source not in self._collectors:
                return None
            info = self._collectors[source]
            return {
                "name": source,
                "status": "running" if self._running.get(source) else "idle",
                "last_sync": self._last_sync.get(source),
                "full_sync_cron": info["full_sync_cron"],
                "incremental_sync_cron": info["incremental_sync_cron"],
                "registered_at": info["registered_at"],
            }

    def trigger_sync(self, source: str, sync_type: SyncType) -> SyncResult:
        """触发采集器同步（同步执行）

        Args:
            source: 采集器名称
            sync_type: 同步类型

        Returns:
            SyncResult: 采集结果

        Raises:
            KeyError: 采集器不存在
            RuntimeError: 采集器正在运行
        """
        with self._lock:
            if source not in self._collectors:
                raise KeyError(f"Collector '{source}' not found")
            if self._running.get(source, False):
                raise RuntimeError(f"Collector '{source}' is already running")
            self._running[source] = True
            collector = self._collectors[source]["collector"]

        try:
            result = collector.sync(sync_type)
            self._last_sync[source] = {
                "status": result.status.value,
                "items_fetched": result.items_fetched,
                "items_total": result.items_total,
                "error_message": result.error_message,
                "synced_at": datetime.now(timezone.utc).isoformat(),
            }
            return result
        finally:
            with self._lock:
                self._running[source] = False
