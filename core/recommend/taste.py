"""兴趣画像提炼

从用户点赞/点踩历史中提炼标题级画像，作为 JEV 的 state 上下文。
只使用标题、来源、标签等列表元信息，不读取文章正文。
画像构建属于低频操作：按 interaction 版本 + TTL 双重判断是否重建。
"""
import json
from collections import Counter
from datetime import datetime, timedelta
from typing import Any, Dict, List, Optional

from sqlalchemy import func
from sqlalchemy.orm import Session

from core.config import cfg
from core.log import logger
from core.recommend.models import (
    RecommendContent,
    RecommendInteraction,
    RecommendTasteProfile,
)


class TasteProfileBuilder:
    """构建并缓存用户兴趣画像"""

    def __init__(self):
        self.ttl_hours = int(cfg.get("recommend.jev.profile_ttl_hours", 24))
        self.max_interactions = int(cfg.get("recommend.jev.max_interactions", 300))
        self.max_exemplars = int(cfg.get("recommend.jev.max_exemplars", 15))
        self.min_history = int(cfg.get("recommend.jev.min_history", 5))

    def get_or_build(
        self, session: Session, user_id: str = "default", force: bool = False
    ) -> Optional[Dict[str, Any]]:
        """返回画像；历史不足时返回 None"""
        version = self._version(session, user_id)
        row = (
            session.query(RecommendTasteProfile)
            .filter(RecommendTasteProfile.user_id == user_id)
            .first()
        )

        if row and not force and row.version == version and self._is_fresh(row):
            try:
                return json.loads(row.profile_json)
            except (TypeError, ValueError):
                logger.warning("兴趣画像缓存损坏，重新构建")

        profile = self._build(session, user_id, version)
        if profile is None:
            return None

        payload = json.dumps(profile, ensure_ascii=False)
        if row is None:
            row = RecommendTasteProfile(
                user_id=user_id,
                version=version,
                profile_json=payload,
                built_at=datetime.utcnow(),
            )
            session.add(row)
        else:
            row.version = version
            row.profile_json = payload
            row.built_at = datetime.utcnow()
        session.commit()
        logger.info(
            f"兴趣画像已构建: user={user_id} like={profile['stats']['like']} "
            f"dislike={profile['stats']['dislike']} version={version}"
        )
        return profile

    def _version(self, session: Session, user_id: str) -> str:
        max_id = (
            session.query(func.max(RecommendInteraction.id))
            .filter(RecommendInteraction.user_id == user_id)
            .scalar()
        )
        count = (
            session.query(func.count(RecommendInteraction.id))
            .filter(RecommendInteraction.user_id == user_id)
            .scalar()
        )
        return f"i{max_id or 0}-{count or 0}"

    def _is_fresh(self, row: RecommendTasteProfile) -> bool:
        if not row.built_at:
            return False
        return datetime.utcnow() - row.built_at < timedelta(hours=self.ttl_hours)

    def _build(
        self, session: Session, user_id: str, version: str
    ) -> Optional[Dict[str, Any]]:
        rows = (
            session.query(RecommendInteraction, RecommendContent)
            .join(
                RecommendContent,
                RecommendInteraction.content_id == RecommendContent.id,
            )
            .filter(
                RecommendInteraction.user_id == user_id,
                RecommendInteraction.action.in_(("like", "dislike")),
            )
            .order_by(RecommendInteraction.created_at.desc())
            .limit(self.max_interactions)
            .all()
        )

        liked: List[RecommendContent] = []
        disliked: List[RecommendContent] = []
        seen_urls = set()
        for interaction, content in rows:
            if not content or not content.url or content.url in seen_urls:
                continue
            seen_urls.add(content.url)
            if interaction.action == "like":
                liked.append(content)
            else:
                disliked.append(content)

        total = len(liked) + len(disliked)
        if total < self.min_history:
            logger.info(
                f"交互历史不足（{total}/{self.min_history}），暂不生成兴趣画像"
            )
            return None

        return {
            "version": version,
            "stats": {
                "like": len(liked),
                "dislike": len(disliked),
                "like_ratio": round(len(liked) / total, 2),
            },
            "liked": self._summarize(liked),
            "disliked": self._summarize(disliked),
        }

    def _summarize(self, contents: List[RecommendContent]) -> Dict[str, Any]:
        tag_counter: Counter = Counter()
        source_counter: Counter = Counter()
        for content in contents:
            tag_counter.update(_clean_tags(content.tags))
            if content.source_name:
                source_counter.update([content.source_name])

        examples = []
        seen_titles = set()
        for content in contents:
            title = _clean_title(content.title)
            if not title:
                continue
            key = title.casefold()
            if key in seen_titles:
                continue
            seen_titles.add(key)
            examples.append(
                {
                    "title": title,
                    "source": content.source_name or "",
                    "tags": _clean_tags(content.tags)[:6],
                }
            )
            if len(examples) >= self.max_exemplars:
                break

        return {
            "top_tags": dict(tag_counter.most_common(15)),
            "top_sources": dict(source_counter.most_common(10)),
            "examples": examples,
        }


def parse_tags(raw: Any) -> List[str]:
    """tags 字段兼容 JSON 字符串 / 列表"""
    if not raw:
        return []
    if isinstance(raw, str):
        try:
            raw = json.loads(raw)
        except (TypeError, ValueError):
            return []
    if not isinstance(raw, list):
        return []
    return [str(tag) for tag in raw if tag]


# 平台采集器写入的统计/目录类标签，不代表内容主题
NOISE_TAGS = {
    "likes", "retweets", "replies", "views", "bookmarks", "quotes",
    "bilibili", "zhihu", "favorite", "video", "recommend", "default",
    "默认收藏夹",
}


def _clean_tags(raw: Any) -> List[str]:
    """过滤平台噪声标签并去重"""
    tags: List[str] = []
    for tag in parse_tags(raw):
        tag = tag.strip()
        if not tag or tag.casefold() in NOISE_TAGS:
            continue
        if tag not in tags:
            tags.append(tag)
    return tags


def _clean_title(raw: Any) -> str:
    """标题归一化：取首个非空行，压缩空白，限制长度"""
    if not raw:
        return ""
    lines = [line.strip() for line in str(raw).splitlines() if line.strip()]
    if not lines:
        return ""
    title = " ".join(lines[0].split())
    return title[:100]
