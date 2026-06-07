"""collectors/framework/autocli.py 单元测试

覆盖 FQA.md 已知问题 #2：autocli daemon flake 兜底重试
"""
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.autocli import is_auth_error, run_autocli


class TestRunAutocliSuccess(unittest.TestCase):
    """正常路径：不需要重试"""

    def test_first_try_succeeds(self):
        """首次成功：不重试、不 sleep"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.return_value = MagicMock(
                returncode=0, stdout="[1,2,3]", stderr="",
            )
            rc, out, err = run_autocli(["foo", "bar"])
            self.assertEqual(rc, 0)
            self.assertEqual(out, "[1,2,3]")
            self.assertEqual(mock_run.call_count, 1)
            mock_sleep.assert_not_called()

    def test_cmd_prefix_is_autocli(self):
        """subprocess.run 必须用 ['autocli', ...args]"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep"):
            mock_run.return_value = MagicMock(
                returncode=0, stdout="ok", stderr="",
            )
            run_autocli(["bilibili", "favorite-folders", "-f", "json"])
            called_cmd = mock_run.call_args[0][0]
            self.assertEqual(called_cmd[0], "autocli")
            self.assertEqual(called_cmd[1:], ["bilibili", "favorite-folders", "-f", "json"])


class TestRunAutocliRetry(unittest.TestCase):
    """瞬时 flake：重试到成功"""

    def test_recovers_after_two_flakes(self):
        """前两次 fail，第三次成功：返回成功结果"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.side_effect = [
                MagicMock(returncode=1, stdout="", stderr="Tab no longer exists"),
                MagicMock(returncode=1, stdout="", stderr="Failed to fetch"),
                MagicMock(returncode=0, stdout="[ok]", stderr=""),
            ]
            rc, out, err = run_autocli(["foo", "bar"], max_retries=3)
            self.assertEqual(rc, 0)
            self.assertEqual(out, "[ok]")
            self.assertEqual(mock_run.call_count, 3)
            # attempt 1 fail -> sleep 1s; attempt 2 fail -> sleep 2s
            self.assertEqual(mock_sleep.call_count, 2)
            mock_sleep.assert_any_call(1.0)
            mock_sleep.assert_any_call(2.0)

    def test_recovers_after_timeout(self):
        """TimeoutExpired 后下次成功：返回成功结果"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.side_effect = [
                subprocess.TimeoutExpired(cmd=["autocli"], timeout=120),
                MagicMock(returncode=0, stdout="[ok]", stderr=""),
            ]
            rc, out, err = run_autocli(["foo", "bar"], max_retries=3)
            self.assertEqual(rc, 0)
            self.assertEqual(mock_run.call_count, 2)
            self.assertEqual(mock_sleep.call_count, 1)


class TestRunAutocliExhaustion(unittest.TestCase):
    """持续失败：用尽重试后返回最后一次结果"""

    def test_gives_up_after_max_retries(self):
        """N 次都失败：返回最后 returncode + stderr，不抛异常"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.return_value = MagicMock(
                returncode=1, stdout="", stderr="Persistent auth error",
            )
            rc, out, err = run_autocli(["foo", "bar"], max_retries=2)
            self.assertEqual(rc, 1)
            self.assertEqual(err, "Persistent auth error")
            # 1 initial + 2 retries = 3 calls
            self.assertEqual(mock_run.call_count, 3)
            # sleep after attempt 1 and 2（attempt 3 是最后一次不 sleep）
            self.assertEqual(mock_sleep.call_count, 2)

    def test_max_retries_zero_means_one_attempt(self):
        """max_retries=0: 只跑 1 次，失败立即返回"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.return_value = MagicMock(
                returncode=1, stdout="", stderr="fail",
            )
            rc, out, err = run_autocli(["foo"], max_retries=0)
            self.assertEqual(rc, 1)
            self.assertEqual(mock_run.call_count, 1)
            mock_sleep.assert_not_called()


