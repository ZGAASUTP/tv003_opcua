"""Точка входа без графики: опрос терминалов + OPC UA-сервер.

Нужна, когда программа работает как служба/на сервере без монитора:
    python -m app.main --config config.json
    python -m app.main --port 4841          # разово переопределить порт OPC UA
    python -m app.main --no-opcua           # только опрос (диагностика)

Окно (app.gui) поднимает тот же менеджер и тот же сервер, просто с интерфейсом.
"""

from __future__ import annotations

import argparse
import logging
import logging.handlers
import os
import signal
import sys
import time
from pathlib import Path

from .manager import TerminalManager
from .model import AppConfig, app_dir
from .opcua_server import OpcuaService


def setup_logging(level: str, log_file: str | None) -> None:
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    if log_file:
        os.makedirs(os.path.dirname(os.path.abspath(log_file)), exist_ok=True)
        handlers.append(
            logging.handlers.RotatingFileHandler(
                log_file, maxBytes=5 * 1024 * 1024, backupCount=5, encoding="utf-8"
            )
        )
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)-28s %(message)s",
        handlers=handlers,
    )
    quiet = logging.WARNING if not os.environ.get("VESY_OPCUA_DEBUG") else logging.DEBUG
    for noisy in ("asyncua", "asyncua.server", "asyncua.server.uaprocessor"):
        logging.getLogger(noisy).setLevel(quiet)


def main() -> int:
    ap = argparse.ArgumentParser(description="Весовой монитор ТВ-003/05Н: опрос + OPC UA")
    ap.add_argument("--config", default=str(app_dir() / "config.json"))
    ap.add_argument("--port", type=int, default=None, help="переопределить порт OPC UA")
    ap.add_argument("--bind", default=None, help="переопределить адрес привязки OPC UA")
    ap.add_argument("--no-opcua", action="store_true", help="не поднимать OPC UA")
    ap.add_argument("--no-poll", action="store_true", help="не запускать опрос")
    ap.add_argument("--log-level", default="INFO")
    ap.add_argument("--log-file", default="logs/vesy.log")
    args = ap.parse_args()

    path = Path(args.config)
    if not path.is_absolute():
        path = Path.cwd() / path
    cfg = AppConfig.load(path)
    setup_logging(args.log_level, args.log_file)

    # Параметры командной строки действуют только на этот запуск и в файл
    # конфигурации не попадают: сервис берёт отдельную копию.
    service_cfg = cfg.opcua
    if args.port or args.bind:
        from .model import OpcuaConfig

        service_cfg = OpcuaConfig(
            enabled=cfg.opcua.enabled,
            bind=args.bind or cfg.opcua.bind,
            port=args.port or cfg.opcua.port,
            namespace=cfg.opcua.namespace,
        )
    if args.no_opcua:
        service_cfg.enabled = False

    manager = TerminalManager(cfg, on_config_change=lambda: cfg.save(path))
    if not args.no_poll:
        manager.start()

    service = None
    if service_cfg.enabled:
        service = OpcuaService(manager, service_cfg)
        if not service.start(timeout=15):
            logging.getLogger(__name__).error("OPC UA не запущен: %s", service.error)
            manager.stop()
            return 2
        print(f"OPC UA: {service.endpoint}")

    stop = False

    def handle(_signum, _frame):
        nonlocal stop
        stop = True

    signal.signal(signal.SIGINT, handle)
    try:
        signal.signal(signal.SIGTERM, handle)
    except (ValueError, AttributeError):
        pass

    print("Работаю. Ctrl+C — остановка.")
    try:
        while not stop:
            time.sleep(0.5)
    finally:
        if service is not None:
            service.stop()
        manager.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
