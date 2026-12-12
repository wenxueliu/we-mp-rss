"""用户交互写入与预测快照

交互表是 JEV 校准唯一的标签来源，这里统一三件事：

1. ``weight`` 表示动作置信度（方向由 ``action`` 决定），不同动作不再同权；
2. ``extra_data`` 保存交互发生时的 JEV 预测快照，重打分覆盖
   ``recommend_contents`` 之后仍能回溯"用户当时看到的分数"；
3. 追加历史而不是覆盖：同一内容可以先跳过再喜欢，
   画像（taste）与校准（calibration）都按时间取最新动作。
"""
import json
from datetime import datetime
from typing import Any, Dict, Optional

from sqlalchemy.orm import Session

from core.recommend.models import RecommendContent, RecommendInteraction

# 动作置信度：只表示强度，不表示方向
ACTION_WEIGHTS: Dict[str, float] = {
    "like": 1.0,
    "save": 1.2,
    "view": 0.5,
    "skip": 0.2,
    "dislike": 1.0,
}

# 动作 → 校准标签；None 表示弱信号，不进主校准集
ACTION_LABELS: Dict[str, Optional[int]] = {
    "like": 1,
    "save": 1,
    "dislike": 0,
    "skip": None,
    "view": None,
}

# 动作 → 内容状态；未列出的动作不改 status
ACTION_STATUS: Dict[str, str] = {
    "like": "accepted",
    "save": "accepted",
    "dislike": "rejected",
}

# 会把内容从推荐列表移除的动作；view / save 保留卡片
HIDING_ACTIONS = frozenset({"like", "dislike", "skip"})

# 动作 → 偏好更新语义；view 不更新主题权重
PREFERENCE_ACTIONS: Dict[str, str] = {
    "like": "like",
    "save": "like",
    "dislike": "dislike",
    "skip": "skip",
}

VALID_ACTIONS = tuple(ACTION_WEIGHTS)


def build_snapshot(content: RecommendContent, rank: Optional[int] = None) -> str:
    """交互发生时的预测快照，存进 extra_data"""
    payload = {
        "jev_like_prob": content.jev_like_prob,
        "jev_decision": content.jev_decision,
        "jev_scored_at": (
            content.jev_scored_at.isoformat() if content.jev_scored_at else None
        ),
        "jev_profile_version": content.jev_profile_version,
        "content_status": content.status,
        "recommendation_score": content.recommendation_score,
        "source_name": content.source_name,
        "rank": rank,
        "scored": content.jev_like_prob is not None,
    }
    return json.dumps(payload, ensure_ascii=False)


def parse_snapshot(raw: Optional[str]) -> Dict[str, Any]:
    """兼容历史空值/坏数据"""
    if not raw:
        return {}
    try:
        data = json.loads(raw)
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def record_interaction(
    session: Session,
    content: RecommendContent,
    action: str,
    user_id: str = "default",
    rank: Optional[int] = None,
) -> RecommendInteraction:
    """写入一次交互并同步内容状态

    同一动作重复触发只刷新时间戳，换动作则追加一条历史。
    """
    if action not in ACTION_WEIGHTS:
        raise ValueError(f"非法动作: {action}")

    now = datetime.utcnow()
    snapshot = build_snapshot(content, rank=rank)
    weight = ACTION_WEIGHTS[action]

    latest = (
        session.query(RecommendInteraction)
        .filter(
            RecommendInteraction.user_id == user_id,
            RecommendInteraction.content_id == content.id,
        )
        .order_by(RecommendInteraction.id.desc())
        .first()
    )

    if latest is not None and latest.action == action:
        latest.weight = weight
        latest.extra_data = snapshot
        latest.created_at = now
        interaction = latest
    else:
        interaction = RecommendInteraction(
            user_id=user_id,
            content_id=content.id,
            action=action,
            weight=weight,
            extra_data=snapshot,
            created_at=now,
        )
        session.add(interaction)

    new_status = ACTION_STATUS.get(action)
    if new_status:
        content.status = new_status
    if action in HIDING_ACTIONS:
        content.is_processed = True

    return interaction
