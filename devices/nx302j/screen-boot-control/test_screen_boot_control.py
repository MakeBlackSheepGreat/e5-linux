from __future__ import annotations

import json
from pathlib import Path
import subprocess
import unittest

import screen_boot_control as sbc


HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "fixtures"
HELPER_STUB = FIXTURES / "status-openwrt.json"


def fixture(name: str):
    return json.loads((FIXTURES / name).read_text(encoding="utf-8"))


class ScriptedRunner:
    def __init__(self, *replies):
        self.calls = []
        self.replies = list(replies)

    def __call__(self, argv, timeout):
        self.calls.append((list(argv), timeout))
        if not self.replies:
            raise AssertionError(f"unexpected command: {argv!r}")
        reply = self.replies.pop(0)
        if isinstance(reply, tuple):
            code, body, stderr = reply
        else:
            code, body, stderr = 0, reply, ""
        if isinstance(body, str):
            stdout = body
        elif body is None:
            stdout = ""
        else:
            stdout = json.dumps(body, ensure_ascii=False)
        return subprocess.CompletedProcess(
            list(argv), code, stdout=stdout, stderr=stderr
        )


class ScreenBootReadTests(unittest.TestCase):
    def test_openwrt_read_exposes_the_two_upstream_style_items(self):
        runner = ScriptedRunner(fixture("status-openwrt.json"))
        view = sbc.ScreenBootControl(HELPER_STUB, runner).read_view()

        self.assertTrue(view["ok"])
        self.assertEqual(
            [item["id"] for item in view["items"]],
            ["default_boot", "android_once"],
        )
        default, once = view["items"]
        self.assertEqual(default["type"], "choice")
        self.assertEqual(default["label"], "默认启动系统")
        self.assertEqual(default["value"], "openwrt")
        self.assertEqual(
            [option["value"] for option in default["options"]],
            ["openwrt", "android"],
        )
        self.assertEqual(once["type"], "action")
        self.assertEqual(once["label"], "单次启动 Android")
        self.assertTrue(once["available"])
        self.assertTrue(once["one_shot"])
        self.assertFalse(once["sets_default_boot"])
        self.assertFalse(once["automatic_return"])
        self.assertEqual(once["return_contract"], "android_handoff_required")
        self.assertIn("不会自动返回 OpenWrt", once["note"])
        self.assertIn("不会自动重启", once["note"])
        self.assertEqual(runner.calls, [([str(HELPER_STUB), "status", "--json"], 5.0)])

    def test_android_default_disables_android_once(self):
        view = sbc.ScreenBootControl(
            HELPER_STUB, ScriptedRunner(fixture("status-android.json"))
        ).read_view()
        default, once = view["items"]

        self.assertEqual(default["value"], "android")
        self.assertFalse(once["available"])
        self.assertEqual(once["type"], "info")
        self.assertEqual(once["error"], "android_once_requires_openwrt_default")
        self.assertIn("先把默认启动系统设为 OpenWrt", once["note"])

    def test_pending_once_disables_duplicate_and_reports_handoff_limit(self):
        view = sbc.ScreenBootControl(
            HELPER_STUB,
            ScriptedRunner(fixture("status-android-once-pending.json")),
        ).read_view()
        default, once = view["items"]

        self.assertTrue(default["reboot_required"])
        self.assertFalse(once["available"])
        self.assertEqual(once["type"], "info")
        self.assertEqual(once["error"], "android_once_already_pending")
        self.assertTrue(once["pending_android_once"])
        self.assertEqual(once["return_contract"], "android_handoff_required")
        self.assertIn("不会自动返回 OpenWrt", once["note"])
        self.assertIn("取消", once["note"])

    def test_consumed_linux_trial_is_read_only_visible_with_warning(self):
        view = sbc.ScreenBootControl(
            HELPER_STUB, ScriptedRunner(fixture("status-linux-consumed.json"))
        ).read_view()

        self.assertTrue(view["ok"])
        self.assertEqual(view["boot"]["warning"], "linux_trial_consumed")
        self.assertIn("linux_trial_consumed", view["items"][0]["note"])
        self.assertEqual(view["items"][0]["next_boot"], "android")
        self.assertFalse(view["items"][0]["linux_successful"])

    def test_unexpected_control_fails_closed(self):
        view = sbc.ScreenBootControl(
            HELPER_STUB,
            ScriptedRunner(fixture("status-unexpected-control.json")),
        ).read_view()

        self.assertFalse(view["ok"])
        self.assertEqual(view["error"], "boot_control_failed")
        self.assertEqual(
            [item["id"] for item in view["items"]],
            ["default_boot", "android_once"],
        )
        self.assertTrue(all(item["available"] is False for item in view["items"]))

    def test_control_hex_contract_rejects_wrong_next_boot(self):
        status = fixture("status-openwrt.json")
        status["next_boot"] = "android"
        with self.assertRaises(sbc.BootControlError) as raised:
            sbc.validate_status(status)
        self.assertEqual(raised.exception.code, "boot_control_contract_invalid")

    def test_legacy_linux_control_hex_values_remain_accepted(self):
        openwrt = fixture("status-openwrt.json")
        openwrt["control_hex"] = sbc.LINUX_LEGACY_HEX
        self.assertTrue(sbc.validate_status(openwrt)["ok"])
        consumed = fixture("status-linux-consumed.json")
        consumed["control_hex"] = sbc.LINUX_LEGACY_CONSUMED_HEX
        self.assertTrue(sbc.validate_status(consumed)["ok"])


