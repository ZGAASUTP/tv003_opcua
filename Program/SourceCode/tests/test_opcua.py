import asyncio
import socket
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from asyncua import Client, ua  # noqa: E402
from asyncua.crypto import cert_gen  # noqa: E402
from asyncua.crypto.security_policies import SecurityPolicyBasic256Sha256  # noqa: E402
from cryptography import x509  # noqa: E402

from app import simulator  # noqa: E402
from app.manager import TerminalManager  # noqa: E402
from app.model import AppConfig, OpcuaConfig, TerminalConfig  # noqa: E402
from app.opcua_server import OpcuaService  # noqa: E402


def free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return sock.getsockname()[1]


def wait_for(predicate, timeout: float = 8.0, step: float = 0.05):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        value = predicate()
        if value:
            return value
        time.sleep(step)
    return None


class OpcuaTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.state = simulator.DeviceState(address=1, decimals=3, use_crc=True)
        cls.dev = simulator._TcpServer(("127.0.0.1", 0), cls.state)
        cls.dev_port = cls.dev.server_address[1]
        cls.ctl = simulator._ControlServer(("127.0.0.1", 0), cls.state)
        cls.ctl_port = cls.ctl.server_address[1]
        threading.Thread(target=cls.dev.serve_forever, daemon=True).start()
        threading.Thread(target=cls.ctl.serve_forever, daemon=True).start()
        time.sleep(0.2)

        cls.cert_dir = Path(__file__).resolve().parent / "_tmp" / f"certs_{free_port()}"
        cls.cert_dir.mkdir(parents=True, exist_ok=True)
        cls.config = AppConfig(
            autostart=False,
            poll_interval_ms=100,
            opcua=OpcuaConfig(bind="127.0.0.1", port=free_port(), cert_dir=str(cls.cert_dir)),
            terminals=[TerminalConfig(name="Весы", kind="ethernet",
                                      host="127.0.0.1", port=cls.dev_port, address=1)],
        )
        cls.manager = TerminalManager(cls.config)
        cls.manager.start()
        cls.service = OpcuaService(cls.manager, cls.config.opcua, publish_interval=0.1)
        cls.ok = cls.service.start(timeout=20)
        cls.url = cls.service.endpoint

    @classmethod
    def tearDownClass(cls):
        cls.service.stop()
        cls.manager.stop()
        cls.dev.shutdown()
        cls.dev.server_close()
        cls.ctl.shutdown()
        cls.ctl.server_close()
        import shutil

        shutil.rmtree(cls.cert_dir, ignore_errors=True)

    def control(self, command: str) -> str:
        with socket.create_connection(("127.0.0.1", self.ctl_port), 2.0) as sock:
            sock.recv(1024)
            sock.sendall((command + "\n").encode())
            return sock.recv(4096).decode().strip()

    def setUp(self):
        self.control("clear_zero")
        self.control("gross 12.345")
        self.control("tare 0")
        self.control("silence 0")
        self.control("stable 1")
        self.assertTrue(self.ok, f"OPC UA не запустился: {self.service.error}")
        time.sleep(0.4)

    async def _open(self):
        client = Client(url=self.url)
        await client.connect()
        idx = await client.get_namespace_index("urn:tenso-m:tv003")
        scales = await client.nodes.objects.get_child(f"{idx}:Scales")
        dev = (await scales.get_children())[0]
        return client, idx, dev

    def test_publishes_weight(self):
        async def run():
            client, idx, dev = await self._open()
            try:
                weight = await dev.get_child(f"{idx}:Weight")
                net = await weight.get_child(f"{idx}:NetWeight")
                gross = await weight.get_child(f"{idx}:GrossWeight")
                dv = await net.read_data_value(raise_on_bad_status=False)
                self.assertTrue(dv.StatusCode.is_good())
                self.assertAlmostEqual(dv.Value.Value, 12.345, places=3)
                self.assertAlmostEqual(await gross.read_value(), 12.345, places=3)
            finally:
                await client.disconnect()

        asyncio.run(run())

    def test_tare_command_tag(self):
        """Запись True в TareCommand обнуляет прибор, тег возвращается в False."""

        async def run():
            client, idx, dev = await self._open()
            try:
                weight = await dev.get_child(f"{idx}:Weight")
                command = await weight.get_child(f"{idx}:TareCommand")
                net = await weight.get_child(f"{idx}:NetWeight")

                await command.write_value(ua.Variant(True, ua.VariantType.Boolean))
                self.assertTrue(wait_for(lambda: (self.manager.snapshot(0).gross is not None and abs(self.manager.snapshot(0).gross) < 0.01), 8.0))
                time.sleep(0.4)

                self.assertFalse(await command.read_value())
                self.assertAlmostEqual((await net.read_data_value()).Value.Value, 0.0, places=3)
                self.assertAlmostEqual(self.manager.snapshot(0).gross, 0.0, places=3)
            finally:
                await client.disconnect()

        asyncio.run(run())

    def test_tare_method(self):
        async def run():
            client, idx, dev = await self._open()
            try:
                methods = await dev.get_child(f"{idx}:Methods")
                tare = await methods.get_child(f"{idx}:Tare")
                await dev.call_method(tare.nodeid)
                self.assertTrue(wait_for(lambda: (self.manager.snapshot(0).gross is not None and abs(self.manager.snapshot(0).gross) < 0.01), 8.0))
                self.assertAlmostEqual(self.manager.snapshot(0).net, 0.0, places=3)
            finally:
                await client.disconnect()

        asyncio.run(run())

    def test_bad_quality_when_offline(self):
        async def run():
            client, idx, dev = await self._open()
            try:
                weight = await dev.get_child(f"{idx}:Weight")
                net = await weight.get_child(f"{idx}:NetWeight")
                self.control("silence 1")
                self.assertTrue(wait_for(lambda: not (self.manager.snapshot(0).online), 8.0))
                time.sleep(0.5)
                dv = await net.read_data_value(raise_on_bad_status=False)
                self.assertTrue(dv.StatusCode.is_bad())
                self.control("silence 0")
            finally:
                await client.disconnect()

        asyncio.run(run())

    def test_secure_endpoint_and_connection(self):
        """Сервер предлагает Basic256Sha256 и принимает защищённое подключение."""

        async def run():
            probe = Client(self.url)
            endpoints = await probe.connect_and_get_server_endpoints()
            policies = {e.SecurityPolicyUri.split("#")[-1] for e in endpoints}
            await probe.disconnect()
            self.assertIn("Basic256Sha256", policies)
            self.assertIn("None", policies)

            host = socket.gethostname()
            key = self.cert_dir / "client_key.pem"
            crt = self.cert_dir / "client_cert.der"
            await cert_gen.setup_self_signed_certificate(
                key, crt, f"urn:{host}:TensoM:TestClient", host,
                [x509.oid.ExtendedKeyUsageOID.CLIENT_AUTH], {"commonName": "TestClient"},
            )
            client = Client(self.url)
            await client.set_security(SecurityPolicyBasic256Sha256, crt, key)
            await client.connect()
            try:
                idx = await client.get_namespace_index("urn:tenso-m:tv003")
                scales = await client.nodes.objects.get_child(f"{idx}:Scales")
                self.assertEqual(len(await scales.get_children()), 1)
            finally:
                await client.disconnect()

        asyncio.run(run())

    def test_port_matches_config(self):
        self.assertIn(str(self.config.opcua.port), self.url)
        with socket.create_connection(("127.0.0.1", self.config.opcua.port), 2.0):
            pass


if __name__ == "__main__":
    unittest.main()
