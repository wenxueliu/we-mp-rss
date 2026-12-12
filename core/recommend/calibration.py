"""JEV 预测校准

样本 = 用户对已打分的推荐内容的最终动作：like / save → 1，dislike → 0。
skip / view 只作为弱信号单独统计，不参与主指标 —— 跳过常常只是"没看"，
把它当成"不喜欢"会让 JEV 学到偏差。

指标：

- Brier：概率误差平方均值，越低越好；
- AUC：排序区分度，0.5 表示和随机没区别；
- ECE：分桶校准误差，衡量"说 70% 喜欢时实际是否约 70%"；
- 阈值扫描：当前 ``like_threshold`` 附近的 precision / recall。

只做统计，不改写任何数据。
"""
import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Sequence

from sqlalchemy.orm import Session

from core.config import cfg
from core.recommend.interactions import ACTION_LABELS, parse_snapshot
from core.recommend.models import RecommendContent, RecommendInteraction

DEFAULT_BINS = 10
DEFAULT_THRESHOLDS = tuple(round(0.30 + 0.05 * i, 2) for i in range(12))  # 0.30 ~ 0.85
MIN_SAMPLES = 100


def load_latest_pairs(
    session: Session,
    user_id: Optional[str] = None,
    since: Optional[datetime] = None,
) -> List[Dict[str, Any]]:
    """取每个 (user_id, content_id) 的交互，优先带标签的最近一次

    "喜欢后再点开原文"会再写一条 view；校准要保留那条 like，不能当成弱信号丢掉。
    """
    query = session.query(RecommendInteraction, RecommendContent).join(
        RecommendContent, RecommendInteraction.content_id == RecommendContent.id
    )
    if user_id:
        query = query.filter(RecommendInteraction.user_id == user_id)
    if since:
        query = query.filter(RecommendInteraction.created_at >= since)

    rows = query.order_by(
        RecommendInteraction.created_at.asc(), RecommendInteraction.id.asc()
    ).all()

    entries: Dict[Any, Dict[str, Any]] = {}
    for interaction, content in rows:
        key = (interaction.user_id, interaction.content_id)
        payload = {
            "action": interaction.action,
            "weight": interaction.weight,
            "created_at": interaction.created_at,
            "snapshot": parse_snapshot(interaction.extra_data),
        }
        entry = entries.get(key)
        if entry is None:
            entry = entries[key] = {
                "content_id": interaction.content_id,
                "user_id": interaction.user_id,
                "content": content,
                "latest": payload,
                "latest_labeled": None,
            }
        entry["latest"] = payload
        if ACTION_LABELS.get(interaction.action) is not None:
            entry["latest_labeled"] = payload

    pairs = []
    for entry in entries.values():
        chosen = entry["latest_labeled"] or entry["latest"]
        pairs.append(
            {
                "content_id": entry["content_id"],
                "user_id": entry["user_id"],
                "content": entry["content"],
                "action": chosen["action"],
                "weight": chosen["weight"],
                "created_at": chosen["created_at"],
                "snapshot": chosen["snapshot"],
                "latest_action": entry["latest"]["action"],
            }
        )
    return pairs


def _prob_of(pair: Dict[str, Any]) -> Optional[float]:
    """优先用交互当时的快照，历史数据回退到内容当前分数"""
    snapshot = pair.get("snapshot") or {}
    prob = snapshot.get("jev_like_prob")
    if isinstance(prob, (int, float)):
        return max(0.0, min(1.0, float(prob)))
    content = pair.get("content")
    prob = getattr(content, "jev_like_prob", None)
    if isinstance(prob, (int, float)):
        return max(0.0, min(1.0, float(prob)))
    return None


def _predicted_at(pair: Dict[str, Any]) -> Optional[datetime]:
    """这条预测是什么时候产生的；用于排除"动作之后才打分"的事后样本"""
    snapshot = pair.get("snapshot") or {}
    raw = snapshot.get("jev_scored_at")
    if raw:
        try:
            return datetime.fromisoformat(raw)
        except (TypeError, ValueError):
            pass
    content = pair.get("content")
    return getattr(content, "jev_scored_at", None)


def brier_score(samples: Sequence[Dict[str, Any]]) -> Optional[float]:
    if not samples:
        return None
    return round(sum((s["prob"] - s["label"]) ** 2 for s in samples) / len(samples), 4)