class TestRunAutocliExponentialBackoff(unittest.TestCase):
    """退避序列验证"""

    def test_backoff_sequence_1_2_4(self):
        """max_retries=3 默认 base=1.0：sleep 1, 2, 4"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.return_value = MagicMock(
                returncode=1, stdout="", stderr="fail",
            )
            run_autocli(["foo"], max_retries=3, backoff_base=1.0)
            # 4 次调用都失败，3 次 sleep
            self.assertEqual(mock_run.call_count, 4)
            self.assertEqual(mock_sleep.call_count, 3)
            mock_sleep.assert_has_calls([
                unittest.mock.call(1.0),
                unittest.mock.call(2.0),
                unittest.mock.call(4.0),
            ])

    def test_backoff_sequence_2_4_8(self):
        """max_retries=3 base=2.0：sleep 2, 4, 8"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.return_value = MagicMock(
                returncode=1, stdout="", stderr="fail",
            )
            run_autocli(["foo"], max_retries=3, backoff_base=2.0)
            mock_sleep.assert_has_calls([
                unittest.mock.call(2.0),
                unittest.mock.call(4.0),
                unittest.mock.call(8.0),
            ])


class TestRunAutocliFatalErrors(unittest.TestCase):
    """不可恢复错误：不重试，直接返回"""

    def test_file_not_found_no_retry(self):
        """autocli 二进制不存在：不重试、立即返回 -1"""
        with patch("subprocess.run") as mock_run, \
             patch("time.sleep") as mock_sleep:
            mock_run.side_effect = FileNotFoundError("autocli: command not found")
            rc, out, err = run_autocli(["foo", "bar"], max_retries=3)
            self.assertEqual(rc, -1)
            self.assertIn("not found", err)
            self.assertEqual(mock_run.call_count, 1)
            mock_sleep.assert_not_called()


class TestIsAuthError(unittest.TestCase):
    """is_auth_error() 帮助函数 — 识别 401/403 鉴权失败

    这些用例对应生产库 collector_sync_metadata 里 zhihu 失败记录
    的真实 stderr 模式（`401 Client Error: Authorization Required`），
    是 zhihu collector 决定返回「登录态过期」友好提示的依据。
    """

    def test_401_client_error_authorization_required(self):
        """匹配：401 Client Error: Authorization Required for url: ..."""
        stderr = (
            "401 Client Error: Authorization Required for url: "
            "https://www.zhihu.com/api/v4/members/me/followees?limit=20&offset=0"
        )
        self.assertTrue(is_auth_error(stderr))

    def test_403_client_error_forbidden(self):
        """匹配：403 Client Error: Forbidden ..."""
        self.assertTrue(is_auth_error("403 Client Error: Forbidden for url: https://x"))

    def test_http_error_401(self):
        """匹配：HTTP Error 401: Unauthorized"""
        self.assertTrue(is_auth_error("HTTP Error 401: Unauthorized"))

    def test_plain_401_unauthorized_keyword(self):
        """匹配：仅 401 + Unauthorized 关键词"""
        self.assertTrue(is_auth_error("401 Unauthorized"))

    def test_unrelated_error_returns_false(self):
        """非鉴权错误：429 / 500 / network error 等不应被误判"""
        self.assertFalse(is_auth_error("429 Too Many Requests"))
        self.assertFalse(is_auth_error("500 Internal Server Error"))
        self.assertFalse(is_auth_error("Connection refused"))
        self.assertFalse(is_auth_error("Tab no longer exists"))

    def test_empty_stderr_returns_false(self):
        """空字符串 / None 不应报错，应返回 False"""
        self.assertFalse(is_auth_error(""))
        self.assertFalse(is_auth_error(None))  # type: ignore[arg-type]

    def test_case_insensitive(self):
        """大小写不敏感"""
        self.assertTrue(is_auth_error("AUTHORIZATION REQUIRED"))
        self.assertTrue(is_auth_error("unauthorized"))


if __name__ == "__main__":
    unittest.main()
