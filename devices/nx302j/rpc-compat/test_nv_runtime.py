#!/usr/bin/env python3
"""Offline runtime checks for the staged NX302J read-only e5-nv payload."""

from __future__ import annotations

import ast
import contextlib
import importlib.machinery
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from unittest import mock


sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
REPO = HERE.parents[3]
PAYLOAD = HERE / "payload/usr/libexec/rpcd/e5-nv"
UPSTREAM_PERSISTENCE = (
    E5_ROOT / "openwrt/luci-app-t551m/root/usr/lib/e5/nv_persistence.py"
)


def load_module(name: str, path: Path):
    loader = importlib.machinery.SourceFileLoader(name, str(path))
    spec = importlib.util.spec_from_loader(name, loader)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load " + str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


NV = load_module("nx302j_rpc_compat_e5_nv", PAYLOAD)


def upstream_methods() -> dict:
    tree = ast.parse(UPSTREAM_PERSISTENCE.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign):
            for target in node.targets:
                if isinstance(target, ast.Name) and target.id == "METHODS":
                    value = ast.literal_eval(node.value)
                    if isinstance(value, dict):
                        return value
    raise AssertionError("upstream METHODS assignment not found")


def make_root(parent: Path) -> Path:
    root = parent / "root"
    files = {
        "etc/e5/device-profile": b"nx302j\n",
        "etc/e5/modem-slot": b"b\n",
        "etc/e5-nv/last-sync.json": json.dumps(
            {
                "direction": "from-original",
                "time": 123,
                "ok": True,
                "reboot_required": True,
                "error": "nv_interrupted_recovered",
                "backup": "/etc/e5-nv/backups/SECRET_BACKUP_ID",
                "cause": "SECRET_CAUSE",
                "boot_id": "11111111-1111-1111-1111-111111111111",
            }
        ).encode(),
        "run/e5-nv/job.json": json.dumps(
            {
                "id": "a" * 24,
                "state": "running",
                "operation": "sync",
                "phase": "backup",
                "error": "nv_busy",
                "result": {"download": "/tmp/SECRET_DOWNLOAD.tar.gz"},
            }
        ).encode(),
        "proc/sys/kernel/random/boot_id": (
            b"22222222-2222-2222-2222-222222222222\n"
        ),
        "opt/e5/nv/nr_fixnv1_a": b"SECRET_IMEI_AND_CALIBRATION",
        "opt/e5/nv/nr_fixnv2_a": b"SECRET_REDUNDANT_NV",
        "opt/e5/nv/calinv": b"SECRET_CALINV",
        "opt/e5/nv/factory-sha256.json": b'{"secret":"SECRET_HASH"}',
        "etc/e5-nv/backups/20261025-123456-012345abcdef/record.json": (
            b'{"work":{"nr_fixnv1_a":"SECRET_BACKUP_HASH"}}'
        ),
        "dev/mmcblk0p1": b"SECRET_BLOCK_DEVICE",
        "sys/class/block/mmcblk0p1/uevent": b"PARTNAME=nr_fixnv1_a\n",
    }
    for name, data in files.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    return root


def call_cli(module, argv: list[str], payload: str, root: Path):
    stdout = io.StringIO()
    with contextlib.redirect_stdout(stdout):
        code = module.main(argv, stdin=io.StringIO(payload), root=root)
    return code, json.loads(stdout.getvalue())


class InterfaceTests(unittest.TestCase):
    def test_method_schema_matches_upstream_changxing60_source(self) -> None:
        self.assertEqual(NV.METHODS, upstream_methods())
        self.assertEqual(set(NV.ALLOWED_METHODS), {"status"})
        self.assertEqual(
            NV.DISABLED_METHODS,
            set(NV.METHODS).difference(NV.ALLOWED_METHODS),
        )

    def test_cli_list_is_exact_upstream_schema(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = NV.main(["e5-nv", "list"], stdin=io.StringIO(""))
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout.getvalue()), upstream_methods())


