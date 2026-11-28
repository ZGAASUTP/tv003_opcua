"""Эмулятор весоизмерительного терминала ТВ-003/05Н (протокол «Тензо-М»).

Небольшая программа для проверки OPC UA-шлюза и любых клиентов без реальных
весов: поднимает TCP-сервер, отвечает на кадры протокола «Тензо-М» и позволяет
менять вес из окна.

Запуск:  python -m app.emulator      (или VesyEmulator.exe в поставке)

Что умеет:
  * задать порт и запустить/остановить приём;
  * менять вес БРУТТО и НЕТТО (тара пересчитывается автоматически);
  * реагировать на команду C0h «Обнулить показания» — как настоящий прибор;
  * отвечать на C2h (нетто), C3h (брутто), BFh (состояние), A1h (серийный номер);
  * показывать журнал принятых команд и отправленных ответов.
"""

from __future__ import annotations

import queue
import socketserver
import threading
import tkinter as tk
from dataclasses import dataclass, field
from datetime import datetime
from tkinter import messagebox, ttk

from . import protocol as p


# --------------------------------------------------------------------------
# Состояние «прибора»
# --------------------------------------------------------------------------


@dataclass
class ScaleState:
    """Вес и настройки эмулятора (доступ под lock)."""

    address: int = 1
    decimals: int = 3
    serial: int = 123456
    stable: bool = True
    net_mode: bool = False
    lock: threading.Lock = field(default_factory=threading.Lock)
    #: «Сырая» нагрузка на весах и смещение нуля (команда C0h)
    _load: float = 0.0
    _zero: float = 0.0
    tare: float = 0.0

    # --- показания ---------------------------------------------------------

    @property
    def gross(self) -> float:
        return round(self._load - self._zero, self.decimals)

    @property
    def net(self) -> float:
        return round(self.gross - self.tare, self.decimals)

    #: Максимум, который помещается в 3 байта BCD (6 десятичных разрядов)
    MAX_RAW = 999999

    @property
    def max_weight(self) -> float:
        return self.MAX_RAW / 10 ** self.decimals

    def _ensure_fits(self, value: float) -> None:
        """Проверить, что вес помещается в 6 разрядов при текущей точности."""
        raw = int(round(abs(value) * 10 ** self.decimals))
        if raw > self.MAX_RAW:
            raise ValueError(
                f"{value:.{self.decimals}f} кг не помещается в 6 разрядов при "
                f"{self.decimals} знаках после запятой (максимум "
                f"{self.max_weight:.{self.decimals}f} кг). Уменьшите точность."
            )

    def set_gross(self, value: float) -> None:
        """Задать показание БРУТТО (с учётом уже установленного нуля)."""
        self._ensure_fits(value)
        old = self._load
        self._load = round(value + self._zero, self.decimals)
        try:
            self._ensure_fits(self.net)
        except ValueError:
            self._load = old
            raise

    def set_net(self, value: float) -> None:
        """Задать НЕТТО: тара пересчитывается от текущего БРУТТО."""
        self._ensure_fits(value)
        self.tare = round(self.gross - value, self.decimals)

    def set_decimals(self, decimals: int) -> None:
        """Сменить число знаков после запятой, если текущий вес помещается."""
        decimals = max(0, min(3, int(decimals)))
        old = self.decimals
        self.decimals = decimals
        try:
            self._ensure_fits(self.gross)
            self._ensure_fits(self.net)
        except ValueError:
            self.decimals = old
            raise

    def zero(self) -> None:
        """Команда C0h: перенести нуль на текущую нагрузку."""
        self._zero = self._load

    def reset_zero(self) -> None:
        """Вернуть нуль в исходное положение (для удобства отладки)."""
        self._zero = 0.0

    # --- кадры -------------------------------------------------------------

    def con_byte(self) -> int:
        con = self.decimals & p.CON_DECIMALS_MASK
        if self.stable:
            con |= p.CON_STABLE
        return con

    def status_byte(self) -> int:
        return p.STATUS_NET_MODE if self.net_mode else 0

    def _weight_bytes(self, value: float) -> bytes:
        negative = value < 0
        raw = int(round(abs(value) * 10 ** self.decimals))
        if raw > self.MAX_RAW:
            raise RuntimeError(f"вес {value} не помещается в 6 разрядов BCD")
        digits = f"{raw:06d}"

        def bcd(pair: str) -> int:
            return (int(pair[0]) << 4) | int(pair[1])

        b0 = bcd(digits[4:6])
        b1 = bcd(digits[2:4])
        b2 = bcd(digits[0:2])
        con = self.con_byte() | (p.CON_NEGATIVE if negative else 0)
        return bytes([b0, b1, b2, con])

    def handle(self, frame: p.Frame) -> bytes | None:
        """Ответить на кадр запроса (или None, если адрес чужой)."""
        with self.lock:
            if frame.address not in (self.address, 0):
                return None
            cop = frame.cop
            if cop == p.COP_GET_NET:
                return self._reply(cop, self._weight_bytes(self.net))
            if cop == p.COP_GET_GROSS:
                return self._reply(cop, self._weight_bytes(self.gross))
            if cop == p.COP_GET_SYSTEM_STATE:
                return self._reply(cop, bytes([self.status_byte()]))
            if cop == p.COP_GET_SERIAL:
                return self._reply(
                    cop,
                    bytes([(self.serial >> 16) & 0xFF, (self.serial >> 8) & 0xFF, self.serial & 0xFF]),
                )
            if cop == p.COP_ZERO:
                self.zero()
                return self._reply(cop)
            return self._reply(p.COP_UNSUPPORTED, b"TB003/05N V1.05")

    def _reply(self, cop: int, data: bytes = b"") -> bytes:
        return p.build_frame(self.address, cop, data, use_crc=True)


