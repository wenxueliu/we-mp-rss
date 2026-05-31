"""采集管理 API

提供采集器状态查询、手动触发同步、元数据查询等管理端点。
"""
import logging
from datetime import datetime, timezone
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException, Query, status

from apis.base import success_response, error_response
from core.auth import get_current_user
from core.database import get_db
from sqlalchemy.orm import Session

from collectors.framework.scheduler import CollectorScheduler
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.base import SyncResult
from collectors.framework.metadata import CollectorMetadataRepo
from collectors.zhihu.collector import ZhihuCollector
from collectors.wx.collector import WxCollector
from collectors.twitter.collector import TwitterCollector

logger = logging.getLogger(__name__)

# 全局调度器实例
_scheduler = CollectorScheduler()
_initialized = False


def _ensure_initialized():
    """确保采集器已注册（惰性初始化）"""
    global _initialized
    if not _initialized:
        _scheduler.register_collector(
            ZhihuCollector(),
            full_sync_cron="0 3 * * 0",        # 每周日凌晨3点全量
            incremental_sync_cron="*/30 * * * *",  # 每30分钟增量
        )
        _scheduler.register_collector(
            WxCollector(),
            full_sync_cron="",
            incremental_sync_cron="",
        )
        _scheduler.register_collector(
            TwitterCollector(),
            full_sync_cron="0 3 * * *",            # 每天凌晨3点全量
            incremental_sync_cron="0 */2 * * *",    # 每2小时增量
        )
        _initialized = True


router = APIRouter(prefix="/collector", tags=["采集管理"])


@router.get("/sources")
async def list_sources(
    current_user: dict = Depends(get_current_user),
):
    """列出所有注册的采集源及其状态"""
    _ensure_initialized()
    collectors = _scheduler.list_collectors()
    return success_response(data=collectors)


@router.get("/{source}/status")
async def get_source_status(
    source: str,
    current_user: dict = Depends(get_current_user),
):
    """获取单个采集源的当前状态"""
    _ensure_initialized()
    status_info = _scheduler.get_collector_status(source)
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
    _ensure_initialized()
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
    """手动触发采集器同步"""
    _ensure_initialized()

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

    # 触发采集
    started_at = datetime.now(timezone.utc)
    try:
        result: SyncResult = _scheduler.trigger_sync(source, st)
    except KeyError:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=error_response(
                code=40401,
                message=f"采集源 '{source}' 不存在",
            ),
        )
    except RuntimeError:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=error_response(
                code=40901,
                message=f"采集源 '{source}' 正在运行中，请等待完成后再试",
            ),
        )

    # 保存元数据
    try:
        repo = CollectorMetadataRepo(db)
        repo.save_metadata(
            source=source,
            sync_type=st,
            result=result,
            started_at=started_at,
        )
    except Exception as e:
        logger.warning("保存采集元数据失败: %s", e)

    return success_response(data={
        "source": source,
        "sync_type": st.value,
        "status": result.status.value,
        "items_fetched": result.items_fetched,
        "items_total": result.items_total,
        "error_message": result.error_message,
    })