class SafeStatusTests(unittest.TestCase):
    def test_status_returns_sanitized_metadata_without_sensitive_fields(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            opened = []
            real_open = os.open

            def tracked_open(path, flags, *args, **kwargs):
                opened.append(Path(path))
                return real_open(path, flags, *args, **kwargs)

            with mock.patch.object(NV.os, "open", side_effect=tracked_open):
                result = NV.dispatch("status", {}, root)

            self.assertTrue(result["ok"])
            self.assertTrue(result["read_only"])
            self.assertTrue(result["initialized"])
            self.assertTrue(result["busy"])
            self.assertEqual(result["profile"], "nx302j")
            self.assertEqual(result["firmware_slot"], "b")
            self.assertFalse(result["validated"])
            self.assertFalse(result["work_validated"])
            self.assertFalse(result["original_validated"])
            self.assertFalse(result["can_import"])
            self.assertFalse(result["can_export"])
            self.assertEqual(result["reason"], "nv_read_only")
            self.assertEqual(result["import_reason"], "nv_read_only")
            self.assertEqual(result["export_reason"], "nv_read_only")
            self.assertNotIn("imei", result)
            self.assertNotIn("comparison", result)
            self.assertNotIn("backup_path", result)
            self.assertEqual(result["last_sync"]["direction"], "from-original")
            self.assertEqual(result["last_sync"]["time"], 123)
            self.assertFalse(result["last_sync"]["reboot_required"])
            self.assertEqual(
                result["last_sync"]["error"], "nv_interrupted_recovered"
            )
            self.assertEqual(
                result["job"],
                {
                    "id": "a" * 24,
                    "state": "running",
                    "operation": "sync",
                    "phase": "backup",
                    "error": "nv_busy",
                },
            )
            serialized = json.dumps(result)
            for forbidden in (
                "SECRET_BACKUP_ID",
                "SECRET_CAUSE",
                "SECRET_DOWNLOAD",
                "SECRET_IMEI",
                "SECRET_CALINV",
                "SECRET_HASH",
                "SECRET_BACKUP_HASH",
                "SECRET_BLOCK_DEVICE",
                "11111111-1111-1111-1111-111111111111",
            ):
                self.assertNotIn(forbidden, serialized)

            allowed_names = {
                "device-profile",
                "modem-slot",
                "android-firmware-slot",
                "last-sync.json",
                "job.json",
                "boot_id",
            }
            self.assertTrue(opened)
            self.assertTrue(
                all(path.name in allowed_names for path in opened),
                [str(path) for path in opened],
            )
            for path in opened:
                parts = path.parts
                self.assertNotIn("nv", parts)
                self.assertNotIn("backups", parts)
                self.assertNotIn("dev", parts)
                self.assertNotIn("block", parts)

    def test_status_does_not_require_optional_metadata(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder) / "root"
            marker = root / "etc/e5/device-profile"
            marker.parent.mkdir(parents=True)
            marker.write_text("nx302j\n", encoding="utf-8")
            result = NV.dispatch("status", {}, root)
            self.assertTrue(result["ok"])
            self.assertEqual(result["profile"], "nx302j")
            self.assertEqual(result["firmware_slot"], "")
            self.assertFalse(result["initialized"])
            self.assertEqual(result["last_sync"], {})
            self.assertEqual(result["job"], {})
            self.assertFalse(result["busy"])

    def test_status_refuses_symlinked_metadata_without_reading_target(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            base = Path(folder)
            root = make_root(base)
            outside = base / "outside.json"
            outside.write_text(
                json.dumps(
                    {
                        "direction": "from-original",
                        "backup": "SECRET_SYMLINK_TARGET",
                    }
                ),
                encoding="utf-8",
            )
            target = root / "etc/e5-nv/last-sync.json"
            target.unlink()
            try:
                target.symlink_to(outside)
            except OSError as error:
                self.skipTest("symlink creation unavailable: " + str(error))
            result = NV.dispatch("status", {}, root)
            self.assertTrue(result["ok"])
            self.assertEqual(result["last_sync"], {})
            self.assertEqual(result["reason"], "nv_unsafe_path")
            self.assertNotIn("SECRET_SYMLINK_TARGET", json.dumps(result))

    def test_disabled_methods_reject_before_any_filesystem_access(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            dangerous = {
                "preview": {"direction": "to-original"},
                "sync": {
                    "direction": "to-original",
                    "token": "x",
                    "confirmation": "yes",
                    "conflict_ack": True,
                },
                "backups": {},
                "delete_backup": {
                    "id": "20261025-123456-012345abcdef",
                    "confirmation": "yes",
                },
                "compress_backup": {
                    "id": "20261025-123456-012345abcdef",
                    "confirmation": "yes",
                },
                "manual_backup": {},
                "prepare_download": {
                    "id": "20261025-123456-012345abcdef",
                },
            }
            self.assertEqual(set(dangerous), set(NV.DISABLED_METHODS))
            with (
                mock.patch.object(
                    NV.os, "open", side_effect=AssertionError("open")
                ),
                mock.patch.object(
                    NV.os, "lstat", side_effect=AssertionError("lstat")
                ),
            ):
                for method, data in dangerous.items():
                    result = NV.dispatch(method, data, root)
                    self.assertEqual(
                        result,
                        {"ok": False, "error": "nv_read_only"},
                        method,
                    )

    def test_cli_call_errors_and_limits(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            code, result = call_cli(
                NV, ["e5-nv", "call", "status"], "{}", root
            )
            self.assertEqual(code, 0)
            self.assertTrue(result["ok"])
            code, result = call_cli(
                NV, ["e5-nv", "call", "sync"], "{}", root
            )
            self.assertEqual(code, 0)
            self.assertEqual(result["error"], "nv_read_only")
            code, result = call_cli(
                NV, ["e5-nv", "call", "unknown"], "{}", root
            )
            self.assertEqual(code, 0)
            self.assertEqual(result["error"], "nv_invalid_method")
            code, result = call_cli(
                NV, ["e5-nv", "call", "status"], "[]", root
            )
            self.assertEqual(code, 0)
            self.assertEqual(result["error"], "nv_invalid_request")
            code, result = call_cli(
                NV, ["e5-nv", "call", "status"], "{bad json", root
            )
            self.assertEqual(code, 0)
            self.assertEqual(result["error"], "nv_operation_failed")
            code, result = call_cli(
                NV, ["e5-nv", "call", "status"], "x" * 4097, root
            )
            self.assertEqual(code, 0)
            self.assertEqual(result["error"], "nv_invalid_request")

    def test_runtime_source_has_no_write_imports_or_protected_nv_paths(self) -> None:
        text = PAYLOAD.read_text(encoding="utf-8")
        for token in (
            "nv_persistence",
            "nv_writeback",
            "nv_backups",
            "nv_format",
            "nv_opaque",
            "/dev/",
            "/sys/class/block",
            "nr_fixnv",
            "nr_runtimenv",
            "nr_deltanv",
            "calinv",
        ):
            self.assertNotIn(token, text)
        for token in ("audio", "bluetooth", "bluez", "a2dp", "hfp"):
            self.assertNotIn(token, text.casefold())

    def test_standalone_script_uses_root_override_for_offline_tests(self) -> None:
        with tempfile.TemporaryDirectory() as folder:
            root = make_root(Path(folder))
            env = dict(os.environ, NX302J_NV_ROOT=str(root))
            result = subprocess.run(
                [sys.executable, "-B", str(PAYLOAD), "call", "status"],
                input="{}",
                text=True,
                encoding="utf-8",
                capture_output=True,
                env=env,
                timeout=15,
                check=False,
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            data = json.loads(result.stdout)
            self.assertEqual(data["profile"], "nx302j")
            self.assertTrue(data["read_only"])


if __name__ == "__main__":
    unittest.main()
