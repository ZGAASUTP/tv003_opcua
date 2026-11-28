"""Транспорты до ТВ-003/05Н: последовательный порт и «сырой» TCP.

Ethernet у самого ТВ-003/05Н нет (в РЭ только RS-232C, RS-485 и USB),
поэтому TCP-режим рассчитан на шлюз RS-485 -> Ethernet в режиме
«прозрачной» передачи байтов (Moxa NPort, USR-TCP232 и аналоги).

Последовательный порт работает двумя путями:
  * через pyserial, если он установлен (предпочтительно);
  * через Win32 API (ctypes), если pyserial нет — тогда программа остаётся
    полностью самодостаточной и не требует установки пакетов.
"""

from __future__ import annotations

import ctypes
import os
import socket
import time
from ctypes import wintypes
from typing import Optional

try:  # pyserial не обязателен
    import serial  # type: ignore
    from serial.tools import list_ports as _serial_ports  # type: ignore

    HAVE_PYSERIAL = True
except Exception:  # pragma: no cover - зависит от окружения
    serial = None  # type: ignore
    _serial_ports = None  # type: ignore
    HAVE_PYSERIAL = False


class TransportError(Exception):
    pass


def list_serial_ports() -> list[str]:
    """Список COM-портов: pyserial, если есть, иначе реестр Windows."""
    ports: set[str] = set()
    if _serial_ports is not None:
        try:
            ports.update(p.device for p in _serial_ports.comports())
        except Exception:
            pass
    if os.name == "nt":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, r"HARDWARE\DEVICEMAP\SERIALCOMM") as key:
                index = 0
                while True:
                    try:
                        _, value, _ = winreg.EnumValue(key, index)
                        ports.add(str(value))
                        index += 1
                    except OSError:
                        break
        except Exception:
            pass
    return sorted(ports)


class Transport:
    def open(self) -> None:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def close(self) -> None:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def write(self, data: bytes) -> None:  # pragma: no cover - интерфейс
        raise NotImplementedError

    def read(self, timeout: float) -> bytes:  # pragma: no cover - интерфейс
        """Прочитать доступные байты; пустой bytes по таймауту."""
        raise NotImplementedError

    def reset_input(self) -> None:
        """Сбросить принятый мусор перед новым запросом."""
        while True:
            try:
                if not self.read(0.001):
                    return
            except TransportError:
                return

    def describe(self) -> str:  # pragma: no cover - интерфейс
        return self.__class__.__name__


# --------------------------------------------------------------------------
# Последовательный порт
# --------------------------------------------------------------------------

_PARITY = {"N": 0, "O": 1, "E": 2, "M": 3, "S": 4}
_STOPBITS = {1: 0, 2: 2, 15: 1}  # 0 = 1 бит, 1 = 1.5 бита, 2 = 2 бита


