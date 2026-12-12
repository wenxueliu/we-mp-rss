"""JEV 客户端与兴趣打分纯函数单元测试"""
import unittest
from unittest.mock import MagicMock, patch

from core.recommend.jev_client import JevClient, JevError
from core.recommend.jev_scorer import decide


def _response(status_code: int, payload=None):
    resp = MagicMock()
    resp.status_code = status_code
    resp.json.return_value = payload or {}
    resp.text = ""
    return resp


class TestJevClient(unittest.TestCase):
    def setUp(self):
        self.client = JevClient(
            base_url="https://example.test/systemone",
            api_key="test-key",
            model="typesafe/jev",
            timeout=1,
            max_retries=2,
        )
        self.questions = {
            "like_1": {
                "type": "noul",
                "instructions": "会不会喜欢？",
                "criteria": {"true": "喜欢", "false": "不喜欢"},
            }
        }

    def test_not_configured_raises(self):
        client = JevClient(base_url="", api_key="")
        with self.assertRaises(JevError):
            client.judge("state", self.questions)

    def test_success_returns_answers(self):
        payload = {
            "model": "typesafe/jev",
            "answers": {"like_1": {"type": "noul", "noul": 0.82}},
            "usage": {"input_tokens": 42, "output_tokens": 1},
        }
        with patch("core.recommend.jev_client.httpx.post", return_value=_response(200, payload)) as post:
            data = self.client.judge("profile", self.questions)

        self.assertEqual(data["answers"]["like_1"]["noul"], 0.82)
        _, kwargs = post.call_args
        self.assertEqual(kwargs["headers"]["Authorization"], "Bearer test-key")
        self.assertEqual(kwargs["json"]["model"], "typesafe/jev")
        self.assertEqual(kwargs["json"]["questions"], self.questions)

    def test_retry_on_429_then_success(self):
        payload = {"answers": {"like_1": {"noul": 0.7}}, "usage": {}}
        responses = [_response(429), _response(200, payload)]
        with patch("core.recommend.jev_client.httpx.post", side_effect=responses), \
                patch("core.recommend.jev_client.time.sleep") as sleep:
            data = self.client.judge("profile", self.questions)

        self.assertEqual(data["answers"]["like_1"]["noul"], 0.7)
        sleep.assert_called_once()

    def test_401_is_not_retried(self):
        with patch("core.recommend.jev_client.httpx.post", return_value=_response(401)) as post:
            with self.assertRaises(JevError):
                self.client.judge("profile", self.questions)
        self.assertEqual(post.call_count, 1)

    def test_retry_exhausted_raises(self):
        with patch("core.recommend.jev_client.httpx.post", return_value=_response(529)), \
                patch("core.recommend.jev_client.time.sleep"):
            with self.assertRaises(JevError):
                self.client.judge("profile", self.questions)


class TestDecide(unittest.TestCase):
    def test_thresholds(self):
        self.assertEqual(decide(0.8, 0.65, 0.35), "like")
        self.assertEqual(decide(0.2, 0.65, 0.35), "dislike")
        self.assertEqual(decide(0.5, 0.65, 0.35), "neutral")
        self.assertEqual(decide(0.65, 0.65, 0.35), "like")
        self.assertEqual(decide(0.35, 0.65, 0.35), "dislike")


if __name__ == "__main__":
    unittest.main()
