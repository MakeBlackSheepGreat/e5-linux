#!/usr/bin/env python3
"""Offline tests for the NX302J UFI-TOOLS hotspot route overlay."""
from __future__ import annotations

import base64
import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
import unittest
from unittest import mock
from urllib.parse import urlencode

import nx_hotspot
import stage
import stage_ufi


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
UFI_PACKAGE = E5_ROOT / "rootfs/overlay/usr/lib/ufi-tools/ufitools"
UFI_UI_COMPAT = UFI_PACKAGE / "api/ui_compat.py"
NODE = shutil.which("node")
HARNESS = HERE / "ucode_harness.cjs"
BRIDGE = HERE / "hotspot-bridge.uc"

FAKE_KEY = "FixtureOnly-9xA!"
FAKE_NEW_KEY = "FixtureOnly-New7Qz!"
FAKE_NEW_B64 = base64.b64encode(FAKE_NEW_KEY.encode("ascii")).decode("ascii")
PAYLOAD_B64 = base64.b64encode(FAKE_KEY.encode("ascii")).decode("ascii")


def completed(payload, *, returncode=0, stderr=b""):
    if isinstance(payload, bytes):
        stdout = payload
    else:
        stdout = json.dumps(payload, ensure_ascii=False).encode("utf-8")
    return types.SimpleNamespace(returncode=returncode, stdout=stdout, stderr=stderr)


def fake_fields(**changes):
    item = {
        "AccessPointSwitchStatus": "1",
        "AccessPointIndex": 0,
        "ChipIndex": "1",
        "SSID": "NX302J-Fixture",
        "Password": PAYLOAD_B64,
        "AuthMode": "WPA2PSK",
        "ApMaxStationNumber": "8",
        "ApBroadcastDisabled": "0",
        "ApIsolate": "0",
        "QrImageUrl": "/linux/placeholder.svg",
    }
    item.update(changes)
    return {"WiFiModuleSwitch": "1", "ResponseList": [item]}


def ufi_action_form(**changes):
    form = {
        "action": "setAccessPointInfo",
        "SSID": "NX302J-Fixture-Renamed",
        "AuthMode": "WPA2PSK",
        "EncrypType": "CCMP",
        "Password": FAKE_NEW_B64,
        "ApMaxStationNumber": "8",
        "ApBroadcastDisabled": "0",
        "ApIsolate": "0",
        "ChipIndex": "1",
        "AccessPointIndex": "0",
    }
    form.update(changes)
    return form


