#!/usr/bin/env python3
"""Offline tests for the NX302J screen charging-boot adapter."""

from __future__ import annotations

import copy
import importlib.util
import json
from pathlib import Path
import subprocess
import sys
import unittest
from unittest import mock


sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "screen_power_control.py"
SPEC = importlib.util.spec_from_file_location("screen_power_control", MODULE_PATH)
assert SPEC and SPEC.loader
MODULE = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = MODULE
SPEC.loader.exec_module(MODULE)


def reply(**overrides):
    value = {
        "ok": True,
        "supported": True,
        "available": True,
        "enabled": True,
        "start": 70,
        "stop": 80,
        "power_on": False,
        "nx_gate": True,
    }
    value.update(overrides)
    return value


class FakeRpc:
    def __init__(self, initial=None, *, missing=(), configure=None):
        self.reports = {
            name: copy.deepcopy(initial if initial is not None else reply())
            for name in MODULE.DEFAULT_OBJECTS
            if name not in missing
        }
        self.calls = []
        self.configure_hook = configure

    def call(self, object_name, method, payload):
        self.calls.append((object_name, method, copy.deepcopy(payload)))
        if object_name not in self.reports:
            raise MODULE.RpcCommandError("charge_unavailable")
        if method == "get":
            return copy.deepcopy(self.reports[object_name])
        if method != "configure":
            raise AssertionError(method)
        report = self.reports[object_name]
        if self.configure_hook is not None:
            result = self.configure_hook(report, payload, self.calls)
            if result is not None:
                return copy.deepcopy(result)
        report["enabled"] = bool(payload["enabled"])
        report["start"] = int(payload["start"])
        report["stop"] = int(payload["stop"])
        report["power_on"] = bool(payload["power_on"])
        report["nx_gate"] = True
        for other in self.reports.values():
            if other is not report:
                other.update(
                    enabled=report["enabled"],
                    start=report["start"],
                    stop=report["stop"],
                    power_on=report["power_on"],
                    nx_gate=report["nx_gate"],
                )
        return copy.deepcopy(report)


