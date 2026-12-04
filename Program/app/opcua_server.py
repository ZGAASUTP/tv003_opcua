"""Встроенный OPC UA-сервер.

Сервер не опрашивает приборы сам: он берёт готовые срезы у TerminalManager
(единственного владельца COM-портов) и публикует их в адресное пространство.
Поэтому окно и SCADA видят одни и те же значения, а RS-485 не делится между
двумя мастерами.

Тарирование выполняется на самом приборе: команда C0h «обнулить показания»
переносит нуль на текущую нагрузку. Запустить её можно двумя способами:
  * записать True в тег Weight/TareCommand (после выполнения сервер сам
    возвращает False и публикует результат в Weight/TareResult);
  * вызвать метод Methods/Tare.

Отдельной команды «тара» в протоколе ТВ-003/05Н нет, поэтому с точки зрения
оператора результат совпадает с кнопкой ТАРА: прибор начинает показывать вес
груза без тары, а нуль остаётся на таре.

Сервер поднимается в отдельном потоке со своим asyncio-циклом; порт и адрес
привязки берутся из конфигурации (opcua.bind / opcua.port).
"""

from __future__ import annotations

import asyncio
import logging
import socket
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from asyncua import Server, ua
from asyncua.crypto import cert_gen
from cryptography import x509

from .manager import Snapshot, TerminalManager
from .model import OpcuaConfig, app_dir

log = logging.getLogger(__name__)


async def _describe(node: Any, text: str) -> None:
    """Записать Description узла (в asyncua 2.x отдельного setter нет)."""
    await node.write_attribute(
        ua.AttributeIds.Description,
        ua.DataValue(ua.Variant(ua.LocalizedText(text))),
    )


