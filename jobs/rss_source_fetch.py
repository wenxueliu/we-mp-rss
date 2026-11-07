"""
外部 RSS 订阅源定时抓取任务
定期检查所有启用的外部 RSS 源，根据 fetch_interval（分钟）决定是否需要抓取。
抓取到的条目写入 Article 主表（mp_id 指向对应的 Feed 行），
因此自动出现在文章列表和 /rss、/feed/{id}.xml 输出中。
"""
import calendar
import hashlib
import re
import time
from datetime import datetime

import feedparser

import core.db as db
from core.db import DB
from core.log import logger
from core.models.base import DATA_STATUS
from core.models.article import Article
from core.models.feed import Feed
from core.models.rss_source import RssSource


def _extract_image(entry) -> str:
    """优先取 media 缩略图 / enclosure 图片，其次取正文第一张图"""
    if hasattr(entry, "media_thumbnail") and entry.media_thumbnail:
        return entry.media_thumbnail[0].get("url", "") or ""
    if hasattr(entry, "media_content"):
        for media in entry.media_content:
            if media.get("url"):
                return media["url"]
    if hasattr(entry, "enclosures"):
        for enclosure in entry.enclosures:
            if enclosure.get("type", "").startswith("image/"):
                return enclosure.get("href", "")
    html = ""
    if entry.get("content"):
        html = entry.content[0].get("value", "") or ""
    if not html:
        html = entry.get("summary", "") or ""
    match = re.search(r'<img[^>]+src=["\']([^"\']+)["\']', html)
    return match.group(1) if match else ""


def _entry_to_article(source: RssSource, entry) -> dict | None:
    """将 feed entry 转为 Article 写库字段，缺标题或链接的条目跳过"""
    link = (entry.get("link") or "").strip()
    title = (entry.get("title") or "").strip()
    if not link or not title:
        return None

    # 正文：content:encoded 优先，其次 summary（仅存 feed 自带内容，不抓原文）
    content = ""
    if entry.get("content"):
        content = entry.content[0].get("value", "") or ""
    if not content:
        content = entry.get("summary", "") or ""

    description = re.sub(r"<[^>]+>", " ", content)
    description = re.sub(r"\s+", " ", description).strip()[:200]

    publish_time = 0
    for key in ("published_parsed", "updated_parsed"):
        struct = entry.get(key)
        if struct:
            publish_time = int(calendar.timegm(struct))
            break
    if not publish_time:
        publish_time = int(time.time())

    return {
        "id": hashlib.md5(link.encode("utf-8")).hexdigest(),
        "mp_id": source.id,
        "title": title,
        "url": link,
        "pic_url": _extract_image(entry),
        "description": description,
        "content": content,
        "content_html": content,
        "publish_time": publish_time,
        "create_time": publish_time,
        "updated_at": publish_time,
        "status": DATA_STATUS.ACTIVE,
    }


def _upsert_feed(session, source: RssSource, parsed) -> None:
    """同步 Feed 行（公众号列表/RSS列表的订阅源载体）"""
    info = parsed.feed
    feed = session.query(Feed).filter(Feed.id == source.id).first()
    if feed is None:
        feed = Feed(
            id=source.id,
            created_at=datetime.now(),
            status=DATA_STATUS.ACTIVE,
        )
        session.add(feed)
    feed.mp_name = source.name or info.get("title") or source.url
    feed.mp_intro = info.get("subtitle") or f"外部RSS订阅源：{source.url}"
    image = info.get("image")
    if isinstance(image, dict):
        image = image.get("href") or image.get("url") or ""
    feed.mp_cover = image or ""
    feed.sync_time = int(time.time())
    feed.update_time = int(time.time())


def fetch_rss_source(source_id: str):
    """抓取单个外部 RSS 源，返回 (新增条数, 错误信息或None)"""
    session = DB.get_session()
    try:
        source = session.query(RssSource).filter(RssSource.id == source_id).first()
        if not source or not source.enabled:
            return 0, None

        url = source.url
        try:
            parsed = feedparser.parse(url)
            if parsed.bozo and not parsed.entries:
                raise Exception(f"RSS 解析失败: {parsed.bozo_exception}")
        except Exception as e:
            error = f"抓取失败: {e}"
            logger.error(f"[外部RSS] {source.name or url} {error}")
            source.last_fetched_at = datetime.now()
            source.last_error = error
            session.commit()
            return 0, error

        _upsert_feed(session, source, parsed)
        session.commit()

        new_count = 0
        for entry in parsed.entries:
            article_data = _entry_to_article(source, entry)
            if article_data is None:
                continue
            # DB.add_article 内部按 url/id 去重，命中已有记录返回 False
            if DB.add_article(article_data):
                new_count += 1

        source.last_fetched_at = datetime.now()
        source.last_error = None
        session.commit()
        logger.info(f"[外部RSS] {source.name or url} 抓取完成，新增 {new_count} 条")
        return new_count, None
    except Exception as e:
        try:
            session.rollback()
        except Exception:
            pass
        logger.error(f"[外部RSS] 抓取异常: {e}")
        return 0, str(e)
    finally:
        session.close()


def check_and_fetch_rss_sources():
    """检查所有启用的外部 RSS 源，到期的执行抓取（由定时任务每10分钟调用）"""
    session = DB.get_session()
    due_ids = []
    try:
        now = datetime.now()
        sources = session.query(RssSource).filter(RssSource.enabled == True).all()  # noqa: E712
        for source in sources:
            interval_minutes = source.fetch_interval or 360
            if source.last_fetched_at is None or \
                    (now - source.last_fetched_at).total_seconds() >= interval_minutes * 60:
                due_ids.append(source.id)
    finally:
        session.close()

    for source_id in due_ids:
        count, error = fetch_rss_source(source_id)
        if error:
            print(f"[外部RSS] 源 {source_id} 抓取失败: {error}")
