"""Hacker News 采集器 — 通过 OmniHub 抓取新闻列表前 200 条

每天早上 23:50（北京时间；调度器按 UTC 计算，因此 schedule 的 cron 是
``50 15 * * *``）抓 news.ycombinator.com/news 前 200 条，写入
recommend_contents，按 URL 去重（同一 HN item 已入库则跳过）。

采集器本身不依赖 sync_type：每次触发都重新扫描当前前 200 条，
由 DB 的 URL 去重决定哪些是新内容。
"""

import json
import logging
from datetime import datetime, timezone
from typing import Optional

from sqlalchemy.exc import IntegrityError

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus
from core.recommend.models import RecommendContent, RecommendSource
from core.recommend.engine import RecommenderEngine, calculate_content_status
from core.database import DB
from .adapter import HackerNewsAdapter

logger = logging.getLogger(__name__)

SOURCE_TYPE = "hackernews"
SOURCE_NAME = "Hacker News"
SOURCE_URL = "https://news.ycombinator.com/news"
MAX_ITEMS = 200


def _parse_timestamp(value: str) -> Optional[datetime]:
    text = str(value or "").strip()
    if not text:
        return None
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt


class _TempContent:
    """推荐引擎用的临时内容对象。"""

    def __init__(self, item: dict):
        self.id = 0
        self.title = item.get("title", "")
        self.url = item.get("url", "")
        self.description = item.get("text", "")
        self.author = item.get("author", "")
        self.published_at = _parse_timestamp(item.get("timestamp", ""))
        self.tags = None
        self.source_name = SOURCE_NAME


class HackerNewsCollector(BaseCollector):
    """Hacker News 首页前 200 条采集器。"""

    source = SOURCE_TYPE

    def __init__(self, adapter: Optional[HackerNewsAdapter] = None):
        self._adapter = adapter or HackerNewsAdapter()

    # ── BaseCollector 接口 ──

    def fetch_followings(self) -> list[dict]:
        return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        return [], SyncResult(status=CollectorStatus.NO_MORE)

    # ── 主采集流程 ──

    def sync(self, sync_type: SyncType) -> SyncResult:
        del sync_type  # 每次都是重新扫描前 200 条，靠 URL 去重
        db = DB.get_session()
        try:
            items, result = self._adapter.fetch_front_page(limit=MAX_ITEMS)
            if result.status == CollectorStatus.ERROR:
                return SyncResult(
                    status=CollectorStatus.ERROR,
                    items_fetched=0,
                    error_message=result.error_message,
                )
            if not items:
                return SyncResult(status=CollectorStatus.NO_MORE, items_fetched=0)

            source_id = self._ensure_source(db)
            if not source_id:
                return SyncResult(
                    status=CollectorStatus.ERROR,
                    items_fetched=0,
                    error_message="Hacker News RecommendSource 创建失败",
                )

            new_count = 0
            last_error: Optional[str] = None
            for item in items:
                saved, err = self._save_item(db, source_id, item)
                if saved:
                    new_count += 1
                if err:
                    last_error = err

            return SyncResult(
                status=CollectorStatus.SUCCESS,
                items_fetched=new_count,
                items_total=len(items),
                cursor="",
                error_message=last_error,
            )
        except Exception as exc:
            logger.exception("Hacker News 采集失败")
            return SyncResult(
                status=CollectorStatus.ERROR,
                error_message=str(exc)[:500],
            )
        finally:
            db.close()

    @staticmethod
    def _ensure_source(db) -> int:
        source = db.query(RecommendSource).filter(
            RecommendSource.source_type == SOURCE_TYPE
        ).first()
        if source:
            return source.id

        source = RecommendSource(
            name=SOURCE_NAME,
            source_type=SOURCE_TYPE,
            url=SOURCE_URL,
            enabled=True,
            fetch_interval=24.0,
        )
        db.add(source)
        try:
            db.commit()
            return source.id
        except IntegrityError:
            db.rollback()
            source = db.query(RecommendSource).filter(
                RecommendSource.source_type == SOURCE_TYPE
            ).first()
            return source.id if source else 0

    @staticmethod
    def _save_item(db, source_id: int, item: dict) -> tuple[bool, Optional[str]]:
        title = str(item.get("title") or "").strip()
        url = str(item.get("url") or "").strip()
        if not title or not url:
            return False, None

        exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == url)
            .exists()
        ).scalar()
        if exists:
            return False, None

        temp = _TempContent(item)
        engine = RecommenderEngine()
        scored = engine.calculate_score(temp, {})
        status = calculate_content_status(scored.score)

        content = RecommendContent(
            source_id=source_id,
            source_type=SOURCE_TYPE,
            source_name=SOURCE_NAME,
            title=title[:500],
            url=url,
            description=item.get("text") or item.get("article_url") or None,
            author=(item.get("author") or None),
            published_at=_parse_timestamp(item.get("timestamp", "")),
            tags=json.dumps(["hackernews", "front_page"]),
            freshness_score=scored.freshness,
            recommendation_score=scored.score,
            status=status,
        )
        db.add(content)
        try:
            db.commit()
            return True, None
        except IntegrityError:
            db.rollback()
            return False, None
        except Exception as exc:
            db.rollback()
            logger.error("Hacker News 入库失败 %s: %s", url, exc)
            return False, str(exc)
