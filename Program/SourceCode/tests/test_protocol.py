import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import protocol as p  # noqa: E402


class CrcTests(unittest.TestCase):
    def test_empty(self):
        self.assertEqual(p.crc8(b""), 0)

    def test_deterministic_and_range(self):
        for data in (b"\x01", b"\x01\xc2", b"\xff\x00\xff", bytes(range(32))):
            value = p.crc8(data)
            self.assertEqual(value, p.crc8(data))
            self.assertTrue(0 <= value <= 0xFF)

    def test_single_bit_difference_changes_crc(self):
        self.assertNotEqual(p.crc8(b"\x01\xc2\x00"), p.crc8(b"\x01\xc2\x01"))

    def test_real_device_vectors(self):
        """Значения, снятые с живого ТВ-003/05Н (проверка алгоритма)."""
        self.assertEqual(p.crc8(b"\x01\xc3"), 0xE3)
        self.assertEqual(p.crc8(b"\x02\xc3"), 0xE6)
        self.assertEqual(p.crc8(b"\x01\xc2"), 0x8A)
        self.assertEqual(p.crc8(b"\x01\xc3\x00\x00\x00\x30"), 0x2C)
        self.assertEqual(p.crc8(b"\x01\xc3\x88\x08\x00\x30"), 0x2A)
        self.assertEqual(p.build_frame(1, p.COP_GET_NET), b"\xff\x01\xc2\x8a\xff\xff")

    def test_parse_real_device_frame(self):
        frame, rest = p.parse_frame(b"\xff\x01\xc3\x88\x08\x00\x30\x2a\xff\xff")
        self.assertIsNotNone(frame)
        self.assertEqual(rest, b"")
        weight = p.decode_weight(frame.data)
        self.assertAlmostEqual(weight.value, 888.0)
        self.assertTrue(weight.stable)


class FrameTests(unittest.TestCase):
    def test_build_layout(self):
        frame = p.build_frame(1, p.COP_GET_NET)
        self.assertEqual(frame[0], 0xFF)
        self.assertEqual(frame[1], 1)
        self.assertEqual(frame[2], p.COP_GET_NET)
        self.assertEqual(frame[-2:], b"\xff\xff")
        self.assertEqual(len(frame), 6)
        self.assertEqual(frame[3], p.crc8(frame[1:3]))

    def test_roundtrip(self):
        for cop, data in ((p.COP_GET_NET, b""), (p.COP_SET_POINT_LEVEL, b"\x01\x02")):
            frame = p.build_frame(5, cop, data)
            parsed, rest = p.parse_frame(frame)
            self.assertIsNotNone(parsed)
            self.assertEqual(rest, b"")
            self.assertEqual(parsed.address, 5)
            self.assertEqual(parsed.cop, cop)
            self.assertEqual(parsed.data, data)
            self.assertTrue(parsed.crc_ok)

    def test_ff_is_escaped(self):
        frame = p.build_frame(1, 0x10, b"\xff\x00")
        self.assertIn(b"\xff\xfe", frame)
        parsed, _ = p.parse_frame(frame)
        self.assertEqual(parsed.data, b"\xff\x00")

    def test_crc_mismatch_raises(self):
        frame = bytearray(p.build_frame(1, p.COP_GET_NET))
        frame[3] ^= 0xFF
        with self.assertRaises(p.CrcError):
            p.parse_frame(bytes(frame))

    def test_split_arrival(self):
        frame = p.build_frame(1, p.COP_GET_NET)
        for cut in range(1, len(frame)):
            parsed, rest = p.parse_frame(frame[:cut])
            self.assertIsNone(parsed)
            parsed, rest = p.parse_frame(frame[:cut] + frame[cut:])
            self.assertIsNotNone(parsed)


class DecodeTests(unittest.TestCase):
    def test_doc_example(self):
        # пример из документации: 05 00 00 91 -> -0.5 кг, вес успокоился
        w = p.decode_weight(bytes([0x05, 0x00, 0x00, 0x91]))
        self.assertAlmostEqual(w.value, -0.5)
        self.assertEqual(w.decimals, 1)
        self.assertTrue(w.stable)
        self.assertTrue(w.negative)
        self.assertFalse(w.overload)

    def test_zero_decimals(self):
        w = p.decode_weight(bytes([0x50, 0x00, 0x00, 0x10]))
        self.assertAlmostEqual(w.value, 50.0)
        self.assertFalse(w.negative)

    def test_three_decimals(self):
        w = p.decode_weight(bytes([0x45, 0x23, 0x01, 0x13]))
        self.assertAlmostEqual(w.value, 12.345)

    def test_overload(self):
        w = p.decode_weight(bytes([0x00, 0x00, 0x01, 0x08]))
        self.assertTrue(w.overload)

    def test_non_bcd(self):
        with self.assertRaises(p.TensoError):
            p.decode_weight(bytes([0xAB, 0x00, 0x00, 0x10]))

    def test_status_bits(self):
        st = p.decode_status(0x20)
        self.assertTrue(st.net_mode)
        self.assertFalse(st.error)

    def test_serial(self):
        self.assertEqual(p.decode_serial(bytes([0x01, 0xE2, 0x40])), 123456)

    def test_error_names(self):
        err = p.TensoError(0x03)
        self.assertIn("обнуления", str(err))


if __name__ == "__main__":
    unittest.main()
