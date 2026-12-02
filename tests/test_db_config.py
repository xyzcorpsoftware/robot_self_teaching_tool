"""Run: python3 -m unittest discover -s tests -p test_db_config.py -v"""
import importlib
import io
from pathlib import Path
import sys
import tempfile
import types
import unittest
from unittest.mock import Mock, patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
CNF = Path("/home/baris-brew/baris_brew_release/config/baris_brew.cnf")
SAMPLE = "[client]\nhost=localhost\nuser=baris_brew\npassword=test%#;secret\ndatabase=baris_brew\nport=3307\ndefault-character-set=utf8mb4\n"


class DBConfigTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        original_open = Path.open

        def open_config(path, *args, **kwargs):
            if path == CNF:
                return io.StringIO(SAMPLE)
            return original_open(path, *args, **kwargs)

        cls.mysql = types.ModuleType("pymysql")
        cls.mysql.connect = Mock()
        cls.patcher = patch.dict(sys.modules, {"pymysql": cls.mysql})
        cls.patcher.start()
        with patch.object(Path, "open", open_config):
            cls.config_module = importlib.import_module("data.db_data")
            cls.points = importlib.import_module("data.points_manager")
            cls.info = importlib.import_module("data.robot_info")
            cls.req = importlib.import_module("data.robot_service_req")

    @classmethod
    def tearDownClass(cls):
        cls.patcher.stop()

    def load(self, text):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "test.cnf"
            path.write_text(text, encoding="utf-8")
            return self.config_module.load_db_config(path)

    def test_credentials_and_optional_defaults(self):
        values = self.load(SAMPLE.replace("port=3307\n", "").replace("default-character-set=utf8mb4\n", ""))
        self.assertEqual(values["user"], "baris_brew")
        self.assertEqual(values["password"], "test%#;secret")
        self.assertEqual(values["port"], 3306)
        self.assertEqual(values["charset"], "utf8mb4")

    def test_quoted_password(self):
        values = self.load(SAMPLE.replace("test%#;secret", '"test%#;secret"'))
        self.assertEqual(values["password"], "test%#;secret")

    def test_missing_file(self):
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(RuntimeError):
                self.config_module.load_db_config(Path(directory) / "missing.cnf")

    def test_invalid_config_does_not_expose_password(self):
        examples = [
            SAMPLE.replace("[client]", "[other]"),
            SAMPLE.replace("user=baris_brew\n", ""),
            SAMPLE.replace("host=localhost", "host="),
            SAMPLE.replace("port=3307", "port=bad"),
            SAMPLE.replace("port=3307", "port=70000"),
            SAMPLE + "malformed test%#;secret",
        ]
        for text in examples:
            with self.subTest(text_length=len(text)):
                with self.assertRaises(RuntimeError) as caught:
                    self.load(text)
                self.assertNotIn("test%#;secret", str(caught.exception))

    def test_all_managers_pass_cnf_values_to_driver(self):
        classes = [self.points.RobotPointsManager, self.points.BrewPointsManager,
                   self.points.SlimPointsManager, self.points.SlimRightPointsManager]
        objects = []
        for manager in classes:
            # BrewPointsManager에는 add_relative_points/add_pic_relative_points가 없어 create=True
            with patch.object(manager, "load_points_from_db"), \
                 patch.object(manager, "add_relative_points", create=True), \
                 patch.object(manager, "add_pic_relative_points", create=True):
                objects.append(manager())
        objects += [self.info.RobotInfoManager(auto_load=False), self.req.RobotServiceReqManager()]
        for obj in objects:
            with self.subTest(manager=type(obj).__name__):
                self.mysql.connect.reset_mock()
                obj._connect()
                self.mysql.connect.assert_called_once_with(**self.config_module.DB_CONFIG.config)


if __name__ == "__main__":
    unittest.main()
