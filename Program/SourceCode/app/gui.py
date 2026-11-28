"""Оконное приложение (Tkinter): весовой монитор ТВ-003/05Н.

Окно — витрина поверх общего менеджера опроса (app.manager). Тот же менеджер
отдаёт данные встроенному OPC UA-серверу, поэтому окно и SCADA видят одинаковые
значения, а COM-порт опрашивает только один процесс.

Возможности:
  * до 10 терминалов, у каждого — Ethernet (IP/порт) или RS-485
    (COM-порт, скорость, чётность, стоп-биты), адрес, CRC, таймаут, повторы;
  * БРУТТО («грязный» вес) и НЕТТО (после тарирования) по каждому терминалу;
  * тарирование: с терминала (кнопка на приборе) и программно — кнопками окна
    или тегом/методом OPC UA;
  * старт/стоп опроса, автозапуск, период опроса;
  * настройка OPC UA (включён, адрес привязки, порт) прямо из окна;
  * конфигурация в config.json рядом с программой.

Запуск:  python -m app.gui
"""

from __future__ import annotations

import json
import logging
import os
import queue
import sys
import threading
import time
import tkinter as tk
from datetime import datetime
from pathlib import Path
from tkinter import messagebox, ttk

from .manager import Snapshot, TerminalManager
from .model import (
    BAUDS,
    MAX_TERMINALS,
    PARITIES,
    AppConfig,
    OpcuaConfig,
    TerminalConfig,
    app_dir,
)
from .opcua_server import OpcuaService
from .transports import list_serial_ports

log = logging.getLogger(__name__)

CONFIG_NAME = "config.json"


# --------------------------------------------------------------------------
# Диалог настройки терминала
# --------------------------------------------------------------------------


def _set_enabled(widget: tk.Misc, enabled: bool) -> None:
    for child in widget.winfo_children():
        try:
            child.configure(state="normal" if enabled else "disabled")
        except tk.TclError:
            pass
        _set_enabled(child, enabled)


