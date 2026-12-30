"""collectors/hackernews/adapter 单元测试 — OmniHub Hacker News 适配"""
import json
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.enums import CollectorStatus
from collectors.hackernews.adapter import HackerNewsAdapter


def _envelope(items=None, ok=True, error=None):
    return json.dumps({
        "schema_version": 1,
        "ok": ok,
        "channel": "hackernews",
        "action": "read",
        "items": items or [],
        "error": error,
    })


def _item(story_id: str, *, duplicate=False):
    return {
        "title": f"Story {story_id}",
        "url": f"https://news.ycombinator.com/item?id={story_id}",
        "author": f"user{story_id}",
        "published_at": "2026-12-29T20:01:30Z",
        "text": "Article: https://example.com/story\n\n10 points · 2 comments",
        "raw": {
            "id": int(story_id),
            "hn_url": f"https://news.ycombinator.com/item?id={story_id}",
            "article_url": "https://example.com/story",
            "points": 10,
            "num_comments": 2,
            "list": "front_page",
        },
    }


class TestHackerNewsAdapter(unittest.TestCase):
    @patch("collectors.hackernews.adapter.subprocess.run")
    def test_requests_top_200_and_converts_items(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=_envelope([_item("1"), _item("2")]),
            stderr="",
        )
        adapter = HackerNewsAdapter(omnihub_path="/usr/bin/omnihub")

        stories, result = adapter.fetch_front_page()

        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        self.assertEqual(result.items_total, 2)
        self.assertEqual([s["title"] for s in stories], ["Story 1", "Story 2"])
        self.assertEqual(stories[0]["article_url"], "https://example.com/story")
        self.assertEqual(stories[0]["points"], 10)
        self.assertEqual(stories[0]["num_comments"], 2)
        cmd = mock_run.call_args.args[0]
        self.assertIn("--platform", cmd)
        self.assertIn("hackernews", cmd)
        self.assertIn("limit=200", cmd)
        self.assertIn("https://news.ycombinator.com/news", cmd)

    @patch("collectors.hackernews.adapter.subprocess.run")
    def test_deduplicates_urls_within_one_response(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=_envelope([_item("1"), _item("1")]),
            stderr="",
        )
        stories, _ = HackerNewsAdapter(
            omnihub_path="/usr/bin/omnihub",
        ).fetch_front_page()
        self.assertEqual(len(stories), 1)

    @patch("collectors.hackernews.adapter.subprocess.run")
    def test_omnihub_error_is_reported(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout=_envelope(
                ok=False,
                error={"code": "UPSTREAM_BROKEN", "message": "bad html"},
            ),
            stderr="",
        )
        adapter = HackerNewsAdapter(
            omnihub_path="/usr/bin/omnihub",
            max_retries=2,
            retry_delay=0,
        )
        stories, result = adapter.fetch_front_page()
        self.assertEqual(stories, [])
        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertIn("UPSTREAM_BROKEN", result.error_message)
        self.assertEqual(mock_run.call_count, 2)


if __name__ == "__main__":
    unittest.main()
