import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import protocol as p  # noqa: E402
from app import simulator  # noqa: E402
from app.device import TensoDevice  # noqa: E402
from app.transports import TcpTransport  # noqa: E402


class DeviceIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = simulator.DeviceState(address=1, decimals=3, use_crc=True)
        cls.dev_server = simulator._TcpServer(("127.0.0.1", 0), cls.state)
        cls.ctl_server = simulator._ControlServer(("127.0.0.1", 0), cls.state)
        cls.dev_port = cls.dev_server.server_address[1]
        cls.ctl_port = cls.ctl_server.server_address[1]
        threading.Thread(target=cls.dev_server.serve_forever, daemon=True).start()
        threading.Thread(target=cls.ctl_server.serve_forever, daemon=True).start()
        time.sleep(0.2)

    @classmethod
    def tearDownClass(cls):
        cls.dev_server.shutdown()
        cls.dev_server.server_close()
        cls.ctl_server.shutdown()
        cls.ctl_server.server_close()

    def control(self, command: str) -> str:
        with socket.create_connection(("127.0.0.1", self.ctl_port), 2.0) as sock:
            sock.recv(1024)
            sock.sendall((command + "\n").encode())
            return sock.recv(4096).decode().strip()

    def make_device(self, **kwargs) -> TensoDevice:
        transport = TcpTransport("127.0.0.1", self.dev_port)
        device = TensoDevice(transport, address=1, use_crc=True, response_timeout=0.5, retries=1, **kwargs)
        device.open()
        self.addCleanup(device.close)
        return device

    def setUp(self):
        self.control("gross 0")
        self.control("tare 0")
        self.control("stable 1")
        self.control("overload 0")
        self.control("silence 0")
        self.control("error 0")
        self.control("decimals 3")
        self.control("crc 1")
        self.control("corrupt 0")

    def test_read_net_zero(self):
        device = self.make_device()
        net = device.read_net()
        self.assertAlmostEqual(net.value, 0.0)
        self.assertTrue(net.stable)
        self.assertEqual(net.decimals, 3)

    def test_tare_is_subtracted(self):
        self.control("gross 12.345")
        self.control("tare 2.000")
        device = self.make_device()
        self.assertAlmostEqual(device.read_net().value, 10.345)
        self.assertAlmostEqual(device.read_gross().value, 12.345)

    def test_full_reading(self):
        self.control("gross 7.5")
        device = self.make_device()
        reading = device.read()
        self.assertTrue(reading.ok)
        self.assertAlmostEqual(reading.net.value, 7.5)
        self.assertAlmostEqual(reading.gross.value, 7.5)
        self.assertAlmostEqual(reading.tare, 0.0)
        self.assertFalse(reading.status.net_mode)

    def test_negative_weight(self):
        self.control("tare 1.000")
        device = self.make_device()
        net = device.read_net()
        self.assertAlmostEqual(net.value, -1.0)
        self.assertTrue(net.negative)

    def test_timeout_reported(self):
        self.control("silence 1")
        device = self.make_device()
        device.response_timeout = 0.15
        reading = device.read()
        self.assertFalse(reading.ok)
        self.assertIn("нет ответа", reading.error)
        self.assertGreaterEqual(device.timeouts, 1)

    def test_device_error_reported(self):
        self.control("error 3")
        device = self.make_device()
        with self.assertRaises(p.TensoError) as ctx:
            device.read_net()
        self.assertEqual(ctx.exception.code, 3)

    def test_bad_crc_counted(self):
        self.control("corrupt 1")
        device = self.make_device()
        device.retries = 1
        with self.assertRaises(p.CrcError):
            device.read_net()
        self.assertGreaterEqual(device.crc_errors, 1)


if __name__ == "__main__":
    unittest.main()