def make_root(
    base: Path,
    *,
    profile: str = "nx302j",
    staged_hotspot: bool = True,
    hotspot_bytes: bytes | None = None,
    with_ufi: bool = True,
) -> Path:
    marker = base / stage.PROFILE_MARKER
    marker.parent.mkdir(parents=True, exist_ok=True)
    marker.write_text(profile + "\n", encoding="utf-8")
    if hotspot_bytes is not None:
        target = base / stage.HOTSPOT
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(hotspot_bytes)
    elif staged_hotspot:
        target = base / stage.HOTSPOT
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(stage._template_bytes())
    if with_ufi:
        target = base / "usr/lib/ufi-tools/ufitools"
        shutil.copytree(
            UFI_PACKAGE,
            target,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        config = base / "etc/ufi-tools/config.json"
        config.parent.mkdir(parents=True, exist_ok=True)
        config.write_text(
            json.dumps({
                "login_token_enabled": True,
                "login_token": "a" * 64,
            }),
            encoding="utf-8",
        )
        if os.name != "nt":
            config.chmod(0o600)
    return base


def legacy_ui_compat_bytes(raw: bytes) -> bytes:
    upstream = raw.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")
    if hashlib.sha256(upstream.encode("utf-8")).hexdigest() not in stage_ufi.UPSTREAM_UI_COMPAT_SHA256:
        raise AssertionError("unexpected upstream ui_compat.py fixture")
    canonical = stage_ufi._stage
    for anchor, replacement in (
        (canonical.IMPORT_ANCHOR, stage_ufi.LEGACY_IMPORT_PATCH),
        (canonical.FIELDS_ANCHOR, stage_ufi.LEGACY_FIELDS_PATCH),
        ('    router.add("GET", "/api/ui/fields", get_cmd)\n', stage_ufi.LEGACY_STATUS_PATCH),
        (canonical.ACTION_ANCHOR, stage_ufi.LEGACY_ACTION_PATCH),
    ):
        if upstream.count(anchor) != 1:
            raise AssertionError("legacy ui_compat.py fixture anchor mismatch")
        upstream = upstream.replace(anchor, replacement, 1)
    encoded = upstream.encode("utf-8")
    if hashlib.sha256(encoded).hexdigest() != stage_ufi.LEGACY_PATCHED_UI_COMPAT_SHA256:
        raise AssertionError("legacy ui_compat.py fixture hash mismatch")
    return encoded


def tree_snapshot(root: Path):
    return sorted(
        (path.relative_to(root).as_posix(),
         "dir" if path.is_dir() else hashlib.sha256(path.read_bytes()).hexdigest(),
         path.stat().st_mtime_ns)
        for path in root.rglob("*")
    )


def run_bridge(scenario: dict):
    if not NODE:
        raise unittest.SkipTest("Node.js is required for bridge logic tests")
    payload = {
        "source": BRIDGE.read_text(encoding="utf-8"),
        "bridge": True,
    }
    payload.update(scenario)
    proc = subprocess.run(
        [NODE, str(HARNESS)],
        input=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        timeout=15,
        check=False,
    )
    if proc.returncode:
        raise AssertionError(proc.stderr.decode("utf-8", errors="replace"))
    reply = json.loads(proc.stdout.decode("utf-8"))
    if reply["failure"] is not None:
        raise AssertionError("bridge harness failure: " + reply["failure"])
    return reply


class StagePatchTests(unittest.TestCase):
    def test_real_upstream_ui_compat_matches_pinned_anchors_and_patch(self):
        raw = UFI_UI_COMPAT.read_bytes()
        normalized = raw.decode("utf-8").replace("\r\n", "\n")
        digest = hashlib.sha256(normalized.encode("utf-8")).hexdigest()
        self.assertIn(digest, stage_ufi.UPSTREAM_UI_COMPAT_SHA256)
        for relative, expected in stage_ufi.UPSTREAM_BASELINE_SHA256.items():
            source = E5_ROOT / "rootfs/overlay" / relative
            text = source.read_bytes().decode("utf-8").replace("\r\n", "\n")
            self.assertEqual(hashlib.sha256(text.encode("utf-8")).hexdigest(), expected)

        patched = stage_ufi.patch_ui_compat(raw)
        text = patched.decode("utf-8")
        self.assertEqual(text.count(stage_ufi.MARKER), 1)
        self.assertNotIn(stage_ufi.LEGACY_MARKER, text)
        self.assertEqual(
            hashlib.sha256(patched).hexdigest(),
            stage_ufi.PATCHED_UI_COMPAT_SHA256,
        )
        compile(text, str(UFI_UI_COMPAT), "exec")
        self.assertEqual(stage_ufi.patch_ui_compat(patched), patched)

    def test_unknown_ui_compat_is_rejected_before_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            target = root / stage_ufi.UI_COMPAT
            target.write_bytes(b"# unrelated custom ui_compat\n")
            with self.assertRaisesRegex(ValueError, "unknown ui_compat.py source"):
                stage_ufi.stage(root)
            self.assertEqual(target.read_bytes(), b"# unrelated custom ui_compat\n")
            self.assertFalse((root / stage_ufi.BRIDGE).exists())
            self.assertFalse((root / stage_ufi.ADAPTER).exists())

    def test_modified_marker_and_unknown_existing_output_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            stage_ufi.stage(root)
            compat = root / stage_ufi.UI_COMPAT
            compat.write_bytes(
                (stage_ufi.MARKER + "\nmodified\n").encode("utf-8"))
            with self.assertRaisesRegex(ValueError, "unknown patched ui_compat.py content"):
                stage_ufi.stage(root)

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            adapter = root / stage_ufi.NX_ADAPTER
            adapter.write_bytes(b"# custom unrelated adapter\n")
            with self.assertRaisesRegex(ValueError, "refusing to overwrite unknown file"):
                stage_ufi.stage(root)
            self.assertEqual(adapter.read_bytes(), b"# custom unrelated adapter\n")
            self.assertFalse((root / stage_ufi.BRIDGE).exists())
            self.assertEqual(
                (root / stage_ufi.UI_COMPAT).read_bytes(), UFI_UI_COMPAT.read_bytes())

    def test_unknown_auth_baseline_is_refused_before_writes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            auth = root / stage_ufi.AUTH
            auth.write_bytes(auth.read_bytes() + b"\n# changed\n")
            with self.assertRaisesRegex(ValueError, "unknown .*auth.py source sha256"):
                stage_ufi.stage(root)
            self.assertFalse((root / stage_ufi.BRIDGE).exists())
            self.assertFalse((root / stage_ufi.ADAPTER).exists())

    def test_stage_requires_nx_profile_and_pinned_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), profile="changxing60")
            with self.assertRaisesRegex(ValueError, "not NX302J"):
                stage_ufi.stage(root)

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory), with_ufi=False)
            with self.assertRaisesRegex(ValueError, "missing required file"):
                stage_ufi.stage(root)
            self.assertFalse((root / stage_ufi.ADAPTER).exists())

    def test_host_root_is_refused(self):
        with self.assertRaisesRegex(ValueError, "unsafe offline root"):
            stage_ufi.stage(Path(Path.cwd().anchor))

    def test_stage_is_idempotent_and_preserves_unrelated_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            unrelated = root / "etc/unrelated.conf"
            unrelated.parent.mkdir(parents=True, exist_ok=True)
            unrelated.write_bytes(b"preserve-me\x00\n")
            mtime = unrelated.stat().st_mtime_ns

            first = stage_ufi.stage(root)
            expected = {
                stage_ufi.BRIDGE,
                stage_ufi.HOTSPOT_UFI,
                stage_ufi.ADAPTER,
                stage_ufi.DEVICE_AGGREGATOR,
                stage_ufi.DEVICE_ADAPTER,
                stage_ufi.DEVICE_ROUTES,
                stage_ufi.UI_COMPAT,
            }
            self.assertEqual(set(first["changed"]), expected)
            patched = (root / stage_ufi.UI_COMPAT).read_text(encoding="utf-8")
            self.assertEqual(patched.count(stage_ufi.MARKER), 1)
            self.assertNotIn(stage_ufi.LEGACY_MARKER, patched)
            for legacy in stage_ufi._stage.LEGACY_FILES_SHA256:
                self.assertFalse((root / legacy).exists())
            self.assertEqual(unrelated.read_bytes(), b"preserve-me\x00\n")
            self.assertEqual(unrelated.stat().st_mtime_ns, mtime)
            if os.name != "nt":
                self.assertEqual(
                    (root / stage_ufi.BRIDGE).stat().st_mode & 0o777, 0o755)

            second = stage_ufi.stage(root)
            self.assertEqual(second["changed"], ())
            self.assertEqual(stage_ufi.check(root)["issues"], ())
            self.assertEqual(unrelated.read_bytes(), b"preserve-me\x00\n")
            self.assertEqual(unrelated.stat().st_mtime_ns, mtime)

    def test_failed_multi_file_stage_rolls_back_without_partial_outputs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            original_compat = (root / stage_ufi.UI_COMPAT).read_bytes()
            real_replace = os.replace
            calls = {"count": 0}

            def flaky_replace(src, dst):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("simulated replace failure")
                return real_replace(src, dst)

            if os.name == "nt":
                patcher = mock.patch.object(
                    stage_ufi._stage, "_replace_file", side_effect=flaky_replace
                )
            else:
                patcher = mock.patch.object(
                    stage_ufi._stage.os, "replace", side_effect=flaky_replace
                )
            with patcher:
                with self.assertRaises(OSError):
                    stage_ufi.stage(root)
            self.assertFalse((root / stage_ufi.BRIDGE).exists())
            self.assertFalse((root / stage_ufi.ADAPTER).exists())
            self.assertEqual((root / stage_ufi.UI_COMPAT).read_bytes(), original_compat)
            self.assertEqual(list(root.rglob("*.ufi-compat.tmp")), [])

            stage_ufi.stage(root)
            self.assertEqual(stage_ufi.check(root)["issues"], ())

    def test_check_never_writes_and_cli_reports_missing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_snapshot(root)
            report = stage_ufi.check(root)
            self.assertIn("missing:" + stage_ufi.BRIDGE, report["issues"])
            self.assertIn("missing:" + stage_ufi.ADAPTER, report["issues"])
            self.assertIn("mismatch:" + stage_ufi.UI_COMPAT, report["issues"])
            self.assertEqual(tree_snapshot(root), before)

            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = stage_ufi.main(["--root", str(root), "--check"])
            self.assertEqual(code, 2)
            self.assertIn("missing:" + stage_ufi.ADAPTER, stderr.getvalue())
            self.assertEqual(tree_snapshot(root), before)

            stage_ufi.stage(root)
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = stage_ufi.main(["--root", str(root), "--check"])
            self.assertEqual(code, 0)
            self.assertIn("NX302J UFI compat ready", stdout.getvalue())

    def test_legacy_overlay_is_migrated_to_the_unified_marker(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            upstream = (root / stage_ufi.UI_COMPAT).read_bytes()
            (root / stage_ufi.UI_COMPAT).write_bytes(legacy_ui_compat_bytes(upstream))
            for name in stage_ufi._stage.LEGACY_FILES_SHA256:
                source_name = Path(name).name
                raw = (HERE / source_name).read_bytes().replace(b"\r\n", b"\n")
                if not raw.endswith(b"\n"):
                    raw += b"\n"
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw)
            sentinel = root / "etc/user-note"
            sentinel.write_bytes(b"keep\n")

            report = stage_ufi.stage(root)
            self.assertEqual(
                set(report["changed"]),
                {
                    stage_ufi.BRIDGE,
                    stage_ufi.HOTSPOT_UFI,
                    stage_ufi.ADAPTER,
                    stage_ufi.DEVICE_AGGREGATOR,
                    stage_ufi.DEVICE_ADAPTER,
                    stage_ufi.DEVICE_ROUTES,
                    stage_ufi.UI_COMPAT,
                    *stage_ufi._stage.LEGACY_FILES_SHA256,
                },
            )
            patched = (root / stage_ufi.UI_COMPAT).read_bytes()
            self.assertEqual(
                hashlib.sha256(patched).hexdigest(),
                stage_ufi.PATCHED_UI_COMPAT_SHA256,
            )
            self.assertEqual(patched.count(stage_ufi.MARKER.encode()), 1)
            self.assertNotIn(stage_ufi.LEGACY_MARKER.encode(), patched)
            for name in stage_ufi._stage.LEGACY_FILES_SHA256:
                self.assertFalse((root / name).exists())
            self.assertEqual(stage_ufi.check(root)["issues"], ())
            self.assertEqual(stage_ufi.stage(root)["changed"], ())
            self.assertEqual(sentinel.read_bytes(), b"keep\n")

    def test_modified_legacy_marker_and_unknown_legacy_artifact_fail_closed(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            upstream = (root / stage_ufi.UI_COMPAT).read_bytes()
            (root / stage_ufi.UI_COMPAT).write_bytes(
                legacy_ui_compat_bytes(upstream) + b"# drift\n"
            )
            before = tree_snapshot(root)
            with self.assertRaisesRegex(ValueError, "unknown patched ui_compat.py content"):
                stage_ufi.stage(root)
            self.assertEqual(tree_snapshot(root), before)

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            upstream = (root / stage_ufi.UI_COMPAT).read_bytes()
            (root / stage_ufi.UI_COMPAT).write_bytes(legacy_ui_compat_bytes(upstream))
            for name in stage_ufi._stage.LEGACY_FILES_SHA256:
                source_name = Path(name).name
                raw = (HERE / source_name).read_bytes().replace(b"\r\n", b"\n")
                if not raw.endswith(b"\n"):
                    raw += b"\n"
                target = root / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(raw if source_name != "nx_hotspot.py" else b"# custom\n")
            before = tree_snapshot(root)
            with self.assertRaisesRegex(ValueError, "unknown legacy file"):
                stage_ufi.stage(root)
            self.assertEqual(tree_snapshot(root), before)

    @unittest.skipIf(os.name == "nt", "Windows symlink creation requires extra privileges")
    def test_symlink_output_is_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            target = root / "outside"
            target.write_text("outside", encoding="ascii")
            output = root / stage_ufi.NX_ADAPTER
            output.parent.mkdir(parents=True, exist_ok=True)
            output.symlink_to(target)
            with self.assertRaisesRegex(ValueError, "symlink"):
                stage_ufi.stage(root)
            self.assertEqual(target.read_text("ascii"), "outside")
            self.assertFalse((root / stage_ufi.BRIDGE).exists())

    def test_stage_ufi_source_has_no_device_or_service_execution_path(self):
        source = (HERE / "stage_ufi.py").read_text(encoding="utf-8")
        for forbidden in (
            "import subprocess",
            "os.system(",
            "os.popen(",
            "adb ",
            "ssh ",
            "ubus ",
            "uci commit",
            "wifi reload",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)


class BridgeContractTests(unittest.TestCase):
    def test_bridge_is_a_fixed_local_adapter_without_config_access(self):
        source = BRIDGE.read_text(encoding="utf-8")
        for required in (
            "import * as hotspot from '/usr/libexec/unisoc-modem/hotspot.uc';",
            "fs.stdin.read('all')",
            "hotspot.ufi_fields(null)",
            "hotspot.ufi_action(null, form)",
            "reply({ ok: true, data: fields });",
            "reply({ ok: true, data: { result: 'success' } });",
        ):
            with self.subTest(required=required):
                self.assertIn(required, source)
        for forbidden in (
            "from 'uci'",
            "/opt/nx-e5",
            "/etc/config/wireless",
            "hostapd",
            "wifi-key",
            "system(",
            "popen(",
            "subprocess",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, source)
        self.assertNotIn("(?:", source, "libucode rejects non-capturing regex groups")

    def test_bridge_fields_operation_delegates_and_returns_generated_fields(self):
        fields = fake_fields()
        reply = run_bridge({
            "stdin": json.dumps({"op": "fields"}),
            "hotspotFields": fields,
        })
        self.assertEqual(reply["result"], {"ok": True, "data": fields})
        self.assertEqual(reply["bridgeCalls"], [{"op": "fields"}])
        self.assertEqual(reply["uciCalls"], [])

    def test_bridge_action_forwards_form_and_only_returns_success_marker(self):
        form = ufi_action_form()
        reply = run_bridge({
            "stdin": json.dumps({"op": "action", "form": form}),
            "hotspotActionResult": {"ok": True, "result": "success", "applied": ["ssid"]},
        })
        self.assertEqual(reply["result"], {"ok": True, "data": {"result": "success"}})
        self.assertEqual(reply["bridgeCalls"], [{"op": "action", "form": form}])
        self.assertNotIn(FAKE_NEW_B64, json.dumps(reply["result"]))
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(reply["result"]))

    def test_bridge_rejects_malformed_requests_without_calling_hotspot(self):
        cases = [
            ("empty", ""),
            ("invalid json", "not-json"),
            ("array", "[]"),
            ("unknown op", json.dumps({"op": "shell"})),
            ("array form", json.dumps({"op": "action", "form": []})),
            ("oversized", "x" * 40000),
        ]
        for label, raw in cases:
            with self.subTest(label=label):
                reply = run_bridge({
                    "stdin": raw,
                    "hotspotFields": fake_fields(),
                    "hotspotActionResult": {"ok": True, "result": "success"},
                })
                self.assertFalse(reply["result"]["ok"])
                self.assertEqual(reply["bridgeCalls"], [])

    def test_bridge_sanitizes_secret_or_control_error_text(self):
        for error, expected in (
            ("failed " + FAKE_NEW_B64, "NX302J 热点操作失败"),
            ("failed " + FAKE_NEW_KEY, "NX302J 热点操作失败"),
            ("failed\nnext", "NX302J 热点操作失败"),
            ("热点密码格式无效", "热点密码格式无效"),
        ):
            with self.subTest(error=error):
                reply = run_bridge({
                    "stdin": json.dumps({
                        "op": "action",
                        "form": ufi_action_form(),
                    }),
                    "hotspotActionResult": {"ok": False, "error": error},
                })
                self.assertEqual(
                    reply["result"], {"ok": False, "error": expected})
                self.assertNotIn(FAKE_NEW_B64, json.dumps(reply["result"]))
                self.assertNotIn(FAKE_NEW_KEY, json.dumps(reply["result"]))


