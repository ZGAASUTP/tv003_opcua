# Весовой монитор и OPC UA-шлюз для ТВ-003/05Н (Тензо-М)

Проект разделён на два независимых комплекта:

| Каталог | Что внутри |
|---|---|
| **Program** | `Vesy.exe` — окно монитора и встроенный OPC UA-сервер; `Runtime`, `app`, `Docs` (руководства), `config.json`, `SourceCode` (исходники Program) |
| **Emulator** | `VesyEmulator.exe` — эмулятор терминала с TCP-сервером «Тензо-М»; `Runtime`, `app`, `docs`, `README`, `SourceCode` |

Программа опрашивает ТВ-003/05Н по RS-485 или через шлюз RS-485/Ethernet, показывает
вес оператору и публикует значения в OPC UA. Тарирование — с прибора, из окна или из SCADA.

![Главное окно](SourceCode/docs/gui-main.png)

## Program: запуск

```powershell
Program\Vesy.exe                 # окно + OPC UA
Program\Vesy.exe --headless      # без окна (служба), только OPC UA
```

Из исходников:

```powershell
cd Program\SourceCode
pip install asyncua
python -m app.gui
python -m app.main               # без окна
```

## Emulator: запуск

```powershell
Emulator\VesyEmulator.exe                          # окно, порт 4001
Emulator\VesyEmulator.exe --port 4021 --start      # сразу слушать 4021
Emulator\VesyEmulator.exe --start --gross 12.345   # с начальным весом
```

Эмулятор отвечает на `C2h` (НЕТТО), `C3h` (БРУТТО), `BFh`, `A1h`, реагирует на `C0h`
«обнулить» (переносит нуль на текущую нагрузку) и показывает журнал обмена.

![Эмулятор](SourceCode/docs/emu-main.png)

## OPC UA

Пространство имён `urn:tenso-m:tv003`, корень `Objects/Scales/<Имя терминала>`.

| Тег | Тип | Доступ |
|---|---|---|
| `Weight/NetWeight` | Double | чтение — НЕТТО (после тары) |
| `Weight/GrossWeight` | Double | чтение — БРУТТО |
| `Weight/Tare` | Double | чтение — тара |
| `Weight/Stable`, `Weight/Overload` | Boolean | чтение |
| `Weight/Decimals` | Int32 | чтение |
| `Weight/TareCommand` | Boolean | **запись True** — тарировать (обнулить) прибор |
| `Weight/TareResult` | String | чтение — результат команды |
| `Weight/LastTare` | DateTime | чтение |
| `Diagnostics/Online`, `LastRead`, `LastError`, `Timeouts`, `CrcErrors` | — | чтение |
| `Methods/Tare` | метод | тарировать прибор |

Идентификаторы узлов: `ns=2;s=Весы 1/Weight/NetWeight`, то есть в карте адресов Alpha —
«Адресное пространство» `urn:tenso-m:tv003`, «Тип идентификатора» `Строковый`,
«Идентификатор узла» `Весы 1/Weight/NetWeight`.

Безопасность: `Basic256Sha256` (Sign & Encrypt / Sign) + `None`, самоподписанный
сертификат создаётся при первом запуске в `Program\certs\server_cert.der`. Клиенту нужно
доверить этот сертификат (OpcExplorer: «Параметры → Сертификаты»).

## Протокол и тарирование

Кадр `FF | Adr | COP | Data… | CRC | FF FF`, CRC-8 (0x69), вес — BCD + байт `CON`.
Протокол `EnSo` («Тензо-М»); старый `6.43` не поддерживается.

Отдельной команды «тара» в протоколе нет — используется `C0h` «обнулить показания»:
прибор переносит нуль на текущую нагрузку, и с тарой на весах показывает вес груза.
Кнопка ТАРА на терминале работает штатно. Ограничение: обнуление проходит, если
нагрузка не больше 25 % НПВ.

## Сборка

```powershell
powershell -ExecutionPolicy Bypass -File Program\SourceCode\build\build.ps1
```

Скрипт собирает оба комплекта: `Program` (Vesy.exe + Runtime + app + Docs) и
`Emulator` (VesyEmulator.exe + Runtime без OPC UA-библиотек + app + docs).
Требуется .NET Framework 4.x (csc.exe) и переносимый Python (путь задаётся параметром `-Python`).

Документация:

```powershell
cd Program\SourceCode
python tools\make_manual_user.py
python tools\make_manual_dev.py
powershell -ExecutionPolicy Bypass -File tools\docx2pdf.ps1 "..\Docs\Руководство_пользователя.docx" "..\Docs\Руководство_программиста.docx"
```

## Тесты

```powershell
cd Program\SourceCode
python -m unittest discover -s tests -v      # сервер, протокол, OPC UA, окно

cd ..\..\Emulator\SourceCode
python -m unittest discover -s tests -v      # эмулятор
```

## Ограничения

1. CRC подтверждён на симуляторе — перед пуском нужен прогон с живым прибором.
2. Протокол `6.43` не поддержан.
3. Тара прибора не сохраняется при отключении питания; отдельной команды тары нет.
4. OPC UA-сервер и прибор должны быть в одной сети; порт по умолчанию 4840.
5. Один процесс: закрытие окна останавливает публикацию (для службы — `--headless`).

## Состав исходников Program

```
app/protocol.py       кодек «Тензо-М»: кадр, CRC-8/0x69, BCD, CON, STATUS, ошибки
app/transports.py     COM-порт (pyserial или Win32/ctypes), TCP-шлюз, список портов
app/device.py         TensoDevice: транзакции, повторы, таймауты, чтение
app/factory.py        сборка TensoDevice по конфигурации
app/model.py          модель конфигурации, JSON
app/manager.py        опрос, снимки состояния, тарирование
app/opcua_server.py   OPC UA: узлы, публикация, методы, порт, перехват записи
app/gui.py            окно Tkinter, диалоги, таблица
app/main.py           режим без окна
app/simulator.py      TCP-симулятор прибора (для отладки)
app/client_check.py   проверка OPC UA-клиентом
build/launcher.cs     запускатель Vesy.exe / VesyEmulator.exe
build/build.ps1       сборка Program и Emulator
tests/                автотесты сервера
tools/                генераторы руководств, утилита тарирования
docs/                 скриншоты
```
