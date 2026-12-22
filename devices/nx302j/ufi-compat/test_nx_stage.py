from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import os
from pathlib import Path
import runpy
import shutil
import stat
import sys
import tempfile
import unittest
from unittest import mock


sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
E5_ROOT = HERE.parents[2]
STAGE_PATH = NX_ROOT / "stage.py"
HOTSPOT_STAGE_PATH = NX_ROOT / "hotspot-compat/stage.py"
HOTSPOT_UFI_STAGE_PATH = NX_ROOT / "hotspot-compat/stage_ufi.py"
UPSTREAM_ROOT = E5_ROOT / "openwrt/luci-app-t551m/root"
COMMON_API_SOURCE = E5_ROOT / "devices/common/infoscreen/base/api.uc"

TEST_PASSPHRASE = "FixtureOnly-NxStage9x!"
TEST_TOKEN_HASH = hashlib.sha256(TEST_PASSPHRASE.encode("utf-8")).hexdigest()


def load_stage():
    name = "nx302j_main_stage_for_tests"
    spec = importlib.util.spec_from_file_location(name, STAGE_PATH)
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


stage = load_stage()


def put(root: Path, relative: str, data: bytes) -> Path:
    target = root / relative
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(data)
    return target


def make_root(parent: Path) -> Path:
    root = parent / "root"
    put(root, "etc/e5/device-profile", b"nx302j\n")
    put(
        root,
        "usr/share/e5-infoscreen/api.uc",
        COMMON_API_SOURCE.read_bytes(),
    )
    put(
        root,
        "usr/share/ucode/e5/dash.uc",
        (UPSTREAM_ROOT / "usr/share/ucode/e5/dash.uc").read_bytes(),
    )
    return root


