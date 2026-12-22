#!/usr/bin/env python3
"""Offline tests for the NX302J screen recovery generator."""

from __future__ import annotations

import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "generate.py"
RUNTIME_SOURCE = HERE / "screen_recovery.py"
INIT_SOURCE = HERE / "nx-screen-recovery.init"
RUNTIME_TARGET = "usr/libexec/nx302j/screen-recovery"
INIT_TARGET = "etc/init.d/nx-screen-recovery"
AUTOSTART_LINK = "etc/rc.d/S99nx-screen-recovery"
AUTOSTART_TARGET = "../init.d/nx-screen-recovery"
UPSTREAM_AUTOSTART_LINK = "etc/rc.d/S95e5-infoscreen"
UPSTREAM_AUTOSTART_TARGET = "../init.d/e5-infoscreen"


def load_module():
    return runpy.run_path(str(MODULE_PATH))


def write_text(path: Path, text: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8", newline="\n")


def snapshot(root: Path) -> dict[str, tuple[str, bytes]]:
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path).encode("utf-8"))
        elif path.is_file():
            result[relative] = ("file", path.read_bytes())
        elif path.is_dir():
            result[relative] = ("dir", b"")
    return result


class GeneratorTests(unittest.TestCase):
    def test_stage_empty_writes_payload_with_upstream_and_recovery_entries(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "payload"
            changed = module["stage_empty"](root)

            self.assertEqual(
                changed,
                (
                    RUNTIME_TARGET,
                    INIT_TARGET,
                    UPSTREAM_AUTOSTART_LINK,
                    AUTOSTART_LINK,
                ),
            )
            self.assertEqual(
                sorted(
                    path.relative_to(root).as_posix()
                    for path in root.rglob("*")
                    if path.is_file() and not path.is_symlink()
                ),
                sorted((RUNTIME_TARGET, INIT_TARGET)),
            )
            link = root / AUTOSTART_LINK
            self.assertTrue(link.is_symlink())
            self.assertEqual(
                os.readlink(link).replace("\\", "/"),
                AUTOSTART_TARGET,
            )
            upstream = root / UPSTREAM_AUTOSTART_LINK
            self.assertTrue(upstream.is_symlink())
            self.assertEqual(
                os.readlink(upstream).replace("\\", "/"),
                UPSTREAM_AUTOSTART_TARGET,
            )
            self.assertEqual(
                (root / RUNTIME_TARGET).read_bytes(),
                RUNTIME_SOURCE.read_bytes().replace(b"\r\n", b"\n"),
            )
            self.assertEqual(
                (root / INIT_TARGET).read_bytes(),
                INIT_SOURCE.read_bytes().replace(b"\r\n", b"\n"),
            )
            self.assertEqual(module["stage_empty"](root), ())

    def test_stage_existing_root_preserves_unowned_files(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            write_text(root / "etc/config/keep", "config keep 'yes'\n")
            write_text(root / "usr/libexec/e5-infoscreen/session", "keep\n")
            before = snapshot(root)

            changed = module["stage"](root)

            self.assertEqual(
                changed,
                (
                    RUNTIME_TARGET,
                    INIT_TARGET,
                    UPSTREAM_AUTOSTART_LINK,
                    AUTOSTART_LINK,
                ),
            )
            after = snapshot(root)
            added = set(after) - set(before)
            self.assertEqual(
                {name for name in added if after[name][0] == "file"},
                {RUNTIME_TARGET, INIT_TARGET},
            )
            self.assertEqual(
                os.readlink(root / AUTOSTART_LINK).replace("\\", "/"),
                AUTOSTART_TARGET,
            )
            for name, value in before.items():
                self.assertEqual(after[name], value, name)
            self.assertEqual(module["check"](root), ())
            self.assertEqual(module["stage"](root), ())

    def test_check_is_read_only_and_reports_pending_files(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            before = snapshot(root)

            self.assertEqual(
                module["check"](root),
                (
                    RUNTIME_TARGET,
                    INIT_TARGET,
                    UPSTREAM_AUTOSTART_LINK,
                    AUTOSTART_LINK,
                ),
            )
            self.assertEqual(snapshot(root), before)

            module["stage"](root)
            (root / RUNTIME_TARGET).write_text("stale\n", encoding="utf-8")
            self.assertEqual(module["check"](root), (RUNTIME_TARGET,))
            (root / AUTOSTART_LINK).unlink()
            self.assertEqual(
                module["check"](root),
                (RUNTIME_TARGET, AUTOSTART_LINK),
            )
            self.assertEqual(
                module["stage"](root),
                (RUNTIME_TARGET, AUTOSTART_LINK),
            )

    def test_competing_graphics_autostart_links_are_rejected(self):
        module = load_module()
        for link_name in (
            "S12nx-e5",
            "S50e5-infoscreen",
            "S99nx-session",
            "S99nx-display",
            "S98nx-screen-recovery",
        ):
            with self.subTest(link_name=link_name):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary) / "root"
                    write_text(root / "etc/e5/device-profile", "nx302j\n")
                    write_text(
                        root / ("etc/init.d/" + link_name[3:]),
                        "#!/bin/sh\n",
                    )
                    rc_dir = root / "etc/rc.d"
                    rc_dir.mkdir(parents=True, exist_ok=True)
                    os.symlink(
                        "../init.d/" + link_name[3:],
                        rc_dir / link_name,
                    )
                    before = snapshot(root)
                    with self.assertRaisesRegex(
                        module["GenerationError"],
                        "autostart link",
                    ):
                        module["stage"](root)
                    self.assertEqual(snapshot(root), before)
                    self.assertFalse((root / AUTOSTART_LINK).exists())

    def test_existing_upstream_infoscreen_link_is_preserved(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            write_text(root / "etc/init.d/e5-infoscreen", "#!/bin/sh\n")
            rc_dir = root / "etc/rc.d"
            rc_dir.mkdir(parents=True, exist_ok=True)
            os.symlink(
                UPSTREAM_AUTOSTART_TARGET,
                rc_dir / "S95e5-infoscreen",
            )
            changed = module["stage"](root)
            self.assertNotIn(UPSTREAM_AUTOSTART_LINK, changed)
            self.assertIn(AUTOSTART_LINK, changed)
            self.assertEqual(
                os.readlink(rc_dir / "S95e5-infoscreen").replace("\\", "/"),
                UPSTREAM_AUTOSTART_TARGET,
            )

    def test_stop_only_k_link_is_preserved(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            write_text(root / "etc/init.d/nx-e5", "#!/bin/sh\n")
            rc_dir = root / "etc/rc.d"
            rc_dir.mkdir(parents=True, exist_ok=True)
            stop_link = rc_dir / "K09nx-e5"
            os.symlink("../init.d/nx-e5", stop_link)

            self.assertIn(AUTOSTART_LINK, module["stage"](root))
            self.assertTrue(stop_link.is_symlink())
            self.assertEqual(
                os.readlink(stop_link).replace("\\", "/"),
                "../init.d/nx-e5",
            )

    def test_wrong_or_regular_autostart_target_is_rejected(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            rc_dir = root / "etc/rc.d"
            rc_dir.mkdir(parents=True, exist_ok=True)
            os.symlink("../init.d/nx-e5", rc_dir / "S99nx-screen-recovery")
            before = snapshot(root)
            with self.assertRaisesRegex(
                module["GenerationError"],
                "autostart target",
            ):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

            (rc_dir / "S99nx-screen-recovery").unlink()
            write_text(rc_dir / "S99nx-screen-recovery", "regular\n")
            before = snapshot(root)
            with self.assertRaisesRegex(
                module["GenerationError"],
                "not a symlink",
            ):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

    def test_wrong_or_missing_profile_is_rejected_before_write(self):
        module = load_module()
        for profile, message in (
            (None, "profile"),
            ("changxing60\n", "another board"),
            ("", "another board"),
        ):
            with self.subTest(profile=profile):
                with tempfile.TemporaryDirectory() as temporary:
                    root = Path(temporary) / "root"
                    root.mkdir()
                    if profile is not None:
                        write_text(root / "etc/e5/device-profile", profile)
                    before = snapshot(root)
                    with self.assertRaisesRegex(
                        module["GenerationError"], message
                    ):
                        module["stage"](root)
                    self.assertEqual(snapshot(root), before)

    def test_cli_check_exit_codes_and_no_write(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            self.assertEqual(module["main"](["--check", str(root)]), 2)
            self.assertFalse((root / RUNTIME_TARGET).exists())
            self.assertEqual(module["main"](["--root", str(root)]), 0)
            self.assertEqual(module["main"](["--check", str(root)]), 0)

    def test_generated_init_has_no_respawn_or_reboot_or_network_control(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "payload"
            module["stage_empty"](root)
            init = (root / INIT_TARGET).read_text(encoding="utf-8")
            self.assertIn("START=99", init)
            self.assertIn("USE_PROCD=1", init)
            self.assertIn("/usr/libexec/nx302j/screen-recovery", init)
            self.assertIn('= "nx302j"', init)
            for forbidden in (
                "respawn",
                "reboot",
                "poweroff",
                "shutdown",
                "dropbear",
                "usb0",
                "/etc/init.d/nx-e5",
            ):
                self.assertNotIn(forbidden, init)

    def test_generated_runtime_forbids_shell_execution(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "payload"
            module["stage_empty"](root)
            source = (root / RUNTIME_TARGET).read_text(encoding="utf-8")
            self.assertNotIn("shell=True", source)
            self.assertIn("shell=False", source)
            self.assertIn("FORBIDDEN_REBOOT_COMMANDS", source)
            self.assertIn("_drm-query", source)

    def test_symlink_target_is_rejected(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            write_text(root / "etc/e5/device-profile", "nx302j\n")
            target = root / "usr/libexec/nx302j/screen-recovery"
            target.parent.mkdir(parents=True)
            try:
                target.symlink_to(root / "elsewhere")
            except OSError:
                self.skipTest("symlinks unavailable in this test environment")
            with self.assertRaisesRegex(module["GenerationError"], "symlink"):
                module["stage"](root)
            self.assertTrue(target.is_symlink())

    def test_executable_mode_drift_is_reported_and_repaired(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "payload"
            module["stage_empty"](root)
            write_text(root / "etc/e5/device-profile", "nx302j\n")

            with mock.patch.dict(
                     module["check"].__globals__, {"TRACK_POSIX_MODES": True}
                 ), \
                 mock.patch.object(
                     module["stat"], "S_IMODE", side_effect=[0o755, 0o644]
                 ):
                self.assertEqual(module["check"](root), (INIT_TARGET,))
            with mock.patch.dict(
                     module["stage_empty"].__globals__,
                     {"TRACK_POSIX_MODES": True},
                 ), \
                 mock.patch.object(
                     module["stat"], "S_IMODE", side_effect=[0o755, 0o644]
                 ):
                self.assertEqual(module["stage_empty"](root), (INIT_TARGET,))


if __name__ == "__main__":
    unittest.main()
