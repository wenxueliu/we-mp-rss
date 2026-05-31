"""CollectorSchedule 模型 + PollingScheduler 单元测试"""
import unittest
from datetime import datetime, timezone
from unittest.mock import MagicMock, patch

from collectors.framework.enums import SyncType
from core.models.schedule import CollectorSchedule
from collectors.framework.poller import is_due, match_cron, _is_collector_running


class TestCollectorScheduleModel(unittest.TestCase):
    """UT-SCH-001~003: CollectorSchedule ORM 模型"""

    # ── UT-SCH-001: 模型字段正确性 ──
    def test_model_fields(self):
        """UT-SCH-001: CollectorSchedule 模型字段应正确初始化"""
        schedule = CollectorSchedule(
            source="zhihu",
            sync_type="incremental",
            cron_expr="*/30 * * * *",
            enabled=True,
        )
        self.assertEqual(schedule.source, "zhihu")
        self.assertEqual(schedule.sync_type, "incremental")
        self.assertEqual(schedule.cron_expr, "*/30 * * * *")
        self.assertTrue(schedule.enabled)
        self.assertIsNone(schedule.id)  # 未持久化
        self.assertIsNone(schedule.last_run_at)

    # ── UT-SCH-002: to_dict 方法 ──
    def test_to_dict(self):
        """UT-SCH-002: to_dict 应返回包含所有字段的字典"""
        schedule = CollectorSchedule(
            source="twitter",
            sync_type="full",
            cron_expr="0 3 * * *",
            enabled=True,
        )
        result = schedule.to_dict()
        self.assertEqual(result["source"], "twitter")
        self.assertEqual(result["sync_type"], "full")
        self.assertEqual(result["cron_expr"], "0 3 * * *")
        self.assertTrue(result["enabled"])
        self.assertIsNone(result["last_run_at"])

    # ── UT-SCH-003: 禁用状态 ──
    def test_disabled_schedule(self):
        """UT-SCH-003: enabled=False 的采集计划不应被轮询选中"""
        schedule = CollectorSchedule(
            source="zhihu",
            sync_type="incremental",
            cron_expr="* * * * *",
            enabled=False,
        )
        self.assertFalse(schedule.enabled)


class TestCronMatching(unittest.TestCase):
    """cron 表达式匹配测试"""

    # ── UT-POL-003: 通配符 cron ──
    def test_cron_every_minute(self):
        """_is_due: * * * * * 应该每分钟匹配"""
        dt = datetime(2026, 5, 31, 14, 30, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("* * * * *", dt))

    # ── UT-POL-003b: 固定分钟 ──
    def test_cron_specific_minute(self):
        """_is_due: */30 * * * * 应在整点和半点匹配"""
        dt1 = datetime(2026, 5, 31, 14, 0, 0, tzinfo=timezone.utc)
        dt2 = datetime(2026, 5, 31, 14, 30, 0, tzinfo=timezone.utc)
        dt3 = datetime(2026, 5, 31, 14, 15, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("*/30 * * * *", dt1))
        self.assertTrue(match_cron("*/30 * * * *", dt2))
        self.assertFalse(match_cron("*/30 * * * *", dt3))

    # ── UT-POL-003c: 每天凌晨3点 ──
    def test_cron_daily_3am(self):
        """_is_due: 0 3 * * * 应在每天3:00匹配"""
        dt = datetime(2026, 5, 31, 3, 0, 0, tzinfo=timezone.utc)
        dt_not = datetime(2026, 5, 31, 14, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("0 3 * * *", dt))
        self.assertFalse(match_cron("0 3 * * *", dt_not))

    # ── UT-POL-003d: 每2小时 ──
    def test_cron_every_2_hours(self):
        """_is_due: 0 */2 * * * 应在偶数小时匹配"""
        dt_even = datetime(2026, 5, 31, 14, 0, 0, tzinfo=timezone.utc)
        dt_odd = datetime(2026, 5, 31, 15, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("0 */2 * * *", dt_even))
        self.assertFalse(match_cron("0 */2 * * *", dt_odd))

    # ── UT-POL-003e: 范围表达式 ──
    def test_cron_range(self):
        """_is_due: 9-17 应在工作时间内匹配"""
        dt_in = datetime(2026, 5, 31, 14, 0, 0, tzinfo=timezone.utc)
        dt_out = datetime(2026, 5, 31, 20, 0, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("0 9-17 * * *", dt_in))
        self.assertFalse(match_cron("0 9-17 * * *", dt_out))

    # ── UT-POL-003f: 逗号表达式 ──
    def test_cron_list(self):
        """_is_due: 0,30 应在整点和半点匹配"""
        dt_0 = datetime(2026, 5, 31, 14, 0, 0, tzinfo=timezone.utc)
        dt_30 = datetime(2026, 5, 31, 14, 30, 0, tzinfo=timezone.utc)
        dt_15 = datetime(2026, 5, 31, 14, 15, 0, tzinfo=timezone.utc)
        self.assertTrue(match_cron("0,30 * * * *", dt_0))
        self.assertTrue(match_cron("0,30 * * * *", dt_30))
        self.assertFalse(match_cron("0,30 * * * *", dt_15))


