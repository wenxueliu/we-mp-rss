"""DB 轮询调度器 — 定时轮询数据库中的采集计划并触发执行"""
import logging
import time
from datetime import datetime, timezone
from typing import Callable, Optional

from sqlalchemy import text
from sqlalchemy.orm import Session

from collectors.framework.base import BaseCollector
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.metadata import CollectorMetadataRepo
from collectors.framework.scheduler import CollectorScheduler
from core.models.schedule import CollectorSchedule
from core.models.collector_metadata import CollectorSyncMetadata

logger = logging.getLogger(__name__)


def _cron_field_match(pattern: str, value: int, min_val: int, max_val: int) -> bool:
    """匹配单个 cron 字段

    Args:
        pattern: cron 字段表达式 (如 *, */30, 1-5, 1,3,5)
        value: 当前时间字段值
        min_val: 字段最小值
        max_val: 字段最大值

    Returns:
        True 如果值匹配表达式
    """
    if pattern == '*':
        return True
    if '/' in pattern:
        base, step = pattern.split('/')
        step = int(step)
        base_val = 0 if base == '*' else int(base)
        if value < base_val:
            return False
        return (value - base_val) % step == 0
    if ',' in pattern:
        return any(_cron_field_match(p.strip(), value, min_val, max_val) for p in pattern.split(','))
    if '-' in pattern:
        low, high = map(int, pattern.split('-'))
        return low <= value <= high
    return int(pattern) == value


def match_cron(cron_expr: str, dt: datetime) -> bool:
    """判断给定时间是否匹配 5 字段 cron 表达式

    Args:
        cron_expr: 标准 5 字段 cron 表达式 (分 时 日 月 周)
        dt: 要判断的时间

    Returns:
        True 如果时间匹配 cron 表达式
    """
    parts = cron_expr.strip().split()
    if len(parts) != 5:
        logger.warning("无效的 cron 表达式: %s", cron_expr)
        return False

    minute, hour, day_of_month, month, day_of_week = parts

    # weekday(): Monday=0, Sunday=6
    if not _cron_field_match(minute, dt.minute, 0, 59):
        return False
    if not _cron_field_match(hour, dt.hour, 0, 23):
        return False
    if not _cron_field_match(day_of_month, dt.day, 1, 31):
        return False
    if not _cron_field_match(month, dt.month, 1, 12):
        return False
    if not _cron_field_match(day_of_week, dt.weekday(), 0, 6):
        return False

    return True


def is_due(schedule: CollectorSchedule, now: Optional[datetime] = None) -> bool:
    """判断采集计划是否到期执行

    规则:
    1. 从未运行过 (last_run_at is None) → 到期
    2. 当前时间匹配 cron 表达式 且 上次运行时间早于当前 cron 窗口 → 到期
    3. 否则 → 未到期

    Args:
        schedule: 采集计划
        now: 当前时间 (UTC)，默认使用 datetime.now(timezone.utc)

    Returns:
        True 如果计划到期应执行
    """
    if now is None:
        now = datetime.now(timezone.utc)

    # 从未运行过 → 到期
    if schedule.last_run_at is None:
        return True

    # 当前时间不匹配 cron → 未到期
    if not match_cron(schedule.cron_expr, now):
        return False

    # 已在此 cron 窗口内运行过 → 未到期
    # 截断到分钟精度比较
    last_run = schedule.last_run_at
    if last_run.tzinfo is None:
        last_run = last_run.replace(tzinfo=timezone.utc)

    cron_window_start = now.replace(second=0, microsecond=0)
    return last_run < cron_window_start


def _is_collector_running(db: Session, source: str, timeout_minutes: int = 30) -> bool:
    """检查采集器是否正在运行 (跨进程锁)

    在 collector_sync_metadata 表中查找 status=running
    且 started_at 未超时的记录。

    Args:
        db: 数据库会话
        source: 采集源名称
        timeout_minutes: 超时分钟数，超过此时间视为已超时

    Returns:
        True 如果采集器正在运行
    """
    now = datetime.now(timezone.utc)
    running = db.query(CollectorSyncMetadata).filter(
        CollectorSyncMetadata.source == source,
        CollectorSyncMetadata.last_status == CollectorStatus.RUNNING.value,
    ).order_by(CollectorSyncMetadata.started_at.desc()).first()

    if running is None:
        return False

    # 检查是否超时
    started_at = running.started_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)

    elapsed = (now - started_at).total_seconds()
    if elapsed > timeout_minutes * 60:
        logger.warning("采集器 %s 运行超时 (%d 分钟前启动)，视为已停止", source, timeout_minutes)
        return False

    return True