def roc_auc(samples: Sequence[Dict[str, Any]]) -> Optional[float]:
    """秩和公式计算 AUC，同分取平均秩"""
    pos = sum(1 for s in samples if s["label"] == 1)
    neg = len(samples) - pos
    if not pos or not neg:
        return None

    ordered = sorted(samples, key=lambda s: s["prob"])
    n = len(ordered)
    ranks = [0.0] * n
    i = 0
    while i < n:
        j = i
        while j + 1 < n and ordered[j + 1]["prob"] == ordered[i]["prob"]:
            j += 1
        average_rank = (i + j) / 2.0 + 1  # 1-based
        for k in range(i, j + 1):
            ranks[k] = average_rank
        i = j + 1

    rank_sum_pos = sum(ranks[k] for k, s in enumerate(ordered) if s["label"] == 1)
    auc = (rank_sum_pos - pos * (pos + 1) / 2.0) / (pos * neg)
    return round(auc, 4)


def calibration_buckets(
    samples: Sequence[Dict[str, Any]], bins: int = DEFAULT_BINS
) -> List[Dict[str, Any]]:
    """按预测概率分桶，对比平均预测与实际正例率"""
    if not samples:
        return []

    edges = [(i / bins, (i + 1) / bins) for i in range(bins)]
    buckets = []
    for low, high in edges:
        members = [
            s
            for s in samples
            if low <= s["prob"] < high or (high == 1.0 and s["prob"] == 1.0)
        ]
        if not members:
            continue
        prob_mean = sum(s["prob"] for s in members) / len(members)
        positive_rate = sum(s["label"] for s in members) / len(members)
        buckets.append(
            {
                "range": f"[{low:.1f},{high:.1f})",
                "count": len(members),
                "avg_prob": round(prob_mean, 4),
                "positive_rate": round(positive_rate, 4),
                "gap": round(positive_rate - prob_mean, 4),
            }
        )
    return buckets


def expected_calibration_error(
    samples: Sequence[Dict[str, Any]], bins: int = DEFAULT_BINS
) -> Optional[float]:
    if not samples:
        return None
    total = len(samples)
    buckets = calibration_buckets(samples, bins)
    ece = sum(b["count"] / total * abs(b["positive_rate"] - b["avg_prob"]) for b in buckets)
    return round(ece, 4)


def threshold_scan(
    samples: Sequence[Dict[str, Any]],
    thresholds: Optional[Sequence[float]] = None,
) -> List[Dict[str, Any]]:
    """按阈值扫描：prob >= t 判为"喜欢"，看 precision / recall"""
    if not samples:
        return []

    thresholds = thresholds or DEFAULT_THRESHOLDS
    results = []
    for threshold in thresholds:
        tp = fp = fn = tn = 0
        for s in samples:
            predicted_positive = s["prob"] >= threshold
            if predicted_positive and s["label"] == 1:
                tp += 1
            elif predicted_positive:
                fp += 1
            elif s["label"] == 1:
                fn += 1
            else:
                tn += 1

        precision = tp / (tp + fp) if tp + fp else None
        recall = tp / (tp + fn) if tp + fn else None
        f1 = (
            2 * precision * recall / (precision + recall)
            if precision is not None and recall and precision + recall
            else None
        )
        results.append(
            {
                "threshold": round(float(threshold), 2),
                "tp": tp,
                "fp": fp,
                "fn": fn,
                "tn": tn,
                "precision": round(precision, 4) if precision is not None else None,
                "recall": round(recall, 4) if recall is not None else None,
                "f1": round(f1, 4) if f1 is not None else None,
                "predicted_positive_rate": round((tp + fp) / len(samples), 4),
            }
        )
    return results


def best_threshold(
    scan: Sequence[Dict[str, Any]], metric: str = "f1"
) -> Optional[Dict[str, Any]]:
    """按指定指标挑最优阈值；同分时取更严格（更高）的阈值"""
    candidates = [row for row in scan if row.get(metric) is not None]
    if not candidates:
        return None
    return max(candidates, key=lambda row: (row[metric], row["threshold"]))


def summarize(
    samples: Sequence[Dict[str, Any]], bins: int = DEFAULT_BINS
) -> Dict[str, Any]:
    if not samples:
        return {
            "n": 0,
            "positives": 0,
            "negatives": 0,
            "brier": None,
            "auc": None,
            "ece": None,
            "mean_prob": None,
            "positive_rate": None,
            "buckets": [],
        }

    positives = sum(1 for s in samples if s["label"] == 1)
    probs = [s["prob"] for s in samples]
    return {
        "n": len(samples),
        "positives": positives,
        "negatives": len(samples) - positives,
        "brier": brier_score(samples),
        "auc": roc_auc(samples),
        "ece": expected_calibration_error(samples, bins),
        "mean_prob": round(sum(probs) / len(probs), 4),
        "positive_rate": round(positives / len(samples), 4),
        "buckets": calibration_buckets(samples, bins),
    }


