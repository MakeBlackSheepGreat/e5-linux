"""Offline regression checks for the NX302J MU300-to-E5 runtime migration."""

from __future__ import annotations

import importlib.util
import os
from pathlib import Path
import runpy
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
PROJECT = HERE.parents[2]
TOOLS = PROJECT / "tools" / "nx-display"


def _load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load " + str(path))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


FIXTURE = _load_module(
    "nx302j_runtime_fixture", HERE / "test_stage_runtime.py"
)
stage_runtime = FIXTURE.stage_runtime


class LegacyRuntimeStagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)

    def root(self, name):
        return FIXTURE.make_nx302j_root(self.base / name)

    @unittest.skipUnless(FIXTURE.SYMLINKS_SUPPORTED, "requires symlinks")
    def test_stage_removes_legacy_services_binaries_and_sms_tree(self):
        root = self.root("legacy")
        service_paths = [
            "etc/init.d/mu300-cpu-driver",
            "etc/init.d/mu300-vendor",
            "etc/init.d/mu300-accounts",
            "etc/init.d/mu300-hw",
            "etc/init.d/mu300-wifi-client",
            "etc/init.d/mu300-modem-log",
            "etc/init.d/mu300-service-cpus",
            "etc/init.d/mu300-sysd",
            "etc/init.d/mu300-user-packages",
        ]
        for relative in service_paths:
            FIXTURE.put(root, relative, b"legacy service\n", 0o755)
        for relative in stage_runtime.LEGACY_MU300_BINARIES:
            FIXTURE.put(root, relative, b"legacy binary\n", 0o755)
        FIXTURE.put(
            root, "etc/mu300/sms/msg/000001", b"legacy sms\n", 0o600
        )
        FIXTURE.put(
            root,
            "etc/mu300/sms/sim1/msg/000002",
            b"legacy sms sim2\n",
            0o600,
        )
        FIXTURE.put(root, "etc/mu300/hotspot.conf", b"keep hotspot\n", 0o644)
        FIXTURE.put(root, "etc/init.d/mu300-smsd", b"keep unknown\n", 0o755)

        rc_dir = root / "etc/rc.d"
        rc_dir.mkdir(parents=True, exist_ok=True)
        for name, target in (
            ("S09mu300-vendor", "../init.d/mu300-vendor"),
            ("S12mu300-hw", "../init.d/mu300-hw"),
            ("S08mu300-cpu-driver", "../init.d/mu300-cpu-driver"),
            ("S92mu300-modem-log", "../init.d/mu300-modem-log"),
            ("S95mu300-sysd", "../init.d/mu300-sysd"),
            ("S99mu300-user-packages", "../init.d/mu300-user-packages"),
            ("S95mu300-smsd", "../init.d/mu300-smsd"),
        ):
            os.symlink(target, rc_dir / name)

        archive = FIXTURE.write_archive(
            self.base / "legacy-runtime.tgz",
            [("opt/nx-e5/upstream/new.txt", b"new\n", 0o644)],
        )
        first = stage_runtime.stage(root, archive)

        for relative in service_paths + list(stage_runtime.LEGACY_MU300_BINARIES):
            self.assertFalse(os.path.lexists(root / relative), relative)
        self.assertFalse((root / "etc/mu300/sms").exists())
        self.assertTrue((root / "etc/init.d/mu300-smsd").is_file())
        self.assertTrue((root / "etc/rc.d/S95mu300-smsd").is_symlink())
        self.assertTrue((root / "etc/mu300/hotspot.conf").is_file())
        self.assertIn("etc/mu300/sms", first["legacy_dirs_removed"])
        self.assertIn(
            "etc/init.d/mu300-vendor", first["legacy_files_removed"]
        )
        stage_runtime.verify(root, archive)

        second = stage_runtime.stage(root, archive)
        self.assertEqual(second["legacy_files_removed"], [])
        self.assertEqual(second["legacy_dirs_removed"], [])
        self.assertEqual(second["written"], [])

    def test_legacy_archive_payloads_do_not_overwrite_upstream_backend(self):
        root = self.root("retired-archive")
        FIXTURE.put(
            root,
            "usr/libexec/unisoc-modem/sml-voltage-check",
            b"#!/bin/sh\nexit 0\n",
            0o755,
        )
        upstream_control = (
            b"#!/usr/bin/python3\n"
            b"class Control:\n"
            b"    def boot(self):\n"
            b"        return {}\n"
        )
        FIXTURE.put(
            root,
            "usr/libexec/unisoc-modem/cpu-control",
            upstream_control,
            0o755,
        )
        archive = FIXTURE.write_archive(
            self.base / "retired-archive.tgz",
            [
                (
                    "opt/mu300/bin/sml-voltage-check",
                    b"#!/bin/sh\n# legacy duplicate\nexit 0\n",
                    0o755,
                ),
                (
                    "usr/libexec/unisoc-modem/cpu-control",
                    b"#!/usr/bin/ucode\n// legacy nx-cpu-reader\nexit 0\n",
                    0o755,
                ),
                ("opt/nx-e5/upstream/new.txt", b"new\n", 0o644),
            ],
        )

        result = stage_runtime.stage(root, archive)

        self.assertFalse((root / "opt/mu300/bin/sml-voltage-check").exists())
        self.assertEqual(
            (root / "usr/libexec/unisoc-modem/cpu-control").read_bytes(),
            upstream_control,
        )
        self.assertNotIn(
            "usr/libexec/unisoc-modem/cpu-control", result["written"]
        )
        self.assertNotIn(
            "opt/mu300/bin/sml-voltage-check", result["written"]
        )
        stage_runtime.verify(root, archive)

    def test_owned_scripts_use_e5_profile_and_upstream_cpu_controller(self):
        launch = (TOOLS / "nx-launch-session").read_text(encoding="utf-8")
        keys = (TOOLS / "nx-keys.init").read_text(encoding="utf-8")
        voltage = (TOOLS / "nx-voltage.uc").read_text(encoding="utf-8")
        status = (TOOLS / "nxstatus.py").read_text(encoding="utf-8")
        for text in (launch, keys, voltage):
            self.assertNotIn("/run/mu300/device", text)
            self.assertIn("/etc/e5/device-profile", text)
        self.assertNotIn("S08mu300-cpu-driver", voltage)
        self.assertNotIn("S99nx-voltage", voltage)
        self.assertNotIn("cpu-voltage", voltage)
        self.assertIn("/usr/libexec/unisoc-modem/cpu-control", voltage)
        self.assertNotIn("mu300-sysd", status)
        self.assertNotIn("mu300-modemd", status)

    def test_native_ui_builder_no_longer_packages_legacy_cpu_assets(self):
        sys.path.insert(0, str(TOOLS))
        try:
            files = runpy.run_path(
                str(TOOLS / "build_native_ui.py")
            )["assets"]()
        finally:
            sys.path.remove(str(TOOLS))
        self.assertNotIn("opt/mu300/bin/sml-voltage-check", files)
        self.assertNotIn("usr/libexec/unisoc-modem/cpu-control", files)
        self.assertNotIn("etc/init.d/nx-voltage", files)
        self.assertIn("opt/nx-e5/nx-voltage.uc", files)


if __name__ == "__main__":
    unittest.main()
