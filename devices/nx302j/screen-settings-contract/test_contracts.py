from __future__ import annotations

import copy
import unittest

from contracts import (
    CONTRACTS,
    ContractViolation,
    contract_matrix,
    validate_failure,
    validate_readback,
    validate_recovery,
    validate_request,
    validate_success,
)
from source_audit import audit_project


EXPECTED_KEYS = (
    "charge.power_on",
    "system.default_boot",
    "system.android_once",
    "system.update_check",
    "notify.test",
    "usb.usb_role",
    "usb.usb_host_boot",
    "usb.usb_net_mode",
    "usb.usb_net_scope",
    "usb.usb_net_auto",
    "usb.usb_lan_auto",
)


def base_usb_state() -> dict:
    return {
        "ok": True,
        "policy": "device",
        "role": "device",
        "role_supported": ["auto", "device", "host"],
        "host_supported": True,
        "role_pending": False,
        "role_error": False,
        "last_error": "",
        "role_contract": {
            "boot_auto": False,
            "boot_auto_supported": False,
            "readback": True,
            "rollback": True,
        },
        "net_mode": "ncm",
        "net_scope": "permanent",
        "net_auto": False,
        "net_current": "ncm",
        "net_supported": ["ncm", "ecm", "rndis"],
        "net_policy_error": False,
        "net_boot": {"mode": "ncm", "error": ""},
        "lan_auto": False,
    }


SUCCESS = {
    "charge.power_on": {
        "request": {"id": "power_on", "value": True},
        "response": {"ok": True},
        "after": {
            "ok": True,
            "power_on": True,
            "nx_gate": True,
            "enabled": True,
            "start": 70,
            "stop": 80,
        },
    },
    "system.default_boot": {
        "request": {"id": "default_boot", "value": "openwrt"},
        "response": {"ok": True, "operation": "default_openwrt"},
        "after": {
            "ok": True,
            "op": "default_openwrt",
            "default": "openwrt",
            "persistent_default": "openwrt",
            "next_boot": "openwrt",
            "pending_android_once": False,
            "reboot_required": False,
            "reboot_scheduled": False,
            "linux_successful": False,
            "android_b_preserved": True,
        },
    },
    "system.android_once": {
        "request": {"id": "android_once"},
        "response": {"ok": True, "op": "android_once"},
        "after": {
            "ok": True,
            "op": "android_once",
            "persistent_default": "openwrt",
            "next_boot": "android",
            "one_shot": True,
            "pending_android_once": True,
            "automatic_return": False,
            "return_contract": "android_handoff_required",
            "reboot_required": True,
            "reboot_scheduled": False,
            "linux_successful": False,
            "android_b_preserved": True,
        },
    },
    "system.update_check": {
        "request": {"id": "update_check"},
        "response": {"ok": True},
        "after": {
            "ok": True,
            "update": {
                "available": False,
                "supported": True,
                "checking": False,
                "busy": False,
                "latest": {"version": "2026.12.17"},
            },
        },
    },
    "notify.test": {
        "request": {"id": "test"},
        "response": {"ok": True},
        "after": {
            "ok": True,
            "accepted": True,
            "status": "executed",
            "timed_out": False,
            "returncode": 0,
            "requested_channels": ["vibrate"],
            "unavailable_channels": [],
            "physical_verified": False,
            "verified": False,
        },
    },
    "usb.usb_role": {
        "request": {"id": "usb_role", "value": "host"},
        "response": {"ok": True},
        "after": {**base_usb_state(), "policy": "host"},
    },
    "usb.usb_host_boot": {
        "request": {"id": "usb_host_boot", "value": True},
        "response": {"ok": True},
        "after": {
            **base_usb_state(),
            "role_contract": {
                **base_usb_state()["role_contract"],
                "boot_auto": True,
            },
        },
    },
    "usb.usb_net_mode": {
        "request": {"id": "usb_net_mode", "value": "ecm"},
        "response": {"ok": True},
        "after": {**base_usb_state(), "net_mode": "ecm"},
    },
    "usb.usb_net_scope": {
        "request": {"id": "usb_net_scope", "value": "once"},
        "response": {"ok": True},
        "after": {**base_usb_state(), "net_scope": "once"},
    },
    "usb.usb_net_auto": {
        "request": {"id": "usb_net_auto", "value": True},
        "response": {"ok": True},
        "after": {**base_usb_state(), "net_auto": True},
    },
    "usb.usb_lan_auto": {
        "request": {"id": "usb_lan_auto", "value": True},
        "response": {"ok": True},
        "after": {**base_usb_state(), "lan_auto": True},
    },
}