# --------------------------------------------------------------------------
# TCP-сервер
# --------------------------------------------------------------------------


class _Handler(socketserver.BaseRequestHandler):
    server: "EmulatorServer"

    def setup(self) -> None:
        self.server.log(f"клиент {self.client_address[0]}:{self.client_address[1]} подключился")

    def finish(self) -> None:
        self.server.log(f"клиент {self.client_address[0]}:{self.client_address[1]} отключился")

    def handle(self) -> None:
        buffer = b""
        while True:
            try:
                chunk = self.request.recv(1024)
            except OSError:
                return
            if not chunk:
                return
            buffer += chunk
            while True:
                try:
                    frame, rest = p.parse_frame(buffer, use_crc=True)
                except p.TensoError as exc:
                    self.server.log(f"ошибка кадра: {exc}")
                    buffer = b""
                    break
                if frame is None:
                    buffer = rest
                    break
                buffer = rest
                reply = self.server.state.handle(frame)
                if reply is None:
                    continue
                self.server.log(self._describe(frame, reply))
                # C0h меняет показания — попросим окно перечитать поля.
                if frame.cop == p.COP_ZERO and self.server.on_change is not None:
                    self.server.on_change()
                try:
                    self.request.sendall(reply)
                except OSError:
                    return

    @staticmethod
    def _describe(frame: p.Frame, reply: bytes) -> str:
        names = {
            p.COP_GET_NET: "C2h нетто",
            p.COP_GET_GROSS: "C3h брутто",
            p.COP_GET_SYSTEM_STATE: "BFh состояние",
            p.COP_GET_SERIAL: "A1h серийный номер",
            p.COP_ZERO: "C0h обнуление",
        }
        name = names.get(frame.cop, f"COP 0x{frame.cop:02X}")
        result = ""
        if frame.cop in (p.COP_GET_NET, p.COP_GET_GROSS) and len(reply) >= 6:
            try:
                weight = p.decode_weight(reply[3:-3])
                result = f" → {weight.value:.{weight.decimals}f} кг"
            except Exception:
                pass
        return f"{name}{result}"


