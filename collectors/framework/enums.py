"""采集框架枚举定义"""
from enum import Enum


class SyncType(str, Enum):
    """采集同步类型"""
    FULL = "full"
    INCREMENTAL = "incremental"


class CollectorStatus(str, Enum):
    """采集器状态"""
    RUNNING = "RUNNING"         # 采集中（跨进程锁用）
    SUCCESS = "SUCCESS"         # 采集成功，还有更多数据
    DUPLICATE = "DUPLICATE"     # 遇到重复文章
    NO_MORE = "NO_MORE"         # 没有更多文章
    ERROR = "ERROR"             # 采集出错
