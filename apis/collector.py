"""采集管理 API

提供采集器状态查询、手动触发同步、元数据查询、采集计划 CRUD 等管理端点。
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Body, Depends, HTTPException, Query, status

from apis.base import success_response, error_response
from core.auth import get_current_user
from core.database import get_db
from core.models.schedule import CollectorSchedule
from core.models.collector_metadata import CollectorSyncMetadata
from core.models.collector_task import CollectorTask
from sqlalchemy.orm import Session

from collectors.framework.scheduler import CollectorScheduler
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult
from collectors.framework.metadata import CollectorMetadataRepo
from collectors.zhihu.collector import ZhihuCollector
from collectors.wx.collector import WxCollector
from collectors.twitter.collector import TwitterCollector
from collectors.hackernews.collector import HackerNewsCollector
from collectors.bilibili.collector import BilibiliFavoriteCollector, BilibiliDynamicCollector

logger = logging.getLogger(__name__)

# 全局调度器实例（元数据查询用，不再用于直接触发采集）
_scheduler = CollectorScheduler()
_collectors_registered = False


def _ensure_collectors(db: Session):
    """确保采集器已注册到调度器（从数据库加载 cron 配置）"""
    global _collectors_registered
    if not _collectors_registered:
        # 从 collector_schedules 表读取已启用的 cron 配置
        schedules = db.query(CollectorSchedule).filter(
            CollectorSchedule.enabled == True
        ).all()

        # 按 source 和 sync_type 组织 cron 配置
        cron_by_source: dict[str, dict[str, str]] = {}
        for s in schedules:
            if s.source not in cron_by_source:
                cron_by_source[s.source] = {}
            cron_by_source[s.source][s.sync_type] = s.cron_expr

        # 注册采集器（使用数据库中的配置）
        for source, crons in cron_by_source.items():
            if source == "zhihu":
                _scheduler.register_collector(
                    ZhihuCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )
            elif source == "wx":
                _scheduler.register_collector(
                    WxCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )
            elif source == "twitter":
                _scheduler.register_collector(
                    TwitterCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )
            elif source == "hackernews":
                _scheduler.register_collector(
                    HackerNewsCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )
            elif source == "bilibili":
                _scheduler.register_collector(
                    BilibiliFavoriteCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )
            elif source == "bilibili_dynamic":
                _scheduler.register_collector(
                    BilibiliDynamicCollector(),
                    full_sync_cron=crons.get("full", ""),
                    incremental_sync_cron=crons.get("incremental", ""),
                )

        # 注册尚未配置 cron 的采集器（避免遗漏）
        registered_sources = set(cron_by_source.keys())
        if "zhihu" not in registered_sources:
            _scheduler.register_collector(ZhihuCollector())
        if "wx" not in registered_sources:
            _scheduler.register_collector(WxCollector())
        if "twitter" not in registered_sources:
            _scheduler.register_collector(TwitterCollector())
        if "hackernews" not in registered_sources:
            _scheduler.register_collector(HackerNewsCollector())
        if "bilibili" not in registered_sources:
            _scheduler.register_collector(BilibiliFavoriteCollector())
        if "bilibili_dynamic" not in registered_sources:
            _scheduler.register_collector(BilibiliDynamicCollector())

        _collectors_registered = True


def _check_cross_process_lock(db: Session, source: str, timeout_minutes: int = 30) -> bool:
    """检查跨进程采集锁

    在 collector_sync_metadata 中查找 status=RUNNING 且未超时的记录。
    如果存在，说明另一个进程（采集器进程）正在采集同一数据源。

    Returns:
        True 如果锁被占用 (采集器在运行)
    """
    now = datetime.now(timezone.utc)
    running = db.query(CollectorSyncMetadata).filter(
        CollectorSyncMetadata.source == source,
        CollectorSyncMetadata.last_status == CollectorStatus.RUNNING.value,
    ).order_by(CollectorSyncMetadata.started_at.desc()).first()

    if running is None:
        return False

    started_at = running.started_at
    if started_at.tzinfo is None:
        started_at = started_at.replace(tzinfo=timezone.utc)

    elapsed = (now - started_at).total_seconds()
    return elapsed <= timeout_minutes * 60


router = APIRouter(prefix="/collector", tags=["采集管理"])


@router.get("/sources")
async def list_sources(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """列出所有注册的采集源及其状态"""
    _ensure_collectors(db)
    collectors = _scheduler.list_collectors(db)
    return success_response(data=collectors)


@router.get("/{source}/status")
async def get_source_status(
    source: str,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """获取单个采集源的当前状态"""
    _ensure_collectors(db)
    status_info = _scheduler.get_collector_status(source, db)
    if status_info is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message=f"采集源 '{source}' 不存在",
            ),
        )
    return success_response(data=status_info)


@router.get("/{source}/metadata")
async def get_source_metadata(
    source: str,
    limit: int = Query(10, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """查询采集源的同步元数据历史"""
    _ensure_collectors(db)
    # 先检查 source 是否存在
    if _scheduler.get_collector_status(source) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message=f"采集源 '{source}' 不存在",
            ),
        )
    repo = CollectorMetadataRepo(db)
    records = repo.query_metadata(source, limit=limit)
    return success_response(data=[
        {
            "id": r.id,
            "source": r.source,
            "sync_type": r.sync_type,
            "last_status": r.last_status,
            "items_fetched": r.items_fetched,
            "items_total": r.items_total,
            "error_message": r.error_message,
            "started_at": r.started_at.isoformat() if r.started_at else None,
            "completed_at": r.completed_at.isoformat() if r.completed_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
        }
        for r in records
    ])


@router.post("/{source}/sync")
async def trigger_sync(
    source: str,
    sync_type: str = Query("incremental", description="同步类型: incremental 或 full"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """手动触发采集器同步（异步：写入任务队列，由采集器进程轮询执行）"""
    _ensure_collectors(db)

    # 校验 sync_type 参数
    try:
        st = SyncType(sync_type)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_response(
                code=40001,
                message=f"无效的同步类型 '{sync_type}'，仅支持 'incremental' 或 'full'",
            ),
        )

    # 校验采集源是否存在
    if _scheduler.get_collector_status(source) is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message=f"采集源 '{source}' 不存在",
            ),
        )

    # 跨进程锁检查: 采集器进程可能在运行同一数据源
    if _check_cross_process_lock(db, source):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=error_response(
                code=40901,
                message=f"采集源 '{source}' 正在运行中，请等待完成后再试",
            ),
        )

    # 检查是否已有同源的 pending 任务
    existing_pending = db.query(CollectorTask).filter(
        CollectorTask.source == source,
        CollectorTask.status == "pending",
    ).first()
    if existing_pending is not None:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=error_response(
                code=40902,
                message=f"采集源 '{source}' 已有等待中的采集任务，请等待完成后再试",
            ),
        )

    # 写入任务队列（由采集器进程轮询执行）
    task = CollectorTask(
        source=source,
        sync_type=st.value,
        status="pending",
    )
    db.add(task)
    db.commit()
    db.refresh(task)

    logger.info("手动采集任务已入队: source=%s, type=%s, task_id=%d", source, st.value, task.id)

    return success_response(data={
        "task_id": task.id,
        "source": source,
        "sync_type": st.value,
        "status": "pending",
        "message": "采集任务已加入队列，采集器将在下次轮询时执行",
    })


# ── 采集任务队列 ──


@router.get("/tasks")
async def list_tasks(
    source: Optional[str] = Query(None, description="按采集源筛选"),
    limit: int = Query(20, ge=1, le=100),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """查询采集任务列表（手动触发的采集请求）"""
    q = db.query(CollectorTask).order_by(CollectorTask.created_at.desc())
    if source:
        q = q.filter(CollectorTask.source == source)
    tasks = q.limit(limit).all()
    return success_response(data=[t.to_dict() for t in tasks])


@router.get("/tasks/{task_id}")
async def get_task(
    task_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """查询单个采集任务状态"""
    task = db.query(CollectorTask).get(task_id)
    if task is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message="采集任务不存在",
            ),
        )
    return success_response(data=task.to_dict())


# ── 采集计划 CRUD ──


@router.get("/schedules")
async def list_schedules(
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """获取所有采集计划列表"""
    _ensure_collectors(db)
    schedules = db.query(CollectorSchedule).order_by(
        CollectorSchedule.created_at.desc()
    ).all()
    return success_response(data=[s.to_dict() for s in schedules])


@router.post("/schedules", status_code=status.HTTP_201_CREATED)
async def create_schedule(
    source: str = Body(..., description="采集源名称"),
    sync_type: str = Body(..., description="同步类型: incremental/full"),
    cron_expr: str = Body(..., description="5 字段 cron 表达式"),
    enabled: bool = Body(True, description="是否启用"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """创建采集计划"""
    _ensure_collectors(db)

    # 校验采集源
    if _scheduler.get_collector_status(source) is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_response(
                code=40001,
                message=f"无效的采集源 '{source}'",
            ),
        )

    # 校验同步类型
    try:
        SyncType(sync_type)
    except ValueError:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_response(
                code=40001,
                message=f"无效的同步类型 '{sync_type}'，仅支持 'incremental' 或 'full'",
            ),
        )

    # 校验 cron 表达式格式
    parts = cron_expr.strip().split()
    if len(parts) != 5:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=error_response(
                code=40001,
                message="cron 表达式格式错误，需要 5 字段格式（分 时 日 月 周）",
            ),
        )

    schedule = CollectorSchedule(
        source=source,
        sync_type=sync_type,
        cron_expr=cron_expr,
        enabled=enabled,
    )
    db.add(schedule)
    db.commit()
    db.refresh(schedule)

    return success_response(data=schedule.to_dict())


@router.put("/schedules/{schedule_id}")
async def update_schedule(
    schedule_id: int,
    source: Optional[str] = Body(None, description="采集源名称"),
    sync_type: Optional[str] = Body(None, description="同步类型: incremental/full"),
    cron_expr: Optional[str] = Body(None, description="5 字段 cron 表达式"),
    enabled: Optional[bool] = Body(None, description="是否启用"),
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """更新采集计划"""
    _ensure_collectors(db)
    schedule = db.query(CollectorSchedule).get(schedule_id)
    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message="采集计划不存在",
            ),
        )

    if source is not None:
        if _scheduler.get_collector_status(source) is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error_response(
                    code=40001,
                    message=f"无效的采集源 '{source}'",
                ),
            )
        schedule.source = source
    if sync_type is not None:
        try:
            SyncType(sync_type)
        except ValueError:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error_response(
                    code=40001,
                    message=f"无效的同步类型 '{sync_type}'",
                ),
            )
        schedule.sync_type = sync_type
    if cron_expr is not None:
        parts = cron_expr.strip().split()
        if len(parts) != 5:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=error_response(
                    code=40001,
                    message="cron 表达式格式错误",
                ),
            )
        schedule.cron_expr = cron_expr
    if enabled is not None:
        schedule.enabled = enabled

    db.commit()
    db.refresh(schedule)
    return success_response(data=schedule.to_dict())


@router.delete("/schedules/{schedule_id}")
async def delete_schedule(
    schedule_id: int,
    db: Session = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """删除采集计划"""
    _ensure_collectors(db)
    schedule = db.query(CollectorSchedule).get(schedule_id)
    if schedule is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message="采集计划不存在",
            ),
        )
    db.delete(schedule)
    db.commit()
    return success_response(data={"message": "deleted"})
