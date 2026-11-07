"""
内容源定时抓取任务
定期检查所有启用的内容源，根据 fetch_interval 决定是否需要抓取
"""
from datetime import datetime
from core.recommend.models import RecommendSource, RecommendContent
from core.recommend.collectors import RSSCollector, WechatCollector
from core.recommend.engine import RecommenderEngine, calculate_content_status
from core.db import DB
from core.log import logger
import json


def fetch_recommend_source(source_id: int):
    """抓取单个内容源"""
    session = DB.get_session()
    try:
        source = session.query(RecommendSource).filter(RecommendSource.id == source_id).first()
        if not source or not source.enabled:
            return 0

        # 根据类型选择采集器
        if source.source_type == "rss":
            collector = RSSCollector()
        elif source.source_type == "wechat":
            collector = WechatCollector()
        else:
            logger.warning(f"Unsupported source type: {source.source_type}")
            return 0

        # 同步执行采集
        import asyncio
        items = asyncio.run(collector.fetch(source.url))
        engine = RecommenderEngine()

        new_count = 0
        for item in items:
            existing = session.query(RecommendContent).filter(
                RecommendContent.url == item.url
            ).first()
            if existing:
                continue

            class TempContent:
                def __init__(self, item):
                    self.id = 0
                    self.title = item.title
                    self.url = item.url
                    self.description = item.description
                    self.author = item.author
                    self.published_at = item.published_at
                    self.thumbnail = item.thumbnail
                    self.tags = json.dumps(item.tags) if item.tags else None
                    self.source_name = source.name

            temp = TempContent(item)
            result = engine.calculate_score(temp, {})
            status = calculate_content_status(result.score)

            content = RecommendContent(
                source_id=source.id,
                source_type=source.source_type,
                source_name=source.name,
                title=item.title,
                url=item.url,
                description=item.description,
                author=item.author,
                published_at=item.published_at,
                thumbnail=item.thumbnail,
                tags=json.dumps(item.tags) if item.tags else None,
                status=status,
            )
            session.add(content)
            new_count += 1

        source.last_fetched_at = datetime.utcnow()
        session.commit()
        logger.info(f"Source {source.name} fetched, {new_count} new items")
        return new_count
    except Exception as e:
        logger.error(f"Fetch source {source_id} failed: {e}")
        session.rollback()
        return 0
    finally:
        session.close()


def check_and_fetch_sources():
    """
    检查所有内容源，根据 fetch_interval 决定是否需要抓取
    这个函数会被定时调度器定期调用
    """
    # 先用短事务读取纯数据（id/name/last_fetched_at/fetch_interval），
    # 避免循环中途调用 fetch_recommend_source（自开自闭 session）后，
    # 剩余 ORM 对象因旧 session 关闭变成 detached 报错
    session = DB.get_session()
    try:
        rows = session.query(
            RecommendSource.id,
            RecommendSource.name,
            RecommendSource.last_fetched_at,
            RecommendSource.fetch_interval,
        ).filter(RecommendSource.enabled == True).all()
    except Exception as e:
        logger.error(f"Check and fetch sources failed: {e}")
        return
    finally:
        session.close()

    now = datetime.utcnow()
    for source_id, name, last_fetched_at, fetch_interval in rows:
        # 如果从未抓取过，立即抓取
        if last_fetched_at is None:
            logger.info(f"Source {name} never fetched, fetching now...")
            fetch_recommend_source(source_id)
            continue

        # 计算距离上次抓取的小时数
        elapsed_hours = (now - last_fetched_at).total_seconds() / 3600

        # 如果超过抓取间隔，执行抓取
        if elapsed_hours >= fetch_interval:
            logger.info(f"Source {name} elapsed {elapsed_hours:.1f}h >= {fetch_interval}h, fetching...")
            fetch_recommend_source(source_id)
        else:
            logger.debug(f"Source {name} elapsed {elapsed_hours:.1f}h < {fetch_interval}h, skip")