class PythonAdapterTests(unittest.TestCase):
    def test_fields_uses_fixed_argv_and_stdin_bridge_and_filters_requested_fields(self):
        fields = fake_fields()
        with mock.patch.object(
            nx_hotspot.subprocess,
            "run",
            return_value=completed({"ok": True, "data": fields}),
        ) as runner:
            result = nx_hotspot.hotspot_fields([
                "queryWiFiModuleSwitch",
                "queryAccessPointInfo",
            ])
        self.assertEqual(result, fields)
        runner.assert_called_once_with(
            [nx_hotspot.UCODE_PATH, nx_hotspot.BRIDGE_PATH],
            input=b'{"op":"fields"}',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=nx_hotspot.FIELD_TIMEOUT_SECONDS,
            check=False,
            shell=False,
        )

        with mock.patch.object(
            nx_hotspot.subprocess,
            "run",
            return_value=completed({"ok": True, "data": fields}),
        ):
            only_ap = nx_hotspot.hotspot_fields(["queryAccessPointInfo"])
        self.assertEqual(only_ap, {"ResponseList": fields["ResponseList"]})

    def test_action_passes_password_only_on_stdin_and_returns_ufi_success(self):
        form = ufi_action_form()
        with mock.patch.object(
            nx_hotspot.subprocess,
            "run",
            return_value=completed({"ok": True, "data": {"result": "success"}}),
        ) as runner:
            result = nx_hotspot.hotspot_action(form)
        self.assertEqual(result["result"], "success")
        self.assertTrue(result["accepted"])
        self.assertEqual(result["state"], "succeeded")
        self.assertTrue(result["completed"])
        self.assertFalse(result["retryable"])
        self.assertEqual(result["poll_after_ms"], 0)
        self.assertEqual(
            result["status_url"],
            "/api/linux/hotspot-status?job_id=" + result["job_id"],
        )
        args, kwargs = runner.call_args
        self.assertEqual(args[0], [nx_hotspot.UCODE_PATH, nx_hotspot.BRIDGE_PATH])
        self.assertNotIn("env", kwargs)
        self.assertFalse(kwargs["shell"])
        self.assertEqual(kwargs["timeout"], nx_hotspot.ACTION_TIMEOUT_SECONDS)
        self.assertNotIn(FAKE_NEW_B64, json.dumps(args, ensure_ascii=False))
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(args, ensure_ascii=False))
        request = json.loads(kwargs["input"].decode("utf-8"))
        self.assertEqual(request, {"op": "action", "form": form})
        self.assertEqual(request["form"]["Password"], FAKE_NEW_B64)
        self.assertNotIn(FAKE_NEW_B64, json.dumps(result))
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(result))

    def test_fields_reject_malformed_bridge_payloads(self):
        valid = fake_fields()
        with_extra = json.loads(json.dumps(valid))
        with_extra["ResponseList"][0]["key"] = FAKE_KEY
        duplicate = json.loads(json.dumps(valid))
        duplicate["ResponseList"].append(json.loads(json.dumps(duplicate["ResponseList"][0])))
        cases = [
            ("switch", {**valid, "WiFiModuleSwitch": "2"}),
            ("list type", {**valid, "ResponseList": {}}),
            ("item type", {**valid, "ResponseList": ["bad"]}),
            ("extra secret field", with_extra),
            ("duplicate index", duplicate),
            ("missing key", {**valid, "ResponseList": [{
                key: value for key, value in valid["ResponseList"][0].items()
                if key != "AuthMode"
            }]}),
            ("bad index", fake_fields(AccessPointIndex=True)),
            ("bad password", fake_fields(Password="not-base64!")),
            ("empty secured password", fake_fields(Password="")),
            ("short password", fake_fields(
                Password=base64.b64encode(b"short").decode("ascii"))),
            ("open with password", fake_fields(AuthMode="OPEN")),
            ("unknown auth", fake_fields(AuthMode="WPA3PSK")),
            ("status mismatch", fake_fields(AccessPointSwitchStatus="0")),
            ("bad ssid", fake_fields(SSID="X" * 33)),
            ("bad max clients", fake_fields(ApMaxStationNumber="0")),
            ("bad qr", fake_fields(QrImageUrl="https://example.invalid/qr")),
        ]
        for label, fields in cases:
            with self.subTest(label=label):
                with mock.patch.object(
                    nx_hotspot.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": fields}),
                ):
                    with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "格式无效"):
                        nx_hotspot.hotspot_fields()

    def test_adapter_maps_process_and_bridge_failures_without_secret_echo(self):
        cases = [
            ("os error", OSError("exec failed " + FAKE_NEW_B64)),
            ("timeout", subprocess.TimeoutExpired("ucode", 1)),
            ("exit", completed(b"secret " + FAKE_NEW_B64.encode("ascii"),
                               returncode=7, stderr=b"secret")),
            ("bad json", completed(b"not-json " + FAKE_NEW_B64.encode("ascii"))),
            ("echo error", completed({
                "ok": False,
                "error": "failed " + FAKE_NEW_B64 + " " + FAKE_NEW_KEY,
            })),
        ]
        for label, result in cases:
            with self.subTest(label=label):
                patcher = (mock.patch.object(
                    nx_hotspot.subprocess, "run", side_effect=result)
                    if isinstance(result, BaseException)
                    else mock.patch.object(
                        nx_hotspot.subprocess, "run", return_value=result))
                with patcher:
                    with self.assertRaises(nx_hotspot.NxHotspotError) as caught:
                        nx_hotspot.hotspot_action(ufi_action_form())
                message = str(caught.exception)
                self.assertNotIn(FAKE_NEW_B64, message)
                self.assertNotIn(FAKE_NEW_KEY, message)
                self.assertNotIn("secret", message)
                expected = (
                    "NX302J 热点操作结果未确认"
                    if label == "timeout" else "NX302J 热点操作失败"
                )
                self.assertEqual(message, expected)

        with mock.patch.object(
            nx_hotspot.subprocess,
            "run",
            return_value=completed({"ok": False, "error": "热点密码格式无效"}),
        ):
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "^热点密码格式无效$"):
                nx_hotspot.hotspot_action(ufi_action_form())

    def test_adapter_rejects_unsupported_or_oversized_requests_before_exec(self):
        with mock.patch.object(nx_hotspot.subprocess, "run") as runner:
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "不支持"):
                nx_hotspot.hotspot_action({"action": "setDeviceAccessControlList"})
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "查询字段无效"):
                nx_hotspot.hotspot_fields(["battery_value"])
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "请求参数无效"):
                nx_hotspot.hotspot_action(ufi_action_form(
                    SSID="X" * (nx_hotspot.MAX_REQUEST_BYTES + 100)))
            runner.assert_not_called()

    def test_open_hotspot_empty_password_is_accepted_as_field_shape(self):
        fields = fake_fields(
            Password="",
            AuthMode="OPEN",
            ApBroadcastDisabled="1",
            ChipIndex="0",
        )
        with mock.patch.object(
            nx_hotspot.subprocess,
            "run",
            return_value=completed({"ok": True, "data": fields}),
        ):
            self.assertEqual(nx_hotspot.hotspot_fields(), fields)

    def test_timeouts_are_bounded_below_client_limits_and_above_owner_duration(self):
        self.assertGreater(nx_hotspot.FIELD_TIMEOUT_SECONDS, 0)
        self.assertLessEqual(nx_hotspot.FIELD_TIMEOUT_SECONDS, 4.5)
        self.assertGreater(nx_hotspot.SYNC_WAIT_SECONDS, 0)
        self.assertLess(nx_hotspot.SYNC_WAIT_SECONDS, 5.0)
        self.assertGreaterEqual(nx_hotspot.ACTION_TIMEOUT_SECONDS, 60.0)
        self.assertLessEqual(nx_hotspot.ACTION_TIMEOUT_SECONDS, 120.0)
        self.assertEqual(nx_hotspot.POLL_AFTER_MS, 500)

    def test_slow_action_returns_pending_without_blocking_fields_or_duplicate_retry(self):
        manager = nx_hotspot.ActionManager()
        started = threading.Event()
        release = threading.Event()
        calls = []
        fields = fake_fields()

        def runner(_args, **kwargs):
            request = json.loads(kwargs["input"].decode("utf-8"))
            calls.append(request)
            if request["op"] == "fields":
                return completed({"ok": True, "data": fields})
            started.set()
            if not release.wait(5):
                raise AssertionError("slow action was not released")
            return completed({"ok": True, "data": {"result": "success"}})

        form = ufi_action_form()
        with mock.patch.object(nx_hotspot, "_ACTIONS", manager), \
                mock.patch.object(nx_hotspot, "SYNC_WAIT_SECONDS", 0.05), \
                mock.patch.object(nx_hotspot.subprocess, "run", side_effect=runner):
            try:
                self.assertEqual(nx_hotspot.hotspot_fields(), fields)
                begin = time.monotonic()
                accepted = nx_hotspot.hotspot_action(form)
                self.assertLess(time.monotonic() - begin, 1.0)
                self.assertEqual(accepted["result"], "success")
                self.assertTrue(accepted["accepted"])
                self.assertFalse(accepted["completed"])
                self.assertIn(accepted["state"], ("pending", "running"))
                self.assertTrue(accepted["retryable"])
                self.assertEqual(accepted["poll_after_ms"], 500)
                self.assertTrue(started.wait(2))

                begin = time.monotonic()
                cached = nx_hotspot.hotspot_fields()
                self.assertLess(time.monotonic() - begin, 0.5)
                self.assertEqual(cached, fields)
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "fields"), 1)

                status = nx_hotspot.hotspot_status(accepted["job_id"])
                self.assertIn(status["state"], ("pending", "running"))
                self.assertFalse(status["completed"])
                self.assertEqual(status["action"], "setAccessPointInfo")
                rendered = json.dumps(status, ensure_ascii=False)
                self.assertNotIn(FAKE_NEW_KEY, rendered)
                self.assertNotIn(FAKE_NEW_B64, rendered)

                duplicate = nx_hotspot.hotspot_action(
                    dict(reversed(list(form.items()))))
                self.assertEqual(duplicate["job_id"], accepted["job_id"])
                self.assertFalse(duplicate["completed"])
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "action"), 1)

                with self.assertRaises(nx_hotspot.NxHotspotError) as busy:
                    nx_hotspot.hotspot_action({
                        "action": "switchWiFiModule",
                        "SwitchOption": "1",
                    })
                self.assertEqual(busy.exception.status, 409)
                self.assertIn("进行中", str(busy.exception))
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "action"), 1)

                release.set()
                snapshot, _status = manager.wait_snapshot(accepted["job_id"], 2.0)
                self.assertTrue(snapshot["completed"])
                self.assertEqual(snapshot["state"], "succeeded")
                final = nx_hotspot.hotspot_status(accepted["job_id"])
                self.assertTrue(final["completed"])
                self.assertEqual(final["state"], "succeeded")
                self.assertNotIn("error", final)
                self.assertEqual(nx_hotspot.hotspot_fields(), fields)
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "fields"), 2)
            finally:
                release.set()
                manager.wait_snapshot(accepted["job_id"], 2.0) \
                    if "accepted" in locals() else None

    def test_timeout_is_unknown_and_retryable_without_echoing_secret(self):
        manager = nx_hotspot.ActionManager()
        form = ufi_action_form()
        with mock.patch.object(nx_hotspot, "_ACTIONS", manager), \
                mock.patch.object(nx_hotspot, "SYNC_WAIT_SECONDS", 0.05), \
                mock.patch.object(
                    nx_hotspot.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired("ucode", 1),
                ):
            with self.assertRaises(nx_hotspot.NxHotspotError) as caught:
                nx_hotspot.hotspot_action(form)
            self.assertEqual(str(caught.exception), "NX302J 热点操作结果未确认")
            self.assertEqual(caught.exception.status, 503)
            self.assertTrue(caught.exception.retryable)
            self.assertTrue(caught.exception.unknown)
            status = nx_hotspot.hotspot_status()
            self.assertEqual(status["state"], "unknown")
            self.assertTrue(status["completed"])
            self.assertTrue(status["retryable"])
            self.assertEqual(status["error"], "NX302J 热点操作结果未确认")
            rendered = json.dumps(status, ensure_ascii=False)
            self.assertNotIn(FAKE_NEW_KEY, rendered)
            self.assertNotIn(FAKE_NEW_B64, rendered)

        with mock.patch.object(nx_hotspot, "_ACTIONS", manager), \
                mock.patch.object(nx_hotspot, "SYNC_WAIT_SECONDS", 0.05), \
                mock.patch.object(
                    nx_hotspot.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": {"result": "success"}}),
                ):
            retried = nx_hotspot.hotspot_action(form)
        self.assertEqual(retried["state"], "succeeded")
        self.assertTrue(retried["completed"])
        self.assertNotEqual(retried["job_id"], status["job_id"])

    def test_explicit_action_failure_and_job_history_are_bounded(self):
        manager = nx_hotspot.ActionManager()
        with mock.patch.object(nx_hotspot, "_ACTIONS", manager), \
                mock.patch.object(nx_hotspot, "MAX_JOBS", 2), \
                mock.patch.object(
                    nx_hotspot.subprocess,
                    "run",
                    return_value=completed({"ok": False, "error": "热点密码格式无效"}),
                ):
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "热点密码格式无效"):
                nx_hotspot.hotspot_action(ufi_action_form())
            failed = nx_hotspot.hotspot_status()
            self.assertEqual(failed["state"], "failed")
            self.assertTrue(failed["completed"])
            self.assertFalse(failed["retryable"])
            self.assertEqual(failed["error"], "热点密码格式无效")
            rendered = json.dumps(failed, ensure_ascii=False)
            self.assertNotIn(FAKE_NEW_KEY, rendered)
            self.assertNotIn(FAKE_NEW_B64, rendered)

            first_job = failed["job_id"]
            with mock.patch.object(
                nx_hotspot.subprocess,
                "run",
                return_value=completed({"ok": True, "data": {"result": "success"}}),
            ):
                second = nx_hotspot.hotspot_action(ufi_action_form(SSID="NX302J-Second"))
                third = nx_hotspot.hotspot_action(ufi_action_form(SSID="NX302J-Third"))
            self.assertNotEqual(second["job_id"], third["job_id"])
            with self.assertRaisesRegex(nx_hotspot.NxHotspotError, "不存在"):
                nx_hotspot.hotspot_status(first_job)
            self.assertEqual(
                nx_hotspot.hotspot_status(third["job_id"])["state"],
                "succeeded",
            )

    def test_fields_query_uses_short_timeout_and_reports_bounded_timeout(self):
        manager = nx_hotspot.ActionManager()
        with mock.patch.object(nx_hotspot, "_ACTIONS", manager), \
                mock.patch.object(
                    nx_hotspot.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired("ucode", 1),
                ) as runner:
            with self.assertRaises(nx_hotspot.NxHotspotError) as caught:
                nx_hotspot.hotspot_fields()
        self.assertEqual(str(caught.exception), "NX302J 热点状态读取超时")
        self.assertEqual(caught.exception.status, 503)
        self.assertTrue(caught.exception.retryable)
        self.assertEqual(
            runner.call_args.kwargs["timeout"],
            nx_hotspot.FIELD_TIMEOUT_SECONDS,
        )
        self.assertLess(runner.call_args.kwargs["timeout"], 5.0)

    def test_adapter_and_route_patch_do_not_touch_uci_reload_or_direct_radio(self):
        sources = {
            "nx_hotspot.py": (HERE / "nx_hotspot.py").read_text(encoding="utf-8"),
            "ui_compat patch": "\n".join((
                stage_ufi.IMPORT_PATCH,
                stage_ufi.FIELDS_PATCH,
                stage_ufi.ACTION_PATCH,
                stage_ufi.REGISTER_PATCH,
            )),
        }
        for name, source in sources.items():
            for forbidden in (
                "from uci",
                "import uci",
                "wifi reload",
                "/etc/config/wireless",
                "nmcli",
                "NetworkManager",
            ):
                with self.subTest(name=name, forbidden=forbidden):
                    self.assertNotIn(forbidden, source)


