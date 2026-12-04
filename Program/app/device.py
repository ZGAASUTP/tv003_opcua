"""Опрос весоизмерительного преобразователя ТВ-003/05Н."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Optional

from . import protocol as p
from .protocol import Frame, TensoError, Weight
from .transports import Transport, TransportError

log = logging.getLogger(__name__)


@dataclass
class Reading:
    """Снимок состояния прибора для публикации в OPC UA."""

    net: Optional[Weight] = None
    gross: Optional[Weight] = None
    status: Optional[p.SystemStatus] = None
    timestamp: datetime = field(default_factory=datetime.now)
    ok: bool = False
    error: Optional[str] = None

    @property
    def tare(self) -> Optional[float]:
        if self.net is None or self.gross is None:
            return None
        return round(self.gross.value - self.net.value, self.net.decimals)


class TensoDevice:
    def __init__(
        self,
        transport: Transport,
        address: int = 1,
        use_crc: bool = True,
        response_timeout: float = 0.4,
        retries: int = 2,
        inter_frame_delay: float = 0.02,
    ):
        self.transport = transport
        self.address = address
        self.use_crc = use_crc
        self.response_timeout = response_timeout
        self.retries = max(1, retries)
        self.inter_frame_delay = inter_frame_delay
        self._lock = threading.Lock()
        self._open = False

        # диагностика
        self.tx_frames = 0
        self.rx_frames = 0
        self.crc_errors = 0
        self.timeouts = 0
        self.last_error: Optional[str] = None
        self.last_success: Optional[datetime] = None
        self.consecutive_errors = 0

    # --- служебное ---------------------------------------------------------

    def open(self) -> None:
        if not self._open:
            self.transport.open()
            self._open = True

    def close(self) -> None:
        if self._open:
            self.transport.close()
            self._open = False

    @property
    def is_open(self) -> bool:
        return self._open

    def _transact(self, cop: int, data: bytes = b"") -> Frame:
        """Отправить запрос и дождаться ответа именно с этим COP.

        Прибор может параллельно отдавать поток кадров (например, C3h), поэтому
        кадры с другим COP и битые кадры пропускаем, а не считаем ошибкой —
        иначе ответ на C2h теряется среди потока.
        """
        request = p.build_frame(self.address, cop, data, use_crc=self.use_crc)
        last_exc: Optional[Exception] = None
        saw_crc: Optional[p.CrcError] = None

        for attempt in range(1, self.retries + 1):
            frame: Optional[Frame] = None
            buffer = b""
            with self._lock:
                try:
                    self.transport.reset_input()
                    self.transport.write(request)
                    self.tx_frames += 1
                    deadline = time.monotonic() + self.response_timeout
                    while time.monotonic() < deadline:
                        chunk = self.transport.read(max(0.01, deadline - time.monotonic()))
                        if chunk:
                            buffer += chunk
                        while True:
                            try:
                                candidate, rest = p.parse_frame(buffer, use_crc=self.use_crc)
                            except p.CrcError as exc:
                                self.crc_errors += 1
                                last_exc = exc
                                saw_crc = exc
                                buffer = buffer[1:] if buffer else b""
                                continue
                            except p.TensoError as exc:
                                last_exc = exc
                                buffer = buffer[1:] if buffer else b""
                                continue
                            if candidate is None:
                                buffer = rest
                                break
                            buffer = rest
                            if candidate.address != self.address:
                                log.debug("кадр от чужого адреса %d", candidate.address)
                                continue
                            if candidate.cop == p.COP_ERROR:
                                code = candidate.data[0] if candidate.data else None
                                raise TensoError(code)
                            if candidate.cop == p.COP_UNSUPPORTED:
                                raise TensoError(message=f"прибор не поддерживает COP 0x{cop:02X}")
                            if candidate.cop != cop:
                                log.debug("пропускаю кадр COP 0x%02X", candidate.cop)
                                continue
                            frame = candidate
                            break
                        if frame is not None:
                            break
                    if frame is None:
                        self.timeouts += 1
                        if saw_crc is not None:
                            raise saw_crc
                        raise TimeoutError(
                            f"нет ответа на COP 0x{cop:02X} за {self.response_timeout*1000:.0f} мс"
                        )
                except TimeoutError as exc:
                    last_exc = exc
                    log.debug("таймаут: %s", exc)
                    continue
                finally:
                    if self.inter_frame_delay:
                        time.sleep(self.inter_frame_delay)
            self.rx_frames += 1
            return frame

        assert last_exc is not None
        raise last_exc

    def read_passive(self, window: float = 0.6) -> Reading:
        """Только приём: разобрать поток кадров, ничего не отправляя прибору.

        Используется, когда прибор сам передаёт данные (инициативная передача)
        или когда в линии уже есть ведущий, которому нельзя мешать запросами.
        """
        reading = Reading()
        deadline = time.monotonic() + max(0.05, window)
        buffer = b""
        while time.monotonic() < deadline:
            chunk = self.transport.read(max(0.01, deadline - time.monotonic()))
            if not chunk:
                continue
            buffer += chunk
            while True:
                try:
                    frame, rest = p.parse_frame(buffer, use_crc=self.use_crc)
                except p.TensoError:
                    buffer = buffer[1:] if buffer else b""
                    continue
                if frame is None:
                    buffer = rest
                    break
                buffer = rest
                self.rx_frames += 1
                if frame.address != self.address:
                    continue
                if frame.cop == p.COP_GET_NET and frame.data:
                    reading.net = p.decode_weight(frame.data)
                elif frame.cop == p.COP_GET_GROSS and frame.data:
                    reading.gross = p.decode_weight(frame.data)
                elif frame.cop == p.COP_GET_SYSTEM_STATE and frame.data:
                    reading.status = p.decode_status(frame.data[0])
        reading.ok = reading.net is not None or reading.gross is not None
        reading.timestamp = time.time()
        if not reading.ok:
            reading.error = "прибор не передал ни одного кадра"
        return reading

    # --- команды -----------------------------------------------------------

    def read_net(self) -> Weight:
        return p.decode_weight(self._transact(p.COP_GET_NET).data)

    def read_gross(self) -> Weight:
        return p.decode_weight(self._transact(p.COP_GET_GROSS).data)

    def read_status(self) -> p.SystemStatus:
        data = self._transact(p.COP_GET_SYSTEM_STATE).data
        if not data:
            raise TensoError(message="пустой ответ состояния")
        return p.decode_status(data[0])

    def read_serial(self) -> int:
        return p.decode_serial(self._transact(p.COP_GET_SERIAL).data)

    def zero(self) -> None:
        """Обнулить показания веса (COP C0h). Не тара."""
        self._transact(p.COP_ZERO)

    def read(self, with_gross: bool = True, with_status: bool = True) -> Reading:
        """Один цикл опроса: НЕТТО + (БРУТТО) + (состояние)."""
        reading = Reading()
        try:
            reading.net = self.read_net()
            if with_gross:
                reading.gross = self.read_gross()
            if with_status:
                reading.status = self.read_status()
            reading.ok = True
            self.last_success = datetime.now()
            self.last_error = None
        except (TensoError, TransportError, OSError, TimeoutError) as exc:
            reading.ok = False
            reading.error = str(exc)
            self.last_error = reading.error
            log.warning("опрос не удался: %s", exc)
        reading.timestamp = datetime.now()
        return reading
