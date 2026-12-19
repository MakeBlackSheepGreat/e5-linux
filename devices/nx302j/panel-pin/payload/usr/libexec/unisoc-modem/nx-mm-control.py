#!/usr/bin/python3
"""SIM PIN controls over ModemManager D-Bus with stdin-only credentials."""

from __future__ import annotations

import asyncio
import json
import re
import subprocess
import sys


sys.path.insert(0, "/usr/lib/e5/vendor/dbus_next-0.2.3-py3-none-any.whl")
from dbus_next import BusType, Message, MessageType  # noqa: E402
from dbus_next.aio import MessageBus  # noqa: E402


MM = "org.freedesktop.ModemManager1"
SIM_INTERFACE = MM + ".Sim"


def query(slot: str, command: str) -> str:
    completed = subprocess.run(
        ["e5-at", "-t", "5", f"AT+SPACTCARD={slot};{command[2:]}"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=8,
        check=False,
    )
    return completed.stdout if completed.returncode == 0 else ""


def sim_state(slot: str) -> str:
    response = query(slot, "AT+CPIN?")
    match = re.search(r"\+CPIN:\s*([^\r\n]+)", response)
    value = match.group(1).strip() if match else "UNKNOWN"
    return value if value in ("READY", "SIM PIN", "SIM PUK", "SIM PIN2", "SIM PUK2") else "UNKNOWN"


def pin_snapshot(slot: str) -> dict[str, object]:
    state = sim_state(slot)
    lock = query(slot, 'AT+CLCK="SC",2')
    found = re.search(r"\+CLCK:\s*([01])", lock)
    enabled = found.group(1) == "1" if found else None
    retries: dict[str, object] = {}
    for name, key in (("SIM PIN", "pin"), ("SIM PUK", "puk")):
        response = query(slot, f'AT+CPINR="{name}"')
        match = re.search(
            rf'\+CPINR:\s*"?{re.escape(name)}"?\s*,\s*(\d+)(?:\s*,\s*(\d+))?',
            response,
        )
        retries[key] = (
            {"remaining": int(match.group(1)),
             "total": int(match.group(2)) if match.group(2) else None}
            if match else None
        )
    return {"ok": 1, "state": state, "enabled": enabled, "retries": retries}


def sim_path(slot: str) -> str:
    completed = subprocess.run(
        ["mmcli", "-J", "-m", "any", "--timeout=10"],
        stdout=subprocess.PIPE,
        stderr=subprocess.DEVNULL,
        text=True,
        timeout=15,
        check=False,
    )
    if completed.returncode:
        raise RuntimeError("modemmanager_unavailable")
    generic = json.loads(completed.stdout)["modem"]["generic"]
    slots = generic.get("sim-slots")
    index = int(slot)
    if isinstance(slots, list) and len(slots) > index and isinstance(slots[index], str):
        path = slots[index]
    else:
        path = generic.get("sim")
    if not isinstance(path, str) or not path.startswith("/org/freedesktop/ModemManager1/SIM/"):
        raise RuntimeError("sim_unavailable")
    return path


async def dbus_call(path: str, method: str, signature: str, body: list[object]) -> None:
    bus = await MessageBus(bus_type=BusType.SYSTEM).connect()
    try:
        reply = await asyncio.wait_for(
            bus.call(
                Message(
                    destination=MM,
                    path=path,
                    interface=SIM_INTERFACE,
                    member=method,
                    signature=signature,
                    body=body,
                )
            ),
            30,
        )
        if reply.message_type == MessageType.ERROR:
            name = reply.error_name or ""
            if "SimPin" in name:
                raise RuntimeError("sim_pin_rejected")
            if "SimPuk" in name:
                raise RuntimeError("sim_puk_rejected")
            if "WrongSimState" in name:
                raise RuntimeError("wrong_sim_state")
            if "SimNotInserted" in name:
                raise RuntimeError("sim_not_inserted")
            raise RuntimeError("modemmanager_rejected")
    finally:
        bus.disconnect()


def validate_pin(value: object, minimum: int = 4, maximum: int = 8) -> str:
    if not isinstance(value, str) or not re.fullmatch(rf"[0-9]{{{minimum},{maximum}}}", value):
        raise ValueError("invalid_pin")
    return value


async def execute(request: dict[str, object]) -> dict[str, object]:
    action = request.get("action")
    slot = str(request.get("slot", "0"))
    if slot not in ("0", "1"):
        raise ValueError("invalid_slot")
    if action == "sim_pin_get":
        return pin_snapshot(slot)
    path = sim_path(slot)
    if action == "sim_pin_unlock":
        kind = request.get("kind")
        if kind == "SIM PUK":
            puk = validate_pin(request.get("pin"), 8, 8)
            new_pin = validate_pin(request.get("new_pin"))
            await dbus_call(path, "SendPuk", "ss", [puk, new_pin])
        elif kind == "SIM PIN":
            pin = validate_pin(request.get("pin"))
            await dbus_call(path, "SendPin", "s", [pin])
        else:
            raise ValueError("invalid_unlock_kind")
        return {"ok": 1, "state": sim_state(slot)}
    if action == "sim_pin_set":
        pin = validate_pin(request.get("pin"))
        enabled = request.get("enabled")
        if type(enabled) is not bool:
            raise ValueError("invalid_enabled")
        await dbus_call(path, "EnablePin", "sb", [pin, enabled])
        return {"ok": 1}
    if action == "sim_pin_change":
        old_pin = validate_pin(request.get("pin"))
        new_pin = validate_pin(request.get("new_pin"))
        await dbus_call(path, "ChangePin", "ss", [old_pin, new_pin])
        return {"ok": 1}
    raise ValueError("unknown_action")


async def main() -> int:
    try:
        if len(sys.argv) > 1:
            with open(sys.argv[1], encoding="utf-8") as stream:
                request = json.load(stream)
        else:
            request = json.load(sys.stdin)
        if not isinstance(request, dict):
            raise ValueError("invalid_request")
        result = await execute(request)
    except (ValueError, RuntimeError, KeyError, TypeError, ValueError, json.JSONDecodeError) as error:
        message = str(error)
        safe = message if message in {
            "invalid_slot", "invalid_pin", "invalid_enabled", "invalid_unlock_kind",
            "unknown_action", "sim_pin_rejected", "sim_puk_rejected",
            "wrong_sim_state", "sim_not_inserted", "modemmanager_rejected",
            "modemmanager_unavailable", "sim_unavailable",
        } else "sim_control_failed"
        result = {"ok": 0, "error": safe}
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0 if result.get("ok") else 1


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
