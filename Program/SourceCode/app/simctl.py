"""Управление симулятором ТВ-003/05Н из командной строки.

    python -m app.simctl gross 12.345
    python -m app.simctl stable 0
    python -m app.simctl status
"""

from __future__ import annotations

import argparse
import socket


def main() -> None:
    ap = argparse.ArgumentParser(description="Команда симулятору ТВ-003/05Н")
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--port", type=int, default=4002)
    ap.add_argument("command", nargs=argparse.REMAINDER)
    args = ap.parse_args()
    if not args.command:
        ap.error("нужна команда, например: gross 12.345")

    with socket.create_connection((args.host, args.port), 3.0) as sock:
        sock.recv(1024)  # приветствие
        sock.sendall((" ".join(args.command) + "\n").encode("ascii"))
        reply = sock.recv(4096).decode("ascii", "replace").strip()
    print(reply)


if __name__ == "__main__":
    main()
