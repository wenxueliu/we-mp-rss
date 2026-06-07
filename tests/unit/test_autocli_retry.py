"""collectors/framework/autocli.py 单元测试

覆盖 FQA.md 已知问题 #2：autocli daemon flake 兜底重试
"""
import subprocess
import unittest
from unittest.mock import MagicMock, patch

from collectors.framework.autocli import run_autocli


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


if __name__ == "__main__":
    unittest.main()
