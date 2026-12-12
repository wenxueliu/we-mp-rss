"""config.yaml 覆盖配置（页面保存）单元测试"""
import os
import tempfile
import unittest

from core.config import Config


class TestConfigOverrides(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        self.main_path = os.path.join(self.tmp, "config.yaml")
        self.db_path = os.path.join(self.tmp, "db.db")
        with open(self.main_path, "w", encoding="utf-8") as f:
            f.write(
                "# 原始注释\n"
                f"db: sqlite:///{self.db_path}\n"
                "recommend:\n"
                "  enabled: false\n"
                "  jev:\n"
                "    api_key: old-key\n"
            )
        self.cfg = Config(config_path=self.main_path)

    def tearDown(self):
        for name in os.listdir(self.tmp):
            os.remove(os.path.join(self.tmp, name))
        os.rmdir(self.tmp)

    def test_overrides_path_next_to_sqlite_db(self):
        self.assertEqual(
            self.cfg.overrides_path,
            os.path.join(self.tmp, "config.overrides.yaml"),
        )

    def test_set_overrides_merges_without_touching_main_file(self):
        self.cfg.set_overrides(
            {"recommend.jev.api_key": "new-key", "recommend.jev.enabled": True}
        )

        self.assertEqual(self.cfg.get("recommend.jev.api_key"), "new-key")
        self.assertTrue(self.cfg.get("recommend.jev.enabled"))
        # 未覆盖的字段保持原值
        self.assertFalse(self.cfg.get("recommend.enabled"))
        # config.yaml 未被改写，注释仍在
        with open(self.main_path, encoding="utf-8") as f:
            content = f.read()
        self.assertIn("# 原始注释", content)
        self.assertIn("old-key", content)

    def test_remove_override_restores_default_and_prunes_empty_nodes(self):
        self.cfg.set_overrides({"recommend.jev.api_key": "new-key"})
        self.assertTrue(self.cfg.remove_override("recommend.jev.api_key"))

        self.assertEqual(self.cfg.get("recommend.jev.api_key"), "old-key")
        self.assertEqual(self.cfg._overrides, {})
        self.assertFalse(os.path.exists(self.cfg.overrides_path))

    def test_partial_override_keeps_other_fields(self):
        self.cfg.set_overrides({"recommend.jev.enabled": True})
        self.assertEqual(self.cfg.get("recommend.jev.api_key"), "old-key")


if __name__ == "__main__":
    unittest.main()
