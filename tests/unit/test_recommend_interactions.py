"""用户交互写入与预测快照单元测试（内存 SQLite）"""
import unittest
from datetime import datetime

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.recommend.interactions import (
    ACTION_WEIGHTS,
    build_snapshot,
    parse_snapshot,
    record_interaction,
)
from core.recommend.models import (
    Base,
    RecommendContent,
    RecommendInteraction,
    RecommendSource,
)


class TestRecordInteraction(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()

        source = RecommendSource(name="测试源", source_type="rss", url="http://src")
        self.session.add(source)
        self.session.flush()

        self.content = RecommendContent(
            source_id=source.id,
            source_type="rss",
            source_name="测试源",
            title="测试文章",
            url="http://example.test/1",
            jev_like_prob=0.72,
            jev_decision="like",
            jev_scored_at=datetime(2026, 12, 1, 8, 0, 0),
            jev_profile_version="i1-1",
        )
        self.session.add(self.content)
        self.session.flush()

    def tearDown(self):
        self.session.close()

    def _rows(self):
        return (
            self.session.query(RecommendInteraction)
            .filter(RecommendInteraction.content_id == self.content.id)
            .order_by(RecommendInteraction.id.asc())
            .all()
        )

    def test_like_snapshots_prediction_and_marks_accepted(self):
        interaction = record_interaction(self.session, self.content, "like", rank=3)
        self.session.commit()

        snapshot = parse_snapshot(interaction.extra_data)
        self.assertEqual(snapshot["jev_like_prob"], 0.72)
        self.assertEqual(snapshot["jev_decision"], "like")
        self.assertEqual(snapshot["jev_profile_version"], "i1-1")
        self.assertTrue(snapshot["scored"])
        self.assertEqual(snapshot["rank"], 3)
        self.assertEqual(snapshot["content_status"], "pending")

        self.assertEqual(interaction.weight, ACTION_WEIGHTS["like"])
        self.assertEqual(self.content.status, "accepted")
        self.assertTrue(self.content.is_processed)

    def test_dislike_marks_rejected(self):
        record_interaction(self.session, self.content, "dislike")
        self.assertEqual(self.content.status, "rejected")
        self.assertTrue(self.content.is_processed)

    def test_view_does_not_hide_content(self):
        interaction = record_interaction(self.session, self.content, "view")
        self.assertEqual(interaction.weight, ACTION_WEIGHTS["view"])
        self.assertFalse(self.content.is_processed)
        self.assertEqual(self.content.status, "pending")

    def test_save_keeps_card_and_sets_accepted(self):
        record_interaction(self.session, self.content, "save")
        self.assertFalse(self.content.is_processed)
        self.assertEqual(self.content.status, "accepted")

    def test_switching_action_keeps_history(self):
        record_interaction(self.session, self.content, "skip")
        record_interaction(self.session, self.content, "like")
        self.session.commit()

        rows = self._rows()
        self.assertEqual([row.action for row in rows], ["skip", "like"])
        self.assertEqual(self.content.status, "accepted")

    def test_repeat_same_action_is_idempotent(self):
        first = record_interaction(self.session, self.content, "like")
        second = record_interaction(self.session, self.content, "like")
        self.session.commit()

        self.assertEqual(len(self._rows()), 1)
        self.assertEqual(first.id, second.id)

    def test_invalid_action_rejected(self):
        with self.assertRaises(ValueError):
            record_interaction(self.session, self.content, "star")


class TestSnapshotHelpers(unittest.TestCase):
    def test_unscored_content_flags_missing_prediction(self):
        class Content:
            jev_like_prob = None
            jev_decision = None
            jev_scored_at = None
            jev_profile_version = None
            status = "pending"
            recommendation_score = 61.5
            source_name = "源"

        snapshot = parse_snapshot(build_snapshot(Content()))
        self.assertFalse(snapshot["scored"])
        self.assertIsNone(snapshot["jev_like_prob"])
        self.assertEqual(snapshot["recommendation_score"], 61.5)

    def test_parse_snapshot_handles_bad_data(self):
        self.assertEqual(parse_snapshot(None), {})
        self.assertEqual(parse_snapshot(""), {})
        self.assertEqual(parse_snapshot("not json"), {})
        self.assertEqual(parse_snapshot("[1, 2]"), {})


if __name__ == "__main__":
    unittest.main()
