"""Симулятор ТВ-003/05Н (протокол «Тензо-М») для разработки без весов.

Поднимает два TCP-порта:
  * порт прибора (по умолчанию 4001) — приём кадров протокола, как у шлюза
    RS-485/Ethernet в прозрачном режиме;
  * порт управления (4002) — текстовые команды, чтобы «крутить» вес.

Пример:
    python -m app.simulator --port 4001
    # в другом окне
    python -m app.simctl --port 4002 gross 12.345
"""

from __future__ import annotations

import argparse
import logging
import math
import socketserver
import threading
import time
from typing import Optional

from . import protocol as p

log = logging.getLogger(__name__)


class DeviceState:
    """Состояние «прибора»: вес в целых единицах дискретности."""

    def __init__(self, address: int = 1, decimals: int = 3, use_crc: bool = True):
        self.lock = threading.Lock()
        self.address = address
        self.decimals = decimals
        self.use_crc = use_crc
        self.gross_raw = 0
        # Смещение нуля: команда C0h «обнулить» запоминает текущую нагрузку,
        # поэтому последующие показания считаются от неё (как у прибора).
        self.zero_offset = 0
        self.tare_raw = 0
        self.stable = True
        self.overload = False
        self.net_mode = False
        self.silence = False
        self.error_code: Optional[int] = None
        self.corrupt_crc = False
        self.response_delay = 0.0
        self.serial = 123456
        self.drift = False
        self._drift_t = 0.0

    # --- представление -----------------------------------------------------

    def _weight_bytes(self, raw: int, negative: bool) -> bytes:
        raw = abs(int(raw))
        digits = f"{raw:06d}"[-6:]

        def bcd(pair: str) -> int:
            return (int(pair[0]) << 4) | int(pair[1])

        b2, b1, b0 = bcd(digits[0:2]), bcd(digits[2:4]), bcd(digits[4:6])
        con = self.decimals & p.CON_DECIMALS_MASK
        if negative:
            con |= p.CON_NEGATIVE
        if self.stable:
            con |= p.CON_STABLE
        if self.overload:
            con |= p.CON_OVERLOAD
        return bytes([b0, b1, b2, con])

    def effective_gross(self) -> int:
        """Показание БРУТТО с учётом обнуления."""
        return self.gross_raw - self.zero_offset

    def net(self) -> tuple[int, bool]:
        diff = self.effective_gross() - self.tare_raw
        return abs(diff), diff < 0

    def status_byte(self) -> int:
        status = 0
        if self.net_mode:
            status |= p.STATUS_NET_MODE
        if self.error_code is not None:
            status |= p.STATUS_ERROR
        return status

    def tick(self) -> None:
        if not self.drift:
            return
        self._drift_t += 0.2
        self.gross_raw = int(5000 + 400 * math.sin(self._drift_t))

    def command(self, line: str) -> str:
        return _control_command(self, line)

    # --- обработка кадров --------------------------------------------------

    def handle(self, frame: p.Frame) -> Optional[bytes]:
        with self.lock:
            if self.silence:
                return None
            if self.response_delay:
                time.sleep(self.response_delay)
            if frame.address not in (self.address, 0):
                return None

            cop = frame.cop
            if cop == p.COP_GET_SYSTEM_STATE:
                return self._reply(cop, bytes([self.status_byte()]))
            if self.error_code is not None:
                return self._reply(p.COP_ERROR, bytes([self.error_code]))
            if cop == p.COP_GET_NET:
                raw, neg = self.net()
                return self._reply(cop, self._weight_bytes(raw, neg))
            if cop == p.COP_GET_GROSS:
                return self._reply(cop, self._weight_bytes(self.effective_gross(), False))
            if cop == p.COP_GET_FIXED_GROSS:
                return self._reply(cop, self._weight_bytes(self.effective_gross(), False))
            if cop == p.COP_GET_SERIAL:
                return self._reply(
                    cop,
                    bytes([(self.serial >> 16) & 0xFF, (self.serial >> 8) & 0xFF, self.serial & 0xFF]),
                )
            if cop == p.COP_ZERO:
                # Прибор не «стирает» вес, а переносит нуль на текущую нагрузку.
                self.zero_offset = self.gross_raw
                return self._reply(cop)
            if cop == p.COP_GET_ADC:
                return self._reply(cop, b"\x00\x10")
            return self._reply(p.COP_UNSUPPORTED, b"TB003/05N V1.05")

    def _reply(self, cop: int, data: bytes = b"") -> bytes:
        address = self.address
        if self.corrupt_crc:
            frame = bytearray(p.build_frame(address, cop, data, use_crc=self.use_crc))
            if self.use_crc and len(frame) >= 3:
                frame[-3] ^= 0xFF  # портим CRC, сохраняя разделители
            return bytes(frame)
        return p.build_frame(address, cop, data, use_crc=self.use_crc)