class ScreenBootWriteTests(unittest.TestCase):
    def test_default_openwrt_uses_fixed_command_and_reads_back(self):
        before = fixture("status-android.json")
        action = fixture("action-default-openwrt.json")
        after = fixture("status-openwrt.json")
        runner = ScriptedRunner(before, action, after)

        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "openwrt"}
        )

        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["operation"], "default_openwrt")
        self.assertEqual(payload["boot"]["default"], "openwrt")
        self.assertEqual(payload["item"]["value"], "openwrt")
        self.assertFalse(payload["reboot_required"])
        self.assertFalse(payload["reboot_scheduled"])
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "default-openwrt", "status"],
        )

    def test_default_android_uses_fixed_command_and_reads_back(self):
        before = fixture("status-openwrt.json")
        action = fixture("action-android-switch.json")
        after = fixture("status-android.json")
        runner = ScriptedRunner(before, action, after)

        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "android"}
        )

        self.assertEqual(code, 200)
        self.assertEqual(payload["operation"], "android_switch")
        self.assertTrue(payload["reboot_required"])
        self.assertFalse(payload["reboot_scheduled"])
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-switch", "status"],
        )

    def test_default_linux_alias_normalizes_to_openwrt(self):
        before = fixture("status-android.json")
        action = fixture("action-default-openwrt.json")
        after = fixture("status-openwrt.json")
        runner = ScriptedRunner(before, action, after)

        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "linux"}
        )

        self.assertEqual(code, 200)
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["item"]["value"], "openwrt")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "default-openwrt", "status"],
        )

    def test_android_once_keeps_openwrt_default_and_requires_handoff(self):
        before = fixture("status-openwrt.json")
        action = fixture("action-android-once.json")
        after = fixture("status-android-once-pending.json")
        runner = ScriptedRunner(before, action, after)

        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )

        self.assertEqual(code, 200)
        self.assertEqual(payload["operation"], "android_once")
        self.assertTrue(payload["reboot_required"])
        self.assertFalse(payload["automatic_return"])
        self.assertEqual(payload["boot"]["default"], "openwrt")
        self.assertEqual(payload["boot"]["next_boot"], "android")
        self.assertTrue(payload["boot"]["pending_android_once"])
        self.assertEqual(
            payload["boot"]["return_contract"], "android_handoff_required"
        )
        self.assertFalse(payload["boot"]["linux_successful"])
        self.assertTrue(payload["boot"]["android_b_preserved"])
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-once", "status"],
        )

    def test_android_once_rejects_android_default_before_action(self):
        runner = ScriptedRunner(fixture("status-android.json"))
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )

        self.assertEqual(code, 409)
        self.assertEqual(
            payload["error"], "android_once_requires_openwrt_default"
        )
        self.assertEqual([call[0][1] for call in runner.calls], ["status"])

    def test_android_once_rejects_duplicate_before_action(self):
        runner = ScriptedRunner(fixture("status-android-once-pending.json"))
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )

        self.assertEqual(code, 409)
        self.assertEqual(payload["error"], "android_once_already_pending")
        self.assertEqual([call[0][1] for call in runner.calls], ["status"])

    def test_invalid_request_fields_are_rejected_without_command(self):
        cases = (
            {"id": "default_boot"},
            {"id": "default_boot", "value": "openwrt", "confirm": True},
            {"id": "default_boot", "value": "android;reboot"},
            {"id": "android_once", "value": "android"},
            {"id": "android_once", "confirm": True},
            {"id": "reboot"},
            {"id": 1},
        )
        for body in cases:
            with self.subTest(body=body):
                runner = ScriptedRunner()
                code, payload = sbc.ScreenBootControl(
                    HELPER_STUB, runner
                ).handle_post(body)
                self.assertEqual(code, 400)
                self.assertFalse(payload["ok"])
                self.assertEqual(runner.calls, [])

    def test_action_failure_does_not_fabricate_success(self):
        runner = ScriptedRunner(
            fixture("status-openwrt.json"),
            (1, {"ok": 0, "error": "boot control busy"}, ""),
        )
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "android"}
        )

        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_busy")
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["reboot_scheduled"])
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-switch"],
        )

    def test_action_contract_mismatch_fails_without_readback(self):
        action = fixture("action-android-once.json")
        action["persistent_default"] = "android"
        runner = ScriptedRunner(fixture("status-openwrt.json"), action)
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )

        self.assertEqual(code, 503)
        self.assertEqual(
            payload["error"], "boot_control_action_contract_invalid"
        )
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-once"],
        )

    def test_readback_mismatch_returns_failure(self):
        after = fixture("status-openwrt.json")
        after["next_boot"] = "android"
        after["control_hex"] = sbc.ANDROID_HEX
        after["warning"] = "none"
        after["reboot_required"] = True
        runner = ScriptedRunner(
            fixture("status-android.json"),
            fixture("action-default-openwrt.json"),
            after,
        )
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "openwrt"}
        )

        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_readback_mismatch")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "default-openwrt", "status"],
        )

    def test_android_once_readback_without_pending_marker_fails(self):
        runner = ScriptedRunner(
            fixture("status-openwrt.json"),
            fixture("action-android-once.json"),
            fixture("status-openwrt.json"),
        )
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )

        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_readback_mismatch")


