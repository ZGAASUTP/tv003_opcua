"""Создание объекта TensoDevice по описанию подключения.

Общая точка для OPC UA-сервера и оконного приложения, чтобы конфигурация
терминала читалась одинаково.
"""

from __future__ import annotations

from typing import Any, Mapping

from .device import TensoDevice
from .transports import SerialTransport, TcpTransport


def build_device(
    cfg: Mapping[str, Any],
    response_timeout: float = 0.4,
    retries: int = 2,
) -> TensoDevice:
    """Собрать TensoDevice из словаря конфигурации терминала.

    Поддерживаются транспорты ``tcp``/``ethernet`` и ``serial``/``rs485``.
    """
    kind = str(cfg.get("transport", "serial")).lower()
    if kind in ("tcp", "ethernet", "eth"):
        transport = TcpTransport(str(cfg.get("host", "127.0.0.1")), int(cfg.get("port", 4001)))
    elif kind in ("serial", "rs485", "com"):
        serial_cfg = cfg.get("serial", {}) or {}
        transport = SerialTransport(
            port=str(serial_cfg.get("port", cfg.get("com_port", "COM1"))),
            baudrate=int(serial_cfg.get("baudrate", cfg.get("baudrate", 9600))),
            bytesize=int(serial_cfg.get("bytesize", 8)),
            parity=str(serial_cfg.get("parity", cfg.get("parity", "N"))),
            stopbits=int(serial_cfg.get("stopbits", cfg.get("stopbits", 1))),
            rs485=bool(serial_cfg.get("rs485", True)),
        )
    else:
        raise ValueError(f"неизвестный транспорт: {kind}")

    return TensoDevice(
        transport=transport,
        address=int(cfg.get("address", 1)),
        use_crc=bool(cfg.get("use_crc", True)),
        response_timeout=float(response_timeout),
        retries=int(retries),
    )