FAILURE = {
    "charge.power_on": "charge_readback_failed",
    "system.default_boot": "boot control failed",
    "system.android_once": "boot control failed",
    "system.update_check": "update_check_failed",
    "notify.test": "native_test_timeout",
    "usb.usb_role": "USB role readback mismatch",
    "usb.usb_host_boot": "usb_host_boot_safety_gate",
    "usb.usb_net_mode": "usb_net_readback_failed",
    "usb.usb_net_scope": "usb_net_readback_failed",
    "usb.usb_net_auto": "usb_net_readback_failed",
    "usb.usb_lan_auto": "usb_lan_auto_readback_failed",
}


def recovery_state(key: str) -> dict:
    state = copy.deepcopy(SUCCESS[key]["after"])
    if key in ("system.default_boot", "system.android_once"):
        # nxboot.status calls this field "default"; the act reply calls the
        # same owner value "persistent_default".
        state["default"] = "openwrt"
        state["default_intent"] = "linux"
        state["control_hex"] = (
            "5f61000042434142010200002f001e000000000000000000000000001c4994eb"
            if key == "system.default_boot"
            else "5f62000042434142010200001e009f0000000000000000000000000039be0c19"
        )
    return state


class ContractDefinitionTests(unittest.TestCase):
    def test_exact_control_set_is_covered(self) -> None:
        self.assertEqual(tuple(CONTRACTS), EXPECTED_KEYS)
        self.assertEqual(len(contract_matrix()), 11)

    def test_every_contract_has_all_required_dimensions(self) -> None:
        for key, contract in CONTRACTS.items():
            with self.subTest(key=key):
                self.assertTrue(contract.request_required)
                self.assertTrue(contract.ui_type)
                self.assertTrue(contract.errors)
                self.assertTrue(contract.readback_required)
                self.assertTrue(contract.recovery)
                self.assertTrue(contract.recovery_paths)
                self.assertTrue(contract.backend_owner)
                self.assertTrue(contract.backend_operation)

    def test_control_types_match_missing_control_semantics(self) -> None:
        expected = {
            "charge.power_on": "toggle",
            "system.default_boot": "choice",
            "system.android_once": "action",
            "system.update_check": "action",
            "notify.test": "action",
            "usb.usb_role": "choice",
            "usb.usb_host_boot": "toggle",
            "usb.usb_net_mode": "choice",
            "usb.usb_net_scope": "choice",
            "usb.usb_net_auto": "toggle",
            "usb.usb_lan_auto": "toggle",
        }
        self.assertEqual({key: value.ui_type for key, value in CONTRACTS.items()}, expected)

    def test_charge_contract_requires_backend_availability_gate_and_readback(self) -> None:
        gate = "\n".join(CONTRACTS["charge.power_on"].required_gate)
        self.assertIn("supported and available", gate)
        self.assertIn("/etc/rc.d/S08nx-charge-mode", gate)
        self.assertIn("power_on/nx_gate readback", gate)

    def test_default_boot_accepts_the_mobile_legacy_value_and_upstream_value(self) -> None:
        for request in (
            {"id": "default_boot", "value": "linux"},
            {"id": "default_boot", "value": "openwrt"},
            {"id": "default_boot", "value": "android"},
        ):
            with self.subTest(request=request):
                validate_request("system.default_boot", request)
        with self.assertRaises(ContractViolation):
            validate_request("system.default_boot", {"id": "default_boot"})
        with self.assertRaises(ContractViolation):
            validate_request(
                "system.default_boot",
                {"id": "default_boot", "value": "windows"},
            )

    def test_default_boot_linux_alias_reads_back_as_openwrt(self) -> None:
        validate_success(
            "system.default_boot",
            {"id": "default_boot", "value": "linux"},
            {"ok": True},
            SUCCESS["system.default_boot"]["after"],
        )
        android_after = {
            **SUCCESS["system.default_boot"]["after"],
            "op": "android_switch",
            "default": "android",
            "persistent_default": "android",
            "next_boot": "android",
            "reboot_required": True,
        }
        validate_success(
            "system.default_boot",
            {"id": "default_boot", "value": "android"},
            {"ok": True},
            android_after,
        )


