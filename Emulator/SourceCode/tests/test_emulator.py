import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import protocol as p  # noqa: E402
from app.emulator import EmulatorServer, ScaleState  # noqa: E402


class ScaleStateTests(unittest.TestCase):
    def setUp(self):
        self.state = ScaleState()
        self.state.set_gross(12.345)

    def ask(self, cop: int) -> bytes:
        frame, _ = p.parse_frame(p.build_frame(1, cop))
        raw = self.state.handle(frame)
        self.assertIsNotNone(raw)
        return raw

    def test_net_and_gross(self):
        self.state.set_net(10.0)
        net, _ = p.parse_frame(self.ask(p.COP_GET_NET))
        self.assertAlmostEqual(p.decode_weight(net.data).value, 10.0)
        gross, _ = p.parse_frame(self.ask(p.COP_GET_GROSS))
        self.assertAlmostEqual(p.decode_weight(gross.data).value, 12.345)

    def test_zero_command_moves_zero(self):
        self.state.set_net(12.345)  # тара 0
        answer, _ = p.parse_frame(self.ask(p.COP_ZERO))
        self.assertEqual(answer.cop, p.COP_ZERO)
        self.assertAlmostEqual(self.state.gross, 0.0)
        self.assertAlmostEqual(self.state.net, 0.0)
        self.state.set_gross(5.0)
        self.assertAlmostEqual(self.state.gross, 5.0)

    def test_status_and_serial(self):
        self.state.net_mode = True
        status, _ = p.parse_frame(self.ask(p.COP_GET_SYSTEM_STATE))
        self.assertTrue(status.data[0] & p.STATUS_NET_MODE)
        serial, _ = p.parse_frame(self.ask(p.COP_GET_SERIAL))
        self.assertEqual(p.decode_serial(serial.data), 123456)

    def test_unknown_command(self):
        answer, _ = p.parse_frame(self.ask(0x77))
        self.assertEqual(answer.cop, p.COP_UNSUPPORTED)

    def test_other_address_ignored(self):
        frame, _ = p.parse_frame(p.build_frame(5, p.COP_GET_NET))
        self.assertIsNone(self.state.handle(frame))

    def test_negative_weight(self):
        self.state.set_gross(0.0)
        self.state.set_net(-1.5)
        net, _ = p.parse_frame(self.ask(p.COP_GET_NET))
        weight = p.decode_weight(net.data)
        self.assertAlmostEqual(weight.value, -1.5)
        self.assertTrue(weight.negative)

    def test_overflow_is_rejected_not_truncated(self):
        """1200 кг при 3 знаках — это 7 разрядов, прибор так не умеет."""
        with self.assertRaises(ValueError):
            self.state.set_gross(1200.0)
        self.assertAlmostEqual(self.state.gross, 12.345)

        self.state.set_decimals(2)
        self.state.set_gross(1200.0)
        gross, _ = p.parse_frame(self.ask(p.COP_GET_GROSS))
        weight = p.decode_weight(gross.data)
        self.assertAlmostEqual(weight.value, 1200.0)
        self.assertEqual(weight.decimals, 2)

        # обратно на 3 знака при таком весе уже нельзя
        with self.assertRaises(ValueError):
            self.state.set_decimals(3)
        self.assertEqual(self.state.decimals, 2)


class EmulatorTcpTests(unittest.TestCase):
    def setUp(self):
        self.state = ScaleState()
        self.state.set_gross(12.345)
        self.server = EmulatorServer(("127.0.0.1", 0), self.state, lambda _msg: None)
        self.port = self.server.server_address[1]
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        time.sleep(0.2)
        self.sock = socket.create_connection(("127.0.0.1", self.port), 2.0)
        self.addCleanup(self.sock.close)
        self.addCleanup(self.server.server_close)
        self.addCleanup(self.server.shutdown)

    def request(self, cop: int) -> p.Frame:
        self.sock.sendall(p.build_frame(1, cop))
        data = self.sock.recv(1024)
        frame, _ = p.parse_frame(data)
        self.assertIsNotNone(frame)
        return frame

    def test_reads_and_zero_over_tcp(self):
        net = p.decode_weight(self.request(p.COP_GET_NET).data)
        self.assertAlmostEqual(net.value, 12.345)
        gross = p.decode_weight(self.request(p.COP_GET_GROSS).data)
        self.assertAlmostEqual(gross.value, 12.345)
        self.assertEqual(self.request(p.COP_ZERO).cop, p.COP_ZERO)
        self.assertAlmostEqual(p.decode_weight(self.request(p.COP_GET_GROSS).data).value, 0.0)


if __name__ == "__main__":
    unittest.main()
