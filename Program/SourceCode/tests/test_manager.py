import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import simulator  # noqa: E402
from app.manager import TerminalManager  # noqa: E402
from app.model import AppConfig, TerminalConfig  # noqa: E402


def wait_for(predicate, timeout: float = 5.0, step: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return None


class ManagerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = simulator.DeviceState(address=1, decimals=3, use_crc=True)
        cls.server = simulator._TcpServer(("127.0.0.1", 0), cls.state)
        cls.port = cls.server.server_address[1]
        cls.ctl = simulator._ControlServer(("127.0.0.1", 0), cls.state)
        cls.ctl_port = cls.ctl.server_address[1]
        threading.Thread(target=cls.server.serve_forever, daemon=True).start()
        threading.Thread(target=cls.ctl.serve_forever, daemon=True).start()
        time.sleep(0.2)
        cls.manager = None

    @classmethod
    def tearDownClass(cls):
        if cls.manager:
            cls.manager.stop()
        cls.server.shutdown()
        cls.server.server_close()
        cls.ctl.shutdown()
        cls.ctl.server_close()

    def control(self, command: str) -> str:
        with socket.create_connection(("127.0.0.1", self.ctl_port), 2.0) as sock:
            sock.recv(1024)
            sock.sendall((command + "\n").encode())
            return sock.recv(4096).decode().strip()

    def setUp(self):
        self.control("clear_zero")
        self.control("gross 12.345")
        self.control("tare 0")
        self.control("stable 1")
        self.control("silence 0")
        self.control("error 0")
        self.config = AppConfig(
            autostart=False,
            poll_interval_ms=100,
            terminals=[TerminalConfig(name="Весы", kind="ethernet",
                                      host="127.0.0.1", port=self.port, address=1)],
        )
        self.manager = TerminalManager(self.config)
        self.addCleanup(self.manager.stop)

    def snapshot_online(self):
        def ready():
            snap = self.manager.snapshot(0)
            return snap if (snap is not None and snap.online) else None

        return wait_for(ready)

    def test_polling_gives_gross_and_net(self):
        self.manager.start()
        snap = self.snapshot_online()
        self.assertIsNotNone(snap, "нет данных от терминала")
        self.assertAlmostEqual(snap.gross, 12.345)
        self.assertAlmostEqual(snap.net, 12.345)
        self.assertTrue(snap.stable)

    def test_tare_zeroes_device(self):
        """Команда тарирования обнуляет сам прибор (C0h)."""
        self.manager.start()
        self.assertIsNotNone(self.snapshot_online())

        snap = self.manager.tare(0)
        self.assertEqual(snap.tare_error, "")
        self.assertAlmostEqual(snap.gross, 0.0)
        self.assertAlmostEqual(snap.net, 0.0)
        self.assertIsNotNone(snap.last_tare_at)

        # Нуль прибора перенесён на 12.345 кг: 15 кг груза дадут 2.655 кг.
        self.control("gross 15.000")
        time.sleep(0.5)
        snap = self.manager.snapshot(0)
        self.assertAlmostEqual(snap.gross, 2.655, places=3)
        self.assertAlmostEqual(snap.net, 2.655, places=3)

        # Повторное тарирование снова обнуляет прибор.
        snap = self.manager.tare(0)
        self.assertAlmostEqual(snap.gross, 0.0)

    def test_tare_without_polling_fails(self):
        with self.assertRaises(ValueError):
            self.manager.tare(0)

    def test_tare_without_link_fails(self):
        self.manager.start()
        self.assertIsNotNone(self.snapshot_online())
        self.control("silence 1")
        time.sleep(0.6)
        with self.assertRaises(ValueError):
            self.manager.tare(0)
        snap = self.manager.snapshot(0)
        self.assertTrue(snap.tare_error)

    def test_offline_reported(self):
        self.manager.start()
        self.assertIsNotNone(self.snapshot_online())
        self.control("silence 1")
        wait_for(lambda: (self.manager.snapshot(0) or None) and not self.manager.snapshot(0).online,
                 timeout=5.0)
        snap = self.manager.snapshot(0)
        self.assertFalse(snap.online)
        self.assertTrue(snap.error)

    def test_stopped_polling_is_not_online(self):
        self.manager.start()
        self.assertIsNotNone(self.snapshot_online())
        self.manager.stop()
        time.sleep(0.2)
        snap = self.manager.snapshot(0)
        self.assertFalse(snap.online)


if __name__ == "__main__":
    unittest.main()
