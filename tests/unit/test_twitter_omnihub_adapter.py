"""collectors/twitter/adapter 单元测试 — OmniHub For You 适配"""
import json
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.enums import CollectorStatus
from collectors.twitter.adapter import TwitterAdapter, _tweet_timestamp


def _envelope(items=None, ok=True, error=None):
    return json.dumps({
        "schema_version": 1,
        "ok": ok,
        "channel": "twitter",
        "action": "read",
        "items": items or [],
        "error": error,
    })


class TestTwitterOmniHubAdapter(unittest.TestCase):
    def _make_adapter(self):
        return TwitterAdapter(
            omnihub_path="/usr/bin/omnihub",
            max_retries=1,
            retry_delay=0,
        )

    @patch("collectors.twitter.adapter.subprocess.run")
    def test_parses_home_feed_and_drops_boundary(self, mock_run):
        items = [
            {
                "url": "https://x.com/alice/status/2137449297092243533",
                "author": "Alice 显示名",
                "text": "新推文",
                "published_at": "17h",
                "raw": {"coordinate": "/alice/status/2137449297092243533"},
            },
            {
                "url": "https://x.com/bob/status/2137562979923325141",
                "author": "Bob",
                "text": "旧推文",
                "published_at": "9h",
                "raw": {
                    "coordinate": "/bob/status/2137562979923325141",
                    "previous_position": True,
                },
            },
        ]
        mock_run.return_value = MagicMock(
            returncode=0, stdout=_envelope(items), stderr="",
        )

        tweets, result = self._make_adapter().fetch_timeline_page()

        self.assertEqual(result.status, CollectorStatus.SUCCESS)
        self.assertEqual(len(tweets), 1)
        tweet = tweets[0]
        self.assertEqual(tweet["id"], "2137449297092243533")
        self.assertEqual(tweet["author"], "alice")
        self.assertEqual(tweet["name"], "Alice 显示名")
        self.assertEqual(tweet["text"], "新推文")
        self.assertEqual(
            tweet["url"],
            "https://x.com/alice/status/2137449297092243533",
        )
        # Snowflake 时间戳可解析为带时区的 ISO 时间
        self.assertEqual(tweet["timestamp"], "2026-12-28T07:23:18+0000")

    @patch("collectors.twitter.adapter.subprocess.run")
    def test_full_sync_requests_reset(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=_envelope([
                {
                    "url": "https://x.com/alice/status/2137449297092243533",
                    "author": "Alice",
                    "text": "x",
                    "raw": {},
                },
            ]),
            stderr="",
        )

        self._make_adapter().fetch_timeline_page(reset=True)

        cmd = mock_run.call_args.args[0]
        self.assertIn("https://x.com/home#omnihub-reset", cmd)
        self.assertIn("--platform", cmd)

    @patch("collectors.twitter.adapter.subprocess.run")
    def test_only_boundary_item_returns_no_more(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=0,
            stdout=_envelope([
                {
                    "url": "https://x.com/bob/status/2137562979923325141",
                    "author": "Bob",
                    "text": "旧推文",
                    "raw": {"previous_position": True},
                },
            ]),
            stderr="",
        )

        tweets, result = self._make_adapter().fetch_timeline_page()

        self.assertEqual(tweets, [])
        self.assertEqual(result.status, CollectorStatus.NO_MORE)

    @patch("collectors.twitter.adapter.subprocess.run")
    def test_terminal_omnihub_error_not_retried(self, mock_run):
        mock_run.return_value = MagicMock(
            returncode=1,
            stdout=_envelope(
                ok=False,
                error={"code": "NEED_LOGIN", "message": "log in to x.com"},
            ),
            stderr="",
        )
        adapter = TwitterAdapter(
            omnihub_path="/usr/bin/omnihub",
            max_retries=3,
            retry_delay=0,
        )

        tweets, result = adapter.fetch_timeline_page()

        self.assertEqual(tweets, [])
        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertIn("NEED_LOGIN", result.error_message)
        self.assertEqual(mock_run.call_count, 1)

    @patch("collectors.twitter.adapter.subprocess.run")
    def test_timeout_retries_then_errors(self, mock_run):
        mock_run.side_effect = subprocess.TimeoutExpired(cmd="omnihub", timeout=1)
        adapter = TwitterAdapter(
            omnihub_path="/usr/bin/omnihub",
            max_retries=2,
            retry_delay=0,
        )

        tweets, result = adapter.fetch_timeline_page()

        self.assertEqual(tweets, [])
        self.assertEqual(result.status, CollectorStatus.ERROR)
        self.assertIn("timeout", result.error_message.lower())
        self.assertEqual(mock_run.call_count, 2)

    def test_timestamp_falls_back_to_published_at(self):
        self.assertEqual(_tweet_timestamp("not-a-number", "17h"), "17h")
        self.assertEqual(_tweet_timestamp("", ""), "")


if __name__ == "__main__":
    unittest.main()
