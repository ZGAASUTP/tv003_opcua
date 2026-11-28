import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import model  # noqa: E402


def temp_dir() -> Path:
    base = Path(__file__).resolve().parents[1] / "tests" / "_tmp"
    base.mkdir(exist_ok=True)
    path = base / f"model_{id(object())}"
    path.mkdir(exist_ok=True)
    return path


class ConfigTests(unittest.TestCase):
    def test_terminal_roundtrip(self):
        cfg = model.TerminalConfig(name="Весы 3", kind="rs485", com_port="COM7",
                                   baudrate=19200, parity="E", address=5, use_crc=False)
        again = model.TerminalConfig.from_dict(cfg.to_dict())
        self.assertEqual(again, cfg)

    def test_old_software_tare_field_ignored(self):
        # В старых конфигурациях было поле tare_offset — оно не должно ломать загрузку.
        cfg = model.TerminalConfig.from_dict({"name": "Весы", "tare_offset": 5.0})
        self.assertEqual(cfg.name, "Весы")
        self.assertFalse(hasattr(cfg, "tare_offset"))

    def test_ethernet_device_cfg(self):
        cfg = model.TerminalConfig(kind="ethernet", host="10.0.0.5", port=4001, address=9)
        dev = cfg.to_device_cfg()
        self.assertEqual(dev["transport"], "tcp")
        self.assertEqual(dev["host"], "10.0.0.5")
        self.assertEqual(dev["address"], 9)

    def test_serial_device_cfg(self):
        cfg = model.TerminalConfig(kind="rs485", com_port="COM4", baudrate=57600,
                                   parity="O", stopbits=2)
        dev = cfg.to_device_cfg()
        self.assertEqual(dev["transport"], "serial")
        self.assertEqual(dev["serial"]["port"], "COM4")
        self.assertEqual(dev["serial"]["parity"], "O")
        self.assertEqual(dev["serial"]["stopbits"], 2)

    def test_validation(self):
        bad = model.TerminalConfig(name="", host="", port=0, address=0)
        self.assertGreaterEqual(len(bad.validate()), 3)
        good = model.TerminalConfig(name="Весы", kind="ethernet", host="127.0.0.1", port=4001)
        self.assertEqual(good.validate(), [])
        serial_bad = model.TerminalConfig(kind="rs485", com_port="", baudrate=123)
        self.assertTrue(any("COM" in e for e in serial_bad.validate()))

    def test_opcua_endpoint(self):
        cfg = model.OpcuaConfig(bind="192.168.1.10", port=4899)
        self.assertEqual(cfg.endpoint(), "opc.tcp://192.168.1.10:4899/tenso/")
        self.assertEqual(cfg.validate(), [])
        self.assertTrue(model.OpcuaConfig(port=0).validate())

    def test_app_config_save_load(self):
        tmp = temp_dir()
        try:
            path = tmp / "cfg.json"
            cfg = model.AppConfig(
                autostart=False,
                poll_interval_ms=250,
                opcua=model.OpcuaConfig(port=4880, bind="127.0.0.1"),
                terminals=[model.TerminalConfig(name="A")],
            )
            cfg.save(path)
            loaded = model.AppConfig.load(path)
            self.assertFalse(loaded.autostart)
            self.assertEqual(loaded.poll_interval_ms, 250)
            self.assertEqual(loaded.opcua.port, 4880)
            self.assertEqual(len(loaded.terminals), 1)
            self.assertEqual(loaded.terminals[0].name, "A")
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_old_format_migration(self):
        tmp = temp_dir()
        try:
            path = tmp / "cfg.json"
            path.write_text(
                '{"devices": [{"name": "Старые весы", "transport": "serial", '
                '"serial": {"port": "COM5", "baudrate": 19200, "parity": "E"}, '
                '"address": 4, "use_crc": false}]}',
                encoding="utf-8",
            )
            cfg = model.AppConfig.load(path)
            self.assertEqual(len(cfg.terminals), 1)
            term = cfg.terminals[0]
            self.assertEqual(term.kind, "rs485")
            self.assertEqual(term.com_port, "COM5")
            self.assertEqual(term.baudrate, 19200)
            self.assertEqual(term.parity, "E")
            self.assertEqual(term.address, 4)
            self.assertFalse(term.use_crc)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_broken_config_is_replaced(self):
        tmp = temp_dir()
        try:
            path = tmp / "cfg.json"
            path.write_text("{не json", encoding="utf-8")
            cfg = model.AppConfig.load(path)
            self.assertEqual(len(cfg.terminals), 2)
            self.assertTrue(path.exists())
            self.assertTrue(path.with_suffix(".broken.json").exists())
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