class _DeviceHandler(socketserver.BaseRequestHandler):
    server: "_TcpServer"

    def handle(self) -> None:
        buf = b""
        while True:
            try:
                chunk = self.request.recv(1024)
            except OSError:
                return
            if not chunk:
                return
            buf += chunk
            while True:
                try:
                    frame, rest = p.parse_frame(buf, use_crc=self.server.state.use_crc)
                except p.TensoError:
                    buf = b""
                    break
                if frame is None:
                    buf = rest
                    break
                buf = rest
                reply = self.server.state.handle(frame)
                log.debug("запрос %r -> %s", frame, reply.hex(" ") if reply else "нет ответа")
                if reply:
                    try:
                        self.request.sendall(reply)
                    except OSError:
                        return


class _TcpServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], state: DeviceState):
        self.state = state
        super().__init__(addr, _DeviceHandler)

    def handle_error(self, request, client_address):  # pragma: no cover
        log.exception("ошибка обработки соединения %s", client_address)


class _ControlHandler(socketserver.StreamRequestHandler):
    server: "_ControlServer"

    def handle(self) -> None:
        self.wfile.write(b"tenso-sim control ready\n")
        for raw in self.rfile:
            line = raw.decode("ascii", "replace").strip()
            if not line:
                continue
            reply = self.server.state.command(line)
            self.wfile.write((reply + "\n").encode("ascii", "replace"))


class _ControlServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], state: DeviceState):
        self.state = state
        super().__init__(addr, _ControlHandler)


def _control_command(state: DeviceState, line: str) -> str:
    parts = line.split()
    cmd = parts[0].lower()
    try:
        if cmd == "status":
            with state.lock:
                raw, neg = state.net()
                return (
                    f"gross={state.effective_gross()/10**state.decimals:.3f} "
                    f"load={state.gross_raw/10**state.decimals:.3f} "
                    f"zero={state.zero_offset/10**state.decimals:.3f} "
                    f"net={(-raw if neg else raw)/10**state.decimals:.3f} "
                    f"tare={state.tare_raw/10**state.decimals:.3f} "
                    f"stable={int(state.stable)} net_mode={int(state.net_mode)} "
                    f"silence={int(state.silence)} error={state.error_code} "
                    f"decimals={state.decimals} crc={int(state.use_crc)}"
                )
        if cmd == "clear_zero":
            with state.lock:
                state.zero_offset = 0
            return "ok"
        if cmd == "gross":
            with state.lock:
                state.gross_raw = round(float(parts[1]) * 10 ** state.decimals)
            return "ok"
        if cmd == "tare":
            with state.lock:
                state.tare_raw = round(float(parts[1]) * 10 ** state.decimals)
            return "ok"
        if cmd == "stable":
            state.stable = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "overload":
            state.overload = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "net_mode":
            state.net_mode = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "decimals":
            state.decimals = int(parts[1])
            return "ok"
        if cmd == "silence":
            state.silence = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "error":
            state.error_code = int(parts[1], 0) or None
            return "ok"
        if cmd == "crc":
            state.use_crc = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "corrupt":
            state.corrupt_crc = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "delay":
            state.response_delay = float(parts[1])
            return "ok"
        if cmd == "drift":
            state.drift = parts[1] not in ("0", "false", "off")
            return "ok"
        if cmd == "help":
            return "gross <t> | tare <t> | stable 0/1 | overload 0/1 | net_mode 0/1 | decimals <n> | clear_zero | silence 0/1 | error <code> | crc 0/1 | corrupt 0/1 | delay <s> | drift 0/1 | status"
        return f"unknown: {cmd}"
    except (IndexError, ValueError) as exc:
        return f"bad args: {exc}"


def serve(host: str, port: int, control_port: int, decimals: int, address: int, use_crc: bool) -> None:
    state = DeviceState(address=address, decimals=decimals, use_crc=use_crc)
    dev = _TcpServer((host, port), state)
    ctl = _ControlServer((host, control_port), state)

    def drift_loop() -> None:
        while True:
            time.sleep(0.2)
            with state.lock:
                state.tick()

    threading.Thread(target=drift_loop, daemon=True).start()
    threading.Thread(target=ctl.serve_forever, daemon=True).start()
    log.info("симулятор ТВ-003/05Н: %s:%d, управление %s:%d", host, port, host, control_port)
    dev.serve_forever()


def main() -> None:
    ap = argparse.ArgumentParser(description="TCP-симулятор ТВ-003/05Н (Тензо-М)")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4001)
    ap.add_argument("--control-port", type=int, default=4002)
    ap.add_argument("--address", type=int, default=1)
    ap.add_argument("--decimals", type=int, default=3)
    ap.add_argument("--no-crc", action="store_true")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(
        level=logging.DEBUG if args.verbose else logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
    )
    serve(args.host, args.port, args.control_port, args.decimals, args.address, not args.no_crc)


if __name__ == "__main__":
    main()
