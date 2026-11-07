"""外部 RSS 订阅源 API 路由"""
from fastapi import APIRouter, Depends, Query
from pydantic import BaseModel, Field
from typing import Optional
from datetime import datetime
import uuid

from core.db import DB
from core.models.rss_source import RssSource
from core.models.feed import Feed
from core.models.article import Article
from core.queue import ContentTaskQueue
from apis.base import success_response, error_response

router = APIRouter(prefix="/rss-sources", tags=["外部RSS"])


def get_session():
    return DB.get_session()


class RssSourceCreateRequest(BaseModel):
    name: Optional[str] = Field(None, description="源名称，为空时使用feed自带标题")
    url: str = Field(..., description="RSS 地址")
    enabled: bool = Field(True, description="是否启用")
    fetch_interval: int = Field(360, ge=10, description="抓取间隔（分钟）")


class RssSourceUpdateRequest(BaseModel):
    name: Optional[str] = None
    url: Optional[str] = None
    enabled: Optional[bool] = None
    fetch_interval: Optional[int] = Field(None, ge=10)


def _source_dict(source: RssSource) -> dict:
    return {
        "id": source.id,
        "name": source.name,
        "url": source.url,
        "enabled": bool(source.enabled),
        "fetch_interval": source.fetch_interval,
        "last_fetched_at": source.last_fetched_at.isoformat() if source.last_fetched_at else None,
        "last_error": source.last_error,
        "created_at": source.created_at.isoformat() if source.created_at else None,
    }


@router.get("")
async def get_rss_sources(
    page: int = Query(1, ge=1),
    page_size: int = Query(50, ge=1, le=100),
    session=Depends(get_session),
):
    """获取外部RSS源列表"""
    query = session.query(RssSource).order_by(RssSource.created_at.desc())
    total = query.count()
    sources = query.offset((page - 1) * page_size).limit(page_size).all()
    return success_response({
        "items": [_source_dict(s) for s in sources],
        "total": total,
        "page": page,
        "page_size": page_size,
    })


@router.post("")
async def create_rss_source(request: RssSourceCreateRequest, session=Depends(get_session)):
    """添加外部RSS源，创建后立即入队首次抓取"""
    existing = session.query(RssSource).filter(RssSource.url == request.url).first()
    if existing:
        return error_response(400, "该RSS地址已存在")

    source = RssSource(
        id=f"rss_{uuid.uuid4().hex[:12]}",
        name=request.name,
        url=request.url,
        enabled=request.enabled,
        fetch_interval=request.fetch_interval,
        created_at=datetime.now(),
        updated_at=datetime.now(),
    )
    session.add(source)
    # 预创建 Feed 行，订阅源立即可见于公众号列表和 /rss 输出
    session.add(Feed(
        id=source.id,
        mp_name=source.name or source.url,
        mp_intro=f"外部RSS订阅源：{source.url}",
        status=1,
        created_at=datetime.now(),
    ))
    session.commit()

    _enqueue_fetch(source.id, source.name or source.url)
    return success_response({"id": source.id}, message="添加成功，已开始首次抓取")


@router.get("/{source_id}")
async def get_rss_source(source_id: str, session=Depends(get_session)):
    """获取外部RSS源详情"""
    source = session.query(RssSource).filter(RssSource.id == source_id).first()
    if not source:
        return error_response(404, "RSS源不存在")
    return success_response(_source_dict(source))


@router.put("/{source_id}")
async def update_rss_source(source_id: str, request: RssSourceUpdateRequest, session=Depends(get_session)):
    """更新外部RSS源"""
    source = session.query(RssSource).filter(RssSource.id == source_id).first()
    if not source:
        return error_response(404, "RSS源不存在")

    if request.name is not None:
        source.name = request.name
    if request.url is not None:
        source.url = request.url
    if request.enabled is not None:
        source.enabled = request.enabled
    if request.fetch_interval is not None:
        source.fetch_interval = request.fetch_interval
    source.updated_at = datetime.now()

    # 同步 Feed 显示名
    if request.name is not None:
        feed = session.query(Feed).filter(Feed.id == source.id).first()
        if feed:
            feed.mp_name = request.name
    session.commit()
    return success_response({})


@router.delete("/{source_id}")
async def delete_rss_source(source_id: str, session=Depends(get_session)):
    """删除外部RSS源及其已抓取的文章"""
    source = session.query(RssSource).filter(RssSource.id == source_id).first()
    if not source:
        return error_response(404, "RSS源不存在")

    session.query(Article).filter(Article.mp_id == source_id).delete()
    session.query(Feed).filter(Feed.id == source_id).delete()
    session.delete(source)
    session.commit()
    return success_response({})


def _enqueue_fetch(source_id: str, name: str):
    ContentTaskQueue.add_task(fetch_task, source_id, task_name=f"抓取外部RSS {name}")


def fetch_task(source_id: str):
    from jobs.rss_source_fetch import fetch_rss_source
    fetch_rss_source(source_id)


@router.post("/{source_id}/fetch")
async def fetch_rss_source_api(source_id: str, session=Depends(get_session)):
    """手动触发抓取"""
    source = session.query(RssSource).filter(RssSource.id == source_id).first()
    if not source:
        return error_response(404, "RSS源不存在")
    _enqueue_fetch(source.id, source.name or source.url)
    return success_response({"message": "任务已加入队列", "source": source.name or source.url})


@router.post("/fetch-all")
async def fetch_all_rss_sources(session=Depends(get_session)):
    """抓取所有启用的外部RSS源"""
    sources = session.query(RssSource).filter(RssSource.enabled == True).all()  # noqa: E712
    for source in sources:
        _enqueue_fetch(source.id, source.name or source.url)
    return success_response({"message": f"已入队 {len(sources)} 个源", "count": len(sources)})