class ScreenBootFailureTests(unittest.TestCase):
    def test_missing_helper_fails_closed(self):
        controller = sbc.ScreenBootControl(
            FIXTURES / "missing-helper", ScriptedRunner()
        )
        code, payload = controller.handle_post(
            {"id": "default_boot", "value": "openwrt"}
        )
        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_unavailable")

    def test_non_json_status_fails_closed(self):
        runner = ScriptedRunner("not json")
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "default_boot", "value": "openwrt"}
        )
        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_invalid_response")

    def test_missing_safety_field_fails_closed(self):
        status = fixture("status-openwrt.json")
        status.pop("bounded_trial_required")
        runner = ScriptedRunner(status)
        code, payload = sbc.ScreenBootControl(HELPER_STUB, runner).handle_post(
            {"id": "android_once"}
        )
        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_contract_invalid")

    def test_timeout_is_reported_without_retry(self):
        calls = []

        def timeout(argv, timeout_value):
            calls.append((list(argv), timeout_value))
            raise subprocess.TimeoutExpired(argv, timeout_value)

        controller = sbc.ScreenBootControl(HELPER_STUB, timeout)
        code, payload = controller.handle_post(
            {"id": "default_boot", "value": "openwrt"}
        )
        self.assertEqual(code, 503)
        self.assertEqual(payload["error"], "boot_control_timeout")
        self.assertEqual(len(calls), 1)