class ContractBehaviorTests(unittest.TestCase):
    def test_success_and_readback_for_every_control(self) -> None:
        for key, fixture in SUCCESS.items():
            with self.subTest(key=key):
                validate_success(
                    key,
                    fixture["request"],
                    fixture["response"],
                    fixture["after"],
                )

    def test_every_declared_error_is_a_non_empty_contract_member(self) -> None:
        for key, contract in CONTRACTS.items():
            for error in contract.errors:
                with self.subTest(key=key, error=error):
                    self.assertIs(type(error), str)
                    self.assertTrue(error)
                    validate_failure(key, {"ok": False, "error": error})
            with self.subTest(key=key, unknown_error=True):
                with self.assertRaises(ContractViolation):
                    validate_failure(key, {"ok": False, "error": "undeclared_error"})

    def test_screen_envelopes_require_boolean_ok_and_a_non_empty_error(self) -> None:
        key = "usb.usb_role"
        fixture = SUCCESS[key]
        with self.assertRaises(ContractViolation):
            validate_success(
                key,
                fixture["request"],
                {"ok": 1},
                fixture["after"],
            )
        with self.assertRaises(ContractViolation):
            validate_failure(key, {"ok": 0, "error": FAILURE[key]})
        with self.assertRaises(ContractViolation):
            validate_failure(key, {"ok": False, "error": ""})
        with self.assertRaises(ContractViolation):
            validate_failure(key, ["not", "an", "object"])  # type: ignore[arg-type]

    def test_unknown_or_missing_required_fields_are_rejected(self) -> None:
        for key, contract in CONTRACTS.items():
            with self.subTest(key=key):
                with self.assertRaises(ContractViolation):
                    validate_request(key, {})
                extra = dict(SUCCESS[key]["request"])
                extra["unexpected"] = True
                with self.assertRaises(ContractViolation):
                    validate_request(key, extra)

    def test_wrong_value_types_are_rejected(self) -> None:
        cases = {
            "charge.power_on": {"id": "power_on", "value": 1},
            "usb.usb_role": {"id": "usb_role", "value": "HOST"},
            "usb.usb_net_mode": {"id": "usb_net_mode", "value": "usb"},
            "usb.usb_net_scope": {"id": "usb_net_scope", "value": "forever"},
            "usb.usb_net_auto": {"id": "usb_net_auto", "value": "1"},
            "usb.usb_lan_auto": {"id": "usb_lan_auto", "value": 1},
            "system.default_boot": {"id": "default_boot", "value": "windows"},
        }
        for key, body in cases.items():
            with self.subTest(key=key):
                with self.assertRaises(ContractViolation):
                    validate_request(key, body)

    def test_missing_readback_fields_are_rejected(self) -> None:
        for key, fixture in SUCCESS.items():
            with self.subTest(key=key):
                broken = copy.deepcopy(fixture["after"])
                first_path = next(iter(CONTRACTS[key].readback_required))
                parts = first_path.split(".")
                cursor = broken
                for part in parts[:-1]:
                    cursor = cursor[part]
                del cursor[parts[-1]]
                with self.assertRaises(ContractViolation):
                    validate_readback(key, broken)

    def test_failed_write_recovers_to_before_state(self) -> None:
        for key, error in FAILURE.items():
            with self.subTest(key=key):
                before = recovery_state(key)
                after = copy.deepcopy(before)
                validate_failure(
                    key,
                    {"ok": False, "error": error, "saved": False},
                    before,
                    after,
                )

    def test_recovery_detects_an_unrestored_field(self) -> None:
        key = "usb.usb_role"
        before = base_usb_state()
        after = {**base_usb_state(), "policy": "host"}
        with self.assertRaises(ContractViolation):
            validate_recovery(key, before, after)

    def test_recovery_rejects_missing_before_or_after_fields(self) -> None:
        key = "charge.power_on"
        before = recovery_state(key)
        after = recovery_state(key)
        del before["stop"]
        with self.assertRaises(ContractViolation):
            validate_recovery(key, before, after)

        before = recovery_state(key)
        del after["power_on"]
        with self.assertRaises(ContractViolation):
            validate_recovery(key, before, after)

    def test_saved_failure_still_has_to_prove_recovery(self) -> None:
        key = "charge.power_on"
        before = {**recovery_state(key), "power_on": False, "nx_gate": False}
        after = {**recovery_state(key), "power_on": True, "nx_gate": True}
        with self.assertRaises(ContractViolation):
            validate_failure(
                key,
                {
                    "ok": False,
                    "error": "charge_apply_failed",
                    "saved": True,
                },
                before,
                after,
            )

    def test_android_once_requires_act_reply_plus_a_fresh_status_readback(self) -> None:
        act_reply = {
            "ok": True,
            "op": "android_once",
            "upstream_operation": "android",
            "upstream_equivalent": "android_switch",
            "persistent_default": "openwrt",
            "next_boot": "android",
            "one_shot": True,
            "automatic_return": False,
            "return_contract": "android_handoff_required",
            "linux_successful": False,
            "android_b_preserved": True,
            "reboot_required": True,
            "reboot_scheduled": False,
        }
        fresh_status = {
            "ok": True,
            "default": "openwrt",
            "default_intent": "linux",
            "next_boot": "android",
            "pending_android_once": True,
            "linux_successful": False,
            "android_b_preserved": True,
        }
        complete_after = {**fresh_status, **act_reply}
        validate_success(
            "system.android_once",
            {"id": "android_once"},
            {"ok": True, "op": "android_once"},
            complete_after,
        )
        incomplete_after = dict(act_reply)
        incomplete_after["ok"] = True
        with self.assertRaises(ContractViolation):
            validate_readback("system.android_once", incomplete_after)