class DeviceNode:
    """Узлы OPC UA одного терминала."""

    def __init__(self, idx: int, root: Any, name: str, index: int, manager: TerminalManager):
        self.idx = idx
        self.root = root
        self.name = name
        self.index = index
        self.manager = manager

    def nid(self, path: str) -> ua.NodeId:
        # Идентификатор узла — без префикса "s=": в Alpha и других клиентах
        # строка идентификатора должна быть ровно "Весы 1/Weight/NetWeight".
        return ua.NodeId(f"{self.name}/{path}", self.idx)

    def qn(self, path: str) -> ua.QualifiedName:
        return ua.QualifiedName(path.rsplit("/", 1)[-1], self.idx)

    async def create(self) -> None:
        idx = self.idx
        obj = await self.root.add_object(self.nid("Device"), ua.QualifiedName(self.name, idx))
        await _describe(obj, f"Весоизмерительный преобразователь ТВ-003/05Н ({self.name})")

        weight = await obj.add_folder(self.nid("Weight"), self.qn("Weight"))
        self.net = await weight.add_variable(self.nid("Weight/NetWeight"), self.qn("NetWeight"), 0.0)
        self.gross = await weight.add_variable(self.nid("Weight/GrossWeight"), self.qn("GrossWeight"), 0.0)
        self.device_net = await weight.add_variable(
            self.nid("Weight/DeviceNetWeight"), self.qn("DeviceNetWeight"), 0.0
        )
        self.tare = await weight.add_variable(self.nid("Weight/Tare"), self.qn("Tare"), 0.0)
        # Команда тарирования: запись True запускает C0h, сервер сразу сбрасывает
        # значение в False, чтобы команда не «залипла» и её можно было повторить.
        self.tare_command = await weight.add_variable(
            self.nid("Weight/TareCommand"), self.qn("TareCommand"), False
        )
        self.tare_result = await weight.add_variable(
            self.nid("Weight/TareResult"), self.qn("TareResult"), "", ua.VariantType.String
        )
        self.last_tare = await weight.add_variable(
            self.nid("Weight/LastTare"), self.qn("LastTare"), datetime(2000, 1, 1), ua.VariantType.DateTime
        )
        self.stable = await weight.add_variable(self.nid("Weight/Stable"), self.qn("Stable"), False)
        self.overload = await weight.add_variable(self.nid("Weight/Overload"), self.qn("Overload"), False)
        self.decimals = await weight.add_variable(
            self.nid("Weight/Decimals"), self.qn("Decimals"), 0, ua.VariantType.Int32
        )

        await _describe(self.net, "Вес НЕТТО с учётом программной тары, кг")
        await _describe(self.gross, "Вес БРУТТО, кг")
        await _describe(self.device_net, "Вес НЕТТО прибора (после тары на терминале), кг")
        await _describe(self.tare, "Тара: БРУТТО − НЕТТО, кг")
        await _describe(self.tare_command, "Запись True = тарировать (обнулить) прибор")
        await _describe(self.tare_result, "Результат последней команды тарирования")
        await _describe(self.last_tare, "Время последнего тарирования")
        await _describe(self.stable, "Вес успокоился")
        await _describe(self.overload, "Перегруз весов")
        await _describe(self.decimals, "Число знаков после запятой")

        eu = await self.net.add_property(self.nid("Weight/EngineeringUnits"), self.qn("EngineeringUnits"), "kg")
        await _describe(eu, "Единица измерения")

        diag = await obj.add_folder(self.nid("Diagnostics"), self.qn("Diagnostics"))
        self.online = await diag.add_variable(self.nid("Diagnostics/Online"), self.qn("Online"), False)
        self.last_read = await diag.add_variable(
            self.nid("Diagnostics/LastRead"), self.qn("LastRead"), datetime(2000, 1, 1), ua.VariantType.DateTime
        )
        self.errors = await diag.add_variable(
            self.nid("Diagnostics/ConsecutiveErrors"), self.qn("ConsecutiveErrors"), 0, ua.VariantType.UInt32
        )
        self.frames_sent = await diag.add_variable(
            self.nid("Diagnostics/FramesSent"), self.qn("FramesSent"), 0, ua.VariantType.UInt32
        )
        self.frames_received = await diag.add_variable(
            self.nid("Diagnostics/FramesReceived"), self.qn("FramesReceived"), 0, ua.VariantType.UInt32
        )
        self.crc_errors = await diag.add_variable(
            self.nid("Diagnostics/CrcErrors"), self.qn("CrcErrors"), 0, ua.VariantType.UInt32
        )
        self.timeouts = await diag.add_variable(
            self.nid("Diagnostics/Timeouts"), self.qn("Timeouts"), 0, ua.VariantType.UInt32
        )
        self.last_error = await diag.add_variable(
            self.nid("Diagnostics/LastError"), self.qn("LastError"), "", ua.VariantType.String
        )

        addr = await obj.add_property(
            self.nid("Address"), self.qn("Address"), int(self.manager.runtimes[self.index].cfg.address),
            ua.VariantType.UInt16,
        )
        await _describe(addr, "Сетевой адрес прибора")
        proto = await obj.add_property(self.nid("Protocol"), self.qn("Protocol"), "Тензо-М (EnSo)")
        await _describe(proto, "Протокол обмена")
        port_value = self.manager.runtimes[self.index].cfg.connection_text()
        port = await obj.add_property(self.nid("Port"), self.qn("Port"), port_value, ua.VariantType.String)
        await _describe(port, "Порт / адрес шлюза")

        methods = await obj.add_folder(self.nid("Methods"), self.qn("Methods"))
        await methods.add_method(self.nid("Methods/Tare"), self.qn("Tare"), self._tare, [], [])
        await _describe(methods, "Команды тарирования")

    # --- команды -----------------------------------------------------------

    async def _tare(self, parent: Any, *args: Any) -> list:
        """Метод OPC UA: обнулить прибор (то же, что запись True в TareCommand)."""
        try:
            self.manager.tare(self.index)
        except Exception as exc:
            log.warning("Tare для %s не выполнена: %s", self.name, exc)
            raise
        return []

    # --- публикация --------------------------------------------------------

    async def update(self, snap: Snapshot) -> None:
        """Записать в узлы текущий снимок состояния терминала."""
        good = ua.StatusCode(ua.StatusCodes.Good)
        bad = ua.StatusCode(ua.StatusCodes.BadCommunicationError)

        if snap.online:
            # В пассивном режиме прибор может отдавать только БРУТТО:
            # отсутствующее значение публикуем как NaN с плохим качеством,
            # а не как честный ноль.
            await self._write(
                self.net,
                snap.net if snap.net is not None else float("nan"),
                ua.VariantType.Double,
                good if snap.net is not None else bad,
            )
            await self._write(
                self.gross,
                snap.gross if snap.gross is not None else float("nan"),
                ua.VariantType.Double,
                good if snap.gross is not None else bad,
            )
            await self._write(self.tare, snap.tare or 0.0, ua.VariantType.Double, good)
            await self._write(self.stable, snap.stable, ua.VariantType.Boolean, good)
            await self._write(self.overload, snap.overload, ua.VariantType.Boolean, good)
            await self._write(self.decimals, snap.decimals, ua.VariantType.Int32, good)
        else:
            await self._write(self.net, float("nan"), ua.VariantType.Double, bad)
            await self._write(self.gross, float("nan"), ua.VariantType.Double, bad)
            await self._write(self.tare, float("nan"), ua.VariantType.Double, bad)
            await self._write(self.stable, False, ua.VariantType.Boolean, bad)
            await self._write(self.overload, False, ua.VariantType.Boolean, bad)
            await self._write(self.decimals, snap.decimals, ua.VariantType.Int32, bad)

        # Команда — импульсная: если клиент выставил True, а сеттер ещё не
        # успел сбросить, сбрасываем здесь, чтобы тег не оставался взведённым.
        if await self.tare_command.read_value():
            await self._write(self.tare_command, False, ua.VariantType.Boolean, good)
        await self._write(self.tare_result, snap.tare_error or "", ua.VariantType.String, good)
        await self._write(
            self.last_tare, snap.last_tare_at or datetime(2000, 1, 1), ua.VariantType.DateTime, good
        )

        await self._write(self.online, snap.online, ua.VariantType.Boolean, good if snap.online else bad)
        await self._write(self.last_read, snap.timestamp, ua.VariantType.DateTime, good)
        await self._write(self.errors, 0 if snap.online else 1, ua.VariantType.UInt32, good)
        await self._write(self.frames_sent, snap.frames_sent, ua.VariantType.UInt32, good)
        await self._write(self.frames_received, snap.frames_received, ua.VariantType.UInt32, good)
        await self._write(self.crc_errors, snap.crc_errors, ua.VariantType.UInt32, good)
        await self._write(self.timeouts, snap.timeouts, ua.VariantType.UInt32, good)
        await self._write(self.last_error, snap.error, ua.VariantType.String, good)

    @staticmethod
    async def _write(node: Any, value: Any, vtype: ua.VariantType, status: ua.StatusCode) -> None:
        dv = ua.DataValue(
            Value=ua.Variant(value, vtype),
            StatusCode=status,
            SourceTimestamp=ua.DateTime.now(),
        )
        await node.write_attribute(ua.AttributeIds.Value, dv)