def snapshot(root: Path) -> dict[str, tuple[object, ...]]:
    state: dict[str, tuple[object, ...]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != "nt" else None
            state[relative] = ("dir", mode)
        elif path.is_file():
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != "nt" else None
            state[relative] = ("file", path.read_bytes(), mode)
        else:
            state[relative] = ("other",)
    return state


@contextlib.contextmanager
def without_token_env():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop("UFI_TOOLS_TOKEN_SHA256", None)
        yield


class NxStageUfiTests(unittest.TestCase):
    def test_main_stage_runs_ufi_after_usb_and_before_audio(self):
        calls = []

        def fake_run_path(path, *args, **kwargs):
            resolved = Path(path).resolve()
            if resolved == (NX_ROOT.parent / "m8/stage.py").resolve():
                return {"stage": lambda target, *, profile="m8": None}
            if resolved == (NX_ROOT.parent / "common/stage-ufs.py").resolve():
                return {"stage": lambda target: None}
            if resolved in (
                (NX_ROOT.parent / "wifi-common.py").resolve(),
                (NX_ROOT.parent / "battery-guard.py").resolve(),
            ):
                return {"stage": lambda target: None}
            if resolved == (NX_ROOT.parent / "e5" / "stage.py").resolve():
                return {
                    "copy": lambda root, source, target, mode=0o644: None,
                    "link": lambda root, name, target: None,
                }
            if resolved == (NX_ROOT.parent / "common" / "infoscreen" / "stage.py").resolve():
                return {"sources": lambda: {}}
            if resolved == (NX_ROOT / "audio-stage.py").resolve():
                calls.append("audio")
                return {"stage_audio": lambda target: None}
            raise AssertionError("unexpected runpy path: " + str(path))

        replacements = {
            "stage_modem_node_perms": lambda target: False,
            "stage_identity": lambda target: calls.append("identity"),
            "stage_upstream_services": lambda target: {},
            "stage_battery_history": lambda target: None,
            "stage_screen": lambda target: None,
            "stage_luci_screen": lambda target: {},
            "stage_screen_controls": lambda target: {},
            "stage_screen_recovery": lambda target: {},
            "stage_touch": lambda target: None,
            "stage_aurora": lambda target: {"root": str(target)},
            "stage_boot_compat": lambda target: {},
            "stage_boot_ready": lambda target: {},
            "stage_nv_compat": lambda target: {},
            "stage_charge_rpc": lambda target: {},
            "stage_charge_boot_gate": lambda target: {},
            "_stage_ufi_overlay": lambda target: calls.append("ufi") or {
                "status": "hotspot_only",
            },
            "stage_release_align": lambda target: {},
        }

        with tempfile.TemporaryDirectory() as directory:
            (Path(directory) / "etc/e5").mkdir(parents=True)
            with mock.patch.multiple(stage, **replacements), mock.patch.object(
                stage.runpy,
                "run_path",
                side_effect=fake_run_path,
            ):
                report = stage.stage(Path(directory), audio=True)

        self.assertEqual(report["ufi_overlay"]["status"], "hotspot_only")
        self.assertLess(calls.index("ufi"), calls.index("audio"))

    def test_default_build_without_runtime_source_stays_hotspot_only(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            missing_runtime = {
                "SOURCE_OVERLAY": base / "missing-overlay",
                "PACKAGE_TREE": "usr/lib/ufi-tools/ufitools",
            }
            with mock.patch.object(
                stage,
                "_load_ufi_runtime_stage",
                return_value=missing_runtime,
            ):
                report = stage._stage_ufi_overlay(root)

            self.assertEqual(report["status"], "hotspot_only")
            self.assertEqual(
                report["reason"],
                "UFI-TOOLS runtime source not present",
            )
            self.assertTrue(
                (root / report["hotspot"]["files"][0]).is_file(),
            )
            self.assertFalse((root / "usr/bin/ufi-tools").exists())
            self.assertFalse(
                (root / "usr/lib/ufi-tools/ufitools/api/nx_hotspot.py").exists(),
            )

    def test_incomplete_runtime_manifest_fails_without_root_changes(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            overlay = base / "overlay"
            package = overlay / "usr/lib/ufi-tools/ufitools"
            package.mkdir(parents=True)
            runtime = {
                "SOURCE_OVERLAY": overlay,
                "PACKAGE_TREE": "usr/lib/ufi-tools/ufitools",
                "_load_sources": mock.Mock(
                    side_effect=ValueError("missing source file: app.py"),
                ),
            }
            before = snapshot(root)
            with mock.patch.object(
                stage,
                "_load_ufi_runtime_stage",
                return_value=runtime,
            ):
                with self.assertRaisesRegex(ValueError, "missing source file"):
                    stage._stage_ufi_overlay(root)
            self.assertEqual(snapshot(root), before)

    def test_unknown_existing_package_baseline_fails_without_changes(self):
        runtime = stage._load_ufi_runtime_stage()
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            package = (
                E5_ROOT
                / "rootfs/overlay/usr/lib/ufi-tools/ufitools"
            )
            shutil.copytree(
                package,
                root / "usr/lib/ufi-tools/ufitools",
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )
            auth = root / "usr/lib/ufi-tools/ufitools/auth.py"
            auth.write_bytes(auth.read_bytes() + b"\n# unknown baseline\n")
            before = snapshot(root)
            with mock.patch.dict(
                os.environ,
                {runtime["TOKEN_ENV"]: TEST_TOKEN_HASH},
                clear=False,
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    "unknown .*auth.py source sha256",
                ):
                    stage._stage_ufi_overlay(root)
            self.assertEqual(snapshot(root), before)

    def test_missing_authentication_falls_back_without_ufi_runtime(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            with without_token_env():
                report = stage._stage_ufi_overlay(root)
            self.assertEqual(report["status"], "hotspot_only")
            self.assertEqual(
                report["reason"],
                "UFI-TOOLS package not present",
            )
            self.assertTrue((root / "usr/libexec/unisoc-modem/hotspot.uc").is_file())
            self.assertTrue((root / "usr/libexec/nx302j/hotspot-uci.uc").is_file())
            self.assertFalse((root / "usr/bin/ufi-tools").exists())
            self.assertEqual(
                list(root.rglob("*.ufi-runtime.tmp")),
                [],
            )

    def test_runtime_entry_requires_auth_and_retires_legacy_ucode_plugin(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            put(root, "etc/config/ufi_tools", b"legacy\n")
            put(root, "usr/libexec/ufi-tools/daemon.uc", b"legacy\n")
            put(root, "usr/share/ucode/ufi_tools/router.uc", b"legacy\n")
            put(root, "usr/bin/ufi-vroot", b"legacy\n")
            with without_token_env():
                with self.assertRaisesRegex(ValueError, "not authenticated"):
                    stage.stage_ufi_runtime(root)
            self.assertFalse((root / "etc/config/ufi_tools").exists())
            self.assertFalse((root / "usr/libexec/ufi-tools").exists())
            self.assertFalse((root / "usr/share/ucode/ufi_tools").exists())
            self.assertFalse((root / "usr/bin/ufi-vroot").exists())
            with mock.patch.dict(
                os.environ,
                {stage._load_ufi_runtime_stage()["TOKEN_ENV"]: TEST_TOKEN_HASH},
                clear=False,
            ):
                report = stage.stage_ufi_runtime(root)
            self.assertEqual(report["status"], "integrated")
            self.assertTrue((root / "etc/init.d/ufi-tools").is_file())
            self.assertTrue((root / "etc/ufi-tools/config.json").is_file())
            if os.name != "nt":
                self.assertEqual(
                    os.readlink(root / "etc/rc.d/S95ufi-tools"),
                    "../init.d/ufi-tools",
                )

    def test_weak_authentication_fails_without_root_changes(self):
        runtime = stage._load_ufi_runtime_stage()
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = snapshot(root)
            with mock.patch.dict(
                os.environ,
                {runtime["TOKEN_ENV"]: runtime["DEFAULT_WEAK_TOKEN_SHA256"]},
                clear=False,
            ):
                with self.assertRaisesRegex(ValueError, "weak"):
                    stage._stage_ufi_overlay(root)
            self.assertEqual(snapshot(root), before)

    def test_runtime_hotspot_and_route_overlays_run_in_order(self):
        runtime = stage._load_ufi_runtime_stage()
        hotspot = runpy.run_path(str(HOTSPOT_STAGE_PATH))
        ufi = stage._load_ufi_stage()
        calls = []

        runtime_wrapped = dict(runtime)
        hotspot_wrapped = dict(hotspot)
        ufi_wrapped = dict(ufi)
        real_runtime_stage = runtime["stage"]
        real_hotspot_stage = hotspot["stage"]
        real_ufi_stage = ufi["stage"]

        def runtime_stage(root, **kwargs):
            calls.append("runtime")
            return real_runtime_stage(root, **kwargs)

        def hotspot_stage(root):
            calls.append("hotspot")
            return real_hotspot_stage(root)

        def ufi_stage(root):
            calls.append("ufi")
            return real_ufi_stage(root)

        runtime_wrapped["stage"] = runtime_stage
        hotspot_wrapped["stage"] = hotspot_stage
        ufi_wrapped["stage"] = ufi_stage

        def load_path(path, *args, **kwargs):
            resolved = Path(path).resolve()
            if resolved == HOTSPOT_STAGE_PATH.resolve():
                return hotspot_wrapped
            if resolved == HOTSPOT_UFI_STAGE_PATH.resolve():
                return ufi_wrapped
            raise AssertionError("unexpected runpy path: " + str(path))

        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            with mock.patch.dict(
                os.environ,
                {runtime["TOKEN_ENV"]: TEST_TOKEN_HASH},
                clear=False,
            ), mock.patch.object(
                stage,
                "_load_ufi_runtime_stage",
                return_value=runtime_wrapped,
            ), mock.patch.object(
                stage.runpy,
                "run_path",
                side_effect=load_path,
            ):
                report = stage._stage_ufi_overlay(root)

        self.assertEqual(calls, ["runtime", "hotspot", "ufi"])
        self.assertEqual(report["status"], "integrated")
        self.assertEqual(len(report["runtime"]["files"]), 59)
        self.assertEqual(
            set(report["runtime"]["files"]),
            set(runtime["_static_outputs"](runtime["_load_sources"]()))
            | {runtime["TARGET_CONFIG"]},
        )

    def test_integrated_stage_is_idempotent_and_keeps_target_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            with mock.patch.dict(
                os.environ,
                {stage._load_ufi_runtime_stage()["TOKEN_ENV"]: TEST_TOKEN_HASH},
                clear=False,
            ):
                first = stage._stage_ufi_overlay(root)

            self.assertEqual(first["status"], "integrated")
            self.assertEqual(
                set(first["changed"]),
                {
                    "usr/libexec/nx302j/ufi-hotspot.uc",
                    "usr/lib/ufi-tools/ufitools/api/nx_ufi.py",
                    "usr/libexec/nx302j/ufi-device.uc",
                    "usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py",
                    "usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py",
                    "usr/lib/ufi-tools/ufitools/api/nx_ufi_kano_routes.py",
                    "usr/lib/ufi-tools/ufitools/api/ui_compat.py",
                },
            )
            self.assertIn(
                "NX302J_UFI_COMPAT_V1",
                (root / "usr/lib/ufi-tools/ufitools/api/ui_compat.py").read_text(
                    encoding="utf-8"
                ),
            )
            self.assertFalse(
                (root / "usr/lib/ufi-tools/ufitools/api/nx_hotspot.py").exists()
            )
            self.assertIn(
                "NX302J_UFI_DEVICE_ROUTES_V1",
                (root / "usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py").read_text(
                    encoding="utf-8"
                ),
            )
            config_path = root / "etc/ufi-tools/config.json"
            config = config_path.read_bytes()
            with without_token_env():
                before = snapshot(root)
                second = stage._stage_ufi_overlay(root)

            self.assertEqual(second["transaction_changed"], ())
            self.assertEqual(second["runtime"]["changed"], ())
            self.assertEqual(second["hotspot"]["changed"], ())
            self.assertEqual(second["changed"], ())
            self.assertEqual(snapshot(root), before)
            self.assertEqual(config_path.read_bytes(), config)

    def test_final_transaction_failure_removes_files_and_directories(self):
        runtime = stage._load_ufi_runtime_stage()
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = snapshot(root)
            real_replace = os.replace
            real_root = root.resolve()
            calls = {"count": 0}
            original_replace_file = runtime["_write_outputs"].__globals__[
                "_replace_file"
            ]

            def fail_fourth_target_replace(source, destination):
                target = Path(destination).resolve()
                if target == real_root or real_root in target.parents:
                    calls["count"] += 1
                    if calls["count"] == 4:
                        raise OSError("injected staging commit failure")
                if os.name == "nt":
                    return original_replace_file(source, destination)
                return real_replace(source, destination)

            with mock.patch.dict(
                os.environ,
                {runtime["TOKEN_ENV"]: TEST_TOKEN_HASH},
                clear=False,
            ):
                runtime["_write_outputs"].__globals__["_replace_file"] = (
                    fail_fourth_target_replace
                )
                with mock.patch.dict(
                    stage._load_ufi_runtime_stage.__globals__,
                    {"_load_ufi_runtime_stage": lambda: runtime},
                ):
                    with self.assertRaisesRegex(
                        OSError,
                        "injected staging commit failure",
                    ):
                        stage._stage_ufi_overlay(root)

            self.assertEqual(snapshot(root), before)
            self.assertEqual(list(root.rglob("*.ufi-runtime.tmp")), [])


if __name__ == "__main__":
    unittest.main()
