"""Опрос терминалов: один поток на прибор, общий снимок состояния.

Менеджер — единственный владелец последовательных портов и TCP-соединений.
И окно, и OPC UA-сервер берут данные только отсюда, поэтому прибор никогда
не опрашивается двумя процессами одновременно (это важно для RS-485).

Тарирование:
  * терминал (кнопка «Тара» на приборе) — прибор сам вычитает тару и отдаёт
    вес НЕТТО командой C2h;
  * программная тара (кнопка в окне или тег TareOffset в OPC UA) — менеджер
    запоминает текущий вес НЕТТО прибора и вычитает его дальше.
Итоговый вес = НЕТТО прибора − программная тара.
"""

from __future__ import annotations

import logging
import queue
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime
from typing import Callable, Optional

from .device import Reading, TensoDevice
from .factory import build_device
from .model import AppConfig, TerminalConfig

log = logging.getLogger(__name__)


@dataclass(frozen=True)
class Snapshot:
    """Неизменяемый срез состояния одного терминала."""

    index: int
    name: str
    connection: str
    address: int
    online: bool
    gross: Optional[float]
    device_net: Optional[float]
    net: Optional[float]
    tare: Optional[float]
    last_tare_at: Optional[datetime]
    decimals: int
    stable: bool
    overload: bool
    error: str
    timestamp: datetime
    frames_sent: int = 0
    frames_received: int = 0
    crc_errors: int = 0
    timeouts: int = 0
    tare_error: str = ""


class TerminalRuntime:
    """Изменяемое состояние терминала (под общим замком менеджера)."""

    def __init__(self, index: int, cfg: TerminalConfig):
        self.index = index
        self.cfg = cfg
        self.device: Optional[TensoDevice] = None
        self.reading: Optional[Reading] = None
        self.reading_at: Optional[datetime] = None
        self.last_tare_at: Optional[datetime] = None
        self.tare_error: str = ""
        self.thread: Optional[threading.Thread] = None
        self.errors = 0