class _Win32Serial:
    """Минимальный COM-порт на Win32 API (без внешних пакетов)."""

    GENERIC_READ = 0x80000000
    GENERIC_WRITE = 0x40000000
    OPEN_EXISTING = 3
    PURGE_TXCLEAR = 0x0004
    PURGE_RXCLEAR = 0x0008
    INVALID_HANDLE_VALUE = ctypes.c_void_p(-1).value

    class DCB(ctypes.Structure):
        _fields_ = [
            ("DCBlength", wintypes.DWORD),
            ("BaudRate", wintypes.DWORD),
            ("fBinary", wintypes.DWORD, 1),
            ("fParity", wintypes.DWORD, 1),
            ("fOutxCtsFlow", wintypes.DWORD, 1),
            ("fOutxDsrFlow", wintypes.DWORD, 1),
            ("fDtrControl", wintypes.DWORD, 2),
            ("fDsrSensitivity", wintypes.DWORD, 1),
            ("fTXContinueOnXoff", wintypes.DWORD, 1),
            ("fOutX", wintypes.DWORD, 1),
            ("fInX", wintypes.DWORD, 1),
            ("fErrorChar", wintypes.DWORD, 1),
            ("fNull", wintypes.DWORD, 1),
            ("fRtsControl", wintypes.DWORD, 2),
            ("fAbortOnError", wintypes.DWORD, 1),
            ("fDummy2", wintypes.DWORD, 17),
            ("wReserved", wintypes.WORD),
            ("XonLim", wintypes.WORD),
            ("XoffLim", wintypes.WORD),
            ("ByteSize", wintypes.BYTE),
            ("Parity", wintypes.BYTE),
            ("StopBits", wintypes.BYTE),
            ("XonChar", ctypes.c_char),
            ("XoffChar", ctypes.c_char),
            ("ErrorChar", ctypes.c_char),
            ("EofChar", ctypes.c_char),
            ("EvtChar", ctypes.c_char),
            ("wReserved1", wintypes.WORD),
        ]

    class COMMTIMEOUTS(ctypes.Structure):
        _fields_ = [
            ("ReadIntervalTimeout", wintypes.DWORD),
            ("ReadTotalTimeoutMultiplier", wintypes.DWORD),
            ("ReadTotalTimeoutConstant", wintypes.DWORD),
            ("WriteTotalTimeoutMultiplier", wintypes.DWORD),
            ("WriteTotalTimeoutConstant", wintypes.DWORD),
        ]

    def __init__(self, port: str, baudrate: int, parity: str, stopbits: int):
        self.port = port
        self.baudrate = baudrate
        self.parity = parity
        self.stopbits = stopbits
        self._handle: Optional[int] = None
        self._k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._setup_api()

    def _setup_api(self) -> None:
        k32 = self._k32
        k32.CreateFileW.argtypes = [
            wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE,
        ]
        k32.CreateFileW.restype = wintypes.HANDLE
        k32.CloseHandle.argtypes = [wintypes.HANDLE]
        k32.GetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(self.DCB)]
        k32.SetCommState.argtypes = [wintypes.HANDLE, ctypes.POINTER(self.DCB)]
        k32.SetCommTimeouts.argtypes = [wintypes.HANDLE, ctypes.POINTER(self.COMMTIMEOUTS)]
        k32.PurgeComm.argtypes = [wintypes.HANDLE, wintypes.DWORD]
        k32.ReadFile.argtypes = [
            wintypes.HANDLE, wintypes.LPVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
        ]
        k32.WriteFile.argtypes = [
            wintypes.HANDLE, wintypes.LPCVOID, wintypes.DWORD,
            ctypes.POINTER(wintypes.DWORD), wintypes.LPVOID,
        ]
        k32.SetupComm.argtypes = [wintypes.HANDLE, wintypes.DWORD, wintypes.DWORD]

    def open(self) -> None:
        path = f"\\\\.\\{self.port}"
        handle = self._k32.CreateFileW(
            path, self.GENERIC_READ | self.GENERIC_WRITE, 0, None,
            self.OPEN_EXISTING, 0, None,
        )
        if handle == self.INVALID_HANDLE_VALUE or handle is None:
            raise OSError(ctypes.get_last_error(), f"не удалось открыть {self.port}")
        self._handle = handle
        try:
            self._k32.SetupComm(handle, 4096, 4096)
            dcb = self.DCB()
            dcb.DCBlength = ctypes.sizeof(self.DCB)
            if not self._k32.GetCommState(handle, ctypes.byref(dcb)):
                raise OSError(ctypes.get_last_error(), "GetCommState")
            dcb.BaudRate = int(self.baudrate)
            dcb.ByteSize = 8
            dcb.Parity = _PARITY.get(self.parity.upper(), 0)
            dcb.StopBits = _STOPBITS.get(int(self.stopbits), 0)
            dcb.fBinary = 1
            dcb.fParity = 1 if dcb.Parity else 0
            if not self._k32.SetCommState(handle, ctypes.byref(dcb)):
                raise OSError(ctypes.get_last_error(), "SetCommState")

            timeouts = self.COMMTIMEOUTS(
                ReadIntervalTimeout=0xFFFFFFFF,
                ReadTotalTimeoutMultiplier=0xFFFFFFFF,
                ReadTotalTimeoutConstant=0,
                WriteTotalTimeoutMultiplier=0,
                WriteTotalTimeoutConstant=2000,
            )
            if not self._k32.SetCommTimeouts(handle, ctypes.byref(timeouts)):
                raise OSError(ctypes.get_last_error(), "SetCommTimeouts")
            self._k32.PurgeComm(handle, self.PURGE_RXCLEAR | self.PURGE_TXCLEAR)
        except Exception:
            self.close()
            raise

    def close(self) -> None:
        if self._handle:
            self._k32.CloseHandle(self._handle)
            self._handle = None

    def write(self, data: bytes) -> None:
        if not self._handle:
            raise OSError("порт не открыт")
        written = wintypes.DWORD(0)
        ok = self._k32.WriteFile(
            self._handle, data, len(data), ctypes.byref(written), None
        )
        if not ok or written.value != len(data):
            raise OSError(ctypes.get_last_error(), "WriteFile")

    def read(self, timeout: float) -> bytes:
        if not self._handle:
            raise OSError("порт не открыт")
        deadline = time.monotonic() + timeout
        buffer = ctypes.create_string_buffer(4096)
        chunk = bytearray()
        while time.monotonic() < deadline:
            got = wintypes.DWORD(0)
            ok = self._k32.ReadFile(
                self._handle, buffer, len(buffer), ctypes.byref(got), None
            )
            if not ok:
                raise OSError(ctypes.get_last_error(), "ReadFile")
            if got.value:
                chunk += buffer.raw[: got.value]
                break
            time.sleep(0.005)
        return bytes(chunk)


