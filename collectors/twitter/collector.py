"""Twitter 采集器 — BaseCollector 实现

与 zhihu 采集器不同，Twitter timeline 是单源 feed（非分用户模式），
因此覆盖 sync() 方法实现独立的采集流程。

采集的推文同时写入 tweets 表和 recommend_contents 表，
使 Twitter 内容进入推荐系统。

断点续采：
    增量模式下从 collector_sync_metadata.last_cursor 续拉，
    全量模式从空 cursor 拉。翻页由 collector 在此处控制，
    adapter 只负责单页抓取。
"""

import json
import logging
from datetime import datetime
from typing import Optional

from sqlalchemy.exc import IntegrityError

from collectors.framework.base import BaseCollector, SyncResult
from collectors.framework.enums import SyncType, CollectorStatus
from collectors.framework.metadata import CollectorMetadataRepo
from core.models.tweet import Tweet
from core.database import DB
from core.recommend.models import RecommendSource, RecommendContent
from core.recommend.engine import RecommenderEngine, calculate_content_status
from .adapter import TwitterAdapter

logger = logging.getLogger(__name__)


class TwitterCollector(BaseCollector):
    """Twitter 数据采集器

    采集用户首页时间线（Home Timeline）。与框架其他采集器不同，
    Twitter 是单源 feed，不涉及"关注用户→逐用户文章"模式。

    采集流程:
        1. 确定 limit（增量50 / 全量1000）
        2. 循环调用 adapter.fetch_timeline() 获取推文
        3. 逐条写入 tweets 表，URL 去重
        4. 增量遇重复停止，全量遇重复跳过继续
    """

    source = "twitter"

    def __init__(self, adapter: Optional[TwitterAdapter] = None):
        self._adapter = adapter or TwitterAdapter()

    # ── BaseCollector 接口实现 ──

    def fetch_followings(self) -> list[dict]:
        """Twitter 无多用户概念，返回空列表"""
        return []

    def fetch_articles(
        self,
        user_id: str,
        cursor: Optional[str] = None,
        limit: int = 20,
    ) -> tuple[list[dict], SyncResult]:
        """Twitter 不按用户获取文章，返回空"""
        return [], SyncResult(status=CollectorStatus.NO_MORE)

    # ── 主采集逻辑 ──

    def sync(self, sync_type: SyncType) -> SyncResult:
        """采集入口：单源 feed 采集流程

        翻页由本方法控制。增量模式下，先从
        collector_sync_metadata.last_cursor 续拉；
        全量模式从首页开始。

        Args:
            sync_type: FULL（全量/每天/最多1000条）
                       或 INCREMENTAL（增量/每2h/最多50条）

        Returns:
            SyncResult: 采集结果（含最终 cursor，由 poller 写入 metadata）
        """
        limit = 50 if sync_type == SyncType.INCREMENTAL else 1000
        page_size = 20

        # 增量模式：断点续采；全量模式：从头开始
        db = DB.get_session()
        try:
            if sync_type == SyncType.INCREMENTAL:
                repo = CollectorMetadataRepo(db)
                resume_cursor = repo.get_last_cursor(self.source, sync_type)
                if resume_cursor:
                    logger.info(
                        "增量模式：从上次 cursor '%s...' 续拉",
                        resume_cursor[:30],
                    )
                cursor = resume_cursor or ""
            else:
                cursor = ""

            total_fetched = 0
            new_count = 0
            last_status = CollectorStatus.SUCCESS
            last_error: Optional[str] = None

            while total_fetched < limit:
                page_limit = min(page_size, limit - total_fetched)

                try:
                    tweets, result = self._adapter.fetch_timeline_page(
                        limit=page_limit,
                        cursor=cursor,
                    )
                except Exception as e:
                    logger.error("Failed to fetch timeline: %s", e)
                    return SyncResult(
                        status=CollectorStatus.ERROR,
                        items_fetched=new_count,
                        cursor=cursor,
                        error_message=str(e),
                    )

                if result.status == CollectorStatus.ERROR:
                    return SyncResult(
                        status=CollectorStatus.ERROR,
                        items_fetched=new_count,
                        cursor=cursor,
                        error_message=result.error_message,
                    )

                if not tweets:
                    last_status = CollectorStatus.NO_MORE
                    break

                # 逐条写入，应用层去重检查
                # 增量遇重复 → 停止，但用 result.cursor 推进（避免死循环在同页）
                for tweet_data in tweets:
                    saved, status, err_msg = self._save_tweet(
                        db, tweet_data, sync_type,
                    )
                    if saved:
                        new_count += 1
                        self._save_to_recommend(db, tweet_data)
                    if err_msg:
                        last_error = err_msg
                    if (status == CollectorStatus.DUPLICATE
                            and sync_type == SyncType.INCREMENTAL):
                        # 用本页返回的新 cursor 推进（已写过的就别再拉了）
                        return SyncResult(
                            status=CollectorStatus.DUPLICATE,
                            items_fetched=new_count,
                            cursor=result.cursor or cursor,
                            error_message=last_error,
                        )

                total_fetched += len(tweets)
                cursor = result.cursor or ""

                if not cursor:
                    last_status = CollectorStatus.NO_MORE
                    break

            return SyncResult(
                status=last_status,
                items_fetched=new_count,
                cursor=cursor,
                error_message=last_error,
            )
        finally:
            db.close()

    @staticmethod
    def _save_tweet(
        db,
        tweet_data: dict,
        sync_type: SyncType,
    ) -> tuple[bool, CollectorStatus, Optional[str]]:
        """写入单条推文，应用层 + DB 层双重去重

        Args:
            db: SQLAlchemy session
            tweet_data: 推文字典，包含 id, author, name, text, url 等字段
            sync_type: 采集类型（影响去重行为）

        Returns:
            (saved, status, error_message):
            - saved: True=成功写入, False=跳过
            - status: SUCCESS / DUPLICATE
            - error_message: 错误信息（如有）
        """
        tweet_url = (tweet_data.get("url") or "").strip()
        if not tweet_url:
            return False, CollectorStatus.SUCCESS, None

        tweet_id = str(tweet_data.get("id", ""))
        if not tweet_id:
            return False, CollectorStatus.SUCCESS, "tweet missing id"

        # 应用层查重
        exists = db.query(
            db.query(Tweet).filter(Tweet.url == tweet_url).exists()
        ).scalar()

        if exists:
            if sync_type == SyncType.INCREMENTAL:
                return False, CollectorStatus.DUPLICATE, None
            return False, CollectorStatus.SUCCESS, None  # 全量跳过继续

        # 写入新推文
        record = Tweet(
            tweet_id=tweet_id,
            author=str(tweet_data.get("author", "")),
            name=str(tweet_data.get("name", "")),
            text=str(tweet_data.get("text", "")),
            likes=int(tweet_data.get("likes", 0) or 0),
            retweets=int(tweet_data.get("retweets", 0) or 0),
            replies=int(tweet_data.get("replies", 0) or 0),
            views=str(tweet_data.get("views", 0) or "0"),
            tweet_timestamp=str(tweet_data.get("timestamp", "")),
            url=tweet_url,
        )
        db.add(record)

        try:
            db.commit()
            return True, CollectorStatus.SUCCESS, None
        except IntegrityError:
            db.rollback()
            # DB 级唯一约束冲突
            if sync_type == SyncType.INCREMENTAL:
                return False, CollectorStatus.DUPLICATE, None
            return False, CollectorStatus.SUCCESS, None  # 全量跳过继续
        except Exception as e:
            db.rollback()
            logger.error("DB write error for tweet %s: %s", tweet_id, e)
            return False, CollectorStatus.ERROR, str(e)

    @staticmethod
    def _ensure_twitter_source(db) -> int:
        """获取或创建 Twitter RecommendSource，返回 source_id"""
        source = db.query(RecommendSource).filter(
            RecommendSource.source_type == "twitter"
        ).first()
        if source:
            return source.id

        source = RecommendSource(
            name="Twitter",
            source_type="twitter",
            url="twitter://timeline",
            enabled=True,
            fetch_interval=24.0,
        )
        db.add(source)
        try:
            db.commit()
            return source.id
        except IntegrityError:
            db.rollback()
            # 并发创建时可能冲突，重新查询
            source = db.query(RecommendSource).filter(
                RecommendSource.source_type == "twitter"
            ).first()
            return source.id if source else 0

    @staticmethod
    def _save_to_recommend(db, tweet_data: dict) -> bool:
        """将推文写入 recommend_contents 表（URL 去重）

        Returns:
            True=成功写入, False=跳过（已存在或写入失败）
        """
        tweet_url = (tweet_data.get("url") or "").strip()
        if not tweet_url:
            return False

        # URL 去重
        exists = db.query(
            db.query(RecommendContent)
            .filter(RecommendContent.url == tweet_url)
            .exists()
        ).scalar()
        if exists:
            return False

        source_id = TwitterCollector._ensure_twitter_source(db)
        if not source_id:
            return False

        text = str(tweet_data.get("text", ""))
        author = str(tweet_data.get("author", ""))

        # 推文无标题，用 @作者: 正文前100字符 作为标题
        title = f"@{author}: {text[:100]}{'...' if len(text) > 100 else ''}"

        # 解析发布时间（Twitter 时间戳格式多样，逐格式尝试）
        published_at = None
        ts_str = str(tweet_data.get("timestamp", ""))
        if ts_str:
            for fmt in (
                "%Y-%m-%dT%H:%M:%S%z",       # ISO 8601 with tz
                "%Y-%m-%dT%H:%M:%S",          # ISO 8601 without tz
                "%a %b %d %H:%M:%S %z %Y",    # Twitter API format
                "%a %b %d %H:%M:%S %Y",       # Twitter API format (no tz)
                "%Y-%m-%d %H:%M:%S",          # Common database format
            ):
                try:
                    published_at = datetime.strptime(ts_str, fmt)
                    break
                except ValueError:
                    continue

        # 构建互动数据
        extra_info = {
            "likes": int(tweet_data.get("likes", 0) or 0),
            "retweets": int(tweet_data.get("retweets", 0) or 0),
            "replies": int(tweet_data.get("replies", 0) or 0),
            "views": str(tweet_data.get("views", "")),
        }

        # 计算推荐分数
        engine = RecommenderEngine()
        temp = _TempContent(
            title=title,
            url=tweet_url,
            description=text,
            author=author,
            published_at=published_at,
            tags=None,
            source_name="Twitter",
        )
        result = engine.calculate_score(temp, {})
        status = calculate_content_status(result.score)

        content = RecommendContent(
            source_id=source_id,
            source_type="twitter",
            source_name="Twitter",
            title=title,
            url=tweet_url,
            description=text,
            author=author,
            published_at=published_at,
            tags=json.dumps(list(extra_info.keys())),
            freshness_score=result.freshness,
            recommendation_score=result.score,
            status=status,
        )
        db.add(content)
        try:
            db.commit()
            return True
        except IntegrityError:
            db.rollback()
            return False
        except Exception as e:
            db.rollback()
            logger.error("Recommend write error for tweet %s: %s",
                         tweet_data.get("id", ""), e)
            return False


class _TempContent:
    """临时内容对象，用于推荐引擎计算分数"""
    def __init__(self, title, url, description, author, published_at,
                 tags, source_name):
        self.id = 0
        self.title = title
        self.url = url
        self.description = description
        self.author = author
        self.published_at = published_at
        self.tags = tags
        self.source_name = source_name