class TerminalManager:
    def __init__(self, config: AppConfig, on_config_change: Callable[[], None] | None = None):
        self.config = config
        self.on_config_change = on_config_change
        self.lock = threading.RLock()
        self.updates: "queue.Queue[Snapshot]" = queue.Queue(maxsize=1000)
        self.runtimes: list[TerminalRuntime] = [
            TerminalRuntime(i, cfg) for i, cfg in enumerate(config.terminals)
        ]
        self._stop = threading.Event()
        self._running = False

    # --- жизненный цикл ----------------------------------------------------

    @property
    def running(self) -> bool:
        return self._running

    def start(self) -> None:
        """Запустить опрос всех терминалов."""
        if self._running:
            return
        self._stop = threading.Event()
        for runtime in self.runtimes:
            runtime.thread = threading.Thread(
                target=self._worker,
                args=(runtime,),
                name=f"poll-{runtime.index}",
                daemon=True,
            )
            runtime.thread.start()
        self._running = True
        log.info("опрос запущен: %d терминал(ов), период %d мс",
                 len(self.runtimes), self.config.poll_interval_ms)

    def stop(self) -> None:
        """Остановить опрос и закрыть каналы."""
        if not self._running:
            return
        self._stop.set()
        for runtime in self.runtimes:
            if runtime.thread is not None:
                runtime.thread.join(timeout=2.0)
                runtime.thread = None
        with self.lock:
            for runtime in self.runtimes:
                if runtime.device is not None:
                    runtime.device.close()
        self._running = False
        log.info("опрос остановлен")

    # --- рабочий цикл ------------------------------------------------------

    def _worker(self, runtime: TerminalRuntime) -> None:
        interval = max(0.1, self.config.poll_interval_ms / 1000.0)
        while not self._stop.is_set():
            started = time.monotonic()
            reading = self._read_once(runtime)
            with self.lock:
                runtime.reading = reading
                runtime.reading_at = reading.timestamp
                runtime.errors = 0 if reading.ok else runtime.errors + 1
                snapshot = self._make_snapshot(runtime)
            # Очередь нужна только окну. Если оно не успевает (например,
            # свёрнуто), вытесняем самый старый срез, а не копим историю.
            try:
                self.updates.put_nowait(snapshot)
            except queue.Full:
                # Окно не успевает — не копим устаревшие срезы.
                try:
                    self.updates.get_nowait()
                except queue.Empty:
                    pass
                try:
                    self.updates.put_nowait(snapshot)
                except queue.Full:
                    pass
            elapsed = time.monotonic() - started
            self._stop.wait(max(0.02, interval - elapsed))

    def _read_once(self, runtime: TerminalRuntime) -> Reading:
        cfg = runtime.cfg
        try:
            if runtime.device is None:
                runtime.device = build_device(
                    cfg.to_device_cfg(),
                    response_timeout=cfg.timeout_ms / 1000.0,
                    retries=cfg.retries,
                )
            if not runtime.device.is_open:
                runtime.device.open()
            if cfg.passive:
                window = max(0.3, self.config.poll_interval_ms / 1000.0)
                return runtime.device.read_passive(window=window)
            return runtime.device.read(with_status=False)
        except Exception as exc:  # порт, сеть, протокол
            if runtime.device is not None:
                runtime.device.close()
            return Reading(ok=False, error=str(exc))

    def _make_snapshot(self, runtime: TerminalRuntime) -> Snapshot:
        reading = runtime.reading
        gross = reading.gross.value if reading and reading.gross else None
        device_net = reading.net.value if reading and reading.net else None
        decimals = 0
        if reading and reading.net:
            decimals = reading.net.decimals
        elif reading and reading.gross:
            decimals = reading.gross.decimals
        net = device_net
        tare: Optional[float] = None
        if gross is not None and net is not None:
            tare = round(gross - net, decimals)
        # В пассивном режиме кадр состояния может не приходить — берём флаги
        # из последнего кадра веса.
        weight = (reading.net or reading.gross) if reading else None
        stable = bool(reading and reading.status and reading.status.stable)
        overload = bool(reading and reading.status and reading.status.overload)
        if reading and reading.status is None and weight is not None:
            stable = bool(weight.stable)
            overload = bool(weight.overload)
        return Snapshot(
            index=runtime.index,
            name=runtime.cfg.name,
            connection=runtime.cfg.connection_text(),
            address=runtime.cfg.address,
            # После остановки опроса данные считаются недостоверными.
            online=bool(self._running and reading and reading.ok),
            gross=gross,
            device_net=device_net,
            net=net,
            tare=tare,
            last_tare_at=runtime.last_tare_at,
            decimals=decimals,
            stable=stable,
            overload=overload,
            error="" if reading is None or reading.ok else (reading.error or "ошибка"),
            timestamp=reading.timestamp if reading else datetime.now(),
            frames_sent=runtime.device.tx_frames if runtime.device else 0,
            frames_received=runtime.device.rx_frames if runtime.device else 0,
            crc_errors=runtime.device.crc_errors if runtime.device else 0,
            timeouts=runtime.device.timeouts if runtime.device else 0,
            tare_error=runtime.tare_error,
        )

    # --- чтение состояния --------------------------------------------------

    def snapshots(self) -> list[Snapshot]:
        with self.lock:
            return [self._make_snapshot(runtime) for runtime in self.runtimes]

    def snapshot(self, index: int) -> Optional[Snapshot]:
        with self.lock:
            if 0 <= index < len(self.runtimes):
                return self._make_snapshot(self.runtimes[index])
        return None

    # --- тарирование -------------------------------------------------------

    def tare(self, index: int) -> Snapshot:
        """Обнулить (затарировать) сам прибор командой C0h.

        Прибор не имеет отдельной команды «тара»: единственное аппаратное
        действие по протоколу — обнуление показаний. Оно переносит нуль на
        текущую нагрузку, поэтому с тарой на весах прибор начинает показывать
        вес груза без тары — для оператора это тот же результат, что и кнопка
        ТАРА на терминале.

        После команды показания перечитываются сразу, чтобы окно и SCADA
        увидели нуль, не дожидаясь очередного периода опроса.
        """
        with self.lock:
            runtime = self._runtime(index)
            device = runtime.device
            passive = runtime.cfg.passive
        if passive:
            raise ValueError("терминал в режиме «только приём»: команды не отправляются")
        if device is None or not device.is_open:
            raise ValueError("прибор не опрашивается — включите опрос")

        try:
            device.zero()
            reading = device.read(with_status=False)
        except Exception as exc:
            with self.lock:
                runtime.tare_error = str(exc)
            log.warning("терминал %s: обнуление не удалось: %s", runtime.cfg.name, exc)
            raise ValueError(str(exc)) from exc

        with self.lock:
            runtime.reading = reading
            runtime.reading_at = reading.timestamp
            runtime.last_tare_at = datetime.now()
            runtime.tare_error = "" if reading.ok else (reading.error or "")
            snapshot = self._make_snapshot(runtime)
        try:
            self.updates.put_nowait(snapshot)
        except queue.Full:
            pass
        log.info("терминал %s: отправлена команда обнуления (C0h)", runtime.cfg.name)
        return snapshot

    def _runtime(self, index: int) -> TerminalRuntime:
        if not 0 <= index < len(self.runtimes):
            raise IndexError(index)
        return self.runtimes[index]