class AdapterTests(unittest.TestCase):
    def make(self, rpc, *, gate=True, restorer=None):
        return MODULE.ScreenPowerControl(
            rpc,
            gate_checker=lambda _: gate,
            gate_restorer=restorer or (lambda _: None),
        )

    def test_read_uses_existing_rpc_contract_and_returns_screen_item(self):
        rpc = FakeRpc(reply(power_on=True))
        result = self.make(rpc).read()
        self.assertTrue(result["ok"])
        self.assertTrue(result["available"])
        self.assertTrue(result["value"])
        self.assertEqual(result["backend"], "e5-charge")
        self.assertEqual(result["item"]["id"], MODULE.SETTING_ID)
        self.assertEqual(result["item"]["label"], "充电·插电自动启动")
        self.assertEqual([call[1] for call in rpc.calls], ["get"])

    def test_only_e5_charge_is_queried(self):
        rpc = FakeRpc(missing=("e5-charge",))
        result = self.make(rpc).read()
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "screen_power_unavailable")
        self.assertEqual([call[0] for call in rpc.calls], ["e5-charge"])

    def test_invalid_policy_never_authorizes_a_write(self):
        rpc = FakeRpc()
        rpc.reports["e5-charge"]["start"] = 0
        result = self.make(rpc).read()
        self.assertEqual(result["error"], "screen_power_policy_invalid")
        self.assertEqual([call[1] for call in rpc.calls], ["get"])

    def test_missing_boot_gate_is_readable_and_write_fails_closed(self):
        rpc = FakeRpc()
        control = self.make(rpc, gate=False)
        read = control.read()
        self.assertTrue(read["ok"])
        self.assertFalse(read["available"])
        self.assertEqual(read["error"], "screen_power_boot_gate_missing")
        write = control.write(True)
        self.assertFalse(write["ok"])
        self.assertEqual(write["error"], "screen_power_boot_gate_missing")
        self.assertEqual([call[1] for call in rpc.calls], ["get", "get"])

    def test_missing_boot_gate_precedes_backend_unavailable(self):
        rpc = FakeRpc(reply(available=False))
        control = self.make(rpc, gate=False)
        read = control.read()
        self.assertTrue(read["ok"])
        self.assertFalse(read["available"])
        self.assertEqual(read["error"], "screen_power_boot_gate_missing")
        write = control.write(True)
        self.assertFalse(write["ok"])
        self.assertEqual(write["error"], "screen_power_boot_gate_missing")
        self.assertEqual([call[1] for call in rpc.calls], ["get", "get"])

    def test_available_boot_gate_still_fails_closed_when_backend_unavailable(self):
        rpc = FakeRpc(reply(available=False))
        control = self.make(rpc, gate=True)
        read = control.read()
        self.assertTrue(read["ok"])
        self.assertFalse(read["available"])
        self.assertTrue(read["boot_gate"])
        self.assertEqual(read["error"], "screen_power_unavailable")
        self.assertFalse(read["item"]["available"])
        write = control.write(True)
        self.assertFalse(write["ok"])
        self.assertFalse(write["available"])
        self.assertEqual(write["error"], "screen_power_unavailable")
        self.assertFalse(any(call[1] == "configure" for call in rpc.calls))

    def test_write_sends_full_snapshot_and_reads_back(self):
        rpc = FakeRpc()
        result = self.make(rpc).write(True)
        self.assertTrue(result["ok"])
        self.assertTrue(result["changed"])
        self.assertTrue(result["readback"]["power_on"])
        self.assertTrue(result["readback"]["nx_gate"])
        configure = [call for call in rpc.calls if call[1] == "configure"]
        self.assertEqual(configure, [(
            "e5-charge",
            "configure",
            {"enabled": 1, "start": 70, "stop": 80, "power_on": 1},
        )])
        self.assertEqual(rpc.reports["e5-charge"]["enabled"], True)
        self.assertEqual(rpc.reports["e5-charge"]["start"], 70)
        self.assertEqual(rpc.reports["e5-charge"]["stop"], 80)

    def test_same_value_is_a_noop(self):
        rpc = FakeRpc(reply(power_on=True))
        result = self.make(rpc).write(True)
        self.assertTrue(result["ok"])
        self.assertFalse(result["changed"])
        self.assertFalse(any(call[1] == "configure" for call in rpc.calls))

    def test_post_commit_failure_rolls_back_fields_and_gate(self):
        restored = []

        def configure(report, payload, calls):
            changes = sum(1 for call in calls if call[1] == "configure")
            if changes == 1:
                report.update(
                    enabled=bool(payload["enabled"]),
                    start=int(payload["start"]),
                    stop=int(payload["stop"]),
                    power_on=bool(payload["power_on"]),
                    nx_gate=True,
                )
                return {"ok": False, "saved": True, "error": "charge_apply_failed"}
            report.update(
                enabled=bool(payload["enabled"]),
                start=int(payload["start"]),
                stop=int(payload["stop"]),
                power_on=bool(payload["power_on"]),
                nx_gate=False,
            )
            return report

        rpc = FakeRpc(reply(nx_gate=False), configure=configure)
        result = self.make(rpc, restorer=restored.append).write(True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "charge_apply_failed")
        self.assertTrue(result["rollback"]["ok"])
        self.assertFalse(result["rollback"]["readback"]["power_on"])
        self.assertFalse(result["rollback"]["readback"]["nx_gate"])
        self.assertEqual(restored, [False])
        self.assertEqual(rpc.reports["e5-charge"]["start"], 70)
        self.assertEqual(rpc.reports["e5-charge"]["stop"], 80)

    def test_transport_failure_rolls_back(self):
        def configure(report, payload, calls):
            if sum(1 for call in calls if call[1] == "configure") == 1:
                report.update(power_on=True, nx_gate=True)
                raise MODULE.RpcCommandError("charge_unavailable")
            report.update(power_on=False, nx_gate=True)
            return report

        rpc = FakeRpc(configure=configure)
        result = self.make(rpc).write(True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "screen_power_write_failed")
        self.assertTrue(result["rollback"]["ok"])
        self.assertFalse(rpc.reports["e5-charge"]["power_on"])

    def test_readback_mismatch_rolls_back(self):
        def configure(report, payload, calls):
            if sum(1 for call in calls if call[1] == "configure") == 1:
                report.update(power_on=False, nx_gate=True)
                return report
            report.update(power_on=bool(payload["power_on"]), nx_gate=True)
            return report

        rpc = FakeRpc(configure=configure)
        result = self.make(rpc).write(True)
        self.assertFalse(result["ok"])
        self.assertEqual(result["error"], "screen_power_readback_mismatch")
        self.assertTrue(result["rollback"]["ok"])
        self.assertFalse(rpc.reports["e5-charge"]["power_on"])

    def test_rollback_failure_is_reported_without_hiding_original_error(self):
        def configure(report, payload, calls):
            return {"ok": False, "saved": True, "error": "charge_apply_failed"}

        def restore(_):
            raise MODULE.AdapterError("screen_power_gate_restore_failed")

        rpc = FakeRpc(configure=configure)
        result = self.make(rpc, restorer=restore).write(True)
        self.assertFalse(result["ok"])
        self.assertFalse(result["rollback"]["ok"])
        self.assertIn("screen_power_rollback_failed", result["rollback"]["errors"])
        self.assertIn("screen_power_gate_restore_failed", result["rollback"]["errors"])

    def test_invalid_policy_and_conflicts_never_write(self):
        cases = [
            (reply(start=80, stop=80), "policy_invalid"),
            (reply(power_on="0"), "policy_invalid"),
            (reply(available="yes"), "policy_invalid"),
            ({"ok": False, "error": "charge_unavailable"}, "unavailable"),
        ]
        for report, expected in cases:
            with self.subTest(report=report):
                rpc = FakeRpc(report)
                result = self.make(rpc).read()
                self.assertEqual(result["error"], "screen_power_" + expected)
                self.assertFalse(any(call[1] == "configure" for call in rpc.calls))

    def test_post_settings_validates_before_creating_live_adapter(self):
        cases = [
            None,
            [],
            {},
            {"id": "charge_auto_start"},
            {"id": "other", "value": True},
            {"id": "charge_auto_start", "value": 1},
            {"id": "charge_auto_start", "value": True, "extra": 1},
        ]
        for body in cases:
            with self.subTest(body=body):
                with mock.patch.object(MODULE, "ScreenPowerControl") as ctor:
                    status, payload = MODULE.post_settings(body)
                self.assertEqual(status, 400)
                self.assertEqual(payload["error"], "screen_power_invalid")
                ctor.assert_not_called()

    def test_post_settings_accepts_screen_id_and_power_on_alias(self):
        rpc = FakeRpc()
        adapter = self.make(rpc)
        for item_id in ("charge_auto_start", "power_on"):
            rpc.reports["e5-charge"]["power_on"] = False
            with self.subTest(item_id=item_id):
                status, payload = MODULE.post_settings(
                    {"id": item_id, "value": True},
                    adapter,
                )
                self.assertEqual(status, 200)
                self.assertTrue(payload["ok"])


