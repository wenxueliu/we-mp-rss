"""JEV 兴趣打分

流程：兴趣画像（state）→ 批量 noul 问题（每篇一个）→ 回写 recommend_contents。
只使用标题级信息，不读取正文；列表接口只展示预测标签，不参与过滤。
"""
import json
import threading
from datetime import datetime
from typing import Any, Dict, List, Optional

from core.config import cfg
from core.db import DB
from core.log import logger
from core.recommend.jev_client import JevClient, JevError
from core.recommend.models import RecommendContent
from core.recommend.taste import TasteProfileBuilder, parse_tags

# 同一进程内只允许一个打分任务，避免定时任务与手动触发重复计费
_score_lock = threading.Lock()


def decide(prob: float, like_threshold: float, dislike_threshold: float) -> str:
    """按概率映射预测结论"""
    if prob >= like_threshold:
        return "like"
    if prob <= dislike_threshold:
        return "dislike"
    return "neutral"


def _build_questions(contents: List[RecommendContent]) -> Dict[str, Dict[str, Any]]:
    questions: Dict[str, Dict[str, Any]] = {}
    for content in contents:
        tags = parse_tags(content.tags)
        questions[f"like_{content.id}"] = {
            "type": "noul",
            "instructions": (
                "判断用户是否会喜欢这篇文章。"
                f"\n标题：{(content.title or '')[:200]}"
                f"\n来源：{content.source_name or '未知'}"
                f"\n标签：{', '.join(tags[:10]) if tags else '无'}"
            ),
            "criteria": {
                "true": "用户会喜欢这篇文章（点赞或收藏）",
                "false": "用户不会喜欢这篇文章（点了不感兴趣）",
            },
        }
    return questions


def score_pending_contents(
    limit: Optional[int] = None,
    force: bool = False,
    user_id: str = "default",
) -> Dict[str, Any]:
    """批量打分待处理内容；返回统计信息"""
    if not cfg.get("recommend.jev.enabled", False):
        return {"skipped": "disabled"}

    if not _score_lock.acquire(blocking=False):
        logger.warning("JEV 打分任务正在运行，跳过本次触发")
        return {"skipped": "busy"}

    session = None
    try:
        session = DB.get_session()
        client = JevClient()
        if not client.configured:
            return {"skipped": "not_configured"}

        builder = TasteProfileBuilder()
        profile = builder.get_or_build(session, user_id=user_id)
        if not profile:
            return {"skipped": "insufficient_history"}

        version = profile.get("version", "")
        state = json.dumps(profile, ensure_ascii=False)

        query = session.query(RecommendContent).filter(
            RecommendContent.is_processed == False  # noqa: E712
        )
        if not force:
            query = query.filter(
                (RecommendContent.jev_scored_at.is_(None))
                | (RecommendContent.jev_profile_version != version)
            )

        max_count = int(limit or cfg.get("recommend.jev.score_limit", 200))
        contents = (
            query.order_by(RecommendContent.created_at.desc()).limit(max_count).all()
        )
        if not contents:
            return {"scored": 0, "skipped": "nothing_pending"}

        batch_size = int(cfg.get("recommend.jev.batch_size", 20))
        like_threshold = float(cfg.get("recommend.jev.like_threshold", 0.65))
        dislike_threshold = float(cfg.get("recommend.jev.dislike_threshold", 0.35))

        scored = 0
        failed_batches = 0
        total_input_tokens = 0

        for start in range(0, len(contents), batch_size):
            batch = contents[start : start + batch_size]
            questions = _build_questions(batch)
            try:
                data = client.judge(state, questions)
            except JevError as e:
                failed_batches += 1
                logger.error(f"JEV 打分失败（batch {start}）: {e}")
                # 连续失败时提前结束，避免拖慢任务
                if failed_batches >= 2:
                    break
                continue

            answers = data.get("answers") or {}
            usage = data.get("usage") or {}
            total_input_tokens += int(usage.get("input_tokens", 0) or 0)

            now = datetime.utcnow()
            for content in batch:
                answer = answers.get(f"like_{content.id}") or {}
                prob = answer.get("noul")
                if not isinstance(prob, (int, float)):
                    continue
                prob = max(0.0, min(1.0, float(prob)))
                content.jev_like_prob = round(prob, 4)
                content.jev_decision = decide(
                    prob, like_threshold, dislike_threshold
                )
                content.jev_scored_at = now
                content.jev_profile_version = version
                scored += 1
            session.commit()

        logger.info(
            f"JEV 打分完成: scored={scored} batches={failed_batches} "
            f"input_tokens={total_input_tokens} profile={version}"
        )
        return {
            "scored": scored,
            "candidates": len(contents),
            "input_tokens": total_input_tokens,
            "profile_version": version,
        }
    finally:
        if session is not None:
            session.close()
        _score_lock.release()