class ScreenBootRestoreTests(unittest.TestCase):
    def test_restore_openwrt_maps_to_default_openwrt(self):
        runner = ScriptedRunner(
            fixture("status-android.json"),
            fixture("action-default-openwrt.json"),
            fixture("status-openwrt.json"),
        )
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default("openwrt")

        self.assertEqual(code, 200)
        self.assertEqual(payload["boot"]["default"], "openwrt")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "default-openwrt", "status"],
        )

    def test_restore_openwrt_cancels_pending_android_once(self):
        runner = ScriptedRunner(
            fixture("status-android-once-pending.json"),
            fixture("action-default-openwrt.json"),
            fixture("status-openwrt.json"),
        )
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default("openwrt")

        self.assertEqual(code, 200)
        self.assertFalse(payload["boot"]["pending_android_once"])
        self.assertEqual(payload["boot"]["next_boot"], "openwrt")

    def test_restore_android_maps_to_android_switch(self):
        runner = ScriptedRunner(
            fixture("status-openwrt.json"),
            fixture("action-android-switch.json"),
            fixture("status-android.json"),
        )
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default("android")

        self.assertEqual(code, 200)
        self.assertEqual(payload["boot"]["default"], "android")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-switch", "status"],
        )

    def test_restore_snapshot_uses_its_recorded_default(self):
        runner = ScriptedRunner(
            fixture("status-openwrt.json"),
            fixture("action-android-switch.json"),
            fixture("status-android.json"),
        )
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default({"default": "android"})

        self.assertEqual(code, 200)
        self.assertEqual(payload["boot"]["default"], "android")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "android-switch", "status"],
        )

    def test_invalid_restore_target_runs_nothing(self):
        runner = ScriptedRunner()
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default("invalid")
        self.assertEqual(code, 400)
        self.assertEqual(payload["error"], "invalid_value")
        self.assertEqual(runner.calls, [])

    def test_restore_linux_alias_maps_to_openwrt(self):
        runner = ScriptedRunner(
            fixture("status-android.json"),
            fixture("action-default-openwrt.json"),
            fixture("status-openwrt.json"),
        )
        code, payload = sbc.ScreenBootControl(
            HELPER_STUB, runner
        ).restore_default("linux")
        self.assertEqual(code, 200)
        self.assertEqual(payload["boot"]["default"], "openwrt")
        self.assertEqual(
            [call[0][1] for call in runner.calls],
            ["status", "default-openwrt", "status"],
        )


class ScreenBootStaticContractTests(unittest.TestCase):
    def test_default_helper_uses_canonical_command_entry(self):
        self.assertEqual(sbc.DEFAULT_HELPER, Path("/opt/e5/e5-next-boot"))

    def test_machine_contract_matches_fixture(self):
        self.assertEqual(sbc.machine_contract(), fixture("contract.json"))

    def test_adapter_has_no_direct_partition_or_power_implementation(self):
        source = (HERE / "screen_boot_control.py").read_text(encoding="utf-8")
        for forbidden in (
            '"/dev/block',
            "'/dev/block",
            "set_active",
            "bootctl",
            "systemctl",
            "/sbin/reboot",
            "/usr/sbin/reboot",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertNotIn('["misc"', source)
        self.assertNotIn('["dd"', source)
        self.assertNotIn("write_bytes(", source)
        self.assertNotIn("write_text(", source)

    def test_fixed_command_allowlist_has_exactly_three_actions(self):
        self.assertEqual(
            sbc.ALLOWED_COMMANDS,
            frozenset(("default-openwrt", "android-switch", "android-once")),
        )
        self.assertEqual(
            sbc.DEFAULT_BOOT_COMMANDS,
            {"openwrt": "default-openwrt", "android": "android-switch"},
        )

    def test_readback_contract_always_keeps_android_b_and_linux_unsuccessful(self):
        for name in (
            "status-openwrt.json",
            "status-android.json",
            "status-android-once-pending.json",
            "status-linux-consumed.json",
        ):
            with self.subTest(name=name):
                status = fixture(name)
                self.assertEqual(status["linux_slot"], "a")
                self.assertEqual(status["android_slot"], "b")
                self.assertIs(status["linux_successful"], False)
                self.assertIs(status["android_b_preserved"], True)
                self.assertIs(status["automatic_return"], False)
                self.assertIs(status["reboot_scheduled"], False)


if __name__ == "__main__":
    unittest.main()