def start_polling(
    session_factory: Callable[[], Session],
    collector_map: dict[str, BaseCollector],
    poll_interval: int = 60,
    wal_mode: bool = True,
) -> None:
    """启动 DB 轮询调度

    无限循环轮询 collector_schedules 表，对每个启用的计划检查
    是否到期，到期则触发采集。

    Args:
        session_factory: 数据库会话工厂函数
        collector_map: 采集源名称到 BaseCollector 实例的映射
        poll_interval: 轮询间隔（秒）
        wal_mode: 是否在连接上启用 WAL 模式
    """
    logger.info("DB 轮询调度器启动 — 轮询间隔: %ds", poll_interval)

    # 启用 WAL 模式
    if wal_mode:
        try:
            session = session_factory()
            session.execute(text("PRAGMA journal_mode=WAL"))
            session.execute(text("PRAGMA busy_timeout=5000"))
            session.commit()
            session.close()
            logger.info("SQLite WAL 模式已启用，busy_timeout=5000ms")
        except Exception as e:
            logger.warning("启用 WAL 模式失败: %s", e)

    while True:
        try:
            _poll_once(session_factory, collector_map)
        except Exception as e:
            logger.error("轮询异常: %s", e, exc_info=True)

        time.sleep(poll_interval)


def _poll_once(
    session_factory: Callable[[], Session],
    collector_map: dict[str, BaseCollector],
) -> None:
    """一次轮询检查

    Args:
        session_factory: 数据库会话工厂函数
        collector_map: 采集源名称到 BaseCollector 实例的映射
    """
    db: Session = session_factory()
    try:
        # 查询所有启用的采集计划
        schedules = db.query(CollectorSchedule).filter(
            CollectorSchedule.enabled.is_(True)
        ).all()

        logger.info("轮询: 找到 %d 个启用的采集计划", len(schedules))

        now = datetime.now(timezone.utc)

        for schedule in schedules:
            if not is_due(schedule, now):
                continue

            source = schedule.source
            if source not in collector_map:
                logger.warning("采集计划 %s: 采集器 '%s' 未注册，跳过", schedule.id, source)
                continue

            if _is_collector_running(db, source):
                logger.info("采集器 '%s' 正在运行中，跳过本轮", source)
                continue

            # 解析同步类型
            try:
                sync_type = SyncType(schedule.sync_type)
            except ValueError:
                logger.warning("采集计划 %s: 无效的同步类型 '%s'，跳过", schedule.id, schedule.sync_type)
                continue

            collector = collector_map[source]
            scheduler = CollectorScheduler()
            repo = CollectorMetadataRepo(db)
            started_at = datetime.now(timezone.utc)

            try:
                # 跨进程锁: 先在 DB 中标记 RUNNING 状态
                running_record = CollectorSyncMetadata(
                    source=source,
                    sync_type=sync_type.value,
                    last_status=CollectorStatus.RUNNING.value,
                    last_cursor="",
                    items_fetched=0,
                    items_total=0,
                    error_message=None,
                    started_at=started_at,
                    completed_at=started_at,
                )
                db.add(running_record)
                db.commit()
                db.refresh(running_record)

                scheduler.register_collector(collector)
                result = scheduler.trigger_sync(source, sync_type)
                logger.info("采集完成: source=%s, type=%s, status=%s, items=%d",
                          source, sync_type.value, result.status.value, result.items_fetched)

                # 更新 RUNNING 记录为实际结果
                running_record.last_status = result.status.value
                running_record.last_cursor = result.cursor or ""
                running_record.items_fetched = result.items_fetched
                running_record.items_total = result.items_total
                running_record.error_message = result.error_message
                running_record.completed_at = datetime.now(timezone.utc)

                # 更新计划的上次运行时间
                schedule.last_run_at = datetime.now(timezone.utc)
                db.commit()
            except KeyError as e:
                logger.error("采集器 '%s' 不存在: %s", source, e)
            except RuntimeError as e:
                logger.warning("采集器 '%s' 已在运行: %s", source, e)
                # 移除 RUNNING 标记
                db.rollback()
            except Exception as e:
                logger.error("采集器 '%s' 执行失败: %s", source, e, exc_info=True)
                db.rollback()
    finally:
        db.close()