class CurrentSourceAuditTests(unittest.TestCase):
    def test_audit_covers_all_eleven_controls_once(self) -> None:
        root = __import__("pathlib").Path(__file__).resolve().parents[4]
        rows = audit_project(root)
        self.assertEqual([row["key"] for row in rows], list(EXPECTED_KEYS))
        self.assertEqual(len({row["key"] for row in rows}), 11)

    def test_current_audit_is_offline_and_reports_known_statuses(self) -> None:
        root = __import__("pathlib").Path(__file__).resolve().parents[4]
        rows = {row["key"]: row for row in audit_project(root)}
        statuses = {key: row["status"] for key, row in rows.items()}
        self.assertEqual(statuses["notify.test"], "READY")
        self.assertEqual(statuses["system.update_check"], "MISSING")
        self.assertEqual(statuses["usb.usb_host_boot"], "BLOCKED")
        self.assertEqual(statuses["charge.power_on"], "BACKEND_ONLY")
        self.assertEqual(
            sum(status == "READY" for status in statuses.values()),
            1,
        )
        self.assertEqual(rows["charge.power_on"]["recovery"], "not-proven")
        self.assertEqual(rows["system.default_boot"]["recovery"], "transactional")
        self.assertEqual(rows["system.android_once"]["readback"], "act-plus-status")
        self.assertEqual(rows["usb.usb_role"]["recovery"], "transactional")
        self.assertEqual(rows["usb.usb_net_mode"]["backend"], "state-schema-only")
        self.assertIn("device-usb set-net", rows["usb.usb_net_mode"]["evidence"])
        self.assertEqual(rows["usb.usb_lan_auto"]["backend"], "passthrough")


if __name__ == "__main__":
    unittest.main()
