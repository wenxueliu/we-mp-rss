"""兴趣画像提炼单元测试（内存 SQLite）"""
import json
import unittest

from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from core.recommend.models import (
    Base,
    RecommendContent,
    RecommendInteraction,
    RecommendSource,
)
from core.recommend.taste import TasteProfileBuilder, parse_tags


class TestParseTags(unittest.TestCase):
    def test_variants(self):
        self.assertEqual(parse_tags('["AI", "LLM"]'), ["AI", "LLM"])
        self.assertEqual(parse_tags(["AI"]), ["AI"])
        self.assertEqual(parse_tags(None), [])
        self.assertEqual(parse_tags("bad json"), [])


class TestTasteProfile(unittest.TestCase):
    def setUp(self):
        self.engine = create_engine("sqlite://")
        Base.metadata.create_all(self.engine)
        self.session = sessionmaker(bind=self.engine)()
        self.builder = TasteProfileBuilder()
        self.builder.min_history = 1

        self.source = RecommendSource(name="测试源", source_type="rss", url="http://src")
        self.session.add(self.source)
        self.session.flush()

    def tearDown(self):
        self.session.close()

    def _add(self, index: int, action: str, tags=None, source_name="测试源", title=None):
        content = RecommendContent(
            source_id=self.source.id,
            source_type="rss",
            source_name=source_name,
            title=title or f"文章标题 {index}",
            url=f"http://example.test/{index}",
            tags=json.dumps(tags or ["AI"]),
        )
        self.session.add(content)
        self.session.flush()
        self.session.add(
            RecommendInteraction(user_id="u1", content_id=content.id, action=action)
        )

    def test_builds_profile_from_titles(self):
        self._add(1, "like", ["AI", "LLM"])
        self._add(2, "like", ["AI"])
        self._add(3, "dislike", ["理财"])
        self.session.commit()

        profile = self.builder.get_or_build(self.session, user_id="u1")
        self.assertIsNotNone(profile)
        self.assertEqual(profile["stats"]["like"], 2)
        self.assertEqual(profile["stats"]["dislike"], 1)
        self.assertEqual(profile["liked"]["top_tags"]["AI"], 2)
        titles = [item["title"] for item in profile["liked"]["examples"]]
        self.assertIn("文章标题 1", titles)
        # 不包含正文
        self.assertNotIn("description", profile["liked"]["examples"][0])

    def test_noise_tags_and_duplicate_titles_filtered(self):
        self._add(1, "like", ["AI", "likes", "views"], title="重复标题")
        self._add(2, "like", ["AI", "retweets"], title="重复标题")
        self._add(3, "like", ["AI"], title="第一行标题\n这是正文内容")
        self.session.commit()

        profile = self.builder.get_or_build(self.session, user_id="u1")
        tags = profile["liked"]["top_tags"]
        self.assertEqual(tags["AI"], 3)
        self.assertNotIn("likes", tags)
        self.assertNotIn("views", tags)
        self.assertNotIn("retweets", tags)

        titles = [item["title"] for item in profile["liked"]["examples"]]
        self.assertEqual(titles.count("重复标题"), 1)
        self.assertIn("第一行标题", titles)
        self.assertNotIn("这是正文内容", titles)

    def test_cache_reused_until_new_interaction(self):
        self._add(1, "like")
        self.session.commit()

        first = self.builder.get_or_build(self.session, user_id="u1")
        second = self.builder.get_or_build(self.session, user_id="u1")
        self.assertEqual(first["version"], second["version"])

        self._add(2, "like")
        self.session.commit()
        third = self.builder.get_or_build(self.session, user_id="u1")
        self.assertNotEqual(third["version"], first["version"])
        self.assertEqual(third["stats"]["like"], 2)

    def test_insufficient_history(self):
        self._add(1, "like")
        self.session.commit()
        self.builder.min_history = 5
        self.assertIsNone(self.builder.get_or_build(self.session, user_id="u1"))


if __name__ == "__main__":
    unittest.main()
