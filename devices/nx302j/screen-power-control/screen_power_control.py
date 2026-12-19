#!/usr/bin/env python3
"""Backend adapter for the NX302J screen charging-boot setting."""

from __future__ import annotations

import argparse
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
from typing import Any


SETTING_ID = "charge_auto_start"
SETTING_LABEL = "充电·插电自动启动"
SETTING_NOTE = "关机后插电跳过充电动画，下次启动生效"
DEFAULT_GATE = Path("/etc/rc.d/S08nx-charge-mode")
DEFAULT_OBJECTS = ("mu300-charge", "e5-charge")
DEFAULT_UBUS = shutil.which("ubus") or "/bin/ubus"
_INTEGER = re.compile(r"^[0-9]{1,3}$")
_ERROR = re.compile(r"^(charge_[a-z_]+|screen_power_[a-z_]+)$")


class AdapterError(RuntimeError):
    """An adapter failure with a stable public error code."""

    def __init__(self, code: str, **detail: Any) -> None:
        super().__init__(code)
        self.code = code
        self.detail = detail


class RpcCommandError(RuntimeError):
    """The ubus transport could not produce a valid reply."""


@dataclass(frozen=True)
class ChargeSnapshot:
    enabled: bool
    start: int
    stop: int
    power_on: bool
    nx_gate: bool
    supported: bool
    available: bool

    def as_public(self) -> dict[str, Any]:
        return {
            "enabled": self.enabled,
            "start": self.start,
            "stop": self.stop,
            "power_on": self.power_on,
            "nx_gate": self.nx_gate,
            "supported": self.supported,
            "available": self.available,
        }

    def configure_payload(self, power_on: bool | None = None) -> dict[str, int]:
        return {
            "enabled": int(self.enabled),
            "start": self.start,
            "stop": self.stop,
            "power_on": int(self.power_on if power_on is None else power_on),
        }