class TerminalDialog(tk.Toplevel):
    """Диалог «Настройки терминала»."""

    def __init__(self, master: "ScaleMonitorApp", cfg: TerminalConfig | None = None,
                 check_duplicate=None):
        super().__init__(master)
        self.result: TerminalConfig | None = None
        self.check_duplicate = check_duplicate
        self._testing = False
        self.src = cfg or TerminalConfig(name=f"Весы {len(master.app_cfg.terminals) + 1}")
        self.title("Настройки терминала")
        self.resizable(False, False)
        self.transient(master)

        self.var_name = tk.StringVar(value=self.src.name)
        self.var_kind = tk.StringVar(value=self.src.kind)
        self.var_host = tk.StringVar(value=self.src.host)
        self.var_port = tk.IntVar(value=self.src.port)
        self.var_com = tk.StringVar(value=self.src.com_port)
        self.var_baud = tk.IntVar(value=self.src.baudrate)
        self.var_parity = tk.StringVar(
            value=dict((code, label) for label, code in PARITIES).get(self.src.parity, "Нет")
        )
        self.var_stopbits = tk.IntVar(value=self.src.stopbits)
        self.var_address = tk.IntVar(value=self.src.address)
        self.var_crc = tk.BooleanVar(value=self.src.use_crc)
        self.var_timeout = tk.IntVar(value=self.src.timeout_ms)
        self.var_retries = tk.IntVar(value=self.src.retries)
        self.var_status = tk.StringVar(value="Проверка не выполнялась")

        self._build()
        self._update_kind()
        self.grab_set()
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())

    # --- построение --------------------------------------------------------

    def _build(self) -> None:
        pad = {"padx": 8, "pady": 4}
        body = ttk.Frame(self, padding=10)
        body.grid(row=0, column=0, sticky="nsew")

        ttk.Label(body, text="Имя терминала:").grid(row=0, column=0, sticky="w", **pad)
        ttk.Entry(body, textvariable=self.var_name, width=32).grid(
            row=0, column=1, columnspan=2, sticky="we", **pad)

        ttk.Label(body, text="Подключение:").grid(row=1, column=0, sticky="w", **pad)
        kinds = ttk.Frame(body)
        kinds.grid(row=1, column=1, columnspan=2, sticky="w", **pad)
        ttk.Radiobutton(kinds, text="Ethernet (шлюз RS-485)", value="ethernet",
                        variable=self.var_kind, command=self._update_kind).pack(side="left", padx=4)
        ttk.Radiobutton(kinds, text="RS-485 / COM", value="rs485",
                        variable=self.var_kind, command=self._update_kind).pack(side="left", padx=4)

        self.frame_eth = ttk.LabelFrame(body, text="Ethernet", padding=6)
        self.frame_eth.grid(row=2, column=0, columnspan=3, sticky="we", **pad)
        ttk.Label(self.frame_eth, text="IP-адрес / хост:").grid(row=0, column=0, sticky="w", padx=4, pady=2)
        ttk.Entry(self.frame_eth, textvariable=self.var_host, width=20).grid(
            row=0, column=1, sticky="w", padx=4, pady=2)
        ttk.Label(self.frame_eth, text="Порт:").grid(row=0, column=2, sticky="w", padx=(16, 4), pady=2)
        ttk.Spinbox(self.frame_eth, from_=1, to=65535, textvariable=self.var_port, width=8).grid(
            row=0, column=3, sticky="w", padx=4, pady=2)

        self.frame_ser = ttk.LabelFrame(body, text="RS-485", padding=6)
        self.frame_ser.grid(row=3, column=0, columnspan=3, sticky="we", **pad)
        ttk.Label(self.frame_ser, text="COM-порт:").grid(row=0, column=0, sticky="w", padx=4, pady=2)
        self.cmb_port = ttk.Combobox(self.frame_ser, textvariable=self.var_com, width=10,
                                     values=list_serial_ports())
        self.cmb_port.grid(row=0, column=1, sticky="w", padx=4, pady=2)
        ttk.Label(self.frame_ser, text="Скорость:").grid(row=0, column=2, sticky="w", padx=(16, 4), pady=2)
        self.cmb_baud = ttk.Combobox(self.frame_ser, textvariable=self.var_baud, width=8,
                                     values=BAUDS, state="readonly")
        self.cmb_baud.grid(row=0, column=3, sticky="w", padx=4, pady=2)

        ttk.Label(self.frame_ser, text="Чётность:").grid(row=1, column=0, sticky="w", padx=4, pady=2)
        self.cmb_parity = ttk.Combobox(self.frame_ser, width=10, state="readonly",
                                       textvariable=self.var_parity,
                                       values=[label for label, _ in PARITIES])
        self.cmb_parity.grid(row=1, column=1, sticky="w", padx=4, pady=2)
        ttk.Label(self.frame_ser, text="Стоп-биты:").grid(row=1, column=2, sticky="w", padx=(16, 4), pady=2)
        self.cmb_stopbits = ttk.Combobox(self.frame_ser, textvariable=self.var_stopbits, width=8,
                                         values=[1, 2], state="readonly")
        self.cmb_stopbits.grid(row=1, column=3, sticky="w", padx=4, pady=2)

        ttk.Label(body, text="Сетевой адрес:").grid(row=4, column=0, sticky="w", **pad)
        addr = ttk.Frame(body)
        addr.grid(row=4, column=1, columnspan=2, sticky="w", **pad)
        ttk.Spinbox(addr, from_=1, to=127, textvariable=self.var_address, width=6).pack(side="left")
        ttk.Checkbutton(addr, text="CRC включён", variable=self.var_crc).pack(side="left", padx=12)

        timing = ttk.Frame(body)
        timing.grid(row=5, column=0, columnspan=3, sticky="w", **pad)
        ttk.Label(timing, text="Таймаут, мс:").pack(side="left")
        ttk.Spinbox(timing, from_=50, to=5000, increment=50, textvariable=self.var_timeout,
                    width=6).pack(side="left", padx=4)
        ttk.Label(timing, text="Повторов:").pack(side="left", padx=(16, 0))
        ttk.Spinbox(timing, from_=1, to=5, textvariable=self.var_retries, width=4).pack(side="left", padx=4)

        ttk.Separator(body, orient="horizontal").grid(row=6, column=0, columnspan=3, sticky="we", pady=8)
        ttk.Label(body, textvariable=self.var_status, foreground="#555").grid(
            row=7, column=0, columnspan=3, sticky="w", padx=8)

        buttons = ttk.Frame(body)
        buttons.grid(row=8, column=0, columnspan=3, sticky="e", pady=(10, 0))
        self.btn_test = ttk.Button(buttons, text="Проверить связь", command=self._test_connection)
        self.btn_test.pack(side="left", padx=4)
        ttk.Button(buttons, text="Сохранить", command=self._ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Отмена", command=self.destroy).pack(side="left", padx=4)

    def _update_kind(self) -> None:
        eth = self.var_kind.get() == "ethernet"
        _set_enabled(self.frame_eth, eth)
        _set_enabled(self.frame_ser, not eth)
        for combo in (self.cmb_baud, self.cmb_parity, self.cmb_stopbits):
            if combo.cget("state") != "disabled":
                combo.configure(state="readonly")

    # --- действия ----------------------------------------------------------

    def _collect(self) -> TerminalConfig:
        parity_label = self.var_parity.get()
        code = dict((label, code) for label, code in PARITIES).get(parity_label, "N")
        return TerminalConfig(
            name=self.var_name.get().strip(),
            kind=self.var_kind.get(),
            host=self.var_host.get().strip(),
            port=int(self.var_port.get()),
            com_port=self.var_com.get().strip(),
            baudrate=int(self.var_baud.get()),
            parity=code,
            stopbits=int(self.var_stopbits.get()),
            address=int(self.var_address.get()),
            use_crc=bool(self.var_crc.get()),
            timeout_ms=int(self.var_timeout.get()),
            retries=int(self.var_retries.get()),
        )

    def _ok(self) -> None:
        try:
            cfg = self._collect()
        except (tk.TclError, ValueError):
            messagebox.showerror("Ошибка", "Проверьте числовые поля.", parent=self)
            return
        errors = cfg.validate()
        if errors:
            messagebox.showerror("Ошибка", "\n".join(errors), parent=self)
            return
        if self.check_duplicate is not None:
            duplicate = self.check_duplicate(cfg)
            if duplicate:
                messagebox.showerror("Ошибка", duplicate, parent=self)
                return
        self.result = cfg
        self.destroy()

    def _test_connection(self) -> None:
        if self._testing:
            return
        try:
            cfg = self._collect()
        except (tk.TclError, ValueError):
            messagebox.showerror("Ошибка", "Проверьте числовые поля.", parent=self)
            return

        self._testing = True
        self.btn_test.configure(state="disabled")
        self.var_status.set("Проверка связи…")
        results: "queue.Queue[tuple[str, bool]]" = queue.Queue()

        def work() -> None:
            from .factory import build_device

            device = build_device(cfg.to_device_cfg(), response_timeout=0.6, retries=1)
            try:
                device.open()
                net = device.read_net()
                gross = device.read_gross()
                text = (f"Связь есть. Нетто {net.value:.{net.decimals}f}, "
                        f"брутто {gross.value:.{gross.decimals}f}, адрес {cfg.address}.")
                results.put((text, True))
            except Exception as exc:
                results.put((f"Нет связи: {exc}", False))
            finally:
                device.close()

        def poll() -> None:
            try:
                text, ok = results.get_nowait()
            except queue.Empty:
                self.after(100, poll)
                return
            self._test_done(text, ok)

        threading.Thread(target=work, daemon=True).start()
        self.after(100, poll)

    def _test_done(self, text: str, ok: bool) -> None:
        self._testing = False
        self.btn_test.configure(state="normal")
        self.var_status.set(text)


# --------------------------------------------------------------------------
# Диалог настроек OPC UA
# --------------------------------------------------------------------------


class OpcuaDialog(tk.Toplevel):
    """Включение сервера и выбор адреса/порта, на котором он поднимается."""

    def __init__(self, master: "ScaleMonitorApp", cfg: OpcuaConfig):
        super().__init__(master)
        self.result: OpcuaConfig | None = None
        self.title("Настройки OPC UA")
        self.resizable(False, False)
        self.transient(master)

        self.var_enabled = tk.BooleanVar(value=cfg.enabled)
        self.var_bind = tk.StringVar(value=cfg.bind)
        self.var_port = tk.IntVar(value=cfg.port)
        self.var_ns = tk.StringVar(value=cfg.namespace)
        self.var_security = tk.BooleanVar(value=cfg.security)
        self.var_cert_dir = tk.StringVar(value=cfg.cert_dir)

        body = ttk.Frame(self, padding=12)
        body.pack(fill="both", expand=True)
        ttk.Checkbutton(body, text="Публиковать данные по OPC UA",
                        variable=self.var_enabled).grid(row=0, column=0, columnspan=2, sticky="w", pady=(0, 8))
        ttk.Label(body, text="Адрес привязки:").grid(row=1, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=self.var_bind, width=20).grid(row=1, column=1, sticky="w", pady=4)
        ttk.Label(body, text="Порт OPC UA:").grid(row=2, column=0, sticky="w", pady=4)
        ttk.Spinbox(body, from_=1, to=65535, textvariable=self.var_port, width=10).grid(
            row=2, column=1, sticky="w", pady=4)
        ttk.Label(body, text="Пространство имён:").grid(row=3, column=0, sticky="w", pady=4)
        ttk.Entry(body, textvariable=self.var_ns, width=30).grid(row=3, column=1, sticky="w", pady=4)
        ttk.Checkbutton(body, text="Шифрование Basic256Sha256 (сертификат)",
                        variable=self.var_security).grid(
            row=4, column=0, columnspan=2, sticky="w", pady=(10, 0))
        ttk.Label(body, text="Сертификат и ключ:", foreground="#555").grid(
            row=5, column=0, sticky="w", pady=4)
        cert_box = ttk.Frame(body)
        cert_box.grid(row=5, column=1, sticky="w", pady=4)
        ttk.Label(cert_box, textvariable=self.var_cert_dir, foreground="#555").pack(side="left")
        ttk.Button(cert_box, text="Открыть", width=9, command=self._open_certs).pack(side="left", padx=6)
        ttk.Label(body, text="Итоговый адрес:", foreground="#555").grid(
            row=6, column=0, sticky="w", pady=(8, 0))
        self.lbl_endpoint = ttk.Label(body, text="", foreground="#0a4a8a")
        self.lbl_endpoint.grid(row=6, column=1, sticky="w", pady=(8, 0))
        self.var_bind.trace_add("write", lambda *_: self._refresh_endpoint())
        self.var_port.trace_add("write", lambda *_: self._refresh_endpoint())
        self._refresh_endpoint()

        buttons = ttk.Frame(body)
        buttons.grid(row=7, column=0, columnspan=2, sticky="e", pady=(14, 0))
        ttk.Button(buttons, text="Применить", command=self._ok).pack(side="left", padx=4)
        ttk.Button(buttons, text="Отмена", command=self.destroy).pack(side="left", padx=4)

        self.update_idletasks()
        height = self.winfo_reqheight()
        self.geometry(f"470x{height}")
        self.minsize(470, height)

        self.grab_set()
        self.bind("<Return>", lambda _e: self._ok())
        self.bind("<Escape>", lambda _e: self.destroy())

    def _open_certs(self) -> None:
        path = Path(self.var_cert_dir.get())
        if not path.is_absolute():
            path = app_dir() / path
        try:
            path.mkdir(parents=True, exist_ok=True)
            os.startfile(path)
        except OSError as exc:
            messagebox.showerror("Сертификаты", str(exc), parent=self)

    def _refresh_endpoint(self) -> None:
        try:
            port = int(self.var_port.get())
        except (tk.TclError, ValueError):
            port = 0
        self.lbl_endpoint.configure(text=f"opc.tcp://{self.var_bind.get()}:{port}/tenso/")

    def _ok(self) -> None:
        try:
            cfg = OpcuaConfig(
                enabled=bool(self.var_enabled.get()),
                bind=self.var_bind.get().strip(),
                port=int(self.var_port.get()),
                namespace=self.var_ns.get().strip() or "urn:tenso-m:tv003",
                security=bool(self.var_security.get()),
                cert_dir=self.var_cert_dir.get().strip() or "certs",
            )
        except (tk.TclError, ValueError):
            messagebox.showerror("Ошибка", "Проверьте числовые поля.", parent=self)
            return
        errors = cfg.validate()
        if errors:
            messagebox.showerror("Ошибка", "\n".join(errors), parent=self)
            return
        self.result = cfg
        self.destroy()


# --------------------------------------------------------------------------
# Главное окно
# --------------------------------------------------------------------------


class ScaleMonitorApp(tk.Tk):
    def __init__(self, config_path: Path | None = None) -> None:
        super().__init__()
        self.title("ТВ-003/05Н — весовой монитор")
        self.geometry("1280x600")
        self.minsize(1000, 480)

        self.cfg_path = Path(config_path) if config_path else app_dir() / CONFIG_NAME
        self.app_cfg = AppConfig.load(self.cfg_path)

        self.snapshots: dict[int, Snapshot] = {}
        self.manager = TerminalManager(self.app_cfg, on_config_change=self._save)
        self.opcua = OpcuaService(self.manager, self.app_cfg.opcua)

        self.var_autostart = tk.BooleanVar(value=self.app_cfg.autostart)
        self.var_interval = tk.IntVar(value=self.app_cfg.poll_interval_ms)
        self.var_status = tk.StringVar(value="Опрос остановлен")

        self._build_menu()
        self._build_ui()
        self._rebuild_tree()

        self.protocol("WM_DELETE_WINDOW", self.on_close)
        self.after(100, self._drain_updates)
        self.after(500, self._tick)
        if self.app_cfg.opcua.enabled:
            self.after(200, self.start_opcua)
        if self.app_cfg.autostart:
            self.after(500, self.start_polling)

    # --- интерфейс ---------------------------------------------------------

    def _build_menu(self) -> None:
        menu = tk.Menu(self)
        file_menu = tk.Menu(menu, tearoff=False)
        file_menu.add_command(label="Сохранить конфигурацию", command=self._save)
        file_menu.add_command(label="Открыть папку с программой", command=self._open_folder)
        file_menu.add_separator()
        file_menu.add_command(label="Выход", command=self.on_close)
        menu.add_cascade(label="Файл", menu=file_menu)

        service = tk.Menu(menu, tearoff=False)
        service.add_command(label="Старт опроса", command=self.start_polling)
        service.add_command(label="Стоп опроса", command=self.stop_polling)
        service.add_separator()
        service.add_command(label="Настройки OPC UA…", command=self.configure_opcua)
        menu.add_cascade(label="Сервис", menu=service)

        help_menu = tk.Menu(menu, tearoff=False)
        help_menu.add_command(label="О программе", command=self._about)
        menu.add_cascade(label="Справка", menu=help_menu)
        self.configure(menu=menu)

    def _build_ui(self) -> None:
        toolbar = ttk.Frame(self, padding=(8, 6))
        toolbar.pack(side="top", fill="x")

        self.btn_start = ttk.Button(toolbar, text="▶ Старт опроса", command=self.start_polling)
        self.btn_start.pack(side="left")
        self.btn_stop = ttk.Button(toolbar, text="■ Стоп", command=self.stop_polling, state="disabled")
        self.btn_stop.pack(side="left", padx=(6, 12))

        ttk.Checkbutton(toolbar, text="Автозапуск опроса при старте", variable=self.var_autostart,
                        command=self._on_autostart).pack(side="left", padx=(0, 16))

        ttk.Label(toolbar, text="Период опроса, мс:").pack(side="left")
        spin = ttk.Spinbox(toolbar, from_=100, to=5000, increment=100, width=6,
                           textvariable=self.var_interval, command=self._on_interval)
        spin.pack(side="left", padx=(4, 12))
        spin.bind("<FocusOut>", lambda _e: self._on_interval())
        spin.bind("<Return>", lambda _e: self._on_interval())

        ttk.Button(toolbar, text="Проверить все", command=self.test_all).pack(side="left")
        ttk.Button(toolbar, text="OPC UA…", command=self.configure_opcua).pack(side="left", padx=6)

        table_frame = ttk.Frame(self, padding=(8, 0))
        table_frame.pack(side="top", fill="both", expand=True)

        columns = ("num", "name", "conn", "addr", "gross", "net", "tare", "stable", "online", "note")
        self.tree = ttk.Treeview(table_frame, columns=columns, show="headings", selectmode="browse")
        headings = {
            "num": ("№", 40),
            "name": ("Терминал", 160),
            "conn": ("Подключение", 250),
            "addr": ("Адрес", 55),
            "gross": ("Брутто, кг", 100),
            "net": ("Нетто, кг", 100),
            "tare": ("Тара, кг", 95),
            "stable": ("Стабильно", 80),
            "online": ("Связь", 70),
            "note": ("Примечание", 220),
        }
        for key, (title, width) in headings.items():
            self.tree.heading(key, text=title)
            anchor = "e" if key in ("gross", "net", "tare") else (
                "center" if key in ("num", "addr", "stable", "online") else "w")
            self.tree.column(key, width=width, anchor=anchor, stretch=(key == "note"))

        scroll = ttk.Scrollbar(table_frame, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        self.tree.pack(side="left", fill="both", expand=True)
        scroll.pack(side="right", fill="y")

        self.tree.tag_configure("offline", foreground="#b00020")
        self.tree.tag_configure("stable", foreground="#0a6b0a")
        self.tree.tag_configure("idle", foreground="#666666")
        self.tree.bind("<Double-1>", lambda _e: self.edit_terminal())

        bottom = ttk.Frame(self, padding=(8, 6))
        bottom.pack(side="top", fill="x")
        ttk.Button(bottom, text="Добавить", command=self.add_terminal).pack(side="left")
        ttk.Button(bottom, text="Изменить", command=self.edit_terminal).pack(side="left", padx=6)
        ttk.Button(bottom, text="Удалить", command=self.delete_terminal).pack(side="left")
        ttk.Separator(bottom, orient="vertical").pack(side="left", fill="y", padx=12)
        ttk.Button(bottom, text="Тара (обнулить прибор)", command=self.tare_selected).pack(side="left")
        ttk.Label(bottom, textvariable=self.var_status, foreground="#0a4a8a").pack(side="right")

        status = ttk.Frame(self, relief="sunken", padding=(8, 4))
        status.pack(side="bottom", fill="x")
        ttk.Label(status, textvariable=tk.StringVar(value=self._config_hint())).pack(side="left")

    def _config_hint(self) -> str:
        return f"Конфигурация: {self.cfg_path}"

    # --- работа с таблицей -------------------------------------------------

    def _rebuild_tree(self) -> None:
        self.tree.delete(*self.tree.get_children())
        for index, cfg in enumerate(self.app_cfg.terminals):
            self.tree.insert("", "end", iid=str(index), values=self._row_values(index), tags=("idle",))

    def _row_values(self, index: int) -> tuple:
        cfg = self.app_cfg.terminals[index]
        snap = self.snapshots.get(index)
        if snap is None or not snap.online:
            note = "" if snap is None else (snap.error or "нет связи")
            if snap is not None and snap.overload:
                note = (note + " " if note else "") + "ПЕРЕГРУЗ"
            return (index + 1, cfg.name, cfg.connection_text(), cfg.address,
                    "—", "—", "—", "—", "нет" if snap is not None else "—", note)
        gross = f"{snap.gross:.{snap.decimals}f}" if snap.gross is not None else "—"
        net = f"{snap.net:.{snap.decimals}f}" if snap.net is not None else "—"
        tare = f"{snap.tare:.{snap.decimals}f}" if snap.tare is not None else "—"
        stable = "да" if snap.stable else "нет"
        online = "OK" if snap.online else "нет"
        note = "" if snap.online else (snap.error or "ошибка")
        if snap.overload:
            note = (note + " " if note else "") + "ПЕРЕГРУЗ"
        return (index + 1, cfg.name, cfg.connection_text(), cfg.address,
                gross, net, tare, stable, online, note)

    def _update_row(self, index: int) -> None:
        iid = str(index)
        if not self.tree.exists(iid):
            return
        snap = self.snapshots.get(index)
        if snap is None:
            tags: tuple[str, ...] = ("idle",) if not self.manager.running else ()
        elif snap.online:
            tags = ("stable",) if snap.stable else ()
        else:
            tags = ("offline",)
        self.tree.item(iid, values=self._row_values(index), tags=tags)

    # --- опрос -------------------------------------------------------------

    def start_polling(self) -> None:
        if self.manager.running:
            return
        if not self.app_cfg.terminals:
            messagebox.showinfo("Опрос", "Сначала добавьте хотя бы один терминал.")
            return
        self.snapshots.clear()
        self.manager.start()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.var_status.set(f"Опрос идёт: {len(self.app_cfg.terminals)} терминал(ов)")
        for index in range(len(self.app_cfg.terminals)):
            self._update_row(index)

    def stop_polling(self) -> None:
        if not self.manager.running:
            return
        self.manager.stop()
        self.snapshots.clear()
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        self.var_status.set("Опрос остановлен")
        for index in range(len(self.app_cfg.terminals)):
            self._update_row(index)

    def _drain_updates(self) -> None:
        try:
            while True:
                snap = self.manager.updates.get_nowait()
                if snap.index < len(self.app_cfg.terminals):
                    self.snapshots[snap.index] = snap
                    self._update_row(snap.index)
        except queue.Empty:
            pass
        self.after(100, self._drain_updates)

    def _tick(self) -> None:
        parts = []
        if self.manager.running:
            online = sum(1 for s in self.snapshots.values() if s.online)
            parts.append(f"опрос идёт: {online}/{len(self.app_cfg.terminals)}")
        else:
            parts.append("опрос остановлен")
        if self.app_cfg.opcua.enabled:
            if self.opcua.running:
                parts.append(f"OPC UA: {self.opcua.endpoint}")
            elif self.opcua.error:
                parts.append(f"OPC UA ошибка: {self.opcua.error}")
            else:
                parts.append("OPC UA: запуск…")
        else:
            parts.append("OPC UA выключен")
        parts.append(f"{datetime.now():%H:%M:%S}")
        self.var_status.set(" | ".join(parts))
        self.after(500, self._tick)

    def test_all(self) -> None:
        if not self.app_cfg.terminals:
            messagebox.showinfo("Проверка", "Список терминалов пуст.")
            return
        if self.manager.running:
            messagebox.showinfo("Проверка", "Опрос уже идёт — смотрите столбцы «Связь» и «Примечание».")
            return
        self.start_polling()

    # --- тарирование -------------------------------------------------------

    def _selected_index(self) -> int | None:
        selection = self.tree.selection()
        if not selection:
            return None
        return int(selection[0])

    def tare_selected(self) -> None:
        """Отправить прибору команду обнуления (C0h) — тарирование на терминале."""
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("Тара", "Выберите терминал в таблице.")
            return
        name = self.app_cfg.terminals[index].name
        try:
            snapshot = self.manager.tare(index)
        except ValueError as exc:
            messagebox.showwarning("Тара", f"{name}: {exc}")
            self._update_row(index)
            return
        if snapshot.tare_error:
            self.var_status.set(f"{name}: тара не выполнена — {snapshot.tare_error}")
        else:
            net = "—" if snapshot.net is None else f"{snapshot.net:.{snapshot.decimals}f}"
            self.var_status.set(f"{name}: команда тарирования отправлена, нетто {net} кг")
        self._update_row(index)

    # --- OPC UA ------------------------------------------------------------

    def start_opcua(self) -> None:
        if not self.app_cfg.opcua.enabled:
            return
        self.opcua = OpcuaService(self.manager, self.app_cfg.opcua)
        ok = self.opcua.start(timeout=10)
        if ok:
            log.info("OPC UA запущен: %s", self.opcua.endpoint)
        else:
            messagebox.showwarning(
                "OPC UA",
                f"Не удалось поднять сервер на {self.opcua.endpoint}:\n{self.opcua.error or 'неизвестная ошибка'}",
            )

    def configure_opcua(self) -> None:
        dialog = OpcuaDialog(self, self.app_cfg.opcua)
        self.wait_window(dialog)
        if dialog.result is None:
            return
        was_running = self.opcua.running
        self.opcua.stop()
        self.app_cfg.opcua = dialog.result
        self._save()
        if dialog.result.enabled:
            self.start_opcua()
        elif was_running:
            self.var_status.set("OPC UA выключен")

    # --- редактирование конфигурации ---------------------------------------

    def add_terminal(self) -> None:
        if len(self.app_cfg.terminals) >= MAX_TERMINALS:
            messagebox.showwarning("Ограничение", f"Не более {MAX_TERMINALS} терминалов.")
            return
        was_polling = self.manager.running
        self._pause_all(was_polling)
        dialog = TerminalDialog(self, None, check_duplicate=self._duplicate_error)
        self.wait_window(dialog)
        if dialog.result is not None:
            self.app_cfg.terminals.append(dialog.result)
            self._after_change(restart=was_polling)
        else:
            self._after_change(restart=was_polling)

    def edit_terminal(self) -> None:
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("Изменение", "Выберите терминал в таблице.")
            return
        was_polling = self.manager.running
        self._pause_all(was_polling)
        dialog = TerminalDialog(
            self,
            self.app_cfg.terminals[index],
            check_duplicate=lambda cand: self._duplicate_error(cand, ignore=index),
        )
        self.wait_window(dialog)
        if dialog.result is not None:
            self.app_cfg.terminals[index] = dialog.result
            self.snapshots.pop(index, None)
        self._after_change(restart=was_polling)

    def delete_terminal(self) -> None:
        index = self._selected_index()
        if index is None:
            messagebox.showinfo("Удаление", "Выберите терминал в таблице.")
            return
        cfg = self.app_cfg.terminals[index]
        if not messagebox.askyesno("Удаление", f"Удалить терминал «{cfg.name}»?"):
            return
        was_polling = self.manager.running
        self._pause_all(was_polling)
        del self.app_cfg.terminals[index]
        self.snapshots.clear()
        self._after_change(restart=was_polling)

    def _pause_all(self, was_polling: bool) -> None:
        if was_polling:
            self.stop_polling()
        self.opcua.stop()

    def _after_change(self, restart: bool) -> None:
        self._save()
        self.snapshots.clear()
        self.manager = TerminalManager(self.app_cfg, on_config_change=self._save)
        self._rebuild_tree()
        if self.app_cfg.opcua.enabled:
            self.start_opcua()
        if restart:
            self.start_polling()

    def _duplicate_error(self, cand: TerminalConfig, ignore: int | None = None) -> str | None:
        """Проверить, что такой же прибор не заведён дважды."""
        for index, other in enumerate(self.app_cfg.terminals):
            if ignore is not None and index == ignore:
                continue
            if cand.kind == other.kind == "rs485" and cand.address == other.address \
                    and cand.com_port.strip().upper() == other.com_port.strip().upper():
                return f"На {cand.com_port} уже есть прибор с адресом {cand.address} («{other.name}»)."
            if cand.kind == other.kind == "ethernet" and cand.address == other.address \
                    and cand.host == other.host and int(cand.port) == int(other.port):
                return f"На {cand.host}:{cand.port} уже есть прибор с адресом {cand.address} («{other.name}»)."
        return None

    def _on_autostart(self) -> None:
        self.app_cfg.autostart = bool(self.var_autostart.get())
        self._save()

    def _on_interval(self) -> None:
        try:
            value = int(self.var_interval.get())
        except (tk.TclError, ValueError):
            self.var_interval.set(self.app_cfg.poll_interval_ms)
            return
        value = max(100, min(5000, value))
        if value == self.app_cfg.poll_interval_ms:
            return
        self.app_cfg.poll_interval_ms = value
        self._save()
        if self.manager.running:
            self.stop_polling()
            self.start_polling()

    def _save(self) -> None:
        try:
            self.app_cfg.save(self.cfg_path)
        except OSError as exc:
            messagebox.showerror("Конфигурация", f"Не удалось сохранить:\n{exc}")

    def _open_folder(self) -> None:
        try:
            os.startfile(app_dir())  # type: ignore[attr-defined]
        except Exception as exc:
            messagebox.showerror("Папка", str(exc))

    def _about(self) -> None:
        messagebox.showinfo(
            "О программе",
            "Весовой монитор ТВ-003/05Н (Тензо-М)\n\n"
            f"Версия 1.0\n"
            f"Опрос до {MAX_TERMINALS} терминалов по RS-485 или Ethernet-шлюзу,\n"
            "показ веса БРУТТО и НЕТТО, тарирование, публикация в OPC UA.\n\n"
            f"Конфигурация: {self.cfg_path}\n"
            f"OPC UA: {self.opcua.endpoint}",
        )

    def on_close(self) -> None:
        try:
            if self.manager.running:
                self.stop_polling()
            self.opcua.stop()
            self._save()
        finally:
            self.destroy()


def _setup_logging() -> None:
    """Лог в файл рядом с программой: при запуске через pythonw консоли нет."""
    log_dir = app_dir() / "logs"
    try:
        log_dir.mkdir(exist_ok=True)
    except OSError:
        pass
    handlers: list[logging.Handler] = []
    if sys.stderr is not None:
        handlers.append(logging.StreamHandler())
    try:
        handlers.append(
            logging.FileHandler(log_dir / "gui.log", encoding="utf-8", delay=True)
        )
    except OSError:
        pass
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        handlers=handlers or [logging.NullHandler()],
    )
    for noisy in ("asyncua", "asyncua.server", "asyncua.server.uaprocessor"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def main() -> None:
    _setup_logging()
    try:
        app = ScaleMonitorApp()
        app.mainloop()
    except Exception:
        logging.getLogger(__name__).exception("аварийное завершение окна")
        raise


if __name__ == "__main__":
    main()
