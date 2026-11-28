"""Проверка OPC UA-сервера: чтение узлов и подписка на изменения веса.

    python -m app.client_check --endpoint opc.tcp://127.0.0.1:4840/tenso/
"""

from __future__ import annotations

import argparse
import asyncio

from asyncua import Client, ua


async def read_dv(node):
    """Прочитать DataValue, не падая на плохом качестве."""
    dv = await node.read_data_value(raise_on_bad_status=False)
    value = dv.Value.Value if dv.Value is not None else None
    return value, dv.StatusCode


async def dump(endpoint: str, seconds: float) -> None:
    async with Client(url=endpoint) as client:
        idx = await client.get_namespace_index("urn:tenso-m:tv003")
        scales = await client.nodes.objects.get_child(f"{idx}:Scales")
        devices = await scales.get_children()
        print(f"Устройств: {len(devices)}")
        for dev in devices:
            name = (await dev.read_browse_name()).Name
            weight = await dev.get_child(f"{idx}:Weight")
            net = await weight.get_child(f"{idx}:NetWeight")
            gross = await weight.get_child(f"{idx}:GrossWeight")
            stable = await weight.get_child(f"{idx}:Stable")
            online = await (await dev.get_child(f"{idx}:Diagnostics")).get_child(f"{idx}:Online")

            net_value, net_status = await read_dv(net)
            gross_value, _ = await read_dv(gross)
            stable_value, _ = await read_dv(stable)
            online_value, _ = await read_dv(online)
            print(
                f"[{name}] Net={net_value} кг  Gross={gross_value}  "
                f"Stable={stable_value}  Online={online_value}  "
                f"Quality={net_status.name}"
            )

            handler = _Handler()
            sub = await client.create_subscription(200, handler)
            await sub.subscribe_data_change(net)
            print(f"Подписка на {name}/Weight/NetWeight на {seconds:.0f} с ...")
            await asyncio.sleep(seconds)
            await sub.delete()
            print(f"Получено обновлений: {len(handler.values)}; последние: {handler.values[-3:]}")


class _Handler:
    def __init__(self) -> None:
        self.values: list[float] = []

    def datachange_notification(self, node, value, data) -> None:
        self.values.append(value)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="opc.tcp://127.0.0.1:4840/tenso/")
    ap.add_argument("--seconds", type=float, default=3.0)
    args = ap.parse_args()
    asyncio.run(dump(args.endpoint, args.seconds))


if __name__ == "__main__":
    main()