class OpcuaService:
    """OPC UA-сервер в отдельном потоке."""

    def __init__(self, manager: TerminalManager, cfg: OpcuaConfig, publish_interval: float = 0.25):
        self.manager = manager
        self.cfg = cfg
        self.publish_interval = publish_interval
        self.endpoint = cfg.endpoint()
        self.error: Optional[str] = None
        self._thread: Optional[threading.Thread] = None
        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop: Optional[asyncio.Event] = None
        self._ready = threading.Event()
        self.running = False
        self.cert_path: str = ""

    # --- управление --------------------------------------------------------

    def start(self, timeout: float = 10.0) -> bool:
        if self._thread is not None and self._thread.is_alive():
            return self.running
        self.error = None
        self._ready.clear()
        self._thread = threading.Thread(target=self._thread_main, name="opcua-server", daemon=True)
        self._thread.start()
        self._ready.wait(timeout)
        if self.error:
            return False
        return self.running

    def stop(self) -> None:
        if self._loop is not None and self._stop is not None:
            try:
                self._loop.call_soon_threadsafe(self._stop.set)
            except RuntimeError:
                pass
        if self._thread is not None:
            self._thread.join(timeout=5.0)
            self._thread = None
        self.running = False

    # --- поток и цикл ------------------------------------------------------

    def _thread_main(self) -> None:
        try:
            asyncio.run(self._main())
        except Exception as exc:  # порт занят, ошибка прав и т.п.
            self.error = str(exc)
            log.exception("OPC UA сервер остановлен с ошибкой")
            self._ready.set()

    async def _main(self) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop = asyncio.Event()
        server = Server()
        await server.init()
        server.set_endpoint(self.endpoint)
        server.set_server_name("ТВ-003/05Н — весоизмерительные терминалы")
        server.allow_remote_admin(False)
        await self._configure_security(server)

        idx = await server.register_namespace(self.cfg.namespace)
        scales = await server.nodes.objects.add_folder(
            ua.NodeId("Scales", idx), ua.QualifiedName("Scales", idx)
        )
        await _describe(scales, "Весоизмерительные преобразователи")

        nodes: list[DeviceNode] = []
        for runtime in self.manager.runtimes:
            node = DeviceNode(idx, scales, runtime.cfg.name, runtime.index, self.manager)
            await node.create()
            nodes.append(node)

        # TareCommand пишется клиентом: перехватываем запись, запускаем C0h
        # в отдельном потоке (обмен с прибором блокирующий) и сразу гасим тег.
        for node in nodes:
            await node.tare_command.set_writable()
            self._bind_tare_setter(server, node)

        log.info("OPC UA: %s, пространство имён %s", self.endpoint, self.cfg.namespace)
        try:
            async with server:
                self.running = True
                self._ready.set()
                publisher = asyncio.create_task(self._publisher(nodes))
                try:
                    await self._stop.wait()
                finally:
                    publisher.cancel()
        except OSError as exc:
            self.error = f"не удалось открыть порт {self.cfg.port}: {exc}"
            raise
        finally:
            self.running = False
            self._ready.set()

    async def _configure_security(self, server: Server) -> None:
        """Настроить политики безопасности OPC UA.

        Клиенты Automiq (OpcExplorer) и большинство промышленных SCADA требуют
        защищённый канал и доверяют только серверу с сертификатом. Поэтому при
        включённой безопасности создаём самоподписанный сертификат при первом
        запуске и предлагаем Basic256Sha256 (Sign&Encrypt / Sign), оставляя
        также NoSecurity для простых клиентов и отладки.
        """
        if not self.cfg.security:
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            return

        cert_dir = Path(self.cfg.cert_dir)
        if not cert_dir.is_absolute():
            cert_dir = app_dir() / cert_dir
        try:
            cert_dir.mkdir(parents=True, exist_ok=True)
        except OSError:
            log.exception("OPC UA: не удалось создать каталог сертификатов %s", cert_dir)
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])
            return

        host = socket.gethostname()
        app_uri = f"urn:{host}:TensoM:Vesy"
        key_file = cert_dir / "server_key.pem"
        cert_file = cert_dir / "server_cert.der"
        try:
            await cert_gen.setup_self_signed_certificate(
                key_file,
                cert_file,
                app_uri,
                host,
                [x509.oid.ExtendedKeyUsageOID.SERVER_AUTH],
                {"commonName": "Vesy OPC UA", "organizationName": "Tenso-M"},
            )
            await server.set_application_uri(app_uri)
            await server.load_certificate(cert_file)
            await server.load_private_key(key_file)
            server.set_security_policy(
                [
                    ua.SecurityPolicyType.Basic256Sha256_SignAndEncrypt,
                    ua.SecurityPolicyType.Basic256Sha256_Sign,
                    ua.SecurityPolicyType.NoSecurity,
                ]
            )
            self.cert_path = str(cert_file)
            log.info("OPC UA: сертификат %s, URI %s", cert_file, app_uri)
        except Exception:
            log.exception("OPC UA: не удалось включить шифрование, работаю без защиты")
            server.set_security_policy([ua.SecurityPolicyType.NoSecurity])

    def _bind_tare_setter(self, server: Server, node: DeviceNode) -> None:
        """Перехват записи Weight/TareCommand = True."""

        def setter(node_data: Any, attr: ua.AttributeIds, datavalue: ua.DataValue) -> None:
            try:
                wanted = bool(datavalue.Value.Value)
            except (TypeError, ValueError):
                wanted = False
            # В любом случае храним False: команда — это импульс, а не состояние.
            node_data.attributes[attr].value = ua.DataValue(
                ua.Variant(False, ua.VariantType.Boolean), ua.StatusCode()
            )
            if not wanted:
                return
            log.info("OPC UA: команда тарирования для %s", node.name)

            def run() -> None:
                # Обмен с прибором блокирующий и занимает до нескольких сотен мс,
                # поэтому выполняем его вне цикла OPC UA.
                try:
                    node.manager.tare(node.index)
                except Exception as exc:
                    log.warning("OPC UA: тарирование %s не выполнено: %s", node.name, exc)

            threading.Thread(target=run, name=f"tare-{node.index}", daemon=True).start()

        server.set_attribute_value_setter(node.tare_command.nodeid, setter)

    async def _publisher(self, nodes: list[DeviceNode]) -> None:
        # Публикуем не по подписке на события, а периодическим опросом
        # менеджера: так проще и надёжнее, задержка не больше publish_interval.
        while True:
            for node in nodes:
                snap = self.manager.snapshot(node.index)
                if snap is not None:
                    try:
                        await node.update(snap)
                    except Exception:
                        log.exception("не удалось опубликовать %s", node.name)
            await asyncio.sleep(self.publish_interval)