class SerialTransport(Transport):
    """COM-порт: pyserial, если установлен, иначе встроенный Win32-драйвер."""

    def __init__(
        self,
        port: str,
        baudrate: int = 9600,
        bytesize: int = 8,
        parity: str = "N",
        stopbits: int = 1,
        rs485: bool = True,
    ):
        self.port = port
        self.baudrate = baudrate
        self.bytesize = bytesize
        self.parity = parity
        self.stopbits = stopbits
        self.rs485 = rs485
        self._serial = None
        self._win32: Optional[_Win32Serial] = None

    def describe(self) -> str:
        return f"serial {self.port} @ {self.baudrate} 8{self.parity}{self.stopbits}"

    def open(self) -> None:
        if HAVE_PYSERIAL:
            try:
                self._serial = serial.Serial(
                    port=self.port,
                    baudrate=self.baudrate,
                    bytesize=self.bytesize,
                    parity=self.parity,
                    stopbits=self.stopbits,
                    timeout=0.05,
                    write_timeout=1.0,
                )
            except Exception as exc:
                raise TransportError(f"не удалось открыть {self.port}: {exc}") from exc
            self.reset_input()
            return

        if os.name != "nt":
            raise TransportError("для COM-порта установите pyserial: pip install pyserial")
        self._win32 = _Win32Serial(self.port, self.baudrate, self.parity, self.stopbits)
        try:
            self._win32.open()
        except Exception as exc:
            self._win32 = None
            raise TransportError(f"не удалось открыть {self.port}: {exc}") from exc

    def close(self) -> None:
        if self._serial is not None:
            try:
                self._serial.close()
            finally:
                self._serial = None
        if self._win32 is not None:
            try:
                self._win32.close()
            finally:
                self._win32 = None

    def write(self, data: bytes) -> None:
        try:
            if self._serial is not None:
                self._serial.write(data)
                self._serial.flush()
            elif self._win32 is not None:
                self._win32.write(data)
            else:
                raise TransportError("порт не открыт")
        except TransportError:
            raise
        except Exception as exc:
            raise TransportError(f"ошибка записи в {self.port}: {exc}") from exc

    def read(self, timeout: float) -> bytes:
        try:
            if self._serial is not None:
                deadline = time.monotonic() + timeout
                data = bytearray()
                while time.monotonic() < deadline:
                    chunk = self._serial.read(self._serial.in_waiting or 1)
                    if chunk:
                        data += chunk
                        break
                return bytes(data)
            if self._win32 is not None:
                return self._win32.read(timeout)
            raise TransportError("порт не открыт")
        except TransportError:
            raise
        except Exception as exc:
            raise TransportError(f"ошибка чтения из {self.port}: {exc}") from exc


# --------------------------------------------------------------------------
# TCP-шлюз
# --------------------------------------------------------------------------


class TcpTransport(Transport):
    """TCP-шлюз RS-485/Ethernet в прозрачном режиме."""

    def __init__(self, host: str, port: int, connect_timeout: float = 3.0):
        self.host = host
        self.port = port
        self.connect_timeout = connect_timeout
        self._sock: Optional[socket.socket] = None

    def describe(self) -> str:
        return f"tcp {self.host}:{self.port}"

    def open(self) -> None:
        self.close()
        try:
            sock = socket.create_connection((self.host, self.port), self.connect_timeout)
        except OSError as exc:
            raise TransportError(f"не удалось подключиться к {self.host}:{self.port}: {exc}") from exc
        sock.settimeout(None)
        sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self._sock = sock

    def close(self) -> None:
        if self._sock is not None:
            try:
                self._sock.close()
            finally:
                self._sock = None

    def write(self, data: bytes) -> None:
        if self._sock is None:
            raise TransportError("соединение не открыто")
        try:
            self._sock.sendall(data)
        except OSError as exc:
            self.close()
            raise TransportError(f"ошибка отправки: {exc}") from exc

    def read(self, timeout: float) -> bytes:
        if self._sock is None:
            raise TransportError("соединение не открыто")
        self._sock.settimeout(max(timeout, 0.001))
        try:
            return self._sock.recv(1024)
        except socket.timeout:
            return b""
        except OSError as exc:
            self.close()
            raise TransportError(f"ошибка приёма: {exc}") from exc
        finally:
            if self._sock is not None:
                self._sock.settimeout(None)