class UbusChargeRpc:
    """Invoke the existing charge RPC objects without a shell."""

    def __init__(
        self,
        ubus: str = DEFAULT_UBUS,
        timeout: float = 4.0,
        runner: Callable[..., subprocess.CompletedProcess[bytes]] = subprocess.run,
    ) -> None:
        self.ubus = ubus
        self.timeout = timeout
        self.runner = runner

    def call(
        self,
        object_name: str,
        method: str,
        payload: Mapping[str, Any],
    ) -> dict[str, Any]:
        command = [
            self.ubus,
            "-t",
            str(self.timeout),
            "call",
            object_name,
            method,
        ]
        try:
            completed = self.runner(
                command,
                input=json.dumps(payload, separators=(",", ":")).encode(),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout,
                check=False,
            )
        except (OSError, subprocess.SubprocessError) as exc:
            raise RpcCommandError("charge_unavailable") from exc
        if completed.returncode != 0:
            raise RpcCommandError("charge_unavailable")
        try:
            result = json.loads(completed.stdout.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise RpcCommandError("charge_unavailable") from exc
        if not isinstance(result, dict):
            raise RpcCommandError("charge_unavailable")
        return result


class UciGateRestorer:
    """Restore the nx_gate ownership bit after an uncertain RPC write."""

    def __init__(
        self,
        uci: str = "/sbin/uci",
        package: str = "mu300-charge",
        section: str = "main",
        option: str = "nx_gate",
    ) -> None:
        self.uci = uci
        self.package = package
        self.section = section
        self.option = option

    def __call__(self, value: bool) -> None:
        target = f"{self.package}.{self.section}.{self.option}={int(value)}"
        for argv in ([self.uci, "-q", "set", target], [self.uci, "-q", "commit", self.package]):
            try:
                completed = subprocess.run(
                    argv,
                    stdout=subprocess.PIPE,
                    stderr=subprocess.PIPE,
                    timeout=3,
                    check=False,
                )
            except (OSError, subprocess.SubprocessError) as exc:
                raise AdapterError("screen_power_gate_restore_failed") from exc
            if completed.returncode != 0:
                raise AdapterError("screen_power_gate_restore_failed")


def executable_gate(path: Path) -> bool:
    try:
        return path.is_file() and os.access(path, os.X_OK)
    except OSError:
        return False


def _strict_bool(report: Mapping[str, Any], key: str) -> bool:
    value = report.get(key)
    if type(value) is not bool:
        raise AdapterError("screen_power_policy_invalid", field=key)
    return value


def _bounded_int(report: Mapping[str, Any], key: str, low: int, high: int) -> int:
    value = report.get(key)
    if type(value) is int and low <= value <= high:
        return value
    if isinstance(value, str) and _INTEGER.fullmatch(value):
        number = int(value)
        if low <= number <= high:
            return number
    raise AdapterError("screen_power_policy_invalid", field=key)


def snapshot(report: Mapping[str, Any]) -> ChargeSnapshot:
    if report.get("ok") is not True:
        code = report.get("error")
        if not isinstance(code, str) or not _ERROR.fullmatch(code):
            code = "screen_power_policy_invalid"
        raise AdapterError(code)
    result = ChargeSnapshot(
        enabled=_strict_bool(report, "enabled"),
        start=_bounded_int(report, "start", 20, 95),
        stop=_bounded_int(report, "stop", 50, 100),
        power_on=_strict_bool(report, "power_on"),
        nx_gate=_strict_bool(report, "nx_gate"),
        supported=_strict_bool(report, "supported"),
        available=_strict_bool(report, "available"),
    )
    if result.start >= result.stop:
        raise AdapterError("screen_power_policy_invalid", field="threshold_order")
    return result


def setting_item(value: bool, *, available: bool, note: str = SETTING_NOTE) -> dict[str, Any]:
    return {
        "id": SETTING_ID,
        "type": "toggle",
        "label": SETTING_LABEL,
        "value": value,
        "available": available,
        "reload": True,
        "note": note,
    }


class ScreenPowerControl:
    """Read, configure and verify the existing charge RPC policy."""

    def __init__(
        self,
        rpc: UbusChargeRpc | None = None,
        *,
        objects: Sequence[str] = DEFAULT_OBJECTS,
        gate: Path | str = DEFAULT_GATE,
        gate_checker: Callable[[Path], bool] = executable_gate,
        gate_restorer: Callable[[bool], None] | None = None,
    ) -> None:
        if not objects or any(not isinstance(name, str) or not name for name in objects):
            raise ValueError("at least one RPC object is required")
        self.rpc = rpc or UbusChargeRpc()
        self.objects = tuple(objects)
        self.gate = Path(gate)
        self.gate_checker = gate_checker
        self.gate_restorer = gate_restorer or UciGateRestorer()

    def _gate_present(self) -> bool:
        try:
            return self.gate_checker(self.gate) is True
        except OSError:
            return False

    def _read_state(self) -> tuple[ChargeSnapshot, str]:
        states: list[tuple[ChargeSnapshot, str]] = []
        failures: list[str] = []
        policy_failures: list[AdapterError] = []
        for object_name in self.objects:
            try:
                report = self.rpc.call(object_name, "get", {})
                states.append((snapshot(report), object_name))
            except AdapterError as exc:
                code = getattr(exc, "code", type(exc).__name__)
                failures.append(f"{object_name}:{code}")
                if exc.code.startswith("screen_power_"):
                    policy_failures.append(exc)
            except (RpcCommandError, OSError, ValueError) as exc:
                code = getattr(exc, "code", type(exc).__name__)
                failures.append(f"{object_name}:{code}")
        if policy_failures:
            raise policy_failures[0]
        if not states:
            raise AdapterError("screen_power_unavailable", sources=failures)
        first, backend = states[0]
        for other, object_name in states[1:]:
            if other != first:
                raise AdapterError(
                    "screen_power_source_conflict",
                    sources=[backend, object_name],
                )
        return first, backend

    def read(self) -> dict[str, Any]:
        try:
            current, backend = self._read_state()
        except AdapterError as exc:
            status = 400 if exc.code in (
                "screen_power_invalid",
                "screen_power_policy_invalid",
            ) else 503
            return {
                "ok": False,
                "status": status,
                "available": False,
                "error": exc.code,
                **exc.detail,
            }
        gate_present = self._gate_present()
        available = current.supported and current.available and gate_present
        if not current.supported:
            error = "screen_power_unsupported"
        elif not current.available:
            error = "screen_power_unavailable"
        elif not gate_present:
            error = "screen_power_boot_gate_missing"
        else:
            error = None
        result: dict[str, Any] = {
            "ok": True,
            "status": 200,
            "available": available,
            "backend": backend,
            "boot_gate": gate_present,
            "value": current.power_on,
            "readback": current.as_public(),
            "item": setting_item(
                current.power_on,
                available=available,
                note=SETTING_NOTE if gate_present else "启动门控未安装，设置不可写",
            ),
        }
        if error:
            result["error"] = error
        return result

    def _verify(
        self,
        after: ChargeSnapshot,
        before: ChargeSnapshot,
        target: bool,
    ) -> bool:
        return (
            after.enabled == before.enabled
            and after.start == before.start
            and after.stop == before.stop
            and after.power_on is target
            and after.nx_gate is True
        )

    def _rollback(
        self,
        *,
        backend: str,
        before: ChargeSnapshot,
        error: str,
    ) -> dict[str, Any]:
        failures: list[str] = []
        try:
            reply = self.rpc.call(
                backend,
                "configure",
                before.configure_payload(),
            )
            if reply.get("ok") is not True:
                failures.append("screen_power_rollback_failed")
                backend_error = reply.get("error")
                if isinstance(backend_error, str) and _ERROR.fullmatch(backend_error):
                    failures.append(backend_error)
        except (AdapterError, RpcCommandError, OSError, ValueError):
            failures.append("screen_power_rollback_failed")
        try:
            self.gate_restorer(before.nx_gate)
        except AdapterError as exc:
            failures.append(exc.code)
        try:
            after, _ = self._read_state()
        except AdapterError as exc:
            failures.append(exc.code)
            after = None
        verified = (
            after is not None
            and after.enabled == before.enabled
            and after.start == before.start
            and after.stop == before.stop
            and after.power_on == before.power_on
            and after.nx_gate == before.nx_gate
            and not failures
        )
        rollback = {
            "attempted": True,
            "ok": verified,
            "readback": after.as_public() if after is not None else None,
            "errors": failures,
        }
        return {
            "ok": False,
            "status": 503,
            "available": True,
            "error": error,
            "rollback": rollback,
        }

    def write(self, value: bool) -> dict[str, Any]:
        if type(value) is not bool:
            raise AdapterError("screen_power_invalid")
        try:
            before, backend = self._read_state()
        except AdapterError as exc:
            return {
                "ok": False,
                "status": 400 if exc.code in (
                    "screen_power_invalid",
                    "screen_power_policy_invalid",
                ) else 503,
                "available": False,
                "error": exc.code,
                **exc.detail,
            }
        if not self._gate_present():
            return {
                "ok": False,
                "status": 503,
                "available": False,
                "error": "screen_power_boot_gate_missing",
            }
        if not before.supported or not before.available:
            return {
                "ok": False,
                "status": 503,
                "available": False,
                "error": "screen_power_unsupported" if not before.supported
                else "screen_power_unavailable",
            }
        if before.power_on is value:
            return {
                "ok": True,
                "status": 200,
                "available": True,
                "changed": False,
                "backend": backend,
                "value": value,
                "readback": before.as_public(),
                "item": setting_item(value, available=True),
            }

        payload = before.configure_payload(value)
        try:
            reply = self.rpc.call(backend, "configure", payload)
        except (RpcCommandError, OSError, ValueError):
            return self._rollback(
                backend=backend,
                before=before,
                error="screen_power_write_failed",
            )
        if not isinstance(reply, dict) or reply.get("ok") is not True:
            code = reply.get("error") if isinstance(reply, dict) else None
            if not isinstance(code, str) or not _ERROR.fullmatch(code):
                code = "screen_power_write_failed"
            return self._rollback(backend=backend, before=before, error=code)

        try:
            after, _ = self._read_state()
        except AdapterError:
            return self._rollback(
                backend=backend,
                before=before,
                error="screen_power_readback_failed",
            )
        if not self._verify(after, before, value):
            return self._rollback(
                backend=backend,
                before=before,
                error="screen_power_readback_mismatch",
            )
        return {
            "ok": True,
            "status": 200,
            "available": True,
            "changed": True,
            "backend": backend,
            "value": value,
            "readback": after.as_public(),
            "item": setting_item(value, available=True),
        }


def post_settings(
    body: Any,
    adapter: ScreenPowerControl | None = None,
) -> tuple[int, dict[str, Any]]:
    """Translate a screen-settings POST body into an adapter response."""
    if not isinstance(body, Mapping):
        return 400, {"ok": False, "status": 400, "error": "screen_power_invalid"}
    if set(body) != {"id", "value"}:
        return 400, {"ok": False, "status": 400, "error": "screen_power_invalid"}
    if body.get("id") not in (SETTING_ID, "power_on"):
        return 400, {"ok": False, "status": 400, "error": "screen_power_invalid"}
    if type(body.get("value")) is not bool:
        return 400, {"ok": False, "status": 400, "error": "screen_power_invalid"}
    control = adapter or ScreenPowerControl()
    try:
        result = control.write(body["value"])
    except AdapterError as exc:
        return 400, {
            "ok": False,
            "status": 400,
            "error": exc.code,
            **exc.detail,
        }
    return int(result.get("status", 503)), result


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument("--read", action="store_true")
    action.add_argument("--set", choices=("0", "1"))
    parser.add_argument("--gate", type=Path, default=DEFAULT_GATE)
    parser.add_argument("--ubus", default=DEFAULT_UBUS)
    args = parser.parse_args(argv)

    control = ScreenPowerControl(
        UbusChargeRpc(ubus=args.ubus),
        gate=args.gate,
    )
    if args.read:
        result = control.read()
    else:
        result = control.write(args.set == "1")
    print(json.dumps(result, ensure_ascii=False, separators=(",", ":")))
    return 0 if result.get("ok") is True else 1


if __name__ == "__main__":
    raise SystemExit(main())