class UfiRouteIntegrationTests(unittest.TestCase):
    TOKEN = "FixtureOnly-UfiToken9x!"
    TIMESTAMP = "1700000000000"

    @classmethod
    def setUpClass(cls):
        cls._temp = tempfile.TemporaryDirectory()
        root = Path(cls._temp.name)
        package_root = root / "usr/lib/ufi-tools"
        target = package_root / "ufitools"
        shutil.copytree(
            UFI_PACKAGE,
            target,
            ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
        )
        compat = target / "api/ui_compat.py"
        compat.write_bytes(legacy_ui_compat_bytes(compat.read_bytes()))
        (target / "api/nx_hotspot.py").write_bytes(
            (HERE / "nx_hotspot.py").read_bytes())

        cls._saved_modules = {
            name: module for name, module in list(sys.modules.items())
            if name == "ufitools" or name.startswith("ufitools.")
        }
        for name in list(cls._saved_modules):
            del sys.modules[name]
        cls._stub_names = []
        if importlib.util.find_spec("termios") is None:
            for missing in ("termios", "tty"):
                if missing not in sys.modules:
                    sys.modules[missing] = types.ModuleType(missing)
                    cls._stub_names.append(missing)
        cls._package_root = str(package_root)
        sys.path.insert(0, cls._package_root)

        cls.ufitools = importlib.import_module("ufitools")
        cls.httpd = importlib.import_module("ufitools.httpd")
        cls.app_mod = importlib.import_module("ufitools.app")
        cls.config_mod = importlib.import_module("ufitools.config")
        cls.auth_mod = importlib.import_module("ufitools.auth")
        cls.uifields_mod = importlib.import_module("ufitools.uifields")
        cls.nx = importlib.import_module("ufitools.api.nx_hotspot")

    @classmethod
    def tearDownClass(cls):
        if cls._package_root in sys.path:
            sys.path.remove(cls._package_root)
        for name in list(sys.modules):
            if name == "ufitools" or name.startswith("ufitools."):
                del sys.modules[name]
        for name, module in cls._saved_modules.items():
            sys.modules[name] = module
        for name in cls._stub_names:
            sys.modules.pop(name, None)
        cls._temp.cleanup()

    def make_app(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        config = self.config_mod.Config(data_dir=directory.name)
        config.update({
            "login_token": self.auth_mod.sha256_hex(self.TOKEN),
            "login_token_enabled": True,
            "ui_shim": True,
            "at_poll_interval": 0,
            "static_root": directory.name,
        }, persist=False)
        app = self.app_mod.Application(
            config=config,
            data_dir=directory.name,
            static_root=directory.name,
            logger=lambda _message: None,
        )
        app.control.hotspot_status = mock.Mock(
            return_value={"active": False, "ssid": "", "psk": ""})
        app.control.set_hotspot = mock.Mock(
            return_value=types.SimpleNamespace(done=True, content=""))
        app.control.configure_hotspot = mock.Mock(
            return_value={"applied": {}, "connection": "Hotspot", "restarted": False})
        app.control.set_samba = mock.Mock(
            return_value=types.SimpleNamespace(done=True))
        app.control.clients = mock.Mock(return_value=[])
        return app

    def auth_headers(self, method: str, path: str, *, token_hash: str | None = None,
                     signature: str | None = None):
        token_hash = token_hash or self.auth_mod.sha256_hex(self.TOKEN)
        raw = "minikano%s%s%s" % (method.upper(), path, self.TIMESTAMP)
        return {
            "kano-t": self.TIMESTAMP,
            "kano-sign": signature or self.auth_mod.hmac_signature(
                self.auth_mod.REQUEST_SECRET_KEY, raw),
            "authorization": token_hash,
        }

    def request(self, method: str, path: str, *, query=None, form=None,
                json_body=None, headers=None):
        body = b""
        all_headers = dict(headers or {})
        if form is not None:
            body = urlencode(form).encode("utf-8")
            all_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
        if json_body is not None:
            body = json.dumps(json_body).encode("utf-8")
            all_headers.setdefault("Content-Type", "application/json")
        return self.httpd.Request(
            method,
            path,
            query or {},
            all_headers,
            body,
            "192.0.2.10",
            None,
        )

    @staticmethod
    def response_json(response):
        return json.loads(response.body.decode("utf-8"))

    def test_unauthenticated_and_bad_signature_requests_stop_before_bridge(self):
        app = self.make_app()
        cases = [
            ("GET", "/api/ui/fields", {"query": {"cmd": [
                "queryWiFiModuleSwitch,queryAccessPointInfo"]}}),
            ("POST", "/api/ui/action", {"form": {
                "action": "switchWiFiModule", "SwitchOption": "0"}}),
            ("GET", "/api/linux/hotspot-status", {}),
            ("GET", "/api/ui/fields", {
                "query": {"cmd": ["queryWiFiModuleSwitch"]},
                "headers": self.auth_headers(
                    "GET", "/api/ui/fields", signature="0" * 64),
            }),
            ("POST", "/api/ui/action", {
                "form": {"action": "switchWiFiModule", "SwitchOption": "0"},
                "headers": self.auth_headers(
                    "POST", "/api/ui/action",
                    token_hash=self.auth_mod.sha256_hex("FixtureOnly-Wrong9x!")),
            }),
        ]
        for method, path, options in cases:
            with self.subTest(method=method, path=path, options=options):
                with mock.patch.object(self.nx.subprocess, "run") as runner:
                    response = app.dispatch(self.request(method, path, **options))
                self.assertEqual(response.status, 401)
                runner.assert_not_called()
        app.control.hotspot_status.assert_not_called()
        app.control.set_hotspot.assert_not_called()
        app.control.configure_hotspot.assert_not_called()

    def test_signed_ui_fields_request_returns_top_level_frontend_shape(self):
        app = self.make_app()
        fields = fake_fields()
        headers = self.auth_headers("GET", "/api/ui/fields")
        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": True, "data": fields}),
        ) as runner:
            response = app.dispatch(self.request(
                "GET",
                "/api/ui/fields",
                query={"cmd": ["queryWiFiModuleSwitch,queryAccessPointInfo"]},
                headers=headers,
            ))
        self.assertEqual(response.status, 200)
        payload = self.response_json(response)
        self.assertEqual(payload, fields)
        self.assertEqual(set(payload), {"WiFiModuleSwitch", "ResponseList"})
        self.assertNotIn("queryWiFiModuleSwitch", payload)
        self.assertNotIn("queryAccessPointInfo", payload)
        self.assertEqual(
            base64.b64decode(payload["ResponseList"][0]["Password"]).decode("ascii"),
            FAKE_KEY,
        )
        self.assertEqual(payload["ResponseList"][0]["QrImageUrl"],
                         "/linux/placeholder.svg")
        runner.assert_called_once()
        app.control.hotspot_status.assert_not_called()

    def test_fields_filter_individual_queries_and_preserve_other_fields(self):
        app = self.make_app()
        fields = fake_fields()
        headers = self.auth_headers("GET", "/api/ui/fields")
        for command, expected_keys in (
            ("queryWiFiModuleSwitch", {"WiFiModuleSwitch"}),
            ("queryAccessPointInfo", {"ResponseList"}),
        ):
            with self.subTest(command=command):
                with mock.patch.object(
                    self.nx.subprocess,
                    "run",
                    return_value=completed({"ok": True, "data": fields}),
                ):
                    response = app.dispatch(self.request(
                        "GET", "/api/ui/fields",
                        query={"cmd": [command]}, headers=headers))
                self.assertEqual(response.status, 200)
                self.assertEqual(
                    set(self.response_json(response)), expected_keys)

        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": True, "data": fields}),
        ) as runner, mock.patch.object(
            self.uifields_mod.UiFields,
            "get_many",
            return_value={"battery_value": "87"},
        ) as get_many:
            response = app.dispatch(self.request(
                "GET",
                "/api/ui/fields",
                query={"cmd": [
                    "queryWiFiModuleSwitch,battery_value,queryAccessPointInfo"]},
                headers=headers,
            ))
        self.assertEqual(response.status, 200)
        payload = self.response_json(response)
        self.assertEqual(payload["battery_value"], "87")
        self.assertEqual(payload["WiFiModuleSwitch"], "1")
        self.assertEqual(payload["ResponseList"], fields["ResponseList"])
        get_many.assert_called_once_with(["battery_value"])
        runner.assert_called_once()
        app.control.hotspot_status.assert_not_called()

        with mock.patch.object(self.nx.subprocess, "run") as runner:
            response = app.dispatch(self.request(
                "GET",
                "/api/ui/fields",
                query={"cmd": ["LD,queryWiFiModuleSwitch"]},
                headers=headers,
            ))
        self.assertEqual(response.status, 500)
        self.assertIn("LD", self.response_json(response)["error"])
        runner.assert_not_called()

    def test_signed_ui_actions_route_only_to_bridge_and_never_networkmanager(self):
        app = self.make_app()
        headers = self.auth_headers("POST", "/api/ui/action")
        form = ufi_action_form()
        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": True, "data": {"result": "success"}}),
        ) as runner:
            response = app.dispatch(self.request(
                "POST", "/api/ui/action", form=form, headers=headers))
        self.assertEqual(response.status, 200)
        payload = self.response_json(response)
        self.assertEqual(payload["result"], "success")
        self.assertTrue(payload["accepted"])
        self.assertTrue(payload["completed"])
        self.assertEqual(payload["state"], "succeeded")
        runner.assert_called_once()
        args, kwargs = runner.call_args
        self.assertNotIn(FAKE_NEW_B64, json.dumps(args, ensure_ascii=False))
        self.assertNotIn(FAKE_NEW_KEY, json.dumps(args, ensure_ascii=False))
        request = json.loads(kwargs["input"].decode("utf-8"))
        self.assertEqual(request["op"], "action")
        self.assertEqual(request["form"]["action"], "setAccessPointInfo")
        self.assertEqual(request["form"]["Password"], FAKE_NEW_B64)
        self.assertNotIn(FAKE_NEW_B64, json.dumps(self.response_json(response)))
        app.control.configure_hotspot.assert_not_called()
        app.control.set_hotspot.assert_not_called()

        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": True, "data": {"result": "success"}}),
        ) as runner:
            response = app.dispatch(self.request(
                "POST",
                "/api/ui/action",
                form={"action": "switchWiFiModule", "SwitchOption": "0"},
                headers=headers,
            ))
        self.assertEqual(response.status, 200)
        payload = self.response_json(response)
        self.assertEqual(payload["result"], "success")
        self.assertTrue(payload["completed"])
        self.assertEqual(payload["state"], "succeeded")
        request = json.loads(runner.call_args.kwargs["input"].decode("utf-8"))
        self.assertEqual(request, {
            "op": "action",
            "form": {"action": "switchWiFiModule", "SwitchOption": "0"},
        })
        app.control.set_hotspot.assert_not_called()
        app.control.configure_hotspot.assert_not_called()

    def test_bridge_failure_is_500_without_control_fallback_or_secret_echo(self):
        app = self.make_app()
        headers = self.auth_headers("POST", "/api/ui/action")
        form = ufi_action_form()
        cases = [
            (completed({"ok": False, "error": "热点密码格式无效"}),
             500, "热点密码格式无效"),
            (completed({"ok": False, "error": "bad " + FAKE_NEW_B64}),
             500, "NX302J 热点操作失败"),
            (completed(b"not-json " + FAKE_NEW_B64.encode("ascii")),
             500, "NX302J 热点操作失败"),
            (completed({"ok": True, "data": {"result": "success"}},
                       returncode=9),
             500, "NX302J 热点操作失败"),
        ]
        for bridge_result, status, expected_error in cases:
            with self.subTest(expected_error=expected_error, status=status):
                with mock.patch.object(
                    self.nx.subprocess, "run", return_value=bridge_result):
                    response = app.dispatch(self.request(
                        "POST", "/api/ui/action", form=form, headers=headers))
                self.assertEqual(response.status, status)
                payload = self.response_json(response)
                self.assertEqual(payload, {"error": expected_error})
                self.assertNotIn("success", payload)
                self.assertNotIn(FAKE_NEW_B64, json.dumps(payload))
                self.assertNotIn(FAKE_NEW_KEY, json.dumps(payload))
        app.control.configure_hotspot.assert_not_called()
        app.control.set_hotspot.assert_not_called()

    def test_switch_wifi_chip_failure_is_500_without_control_fallback(self):
        app = self.make_app()
        headers = self.auth_headers("POST", "/api/ui/action")
        form = {"action": "switchWiFiChip", "ChipEnum": "chip2", "GuestEnable": "0"}
        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": False, "error": "无线频段切换不受支持"}),
        ):
            response = app.dispatch(self.request(
                "POST", "/api/ui/action", form=form, headers=headers))
        self.assertEqual(response.status, 500)
        self.assertEqual(self.response_json(response), {"error": "无线频段切换不受支持"})
        app.control.configure_hotspot.assert_not_called()
        app.control.set_hotspot.assert_not_called()

    def test_unrelated_actions_native_routes_and_placeholder_keep_original_behavior(self):
        app = self.make_app()
        with mock.patch.object(self.nx.subprocess, "run") as runner:
            response = app.dispatch(self.request(
                "POST",
                "/api/ui/action",
                form={"action": "SAMBA_SETTING", "samba_switch": "0"},
                headers=self.auth_headers("POST", "/api/ui/action"),
            ))
        self.assertEqual(response.status, 200)
        self.assertEqual(self.response_json(response), {"result": "success"})
        app.control.set_samba.assert_called_once_with(False)
        runner.assert_not_called()

        app.control.hotspot_status.reset_mock()
        with mock.patch.object(self.nx.subprocess, "run") as runner:
            response = app.dispatch(self.request(
                "GET", "/api/linux/hotspot",
                headers=self.auth_headers("GET", "/api/linux/hotspot")))
        self.assertEqual(response.status, 200)
        self.assertEqual(
            self.response_json(response),
            {"active": False, "ssid": "", "psk": ""},
        )
        app.control.hotspot_status.assert_called_once()
        runner.assert_not_called()

        with mock.patch.object(self.nx.subprocess, "run") as runner:
            response = app.dispatch(self.request(
                "POST", "/api/linux/hotspot",
                json_body={"enabled": True},
                headers=self.auth_headers("POST", "/api/linux/hotspot")))
        self.assertEqual(response.status, 200)
        app.control.set_hotspot.assert_called_once_with(True)
        runner.assert_not_called()

        with mock.patch.object(self.nx.subprocess, "run") as runner:
            response = app.dispatch(self.request(
                "GET", "/api/linux/placeholder.svg",
                headers=self.auth_headers("GET", "/api/linux/placeholder.svg")))
        self.assertEqual(response.status, 200)
        self.assertTrue(response.content_type.startswith("image/svg+xml"))
        runner.assert_not_called()

    def test_switch_wifi_chip_routes_to_bridge_without_networkmanager_fallback(self):
        app = self.make_app()
        form = {"action": "switchWiFiChip", "ChipEnum": "chip2", "GuestEnable": "0"}
        with mock.patch.object(
            self.nx.subprocess,
            "run",
            return_value=completed({"ok": True, "data": {"result": "success"}}),
        ) as runner:
            response = app.dispatch(self.request(
                "POST",
                "/api/ui/action",
                form=form,
                headers=self.auth_headers("POST", "/api/ui/action"),
            ))
        self.assertEqual(response.status, 200)
        payload = self.response_json(response)
        self.assertEqual(payload["result"], "success")
        self.assertTrue(payload["completed"])
        self.assertEqual(payload["state"], "succeeded")
        runner.assert_called_once()
        payload = json.loads(runner.call_args.kwargs["input"].decode("utf-8"))
        self.assertEqual(payload, {"op": "action", "form": form})
        app.control.configure_hotspot.assert_not_called()
        app.control.set_hotspot.assert_not_called()

    def test_async_action_route_returns_pending_and_status_is_secret_free(self):
        app = self.make_app()
        manager = self.nx.ActionManager()
        started = threading.Event()
        release = threading.Event()
        calls = []
        fields = fake_fields()

        def runner(_args, **kwargs):
            request = json.loads(kwargs["input"].decode("utf-8"))
            calls.append(request)
            if request["op"] == "fields":
                return completed({"ok": True, "data": fields})
            started.set()
            if not release.wait(5):
                raise AssertionError("slow action was not released")
            return completed({"ok": True, "data": {"result": "success"}})

        action_headers = self.auth_headers("POST", "/api/ui/action")
        fields_headers = self.auth_headers("GET", "/api/ui/fields")
        status_headers = self.auth_headers("GET", "/api/linux/hotspot-status")
        form = ufi_action_form()
        with mock.patch.object(self.nx, "_ACTIONS", manager), \
                mock.patch.object(self.nx, "SYNC_WAIT_SECONDS", 0.05), \
                mock.patch.object(self.nx.subprocess, "run", side_effect=runner):
            try:
                initial = app.dispatch(self.request(
                    "GET",
                    "/api/ui/fields",
                    query={"cmd": ["queryWiFiModuleSwitch,queryAccessPointInfo"]},
                    headers=fields_headers,
                ))
                self.assertEqual(initial.status, 200)
                self.assertEqual(self.response_json(initial), fields)

                begin = time.monotonic()
                accepted = app.dispatch(self.request(
                    "POST",
                    "/api/ui/action",
                    form=form,
                    headers=action_headers,
                ))
                self.assertLess(time.monotonic() - begin, 1.0)
                self.assertEqual(accepted.status, 200)
                accepted_payload = self.response_json(accepted)
                self.assertEqual(accepted_payload["result"], "success")
                self.assertTrue(accepted_payload["accepted"])
                self.assertFalse(accepted_payload["completed"])
                self.assertIn(accepted_payload["state"], ("pending", "running"))
                job_id = accepted_payload["job_id"]
                self.assertTrue(started.wait(2))

                cached = app.dispatch(self.request(
                    "GET",
                    "/api/ui/fields",
                    query={"cmd": ["queryWiFiModuleSwitch,queryAccessPointInfo"]},
                    headers=fields_headers,
                ))
                self.assertEqual(cached.status, 200)
                self.assertEqual(self.response_json(cached), fields)
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "fields"), 1)

                status = app.dispatch(self.request(
                    "GET",
                    "/api/linux/hotspot-status",
                    query={"job_id": [job_id]},
                    headers=status_headers,
                ))
                self.assertEqual(status.status, 200)
                status_payload = self.response_json(status)
                self.assertEqual(status_payload["job_id"], job_id)
                self.assertEqual(status_payload["action"], "setAccessPointInfo")
                self.assertIn(status_payload["state"], ("pending", "running"))
                self.assertFalse(status_payload["completed"])
                rendered = json.dumps(status_payload, ensure_ascii=False)
                self.assertNotIn(FAKE_NEW_KEY, rendered)
                self.assertNotIn(FAKE_NEW_B64, rendered)

                duplicate = app.dispatch(self.request(
                    "POST",
                    "/api/ui/action",
                    form=form,
                    headers=action_headers,
                ))
                self.assertEqual(duplicate.status, 200)
                self.assertEqual(
                    self.response_json(duplicate)["job_id"], job_id)
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "action"), 1)

                busy = app.dispatch(self.request(
                    "POST",
                    "/api/ui/action",
                    form={"action": "switchWiFiModule", "SwitchOption": "1"},
                    headers=action_headers,
                ))
                self.assertEqual(busy.status, 409)
                self.assertIn("进行中", self.response_json(busy)["error"])
                self.assertEqual(
                    sum(1 for call in calls if call["op"] == "action"), 1)

                release.set()
                manager.wait_snapshot(job_id, 2.0)
                final = app.dispatch(self.request(
                    "GET",
                    "/api/linux/hotspot-status",
                    query={"job_id": [job_id]},
                    headers=status_headers,
                ))
                self.assertEqual(final.status, 200)
                final_payload = self.response_json(final)
                self.assertTrue(final_payload["completed"])
                self.assertEqual(final_payload["state"], "succeeded")
                self.assertNotIn("error", final_payload)
                self.assertNotIn(FAKE_NEW_KEY, json.dumps(final_payload))
                self.assertNotIn(FAKE_NEW_B64, json.dumps(final_payload))
            finally:
                release.set()
                if "job_id" in locals():
                    manager.wait_snapshot(job_id, 2.0)

        app.control.configure_hotspot.assert_not_called()
        app.control.set_hotspot.assert_not_called()

    def test_status_route_returns_idle_completed_and_rejects_unknown_job(self):
        app = self.make_app()
        manager = self.nx.ActionManager()
        headers = self.auth_headers("GET", "/api/linux/hotspot-status")
        with mock.patch.object(self.nx, "_ACTIONS", manager):
            idle = app.dispatch(self.request(
                "GET", "/api/linux/hotspot-status", headers=headers))
            self.assertEqual(idle.status, 200)
            self.assertEqual(self.response_json(idle)["state"], "idle")
            self.assertIsNone(self.response_json(idle)["job_id"])

            with mock.patch.object(
                self.nx.subprocess,
                "run",
                return_value=completed({"ok": True, "data": {"result": "success"}}),
            ):
                accepted = app.dispatch(self.request(
                    "POST",
                    "/api/ui/action",
                    form=ufi_action_form(),
                    headers=self.auth_headers("POST", "/api/ui/action"),
                ))
            job_id = self.response_json(accepted)["job_id"]
            done = app.dispatch(self.request(
                "GET",
                "/api/linux/hotspot-status",
                query={"job_id": [job_id]},
                headers=headers,
            ))
            self.assertEqual(done.status, 200)
            self.assertEqual(self.response_json(done)["state"], "succeeded")
            self.assertNotIn(
                "Password", json.dumps(self.response_json(done), ensure_ascii=False))

            missing = app.dispatch(self.request(
                "GET",
                "/api/linux/hotspot-status",
                query={"job_id": ["missing"]},
                headers=headers,
            ))
            self.assertEqual(missing.status, 404)
            self.assertIn("不存在", self.response_json(missing)["error"])

            invalid = app.dispatch(self.request(
                "GET",
                "/api/linux/hotspot-status",
                query={"job_id": ["bad\nid"]},
                headers=headers,
            ))
            self.assertEqual(invalid.status, 400)

    def test_fields_timeout_route_returns_503_without_control_fallback(self):
        app = self.make_app()
        manager = self.nx.ActionManager()
        with mock.patch.object(self.nx, "_ACTIONS", manager), \
                mock.patch.object(
                    self.nx.subprocess,
                    "run",
                    side_effect=subprocess.TimeoutExpired("ucode", 1),
                ) as runner:
            response = app.dispatch(self.request(
                "GET",
                "/api/ui/fields",
                query={"cmd": ["queryWiFiModuleSwitch,queryAccessPointInfo"]},
                headers=self.auth_headers("GET", "/api/ui/fields"),
            ))
        self.assertEqual(response.status, 503)
        self.assertEqual(
            self.response_json(response),
            {"error": "NX302J 热点状态读取超时"},
        )
        self.assertEqual(
            runner.call_args.kwargs["timeout"],
            self.nx.FIELD_TIMEOUT_SECONDS,
        )
        app.control.hotspot_status.assert_not_called()
        app.control.set_hotspot.assert_not_called()
        app.control.configure_hotspot.assert_not_called()


if __name__ == "__main__":
    unittest.main()
