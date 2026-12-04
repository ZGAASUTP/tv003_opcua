"""Диагностика обмена по TCP с весоизмерительным терминалом.

    python tools/diagnose_tcp.py 192.168.100.181 1001 1

Скрипт только читает: отправляет кадры запросов C2h/C3h/BFh/A1h и печатает
hex отправленного и полученного. Никаких команд, меняющих состояние прибора
(обнуление, тара), не отправляется.
"""

from __future__ import annotations

import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app import protocol as p  # noqa: E402


def probe(host: str, port: int, address: int) -> None:
    requests = [
        ("C2h нетто", p.COP_GET_NET),
        ("C3h брутто", p.COP_GET_GROSS),
        ("BFh состояние", p.COP_GET_SYSTEM_STATE),
        ("A1h серийный", p.COP_GET_SERIAL),
    ]
    for title, cop in requests:
        for use_crc in (True, False):
            frame = p.build_frame(address, cop, use_crc=use_crc)
            try:
                with socket.create_connection((host, port), 3.0) as sock:
                    sock.settimeout(1.5)
                    sock.sendall(frame)
                    time.sleep(0.1)
                    data = b""
                    deadline = time.monotonic() + 1.5
                    while time.monotonic() < deadline:
                        try:
                            chunk = sock.recv(256)
                        except socket.timeout:
                            break
                        if not chunk:
                            break
                        data += chunk
                        if data.endswith(b"\xff\xff"):
                            break
            except OSError as exc:
                print(f"{title:14} crc={int(use_crc)}  ошибка: {exc}")
                continue
            sent = frame.hex(" ")
            got = data.hex(" ") if data else "—"
            print(f"{title:14} crc={int(use_crc)}  ->  {sent}")
            print(f"{'':14}              <-  {got}")
            if data:
                try:
                    parsed, _ = p.parse_frame(data, use_crc=use_crc)
                    if parsed is not None:
                        print(f"{'':14}              разбор: addr={parsed.address} cop=0x{parsed.cop:02X} "
                              f"data={parsed.data.hex(' ')} crc_ok={parsed.crc_ok}")
                except p.TensoError as exc:
                    print(f"{'':14}              разбор не удался: {exc}")


def main() -> None:
    host = sys.argv[1] if len(sys.argv) > 1 else "192.168.100.181"
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 1001
    address = int(sys.argv[3]) if len(sys.argv) > 3 else 1
    print(f"Проверяю {host}:{port}, адрес {address}")
    probe(host, port, address)


if __name__ == "__main__":
    main()
