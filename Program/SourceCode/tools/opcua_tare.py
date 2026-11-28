"""Проверка тарирования через OPC UA.

    python tools/opcua_tare.py                       # только чтение
    python tools/opcua_tare.py --tare                # записать True в TareCommand
    python tools/opcua_tare.py --tare --name "Весы 1"

Скрипт пишет команду в тег Weight/TareCommand — прибор получает C0h и обнуляется
сам, как при нажатии кнопки на терминале.
"""

from __future__ import annotations

import argparse
import asyncio

from asyncua import Client, ua


async def main(endpoint: str, tare: bool, name_filter: str | None) -> None:
    async with Client(url=endpoint) as client:
        idx = await client.get_namespace_index("urn:tenso-m:tv003")
        scales = await client.nodes.objects.get_child(f"{idx}:Scales")
        for dev in await scales.get_children():
            name = (await dev.read_browse_name()).Name
            if name_filter and name != name_filter:
                continue
            weight = await dev.get_child(f"{idx}:Weight")
            net = await weight.get_child(f"{idx}:NetWeight")
            gross = await weight.get_child(f"{idx}:GrossWeight")
            tare_value = await weight.get_child(f"{idx}:Tare")
            command = await weight.get_child(f"{idx}:TareCommand")
            result = await weight.get_child(f"{idx}:TareResult")

            if tare:
                await command.write_value(ua.Variant(True, ua.VariantType.Boolean))
                await asyncio.sleep(1.0)

            dv = await net.read_data_value(raise_on_bad_status=False)
            print(
                f"{name}: нетто={dv.Value.Value} брутто={await gross.read_value()} "
                f"тара={await tare_value.read_value()} "
                f"команда={await command.read_value()} "
                f"результат={await result.read_value()!r} "
                f"качество={dv.StatusCode.name}"
            )


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--endpoint", default="opc.tcp://127.0.0.1:4840/tenso/")
    ap.add_argument("--tare", action="store_true", help="выполнить тарирование (C0h)")
    ap.add_argument("--name", default=None, help="только указанный терминал")
    args = ap.parse_args()
    asyncio.run(main(args.endpoint, args.tare, args.name))
