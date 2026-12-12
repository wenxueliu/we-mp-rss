"""JEV 校准指标与样本装载单元测试（内存 SQLite）"""
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.recommend.calibration import (
    best_threshold,
    brier_score,
    build_report,
    calibration_buckets,
    expected_calibration_error,
    load_latest_pairs,
    roc_auc,
    summarize,
    threshold_scan,
)
from core.recommend.interactions import record_interaction
from core.recommend.models import (
    Base,
    RecommendContent,
    RecommendInteraction,
    RecommendSource,
)


def _sample(prob, label):
    return {"prob": prob, "label": label}


class TestMetrics(unittest.TestCase):
    def test_brier_scores_confidence(self):
        self.assertEqual(brier_score([_sample(0.0, 0), _sample(1.0, 1)]), 0.0)
        self.assertAlmostEqual(brier_score([_sample(0.9, 1), _sample(0.1, 0)]), 0.01)
        self.assertIsNone(brier_score([]))

    def test_auc_perfect_separation(self):
        self.assertEqual(roc_auc([_sample(0.9, 1), _sample(0.2, 0)]), 1.0)
        self.assertEqual(roc_auc([_sample(0.1, 1), _sample(0.8, 0)]), 0.0)

    def test_auc_handles_ties_and_single_class(self):
        # 同分样本按 0.5 计
        self.assertEqual(roc_auc([_sample(0.5, 1), _sample(0.5, 0)]), 0.5)
        self.assertIsNone(roc_auc([_sample(0.9, 1), _sample(0.8, 1)]))

    def test_buckets_and_ece(self):
        samples = [_sample(0.02, 0), _sample(0.03, 0), _sample(0.92, 1)]
        buckets = calibration_buckets(samples, bins=10)
        self.assertEqual(len(buckets), 2)
        self.assertEqual(buckets[0]["range"], "[0.0,0.1)")
        self.assertEqual(buckets[0]["count"], 2)
        self.assertEqual(buckets[1]["positive_rate"], 1.0)

        ece = expected_calibration_error(samples, bins=10)
        expected = (2 / 3) * 0.025 + (1 / 3) * 0.08
        self.assertAlmostEqual(ece, round(expected, 4))

    def test_threshold_scan_precision_recall(self):
        samples = [_sample(0.9, 1), _sample(0.6, 0), _sample(0.4, 1)]
        scan = {row["threshold"]: row for row in threshold_scan(samples, [0.65, 0.5])}

        high = scan[0.65]
        self.assertEqual((high["tp"], high["fp"], high["fn"], high["tn"]), (1, 0, 1, 1))
        self.assertEqual(high["precision"], 1.0)
        self.assertEqual(high["recall"], 0.5)
        self.assertAlmostEqual(high["f1"], round(2 * 1.0 * 0.5 / 1.5, 4))

        low = scan[0.5]
        self.assertEqual((low["tp"], low["fp"]), (1, 1))
        self.assertEqual(low["recall"], 0.5)

    def test_best_threshold_prefers_f1(self):
        scan = threshold_scan(
            [_sample(0.9, 1), _sample(0.6, 0), _sample(0.4, 1)], [0.5, 0.65]
        )
        best = best_threshold(scan)
        self.assertIsNotNone(best)
        self.assertIn(best["threshold"], (0.5, 0.65))

    def test_summarize_empty(self):
        summary = summarize([])
        self.assertEqual(summary["n"], 0)
        self.assertIsNone(summary["auc"])


class TestLoaderAndReport(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()

        source = RecommendSource(name="测试源", source_type="rss", url="http://src")
        self.session.add(source)
        self.session.flush()

        self.contents = []
        for index, (prob, decision) in enumerate(
            [(0.8, "like"), (0.3, "dislike"), (0.55, "neutral")], start=1
        ):
            content = RecommendContent(
                source_id=source.id,
                source_type="rss",
                source_name="测试源",
                title=f"文章 {index}",
                url=f"http://example.test/{index}",
                jev_like_prob=prob,
                jev_decision=decision,
                jev_scored_at=datetime(2026, 12, 1),
                jev_profile_version="i1-1",
            )
            self.session.add(content)
            self.session.flush()
            self.contents.append(content)

    def tearDown(self):
        self.session.close()

    def test_latest_action_wins(self):
        record_interaction(self.session, self.contents[0], "skip")
        record_interaction(self.session, self.contents[0], "like")
        record_interaction(self.session, self.contents[1], "dislike")
        record_interaction(self.session, self.contents[2], "view")
        self.session.commit()

        pairs = load_latest_pairs(self.session)
        self.assertEqual(len(pairs), 3)
        actions = {pair["content_id"]: pair["action"] for pair in pairs}
        self.assertEqual(actions[self.contents[0].id], "like")
        self.assertEqual(actions[self.contents[1].id], "dislike")
        self.assertEqual(actions[self.contents[2].id], "view")

    def test_report_separates_weak_signals_and_warns(self):
        record_interaction(self.session, self.contents[0], "like")
        record_interaction(self.session, self.contents[1], "dislike")
        record_interaction(self.session, self.contents[2], "skip")
        self.session.commit()

        report = build_report(self.session, bins=5)
        counts = report["counts"]

        self.assertEqual(counts["pairs"], 3)
        self.assertEqual(counts["samples"], 2)
        self.assertEqual(counts["weak"], 1)
        self.assertEqual(report["by_action"], {"like": 1, "dislike": 1})
        self.assertEqual(report["weak_by_action"], {"skip": 1})
        self.assertEqual(report["coverage"], 1.0)
        self.assertEqual(counts["from_snapshot"], 2)
        self.assertTrue(report["warnings"])

    def test_report_uses_snapshot_probability(self):
        record_interaction(self.session, self.contents[0], "like")
        self.session.commit()

        # 重打分覆盖内容分数，但快照保留交互当时的值
        self.contents[0].jev_like_prob = 0.1
        self.session.commit()

        report = build_report(self.session)
        pairs = load_latest_pairs(self.session)
        self.assertEqual(pairs[0]["snapshot"]["jev_like_prob"], 0.8)
        self.assertEqual(report["metrics"]["mean_prob"], 0.8)

    def test_view_after_like_keeps_labeled_sample(self):
        record_interaction(self.session, self.contents[0], "like")
        record_interaction(self.session, self.contents[0], "view")
        self.session.commit()

        report = build_report(self.session)
        self.assertEqual(report["counts"]["samples"], 1)
        self.assertEqual(report["by_action"], {"like": 1})

    def test_post_hoc_prediction_excluded(self):
        """动作之后才打的分不能进校准集"""
        self.contents[2].jev_scored_at = datetime(2026, 12, 10, 12, 0, 0)
        self.session.commit()
        self.session.add(
            RecommendInteraction(
                user_id="default",
                content_id=self.contents[2].id,
                action="like",
                weight=1.0,
                created_at=datetime(2026, 12, 1, 9, 0, 0),
            )
        )
        self.session.commit()

        report = build_report(self.session)
        self.assertEqual(report["counts"]["samples"], 0)
        self.assertEqual(report["counts"]["post_hoc"], 1)
        self.assertEqual(report["coverage"], 0.0)
        self.assertTrue(any("事后" in w for w in report["warnings"]))


if __name__ == "__main__":
    unittest.main()
