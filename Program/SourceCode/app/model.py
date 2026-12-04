"""Модель конфигурации приложения (единый config.json).

Файл лежит рядом с программой (рядом с exe в сборке) и содержит:
  * параметры OPC UA-сервера (включён, адрес привязки, порт);
  * общие параметры опроса (автозапуск, период);
  * список терминалов ТВ-003/05Н с их подключением и тарой.

Модуль намеренно не зависит от Tkinter и от asyncua — его можно использовать
и в оконном приложении, и в службе без графики.
"""

from __future__ import annotations

import json
import logging
import sys
from dataclasses import dataclass, field
from pathlib import Path

log = logging.getLogger(__name__)

BAUDS = [2400, 4800, 9600, 14400, 19200, 28800, 38400, 57600, 115200]
PARITIES = [("Нет", "N"), ("Чётная", "E"), ("Нечётная", "O")]
MAX_TERMINALS = 10
CONFIG_NAME = "config.json"


def app_dir() -> Path:
    """Каталог программы: рядом с exe в сборке, иначе корень проекта."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parents[1]


@dataclass
class TerminalConfig:
    """Один весоизмерительный терминал."""

    name: str = "Весы"
    kind: str = "ethernet"  # ethernet | rs485
    host: str = "127.0.0.1"
    port: int = 4001
    com_port: str = "COM1"
    baudrate: int = 9600
    parity: str = "N"
    stopbits: int = 1
    address: int = 1
    use_crc: bool = True
    timeout_ms: int = 400
    retries: int = 1
    #: Только приём: не отправлять прибору никаких кадров, разбирать поток.
    passive: bool = False

    @classmethod
    def from_dict(cls, data: dict) -> "TerminalConfig":
        known = set(cls.__dataclass_fields__)  # type: ignore[attr-defined]
        clean = {k: v for k, v in (data or {}).items() if k in known}
        if clean.get("kind") not in ("ethernet", "rs485"):
            clean["kind"] = "ethernet"
        clean["address"] = int(clean.get("address", 1))
        clean["port"] = int(clean.get("port", 4001))
        clean["baudrate"] = int(clean.get("baudrate", 9600))
        clean["stopbits"] = int(clean.get("stopbits", 1))
        clean["timeout_ms"] = int(clean.get("timeout_ms", 400))
        clean["retries"] = int(clean.get("retries", 1))
        # Неизвестные поля (например, устаревшее tare_offset) просто игнорируются.
        return cls(**clean)

    def to_dict(self) -> dict:
        return {
            "name": self.name,
            "kind": self.kind,
            "host": self.host,
            "port": int(self.port),
            "com_port": self.com_port,
            "baudrate": int(self.baudrate),
            "parity": self.parity,
            "stopbits": int(self.stopbits),
            "address": int(self.address),
            "use_crc": bool(self.use_crc),
            "timeout_ms": int(self.timeout_ms),
            "retries": int(self.retries),
            "passive": bool(self.passive),
        }

    def to_device_cfg(self) -> dict:
        """Описание для app.factory.build_device."""
        if self.kind == "ethernet":
            return {
                "transport": "tcp",
                "host": self.host,
                "port": int(self.port),
                "address": int(self.address),
                "use_crc": bool(self.use_crc),
            }
        return {
            "transport": "serial",
            "address": int(self.address),
            "use_crc": bool(self.use_crc),
            "serial": {
                "port": self.com_port,
                "baudrate": int(self.baudrate),
                "bytesize": 8,
                "parity": self.parity,
                "stopbits": int(self.stopbits),
                "rs485": True,
            },
        }

    def connection_text(self) -> str:
        if self.kind == "ethernet":
            return f"Ethernet {self.host}:{self.port}"
        return f"RS-485 {self.com_port}, {self.baudrate} 8{self.parity}{self.stopbits}"

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not self.name.strip():
            errors.append("Не задано имя терминала.")
        if not 1 <= int(self.address) <= 127:
            errors.append("Адрес прибора должен быть от 1 до 127.")
        if self.kind == "ethernet":
            if not self.host.strip():
                errors.append("Не задан IP-адрес или имя хоста.")
            if not 1 <= int(self.port) <= 65535:
                errors.append("Порт должен быть от 1 до 65535.")
        else:
            if not self.com_port.strip():
                errors.append("Не задан COM-порт.")
            if int(self.baudrate) not in BAUDS:
                errors.append("Скорость обмена — из стандартного ряда.")
        if not 50 <= int(self.timeout_ms) <= 5000:
            errors.append("Таймаут ответа должен быть 50…5000 мс.")
        return errors


@dataclass
class OpcuaConfig:
    """Параметры встроенного OPC UA-сервера."""

    enabled: bool = True
    bind: str = "0.0.0.0"
    port: int = 4840
    namespace: str = "urn:tenso-m:tv003"
    #: Шифрование канала (Basic256Sha256). Сертификат создаётся автоматически
    #: при первом запуске в папку cert_dir рядом с программой.
    security: bool = True
    cert_dir: str = "certs"

    @classmethod
    def from_dict(cls, data: dict) -> "OpcuaConfig":
        data = data or {}
        return cls(
            enabled=bool(data.get("enabled", True)),
            bind=str(data.get("bind", "0.0.0.0")),
            port=int(data.get("port", 4840)),
            namespace=str(data.get("namespace", "urn:tenso-m:tv003")),
            security=bool(data.get("security", True)),
            cert_dir=str(data.get("cert_dir", "certs")),
        )

    def to_dict(self) -> dict:
        return {
            "enabled": bool(self.enabled),
            "bind": self.bind,
            "port": int(self.port),
            "namespace": self.namespace,
            "security": bool(self.security),
            "cert_dir": self.cert_dir,
        }

    def endpoint(self) -> str:
        return f"opc.tcp://{self.bind}:{int(self.port)}/tenso/"

    def validate(self) -> list[str]:
        errors: list[str] = []
        if not 1 <= int(self.port) <= 65535:
            errors.append("Порт OPC UA должен быть от 1 до 65535.")
        if not self.bind.strip():
            errors.append("Не задан адрес привязки OPC UA (обычно 0.0.0.0).")
        return errors


@dataclass
class AppConfig:
    autostart: bool = True
    poll_interval_ms: int = 500
    opcua: OpcuaConfig = field(default_factory=OpcuaConfig)
    terminals: list[TerminalConfig] = field(default_factory=list)

    @classmethod
    def default(cls) -> "AppConfig":
        return cls(
            autostart=True,
            poll_interval_ms=500,
            opcua=OpcuaConfig(),
            terminals=[
                TerminalConfig(name="Весы 1", kind="ethernet", host="127.0.0.1", port=4001, address=1),
                TerminalConfig(name="Весы 2", kind="ethernet", host="127.0.0.1", port=4002, address=1),
            ],
        )

    @classmethod
    def load(cls, path: Path) -> "AppConfig":
        if not path.exists():
            cfg = cls.default()
            cfg.save(path)
            return cfg
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError) as exc:
            log.error("не удалось прочитать %s: %s", path, exc)
            try:
                path.replace(path.with_suffix(".broken.json"))
            except OSError:
                pass
            cfg = cls.default()
            cfg.save(path)
            return cfg

        # Поддержка старого формата, где список назывался "devices".
        raw_terminals = data.get("terminals") or data.get("devices") or []
        terminals: list[TerminalConfig] = []
        for item in raw_terminals:
            item = dict(item)
            if "kind" not in item and "transport" in item:
                item["kind"] = "rs485" if item["transport"] in ("serial", "rs485") else "ethernet"
            serial_cfg = item.get("serial") or {}
            for key in ("baudrate", "parity", "stopbits"):
                if key in serial_cfg and key not in item:
                    item[key] = serial_cfg[key]
            if "com_port" not in item and serial_cfg.get("port"):
                item["com_port"] = serial_cfg["port"]
            terminals.append(TerminalConfig.from_dict(item))

        cfg = cls(
            autostart=bool(data.get("autostart", True)),
            poll_interval_ms=int(data.get("poll_interval_ms", 500)),
            opcua=OpcuaConfig.from_dict(data.get("opcua", {})),
            terminals=terminals[:MAX_TERMINALS],
        )
        return cfg

    def save(self, path: Path) -> None:
        payload = {
            "version": 2,
            "autostart": self.autostart,
            "poll_interval_ms": int(self.poll_interval_ms),
            "opcua": self.opcua.to_dict(),
            "terminals": [t.to_dict() for t in self.terminals],
        }
        tmp = path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        tmp.replace(path)