class UbusTransportTests(unittest.TestCase):
    def test_transport_passes_json_argument_and_timeout(self):
        calls = []

        def runner(command, **kwargs):
            calls.append((command, kwargs))
            return subprocess.CompletedProcess(
                command,
                0,
                stdout=json.dumps(reply()).encode(),
                stderr=b"",
            )

        rpc = MODULE.UbusChargeRpc(ubus="/usr/bin/ubus", timeout=2, runner=runner)
        result = rpc.call("e5-charge", "get", {"unused": True})
        self.assertTrue(result["ok"])
        command, options = calls[0]
        self.assertEqual(
            command,
            [
                "/usr/bin/ubus",
                "-t",
                "2",
                "call",
                "e5-charge",
                "get",
                '{"unused":true}',
            ],
        )
        self.assertNotIn("input", options)
        self.assertEqual(options["timeout"], 2)
        self.assertFalse(options["check"])

    def test_transport_rejects_nonzero_invalid_json_and_non_object(self):
        outputs = [
            (1, b"", b"error"),
            (0, b"{", b""),
            (0, b"[]", b""),
        ]
        for code, stdout, stderr in outputs:
            with self.subTest(code=code, stdout=stdout):
                rpc = MODULE.UbusChargeRpc(
                    runner=lambda command, **kwargs: subprocess.CompletedProcess(
                        command, code, stdout=stdout, stderr=stderr,
                    )
                )
                with self.assertRaises(MODULE.RpcCommandError):
                    rpc.call("e5-charge", "get", {})


if __name__ == "__main__":
    unittest.main(verbosity=2)
