#!/usr/bin/env python3
"""Offline tests for the NX302J screen notification backend."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest.mock import patch

import jsonschema


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "nx_notify_control.py"
SCHEMA_PATH = HERE / "schema.json"


def load_module():
    spec = importlib.util.spec_from_file_location(
        "nx_notify_control_test_target", MODULE_PATH
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("module loader unavailable")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def completed(returncode=0, stdout="", stderr=""):
    return subprocess.CompletedProcess(
        ["/usr/bin/e5-sms-notify", "test"],
        returncode,
        stdout,
        stderr,
    )


class FakeSettings:
    SMS_NOTIFY = Path("/usr/bin/e5-sms-notify")

    def __init__(self, capabilities, view=None, post_result=None):
        self.base_capabilities = capabilities
        self.view_payload = view
        self.post_result = post_result
        self.capability_calls = []
        self.get_calls = []
        self.post_calls = []

    def notify_capabilities(self, preferences=None):
        self.capability_calls.append(preferences)
        result = json.loads(json.dumps(self.base_capabilities))
        if preferences is not None:
            result["preferences"] = dict(preferences)
            enabled = [
                key for key in ("vibrate", "sound") if preferences.get(key)
            ]
            blocked = [
                key for key in enabled if not result[key]["available"]
            ]
            if not enabled:
                error = "notification_channels_disabled"
                reason = "短信震动和提示音均已关闭"
            elif blocked:
                error = "notification_hardware_unavailable"
                reason = "硬件不可用"
            else:
                error = None
                reason = None
            result["test"] = {
                "available": error is None,
                "can_test": error is None,
                "error": error,
                "reason": reason,
                "channels": enabled if error is None else [],
                "blocked": blocked,
                "service_available": True,
            }
        return result

    def get(self, path):
        self.get_calls.append(path)
        return json.loads(json.dumps(self.view_payload))

    def post(self, path, body):
        self.post_calls.append((path, body))
        return self.post_result


def ready_capabilities(sound=True, vibrate=True, sound_state=None):
    sound_ready = bool(sound)
    sound_state = sound_state or ("present" if sound_ready else "loopback_only")
    sound_reason = None if sound_ready else "未检测到真实音频硬件（仅有 Loopback）"
    vibrate_reason = None if vibrate else "未检测到 sc27xx:vibrator 振动设备"
    return {
        "sound": {
            "available": sound_ready,
            "hardware_available": sound_ready,
            "state": sound_state,
            "reason": sound_reason,
            "physical_verified": False,
        },
        "vibrate": {
            "available": bool(vibrate),
            "hardware_available": bool(vibrate),
            "state": "present" if vibrate else "absent",
            "input_node": "event1" if vibrate else None,
            "dev_node": "/dev/input/event1" if vibrate else None,
            "reason": vibrate_reason,
            "physical_verified": False,
        },
        "preferences": {"vibrate": True, "sound": True},
        "test": {
            "available": True,
            "can_test": True,
            "error": None,
            "reason": None,
            "channels": ["vibrate", "sound"],
            "blocked": [],
            "service_available": True,
        },
    }


def view_payload():
    return {
        "id": "notify",
        "items": [
            {
                "id": "vibrate",
                "type": "toggle",
                "label": "短信震动",
                "value": True,
            },
            {
                "id": "screen",
                "type": "toggle",
                "label": "短信亮屏",
                "value": False,
            },
            {
                "id": "sound",
                "type": "toggle",
                "label": "短信提示音",
                "value": True,
            },
            {
                "id": "alert_status",
                "type": "info",
                "label": "短信震动与提示音",
                "value": "状态",
            },
            {
                "id": "test",
                "type": "action",
                "label": "旧测试",
                "note": "旧说明",
            },
        ],
    }


class ControllerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.module = load_module()
        cls.schema = json.loads(SCHEMA_PATH.read_text(encoding="utf-8"))

    def runtime(self, root: Path, create_helper: bool = True, **overrides):
        helper = root / "usr/bin/e5-sms-notify"
        if create_helper:
            helper.parent.mkdir(parents=True, exist_ok=True)
            helper.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
        defaults = {
            "settings": FakeSettings(
                ready_capabilities(),
                view=view_payload(),
                post_result=(
                    200,
                    {
                        "ok": True,
                        "item": {
                            "id": "sound",
                            "type": "toggle",
                            "label": "短信提示音",
                            "value": False,
                        },
                    },
                ),
            ),
            "runner": lambda *args, **kwargs: completed(),
            "root": root,
            "sms_notify": helper,
        }
        defaults.update(overrides)
        return self.module.NotifyController(**defaults)

    def test_schema_accepts_view_capabilities_and_both_test_outcomes(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(root)
            jsonschema.validate(controller.view(), self.schema)
            jsonschema.validate(controller.capabilities(), self.schema)

            code, success = controller.post({"id": "test"})
            self.assertEqual(code, 200)
            jsonschema.validate(success, self.schema)

            failing = self.runtime(
                root,
                settings=FakeSettings(
                    ready_capabilities(sound=False),
                    view=view_payload(),
                ),
            )
            code, failure = failing.post({"id": "test"})
            self.assertEqual(code, 503)
            jsonschema.validate(failure, self.schema)

    def test_view_replaces_only_test_item_and_adds_diagnostics(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            settings = FakeSettings(
                ready_capabilities(sound=False),
                view=view_payload(),
                post_result=(200, {"ok": True}),
            )
            controller = self.runtime(root, settings=settings)
            result = controller.view()

        self.assertEqual(result["id"], "notify")
        self.assertEqual(result["schema_version"], 1)
        self.assertEqual(
            [item["id"] for item in result["items"]],
            ["vibrate", "screen", "sound", "alert_status", "test"],
        )
        test = next(item for item in result["items"] if item["id"] == "test")
        self.assertEqual(test["type"], "info")
        self.assertEqual(test["error"], "notification_hardware_unavailable")
        self.assertIn("提示音不可用", test["note"])
        self.assertEqual(settings.get_calls, ["/api/settings/notify"])

    def test_loopback_sound_is_rejected_before_the_helper_runs(self):
        calls = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def runner(*args, **kwargs):
                calls.append((args, kwargs))
                return completed()

            controller = self.runtime(
                root,
                settings=FakeSettings(
                    ready_capabilities(sound=False, sound_state="loopback_only"),
                    view=view_payload(),
                ),
                runner=runner,
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "notification_hardware_unavailable")
        self.assertEqual(result["channel_errors"]["sound"], "notification_hardware_unavailable")
        self.assertEqual(result["hardware_unavailable_channels"], ["sound"])
        self.assertEqual(calls, [])
        self.assertIs(result["physical_verified"], False)
        self.assertIs(result["verified"], False)

    def test_disabled_channels_remain_explicit_about_missing_sound(self):
        preferences = {"vibrate": False, "sound": False}
        capabilities = ready_capabilities(sound=False)
        capabilities["preferences"] = preferences
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                settings=FakeSettings(
                    capabilities,
                    view=view_payload(),
                ),
            )
            code, result = controller.post({"id": "test"})
            capabilities = controller.capabilities(preferences)

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "notification_channels_disabled")
        self.assertEqual(result["hardware_unavailable_channels"], ["sound"])
        self.assertEqual(
            capabilities["test"]["error"], "notification_channels_disabled"
        )

    def test_both_ready_runs_the_single_allowlisted_helper(self):
        calls = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)

            def runner(*args, **kwargs):
                calls.append((args, kwargs))
                return completed(stdout="noise\n")

            controller = self.runtime(root, runner=runner)
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 200)
        self.assertEqual(result["status"], "executed")
        self.assertEqual(result["requested_channels"], ["vibrate", "sound"])
        self.assertIs(result["accepted"], True)
        self.assertIs(result["physical_verified"], False)
        self.assertIs(result["verified"], False)
        self.assertEqual(len(calls), 1)
        args, kwargs = calls[0]
        self.assertEqual(args[0], [str(root / "usr/bin/e5-sms-notify"), "test"])
        self.assertFalse(kwargs["check"])
        self.assertEqual(kwargs["timeout"], 15)
        self.assertEqual(set(kwargs["env"]), {"PATH", "LANG", "LC_ALL"})
        serialized = json.dumps(result, ensure_ascii=False)
        for phrase in ("已响", "已播放", "已振动", "播放成功", "振动成功"):
            self.assertNotIn(phrase, serialized)

    def test_vibration_only_runs_with_sound_hardware_missing(self):
        calls = []
        capabilities = ready_capabilities(sound=False, vibrate=True)
        capabilities["preferences"] = {"vibrate": True, "sound": False}
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                settings=FakeSettings(capabilities, view=view_payload()),
                runner=lambda *args, **kwargs: (
                    calls.append((args, kwargs)) or completed()
                ),
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 200)
        self.assertEqual(result["requested_channels"], ["vibrate"])
        self.assertEqual(result["hardware_unavailable_channels"], ["sound"])
        self.assertEqual(len(calls), 1)

    def test_preference_updates_are_delegated_without_reimplementation(self):
        settings = FakeSettings(
            ready_capabilities(),
            view=view_payload(),
            post_result=(
                200,
                {
                    "ok": True,
                    "item": {
                        "id": "sound",
                        "type": "toggle",
                        "label": "短信提示音",
                        "value": False,
                    },
                },
            ),
        )
        with tempfile.TemporaryDirectory() as temporary:
            controller = self.runtime(Path(temporary), settings=settings)
            code, result = controller.post({"id": "sound", "value": False})

        self.assertEqual(code, 200)
        self.assertIs(result["ok"], True)
        self.assertEqual(
            settings.post_calls,
            [("/api/settings/notify", {"id": "sound", "value": False})],
        )
        self.assertEqual(settings.capability_calls, [])

    def test_preference_readback_failure_is_returned_unchanged(self):
        failed = (503, {"ok": False, "error": "native_readback_failed"})
        settings = FakeSettings(
            ready_capabilities(),
            view=view_payload(),
            post_result=failed,
        )
        with tempfile.TemporaryDirectory() as temporary:
            controller = self.runtime(Path(temporary), settings=settings)
            result = controller.post({"id": "sound", "value": True})

        self.assertIs(result, failed)
        self.assertEqual(len(settings.post_calls), 1)

    def test_nonzero_exit_and_output_cleanup_do_not_claim_physical_effect(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                runner=lambda *args, **kwargs: completed(
                    1,
                    "\x1b[31mlaunching\x1b[0m test\n",
                    "e5-vibrate: no device\n",
                ),
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "native_test_failed")
        self.assertEqual(result["returncode"], 1)
        self.assertEqual(result["stdout"], "launching test")
        self.assertIn("e5-vibrate: no device", result["detail"])
        self.assertIs(result["physical_verified"], False)
        self.assertIs(result["verified"], False)

    def test_timeout_is_bounded_and_redacts_partial_output(self):
        expired = subprocess.TimeoutExpired(
            ["e5-sms-notify", "test"],
            15,
            output=b"partial\n",
            stderr=b"vibrator hung\n",
        )
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                runner=lambda *args, **kwargs: (_ for _ in ()).throw(expired),
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "native_test_timeout")
        self.assertIs(result["timed_out"], True)
        self.assertEqual(result["timeout"], 15)
        self.assertEqual(result["stdout"], "partial")
        self.assertEqual(result["stderr"], "vibrator hung")
        self.assertIs(result["physical_verified"], False)

    def test_missing_helper_is_rejected_before_execution(self):
        calls = []
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            missing = root / "usr/bin/e5-sms-notify"
            controller = self.runtime(
                root,
                create_helper=False,
                sms_notify=missing,
                runner=lambda *args, **kwargs: calls.append(args),
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "sms_notify_service_unavailable")
        self.assertEqual(calls, [])

    def test_empty_runner_result_fails_closed_without_physical_claim(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                runner=lambda *args, **kwargs: None,
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(result["error"], "native_test_failed")
        self.assertIsNone(result["returncode"])
        self.assertEqual(result["requested_channels"], [])
        self.assertIs(result["physical_verified"], False)
        self.assertIs(result["verified"], False)
        self.assertNotIn("accepted", result)
        jsonschema.validate(result, self.schema)

    def test_invalid_upstream_shapes_fail_closed(self):
        class InvalidSettings:
            SMS_NOTIFY = Path("/usr/bin/e5-sms-notify")

            def notify_capabilities(self, preferences=None):
                return {"sound": {}, "vibrate": {}, "preferences": {}}

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.module.NotifyController(
                settings=InvalidSettings(),
                root=root,
                sms_notify=root / "usr/bin/e5-sms-notify",
            )
            with self.assertRaisesRegex(
                self.module.NotifyBackendError, "omitted test"
            ):
                controller.capabilities()

    def test_diagnostics_identify_hci_vibrator_ff_and_buzzer_without_execution(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            hci = root / "sys/class/bluetooth/hci0"
            hci.mkdir(parents=True)
            (hci / "address").write_text("02:00:00:00:00:00\n", encoding="utf-8")
            ff = root / "sys/class/input/event1/device/capabilities/ff"
            ff.parent.mkdir(parents=True)
            ff.write_text("107030000 0\n", encoding="utf-8")
            volume = root / "usr/libexec/e5-volume"
            volume.parent.mkdir(parents=True)
            volume.write_text(
                'play FILE|beep\ncase "$f" in beep) f=beep.wav ;; esac\n',
                encoding="utf-8",
            )
            beep = root / "usr/share/e5/beep.wav"
            beep.parent.mkdir(parents=True)
            beep.write_bytes(b"RIFF")

            controller = self.runtime(
                root,
                settings=FakeSettings(
                    ready_capabilities(sound=False),
                    view=view_payload(),
                ),
            )
            result = controller.capabilities()

        hci_result = result["diagnostics"]["hci0"]
        self.assertIs(hci_result["sysfs_present"], True)
        self.assertEqual(hci_result["address"], "02:00:00:00:00:00")
        self.assertIs(hci_result["controller_identified"], True)
        vibrator = result["diagnostics"]["vibrator"]
        self.assertIs(vibrator["force_feedback"], True)
        self.assertEqual(vibrator["ff_capabilities"], "107030000 0")
        buzzer = result["diagnostics"]["buzzer"]
        self.assertIs(buzzer["volume_beep_surface"], True)
        self.assertIs(buzzer["beep_asset"], True)
        self.assertIs(buzzer["dedicated_pwm_buzzer"], False)
        self.assertIs(buzzer["available"], False)
        self.assertIn("real audio", buzzer["reason"])

    def test_output_limit_is_applied(self):
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary)
            controller = self.runtime(
                root,
                runner=lambda *args, **kwargs: completed(
                    1, "x" * 1000, ""
                ),
            )
            code, result = controller.post({"id": "test"})

        self.assertEqual(code, 503)
        self.assertEqual(len(result["stdout"]), 400)
        self.assertTrue(result["stdout"].endswith("..."))


if __name__ == "__main__":
    unittest.main()