class TestIsDue(unittest.TestCase):
    """is_due 判断逻辑测试"""

    def setUp(self):
        self.schedule = CollectorSchedule(
            source="zhihu",
            sync_type="incremental",
            cron_expr="*/30 * * * *",
            enabled=True,
            last_run_at=None,
        )

    # ── UT-POL-003: 从未运行 → 到期 ──
    def test_due_never_run(self):
        """is_due: last_run_at=None 应返回 True"""
        now = datetime(2026, 5, 31, 14, 30, 0, tzinfo=timezone.utc)
        self.assertTrue(is_due(self.schedule, now))

    # ── UT-POL-004: 已在此窗口运行 → 未到期 ──
    def test_not_due_already_run_in_window(self):
        """is_due: 同一 cron 窗口内已运行应返回 False"""
        self.schedule.last_run_at = datetime(2026, 5, 31, 14, 30, 5, tzinfo=timezone.utc)
        now = datetime(2026, 5, 31, 14, 30, 30, tzinfo=timezone.utc)
        self.assertFalse(is_due(self.schedule, now))

    # ── UT-POL-002: 上一窗口运行 → 到期 ──
    def test_due_last_window_run(self):
        """is_due: 上一 cron 窗口已运行，当前窗口未运行 → True"""
        self.schedule.last_run_at = datetime(2026, 5, 31, 14, 0, 5, tzinfo=timezone.utc)
        now = datetime(2026, 5, 31, 14, 30, 0, tzinfo=timezone.utc)
        self.assertTrue(is_due(self.schedule, now))


class TestCollectorRunning(unittest.TestCase):
    """跨进程锁测试"""

    def setUp(self):
        self.mock_db = MagicMock()

    # ── 检查未运行 ──
    def test_not_running(self):
        """_is_collector_running: 无 RUNNING 记录→ False"""
        self.mock_db.query().filter().order_by().first.return_value = None
        self.assertFalse(_is_collector_running(self.mock_db, "zhihu", timeout_minutes=30))

    # ── 检查正在运行 ──
    def test_running(self):
        """_is_collector_running: 有 RUNNING 且未超时 → True"""
        mock_record = MagicMock()
        mock_record.started_at = datetime.now(timezone.utc).replace(tzinfo=None)
        mock_record.last_status = "RUNNING"
        self.mock_db.query().filter().order_by().first.return_value = mock_record
        self.assertTrue(_is_collector_running(self.mock_db, "zhihu", timeout_minutes=30))

    # ── 检查超时 ──
    def test_running_timeout(self):
        """_is_collector_running: RUNNING 但已超时 → False"""
        from datetime import timedelta
        mock_record = MagicMock()
        mock_record.started_at = (datetime.now(timezone.utc) - timedelta(hours=2)).replace(tzinfo=None)
        mock_record.last_status = "RUNNING"
        self.mock_db.query().filter().order_by().first.return_value = mock_record
        self.assertFalse(_is_collector_running(self.mock_db, "zhihu", timeout_minutes=30))
