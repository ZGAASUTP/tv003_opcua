"""Протокол обмена "Тензо-М" для ТВ-003/05Н (ПО C.4.002).

Кадр:  FF | Adr | COP | Data... | CRC | FF FF
       ^                          ^
       стартовый разделитель      CRC опционален (включается настройкой прибора)

* Adr  - сетевой адрес 1..127 (0 = расширенный адрес + 3 байта серийного номера)
* COP  - код операции
* Data - полезная нагрузка, младшие байты первыми
* CRC  - 8-битный, полином 0x69 (см. crc8), считается по Adr..Data
* FF внутри Adr..CRC передаётся как FF FE, на приёме FE отбрасывается
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Optional

# --- Коды операций ---------------------------------------------------------

COP_SET_ADDRESS = 0xA0
COP_GET_SERIAL = 0xA1
COP_START_PROCEDURE = 0xA2

COP_SET_POINT_LEVELS = 0xB1
COP_GET_SPECIAL = 0xB3
COP_SET_SPECIAL = 0xB4
COP_WRITE_T_KNP = 0xB5
COP_WRITE_T_KRP = 0xB6
COP_WRITE_LINEAR = 0xB7
COP_GET_FIXED_GROSS = 0xB8
COP_GET_SYSTEM_STATE = 0xBF

COP_ZERO = 0xC0
COP_GET_SETTINGS = 0xC1
COP_GET_NET = 0xC2
COP_GET_GROSS = 0xC3
COP_GET_INPUTS = 0xC4
COP_GET_OUTPUTS = 0xC5
COP_GET_INDICATOR = 0xC6
COP_GET_KEY_SEQUENCE = 0xC7
COP_GET_COUNTER = 0xC8
COP_GET_LAST_KEY = 0xC9
COP_GET_COMPLEX = 0xCA
COP_GET_CALIB = 0xCB
COP_GET_ADC = 0xCC
COP_TO_WEIGHT_MODE = 0xCD
COP_START_STREAM = 0xCE
COP_STOP_STREAM = 0xCF

COP_SET_OUTPUTS = 0xD0
COP_SET_POINT_LEVEL = 0xD1
COP_SHOW_MESSAGE = 0xD2
COP_WRITE_TERMINAL_MEM = 0xD3
COP_SET_INPUT_RANGE = 0xD8
COP_SET_ADC_RATE = 0xD9
COP_SET_FILTER = 0xDA
COP_SET_RATE = 0xDB
COP_SET_CHANNEL = 0xDC
COP_DOSING = 0xDF

COP_GET_T_KNP = 0xE5
COP_GET_T_KRP = 0xE6
COP_GET_LINEAR = 0xE7
COP_ERROR = 0xEE
COP_PROCEDURE_STATE = 0xEF

COP_UNSUPPORTED = 0xFD

#: Коды ошибок в ответе EEh (байт NER)
ERROR_NAMES = {
    0x01: "ошибка №1",
    0x02: "ошибка №2",
    0x03: "ошибка диапазона обнуления",
    0x04: "изменение параметров запрещено",
    0x05: "превышение длины посылки",
    0x06: "ошибка CRC",
    0x20: "внутренняя калибровка нуля АЦП не завершена",
    0x21: "внутренняя калибровка шкалы АЦП не завершена",
}

#: Биты байта CON (ответы C2h/C3h/B8h)
CON_NEGATIVE = 0x80
CON_STABLE = 0x10
CON_OVERLOAD = 0x08
CON_DECIMALS_MASK = 0x03

#: Биты байта STATUS (ответ BFh)
STATUS_RESTART = 0x80
STATUS_ERROR = 0x40
STATUS_NET_MODE = 0x20
STATUS_KEY_PRESSED = 0x10
STATUS_DOSING_DONE = 0x08
STATUS_WEIGHT_FIXED = 0x04
STATUS_CALIBRATION = 0x02
STATUS_DOSING = 0x01

DELIM = 0xFF
ESCAPE = 0xFE
MAX_FRAME_LEN = 255


class TensoError(Exception):
    """Прибор ответил EEh (NER) либо кадр не разобран."""

    def __init__(self, code: Optional[int] = None, message: str = ""):
        self.code = code
        if code is not None:
            message = message or ERROR_NAMES.get(code, f"код ошибки 0x{code:02X}")
        super().__init__(message or "ошибка протокола")


class CrcError(TensoError):
    def __init__(self, got: int, expected: int):
        super().__init__(0x06, f"CRC не совпал: принят 0x{got:02X}, расчёт 0x{expected:02X}")
        self.got = got
        self.expected = expected


def crc8(data: bytes) -> int:
    """CRC-8 протокола «Тензо-М» (полином 0x69, старший бит вперёд).

    Реализация повторяет ассемблерную подпрограмму из документации:
    al = байт, ah = crc; 8 раз: rol al,1 / rcl ah,1 / jnc / xor ah,69h.
    """
    crc = 0
    for byte in data:
        # al — очередной байт данных, ah — накопитель CRC.
        # За такт старший бит байта «переезжает» в младший бит CRC,
        # а старший бит CRC становится обратной связью по полиному 0x69.
        al = byte
        ah = crc
        for _ in range(8):
            carry = (al >> 7) & 1
            al = (al << 1) & 0xFF
            msb = (ah >> 7) & 1
            ah = ((ah << 1) | carry) & 0xFF
            if msb:
                ah ^= 0x69
        crc = ah
    return crc


def _escape(payload: bytes) -> bytes:
    out = bytearray()
    for b in payload:
        out.append(b)
        if b == DELIM:
            out.append(ESCAPE)
    return bytes(out)


def build_frame(address: int, cop: int, data: bytes = b"", use_crc: bool = True) -> bytes:
    """Собрать кадр запроса."""
    if not 0 <= address <= 0x9F:
        raise ValueError(f"недопустимый адрес {address}")
    payload = bytes([address, cop]) + bytes(data)
    if use_crc:
        payload += bytes([crc8(payload)])
    return b"\xff" + _escape(payload) + b"\xff\xff"


@dataclass
class Frame:
    address: int
    cop: int
    data: bytes
    crc_ok: Optional[bool]  # None - CRC в кадре отсутствует

    def __repr__(self) -> str:  # pragma: no cover - отладка
        return (
            f"Frame(addr={self.address}, cop=0x{self.cop:02X}, "
            f"data={self.data.hex(' ')}, crc_ok={self.crc_ok})"
        )


def parse_frame(buffer: bytes, use_crc: bool = True) -> tuple[Optional[Frame], bytes]:
    """Выделить кадр из буфера.

    Возвращает (кадр | None, остаток буфера). None означает «данных пока мало».
    """
    i = 0
    n = len(buffer)
    # Кадр начинается с FF, но первый значащий байт — адрес, поэтому
    # все ведущие FF/FE просто пропускаем.
    while i < n and buffer[i] in (DELIM, ESCAPE):
        i += 1
    if i >= n:
        return None, b""

    body = bytearray()
    while i < n:
        b = buffer[i]
        if b == DELIM:
            if i + 1 >= n:
                return None, bytes(buffer)  # ждём продолжения
            nxt = buffer[i + 1]
            if nxt == ESCAPE:
                body.append(DELIM)
                i += 2
                continue
            if nxt == DELIM:
                frame = _decode_body(bytes(body), use_crc)
                return frame, bytes(buffer[i + 2:])
            # одиночный FF — граница кадра, дальше мусор
            frame = _decode_body(bytes(body), use_crc)
            return frame, bytes(buffer[i + 1:])
        body.append(b)
        i += 1
        if len(body) > MAX_FRAME_LEN:
            raise TensoError(message="превышение длины кадра")
    return None, bytes(buffer)


def _decode_body(body: bytes, use_crc: bool) -> Frame:
    if len(body) < 2:
        raise TensoError(message=f"слишком короткий кадр: {body.hex(' ')}")
    address, cop = body[0], body[1]
    rest = body[2:]
    if use_crc:
        if not rest:
            raise TensoError(message="в кадре нет CRC")
        crc_got = rest[-1]
        calc = crc8(body[:-1])
        if crc_got != calc:
            raise CrcError(crc_got, calc)
        return Frame(address, cop, rest[:-1], True)
    return Frame(address, cop, rest, None)


@dataclass(frozen=True)
class Weight:
    """Показание веса (ответ C2h/C3h/B8h)."""

    value: float
    decimals: int
    stable: bool
    overload: bool
    negative: bool
    raw_digits: int

    @property
    def con(self) -> int:
        con = self.decimals & CON_DECIMALS_MASK
        if self.negative:
            con |= CON_NEGATIVE
        if self.stable:
            con |= CON_STABLE
        if self.overload:
            con |= CON_OVERLOAD
        return con


def decode_weight(data: bytes) -> Weight:
    """Разобрать 4 байта ответа: W0 W1 W2 CON (BCD, младший байт первым)."""
    if len(data) < 4:
        raise TensoError(message=f"короткий ответ веса: {data.hex(' ')}")
    w0, w1, w2, con = data[0], data[1], data[2], data[3]

    digits = ""
    for byte in (w2, w1, w0):
        hi, lo = byte >> 4, byte & 0x0F
        if hi > 9 or lo > 9:
            raise TensoError(message=f"не BCD в ответе веса: {data.hex(' ')}")
        digits += f"{hi}{lo}"

    # D0-D1 — количество знаков после запятой (0…3),
    # D7 — знак «минус», D4 — «вес успокоился», D3 — перегруз.
    decimals = con & CON_DECIMALS_MASK
    raw = int(digits)
    value = raw / (10 ** decimals)
    if con & CON_NEGATIVE:
        value = -value
    return Weight(
        value=value,
        decimals=decimals,
        stable=bool(con & CON_STABLE),
        overload=bool(con & CON_OVERLOAD),
        negative=bool(con & CON_NEGATIVE),
        raw_digits=raw,
    )


@dataclass(frozen=True)
class SystemStatus:
    raw: int
    restart: bool
    error: bool
    net_mode: bool
    key_pressed: bool
    dosing_done: bool
    weight_fixed: bool
    calibration: bool
    dosing: bool


def decode_status(byte: int) -> SystemStatus:
    return SystemStatus(
        raw=byte,
        restart=bool(byte & STATUS_RESTART),
        error=bool(byte & STATUS_ERROR),
        net_mode=bool(byte & STATUS_NET_MODE),
        key_pressed=bool(byte & STATUS_KEY_PRESSED),
        dosing_done=bool(byte & STATUS_DOSING_DONE),
        weight_fixed=bool(byte & STATUS_WEIGHT_FIXED),
        calibration=bool(byte & STATUS_CALIBRATION),
        dosing=bool(byte & STATUS_DOSING),
    )


def decode_serial(data: bytes) -> int:
    """Серийный номер (ответ A1h): SN2 SN1 SN0, старший байт первым."""
    if len(data) < 3:
        raise TensoError(message="короткий ответ с серийным номером")
    return (data[0] << 16) | (data[1] << 8) | data[2]


def decode_name(data: bytes) -> str:
    """Ответ FDh: имя прибора + версия ПО ASCII-строкой."""
    return data.decode("ascii", errors="replace").strip("\x00 ")