class EmulatorServer(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True

    def __init__(self, addr: tuple[str, int], state: ScaleState, log, on_change=None):
        self.state = state
        self.log = log
        self.on_change = on_change
        super().__init__(addr, _Handler)

    def handle_error(self, request, client_address) -> None:  # pragma: no cover
        self.log(f"ошибка обработки {client_address}")


# --------------------------------------------------------------------------
# Окно
# --------------------------------------------------------------------------


class EmulatorApp(tk.Tk):
    def __init__(self, port: int = 4001, autostart: bool = False) -> None:
        super().__init__()
        self.title("Эмулятор ТВ-003/05Н — протокол «Тензо-М»")
        self.geometry("660x560")
        self.minsize(620, 500)

        self.state = ScaleState()
        self.server: EmulatorServer | None = None
        self._thread: threading.Thread | None = None
        self._log_queue: "queue.Queue[str]" = queue.Queue()
        self._refresh_needed = threading.Event()

        self.var_port = tk.IntVar(value=port)
        self.var_gross = tk.StringVar(value="0.000")
        self.var_net = tk.StringVar(value="0.000")
        self.var_tare = tk.StringVar(value="0.000")
        self.var_decimals = tk.IntVar(value=self.state.decimals)
        self.var_stable = tk.BooleanVar(value=True)
        self.var_net_mode = tk.BooleanVar(value=False)
        self.var_status = tk.StringVar(value="Сервер остановлен")

        self._build()
        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self.after(100, self._drain_log)
        if autostart:
            self.after(300, self.start_server)

    # --- интерфейс ---------------------------------------------------------

    def _build(self) -> None:
        top = ttk.LabelFrame(self, text="TCP-сервер", padding=10)
        top.pack(fill="x", padx=10, pady=(10, 6))

        ttk.Label(top, text="Порт:").grid(row=0, column=0, sticky="w")
        ttk.Spinbox(top, from_=1, to=65535, width=8, textvariable=self.var_port).grid(
            row=0, column=1, sticky="w", padx=(4, 12))
        self.btn_start = ttk.Button(top, text="▶ Запустить", command=self.start_server)
        self.btn_start.grid(row=0, column=2, sticky="w")
        self.btn_stop = ttk.Button(top, text="■ Остановить", command=self.stop_server, state="disabled")
        self.btn_stop.grid(row=0, column=3, sticky="w", padx=6)
        ttk.Label(top, textvariable=self.var_status, foreground="#0a4a8a").grid(
            row=1, column=0, columnspan=4, sticky="w", pady=(8, 0))

        weight = ttk.LabelFrame(self, text="Показания", padding=10)
        weight.pack(fill="x", padx=10, pady=6)

        ttk.Label(weight, text="Брутто, кг:").grid(row=0, column=0, sticky="w", pady=4)
        ttk.Entry(weight, textvariable=self.var_gross, width=12).grid(row=0, column=1, sticky="w", padx=6)
        ttk.Button(weight, text="Применить", command=self.apply_gross).grid(row=0, column=2, sticky="w")

        ttk.Label(weight, text="Нетто, кг:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(weight, textvariable=self.var_net, width=12).grid(row=1, column=1, sticky="w", padx=6)
        ttk.Button(weight, text="Применить", command=self.apply_net).grid(row=1, column=2, sticky="w")

        ttk.Label(weight, text="Тара, кг:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Label(weight, textvariable=self.var_tare, foreground="#555").grid(
            row=2, column=1, sticky="w", padx=6)

        options = ttk.Frame(weight)
        options.grid(row=3, column=0, columnspan=3, sticky="w", pady=(8, 0))
        ttk.Checkbutton(options, text="Вес стабилен", variable=self.var_stable,
                        command=self.apply_flags).pack(side="left")
        ttk.Checkbutton(options, text="Режим НЕТТО", variable=self.var_net_mode,
                        command=self.apply_flags).pack(side="left", padx=16)
        ttk.Button(options, text="Сбросить нуль", command=self.reset_zero).pack(side="left", padx=8)
        ttk.Label(options, text="Знаков после запятой:").pack(side="left", padx=(20, 4))
        self.cmb_decimals = ttk.Combobox(
            options, textvariable=self.var_decimals, values=[0, 1, 2, 3], width=3,
            state="readonly",
        )
        self.cmb_decimals.pack(side="left")
        self.cmb_decimals.bind("<<ComboboxSelected>>", lambda _e: self.apply_decimals())

        log_frame = ttk.LabelFrame(self, text="Журнал обмена", padding=8)
        log_frame.pack(fill="both", expand=True, padx=10, pady=(6, 10))
        self.txt_log = tk.Text(log_frame, height=12, state="disabled", font=("Consolas", 9))
        scroll = ttk.Scrollbar(log_frame, orient="vertical", command=self.txt_log.yview)
        self.txt_log.configure(yscrollcommand=scroll.set)
        self.txt_log.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        hint = ttk.Label(
            self,
            text="C0h «обнулить» переносит нуль на текущую нагрузку — как кнопка на приборе.",
            foreground="#666",
        )
        hint.pack(fill="x", padx=12, pady=(0, 8))

    # --- сервер ------------------------------------------------------------

    def start_server(self) -> None:
        if self.server is not None:
            return
        try:
            port = int(self.var_port.get())
        except (tk.TclError, ValueError):
            messagebox.showerror("Порт", "Укажите номер порта.")
            return
        try:
            self.server = EmulatorServer(
                ("0.0.0.0", port), self.state, self._log, on_change=self._refresh_needed.set
            )
        except OSError as exc:
            messagebox.showerror("Порт", f"Не удалось занять порт {port}:\n{exc}")
            self.server = None
            return
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.var_status.set(f"Слушаю 0.0.0.0:{port}")
        self._log(f"сервер запущен на порту {port}")

    def stop_server(self) -> None:
        if self.server is None:
            return
        self.server.shutdown()
        self.server.server_close()
        self.server = None
        self._thread = None
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self.var_status.set("Сервер остановлен")
        self._log("сервер остановлен")

    # --- вес ---------------------------------------------------------------

    def _refresh_fields(self) -> None:
        with self.state.lock:
            self.var_gross.set(f"{self.state.gross:.{self.state.decimals}f}")
            self.var_net.set(f"{self.state.net:.{self.state.decimals}f}")
            self.var_tare.set(f"{self.state.tare:.{self.state.decimals}f}")

    def apply_gross(self) -> None:
        try:
            value = float(self.var_gross.get().replace(",", "."))
        except ValueError:
            messagebox.showerror("Вес", "Брутто должно быть числом.")
            return
        with self.state.lock:
            try:
                self.state.set_gross(value)
            except ValueError as exc:
                messagebox.showwarning("Вес", str(exc))
                self._refresh_fields()
                return
        self._refresh_fields()
        self._log(f"брутто := {value:.{self.state.decimals}f} кг")

    def apply_net(self) -> None:
        try:
            value = float(self.var_net.get().replace(",", "."))
        except ValueError:
            messagebox.showerror("Вес", "Нетто должно быть числом.")
            return
        with self.state.lock:
            try:
                self.state.set_net(value)
            except ValueError as exc:
                messagebox.showwarning("Вес", str(exc))
                self._refresh_fields()
                return
        self._refresh_fields()
        self._log(f"нетто := {value:.{self.state.decimals}f} кг")

    def apply_decimals(self) -> None:
        value = int(self.var_decimals.get())
        with self.state.lock:
            try:
                self.state.set_decimals(value)
            except ValueError as exc:
                messagebox.showwarning("Точность", str(exc))
                self.var_decimals.set(self.state.decimals)
                return
        self._refresh_fields()
        self._log(f"точность: {self.state.decimals} знака(ов) после запятой")

    def apply_flags(self) -> None:
        with self.state.lock:
            self.state.stable = bool(self.var_stable.get())
            self.state.net_mode = bool(self.var_net_mode.get())

    def reset_zero(self) -> None:
        with self.state.lock:
            self.state.reset_zero()
        self._refresh_fields()
        self._log("нуль возвращён в исходное положение")

    # --- журнал ------------------------------------------------------------

    def _log(self, message: str) -> None:
        self._log_queue.put(f"{datetime.now():%H:%M:%S}  {message}")

    def _drain_log(self) -> None:
        if self._refresh_needed.is_set():
            self._refresh_needed.clear()
            self._refresh_fields()
        try:
            while True:
                line = self._log_queue.get_nowait()
                self.txt_log.configure(state="normal")
                self.txt_log.insert("end", line + "\n")
                self.txt_log.see("end")
                self.txt_log.configure(state="disabled")
        except queue.Empty:
            pass
        self.after(100, self._drain_log)

    def _on_close(self) -> None:
        try:
            self.stop_server()
        finally:
            self.destroy()


def main() -> None:
    import argparse

    parser = argparse.ArgumentParser(description="Эмулятор ТВ-003/05Н (протокол «Тензо-М»)")
    parser.add_argument("--port", type=int, default=4001, help="TCP-порт для приёма кадров")
    parser.add_argument("--start", action="store_true", help="сразу запустить сервер")
    parser.add_argument("--gross", type=float, default=0.0, help="начальный вес БРУТТО, кг")
    parser.add_argument("--decimals", type=int, default=3, help="знаков после запятой (0…3)")
    parser.add_argument("--tare", type=float, default=0.0, help="начальная тара, кг")
    args = parser.parse_args()
    app = EmulatorApp(port=args.port, autostart=args.start)
    with app.state.lock:
        try:
            app.state.set_decimals(args.decimals)
            app.state.tare = args.tare
            app.state.set_gross(args.gross)
        except ValueError as exc:
            messagebox.showwarning("Эмулятор", str(exc))
    app.var_decimals.set(app.state.decimals)
    app._refresh_fields()
    app.mainloop()


if __name__ == "__main__":
    main()