def build_report(
    session: Session,
    user_id: Optional[str] = None,
    since: Optional[datetime] = None,
    bins: int = DEFAULT_BINS,
    thresholds: Optional[Sequence[float]] = None,
) -> Dict[str, Any]:
    """汇总校准报告（含覆盖率与弱信号）"""
    pairs = load_latest_pairs(session, user_id=user_id, since=since)

    samples: List[Dict[str, Any]] = []
    weak: List[Dict[str, Any]] = []
    missing = 0
    post_hoc = 0
    from_snapshot = 0

    for pair in pairs:
        prob = _prob_of(pair)
        action = pair["action"]
        label = ACTION_LABELS.get(action)
        created_at = pair["created_at"]
        predicted_at = _predicted_at(pair)
        record = {
            "content_id": pair["content_id"],
            "user_id": pair["user_id"],
            "action": action,
            "weight": pair["weight"],
            "prob": prob,
            "label": label,
            "created_at": created_at.isoformat() if created_at else None,
            "from_snapshot": (pair.get("snapshot") or {}).get("jev_like_prob") is not None,
            "rank": (pair.get("snapshot") or {}).get("rank"),
        }
        if prob is None:
            missing += 1
            continue
        # 预测晚于用户动作 = 事后打分，不能用来校准（信息泄漏）
        if predicted_at and created_at and predicted_at > created_at:
            post_hoc += 1
            continue
        if label is None:
            weak.append(record)
        else:
            if record["from_snapshot"]:
                from_snapshot += 1
            samples.append(record)

    like_threshold = float(cfg.get("recommend.jev.like_threshold", 0.65))
    dislike_threshold = float(cfg.get("recommend.jev.dislike_threshold", 0.35))
    scan = threshold_scan(samples, thresholds)
    configured = _metrics_at(samples, like_threshold)

    by_action: Dict[str, int] = {}
    for record in samples:
        by_action[record["action"]] = by_action.get(record["action"], 0) + 1

    weak_by_action: Dict[str, int] = {}
    for record in weak:
        key = record["action"]
        weak_by_action[key] = weak_by_action.get(key, 0) + 1

    summary = summarize(samples, bins)
    report = {
        "generated_at": datetime.utcnow().isoformat(),
        "filters": {
            "user_id": user_id or "all",
            "since": since.isoformat() if since else None,
        },
        "counts": {
            "pairs": len(pairs),
            "samples": summary["n"],
            "positives": summary["positives"],
            "negatives": summary["negatives"],
            "weak": len(weak),
            "missing_score": missing,
            "post_hoc": post_hoc,
            "from_snapshot": from_snapshot,
            "fallback_current_score": summary["n"] - from_snapshot,
        },
        "coverage": (
            round((len(pairs) - missing - post_hoc) / len(pairs), 4) if pairs else 0.0
        ),
        "metrics": {k: summary[k] for k in ("brier", "auc", "ece", "mean_prob", "positive_rate")},
        "buckets": summary["buckets"],
        "thresholds": {
            "configured": {
                "like_threshold": like_threshold,
                "dislike_threshold": dislike_threshold,
                "precision": configured["precision"],
                "recall": configured["recall"],
                "f1": configured["f1"],
            },
            "scan": scan,
            "best_by_f1": best_threshold(scan, "f1"),
        },
        "by_action": by_action,
        "weak_by_action": weak_by_action,
        "warnings": [],
    }

    warnings = report["warnings"]
    if summary["n"] < MIN_SAMPLES:
        warnings.append(
            f"主校准样本只有 {summary['n']} 条（< {MIN_SAMPLES}），"
            "指标只能看趋势，不要据此调整阈值"
        )
    if summary["n"] and (not summary["positives"] or not summary["negatives"]):
        warnings.append("样本只有单一类别，AUC / 阈值扫描无参考价值")
    if pairs and report["coverage"] < 0.5:
        warnings.append(
            f"只有 {report['coverage']:.0%} 的交互带 JEV 预测，"
            "建议在抓取入库时打分（让展示过的内容先有预测）"
        )
    if missing:
        warnings.append(f"{missing} 条交互发生在打分之前，没有可用的 JEV 预测")
    if post_hoc:
        warnings.append(
            f"{post_hoc} 条交互的预测晚于用户动作（事后重打分），已排除以免泄漏"
        )
    if from_snapshot < summary["n"]:
        warnings.append(
            f"{summary['n'] - from_snapshot} 条样本回退用了内容当前分数（无交互快照）"
        )

    return report


def _metrics_at(samples: Sequence[Dict[str, Any]], threshold: float) -> Dict[str, Any]:
    scan = threshold_scan(samples, [threshold])
    return scan[0] if scan else {"precision": None, "recall": None, "f1": None}


def dumps(report: Dict[str, Any]) -> str:
    """稳定的 JSON 输出（便于脚本消费）"""
    return json.dumps(report, ensure_ascii=False, indent=2, default=str)
