import gc
import itertools
import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import gui  # noqa: E402
from app.manager import Snapshot  # noqa: E402
from app.model import AppConfig, OpcuaConfig, TerminalConfig  # noqa: E402

_counter = itertools.count(1)


def temp_dir() -> Path:
    base = Path(__file__).resolve().parents[1] / "tests" / "_tmp"
    base.mkdir(exist_ok=True)
    path = base / f"gui_{next(_counter)}"
    path.mkdir(exist_ok=True)
    return path


def make_snapshot(index: int, net: float, gross: float, stable: bool = True,
                  online: bool = True, error: str = "") -> Snapshot:
    from datetime import datetime

    return Snapshot(
        index=index,
        name=f"Весы {index + 1}",
        connection="Ethernet 127.0.0.1:4001",
        address=1,
        online=online,
        gross=gross,
        device_net=net,
        net=net,
        tare=gross - net,
        last_tare_at=None,
        decimals=3,
        stable=stable,
        overload=False,
        error=error,
        timestamp=datetime.now(),
    )


class GuiTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = temp_dir()
        cls.cfg_path = cls.tmp / "config.json"
        cfg = AppConfig(
            autostart=False,
            poll_interval_ms=250,
            opcua=OpcuaConfig(enabled=False, port=4999, bind="127.0.0.1"),
            terminals=[
                TerminalConfig(name="Весы 1", kind="ethernet", host="127.0.0.1", port=4001),
                TerminalConfig(name="Весы 2", kind="ethernet", host="127.0.0.1", port=4002),
            ],
        )
        cfg.save(cls.cfg_path)
        try:
            cls.app = gui.ScaleMonitorApp(config_path=cls.cfg_path)
        except Exception as exc:  # pragma: no cover - без графической сессии
            shutil.rmtree(cls.tmp, ignore_errors=True)
            raise unittest.SkipTest(f"Tk недоступен: {exc}")
        cls.app.withdraw()

    @classmethod
    def tearDownClass(cls):
        try:
            cls.app.opcua.stop()
            cls.app.manager.stop()
            cls.app.destroy()
        except Exception:
            pass
        cls.app = None
        gc.collect()
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def test_rows_follow_config(self):
        app = self.app
        self.assertEqual(len(app.tree.get_children()), 2)
        values = app.tree.item("0", "values")
        self.assertEqual(values[1], "Весы 1")

    def test_row_shows_weights(self):
        app = self.app
        app.snapshots[0] = make_snapshot(0, net=10.345, gross=12.345)
        app._update_row(0)
        values = app.tree.item("0", "values")
        self.assertEqual(values[4], "12.345")
        self.assertEqual(values[5], "10.345")
        self.assertEqual(values[6], "2.000")
        self.assertEqual(values[7], "да")
        self.assertEqual(values[8], "OK")
        self.assertIn("stable", app.tree.item("0", "tags"))

    def test_offline_row_is_red(self):
        app = self.app
        app.snapshots[1] = make_snapshot(1, net=0.0, gross=0.0, online=False, error="нет ответа")
        app._update_row(1)
        values = app.tree.item("1", "values")
        self.assertEqual(values[5], "—")
        self.assertEqual(values[8], "нет")
        self.assertIn("нет ответа", values[9])
        self.assertIn("offline", app.tree.item("1", "tags"))

    def test_duplicate_detection(self):
        app = self.app
        first = app.app_cfg.terminals[0]
        same = TerminalConfig(name="Копия", kind="ethernet", host=first.host,
                              port=first.port, address=first.address)
        self.assertIsNotNone(app._duplicate_error(same))
        self.assertIsNone(app._duplicate_error(same, ignore=0))
        other = TerminalConfig(name="Другая", kind="ethernet", host=first.host,
                               port=first.port, address=first.address + 1)
        self.assertIsNone(app._duplicate_error(other))

    def test_dialog_collects_and_checks_duplicates(self):
        app = self.app
        dialog = gui.TerminalDialog(app, app.app_cfg.terminals[0],
                                    check_duplicate=app._duplicate_error)
        try:
            cfg = dialog._collect()
            self.assertEqual(cfg.name, app.app_cfg.terminals[0].name)
            self.assertEqual(cfg.kind, app.app_cfg.terminals[0].kind)
            self.assertIsNotNone(dialog.check_duplicate(cfg))
        finally:
            dialog.destroy()

    def test_opcua_dialog_endpoint(self):
        app = self.app
        dialog = gui.OpcuaDialog(app, OpcuaConfig(bind="127.0.0.1", port=4888))
        try:
            dialog.var_port.set(4890)
            dialog.update_idletasks()
            self.assertIn(":4890/", dialog.lbl_endpoint.cget("text"))
            dialog._ok()
            self.assertEqual(dialog.result.port, 4890)
        finally:
            dialog.destroy()


if __name__ == "__main__":
    unittest.main()
