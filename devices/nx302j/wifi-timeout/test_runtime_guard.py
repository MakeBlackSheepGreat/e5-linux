"""Offline tests for the NX302J PHY-add hotplug stabilization tool."""

from __future__ import annotations

import ast
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import nx_offline
import runtime_guard as guard


DISABLED_TEMPLATE = (
    b"config wifi-device 'radio0'\n"
    b"\toption type 'mac80211'\n"
    b"\toption path 'platform/sprd-marlin3/sprd-marlin3:wlan'\n"
    b"\toption disabled '1'\n"
)
STANDALONE_MARKER = b"# NX302J standalone AP owns phy0\n"
CUSTOM_WIRELESS = (
    b"config wifi-device 'radio0'\n"
    b"\toption channel '36'\n"
    b"\toption htmode 'VHT80'\n"
)


class RuntimeGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory()
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = self.base / "root"
        (self.root / "etc/e5").mkdir(parents=True)
        (self.root / "etc/config").mkdir()
        (self.root / "etc/hotplug.d/ieee80211").mkdir(parents=True)
        (self.root / "etc/e5/device-profile").write_bytes(guard.PROFILE)
        (self.root / "etc/config/wireless").write_bytes(DISABLED_TEMPLATE)
        (self.root / "etc/board.json").write_bytes(b"{}\n")
        hotplug = self.root / guard.HOTPLUG_RELATIVE
        hotplug.write_bytes(guard.UPSTREAM_HOTPLUG)
        hotplug.chmod(0o755)
        self.wireless = self.root / "etc/config/wireless"

    def test_pinned_constants_match_historical_files(self) -> None:
        self.assertEqual(len(DISABLED_TEMPLATE), 128)
        self.assertEqual(
            nx_offline.sha256(DISABLED_TEMPLATE), guard.DISABLED_TEMPLATE_SHA256
        )
        self.assertEqual(len(STANDALONE_MARKER), 33)
        self.assertEqual(
            nx_offline.sha256(STANDALONE_MARKER), guard.STANDALONE_MARKER_SHA256
        )
        self.assertEqual(len(guard.UPSTREAM_HOTPLUG), 121)
        self.assertEqual(
            nx_offline.sha256(guard.UPSTREAM_HOTPLUG), guard.UPSTREAM_SHA256
        )

    def test_ready_apply_only_changes_hotplug_and_state(self) -> None:
        report = guard.check(self.root)
        self.assertEqual(report["status"], "ready")
        wireless_before = self.wireless.read_bytes()
        profile_before = (self.root / "etc/e5/device-profile").read_bytes()
        board_before = (self.root / "etc/board.json").read_bytes()
        self.assertEqual(guard.apply(self.root), "applied")
        self.assertEqual(self.wireless.read_bytes(), wireless_before)
        self.assertEqual(
            (self.root / "etc/e5/device-profile").read_bytes(), profile_before
        )
        self.assertEqual((self.root / "etc/board.json").read_bytes(), board_before)
        hotplug = self.root / guard.HOTPLUG_RELATIVE
        self.assertEqual(hotplug.read_bytes(), guard.GUARDED_HOTPLUG)
        state = self.root / "etc/nx302j-wifi-timeout"
        self.assertEqual((state / guard.BACKUP_NAME).read_bytes(), guard.UPSTREAM_HOTPLUG)
        manifest = nx_offline.read_regular(state / "manifest.json")
        self.assertIn(b'"wireless_touched": false', manifest)
        self.assertEqual(guard.check(self.root)["status"], "applied")
        self.assertEqual(guard.apply(self.root), "already-applied")

    def test_rollback_restores_upstream_and_preserves_changed_user_config(self) -> None:
        guard.apply(self.root)
        self.wireless.write_bytes(CUSTOM_WIRELESS)
        self.assertEqual(guard.rollback(self.root), "rolled-back")
        self.assertEqual(
            (self.root / guard.HOTPLUG_RELATIVE).read_bytes(), guard.UPSTREAM_HOTPLUG
        )
        self.assertEqual(self.wireless.read_bytes(), CUSTOM_WIRELESS)
        self.assertFalse((self.root / "etc/nx302j-wifi-timeout").exists())

    def test_rollback_refuses_locally_edited_guard(self) -> None:
        guard.apply(self.root)
        hotplug = self.root / guard.HOTPLUG_RELATIVE
        edited = guard.GUARDED_HOTPLUG + b"# local edit\n"
        hotplug.write_bytes(edited)
        with self.assertRaises(nx_offline.OfflineError):
            guard.rollback(self.root)
        self.assertEqual(hotplug.read_bytes(), edited)
        self.assertTrue((self.root / "etc/nx302j-wifi-timeout").exists())

    def test_unknown_upstream_or_wrong_profile_refused_without_writes(self) -> None:
        hotplug = self.root / guard.HOTPLUG_RELATIVE
        original = hotplug.read_bytes()
        hotplug.write_bytes(original + b"# vendor change\n")
        with self.assertRaises(nx_offline.OfflineError):
            guard.apply(self.root)
        self.assertFalse((self.root / "etc/nx302j-wifi-timeout").exists())
        self.assertEqual(hotplug.read_bytes(), original + b"# vendor change\n")

        hotplug.write_bytes(original)
        (self.root / "etc/e5/device-profile").write_bytes(b"other\n")
        self.assertEqual(guard.check(self.root)["status"], "unsupported-profile")
        with self.assertRaises(nx_offline.OfflineError):
            guard.apply(self.root)
        self.assertEqual(hotplug.read_bytes(), original)
        self.assertFalse((self.root / "etc/nx302j-wifi-timeout").exists())

    def test_symlinked_hotplug_is_refused_when_supported(self) -> None:
        hotplug = self.root / guard.HOTPLUG_RELATIVE
        target = self.base / "real-hotplug"
        target.write_bytes(guard.UPSTREAM_HOTPLUG)
        hotplug.unlink()
        try:
            hotplug.symlink_to(target)
        except OSError as error:
            self.skipTest(f"symlink creation unavailable: {error}")
        with self.assertRaises(nx_offline.OfflineError):
            guard.apply(self.root)

    def _shell(self) -> str | None:
        for candidate in (
            shutil.which("sh"),
            shutil.which("bash"),
            r"C:\Program Files\Git\usr\bin\sh.exe",
            r"C:\Program Files\Git\bin\bash.exe",
        ):
            if not candidate or not Path(candidate).is_file():
                continue
            probe = subprocess.run(
                [candidate, "-c", "printf ok"], capture_output=True
            )
            if probe.returncode == 0 and probe.stdout == b"ok":
                return candidate
        return None

    def _posix(self, path: Path) -> str:
        value = path.resolve().as_posix()
        if len(value) > 1 and value[1] == ":":
            return "/" + value[0].lower() + value[2:]
        return value

    def test_guard_script_policy_with_posix_shell(self) -> None:
        shell = self._shell()
        if shell is None:
            self.skipTest("no working POSIX shell for hotplug behavior test")
        guard.apply(self.root)
        installed = self.root / guard.HOTPLUG_RELATIVE
        bin_dir = self.base / "fake-bin"
        bin_dir.mkdir()
        log = self.base / "calls.log"
        for name in ("wifi", "ubus", "logger"):
            script = bin_dir / name
            script.write_text(
                "#!/bin/sh\n"
                f'printf "{name}:%s\\n" "$*" >> "$NX_TEST_LOG"\n',
                encoding="ascii",
            )
            script.chmod(0o755)
        env = os.environ.copy()
        env["PATH"] = "/usr/bin:/bin:" + env.get("PATH", "")
        env.update(
            {
                "NX302J_WIFI_GUARD_PROFILE": self._posix(
                    self.root / "etc/e5/device-profile"
                ),
                "NX302J_WIFI_GUARD_WIRELESS": self._posix(self.wireless),
                "NX302J_WIFI_GUARD_BOARD": self._posix(self.root / "etc/board.json"),
                "NX302J_WIFI_GUARD_WIFI": self._posix(bin_dir / "wifi"),
                "NX302J_WIFI_GUARD_UBUS": self._posix(bin_dir / "ubus"),
                "NX302J_WIFI_GUARD_LOGGER": self._posix(bin_dir / "logger"),
                "NX_TEST_LOG": self._posix(log),
            }
        )
        installed_posix = self._posix(installed)

        def run(action: str = "add") -> str:
            log.unlink(missing_ok=True)
            command = f'ACTION="{action}" "{installed_posix}"'
            result = subprocess.run(
                [shell, "-c", command], env=env, capture_output=True, text=True
            )
            self.assertEqual(result.returncode, 0, result.stderr)
            return log.read_text("utf-8") if log.exists() else ""

        self.wireless.write_bytes(DISABLED_TEMPLATE)
        calls = run()
        self.assertIn("logger:", calls)
        self.assertNotIn("wifi:", calls)
        self.assertNotIn("ubus:", calls)

        self.wireless.write_bytes(STANDALONE_MARKER)
        calls = run()
        self.assertIn("logger:", calls)
        self.assertNotIn("wifi:", calls)

        self.wireless.write_bytes(CUSTOM_WIRELESS)
        calls = run()
        self.assertIn("wifi:config", calls)
        self.assertIn("ubus:call network.wireless retry", calls)

        self.wireless.write_bytes(DISABLED_TEMPLATE)
        (self.root / "etc/e5/device-profile").write_bytes(b"other\n")
        calls = run()
        self.assertIn("wifi:config", calls)
        self.assertIn("ubus:call network.wireless retry", calls)

        (self.root / "etc/e5/device-profile").write_bytes(guard.PROFILE)
        self.assertEqual(run("remove"), "")


class StaticSafetyTests(unittest.TestCase):
    def test_tools_do_not_import_or_spell_disallowed_operations(self) -> None:
        directory = Path(__file__).resolve().parent
        production = [
            directory / "nx_offline.py",
            directory / "wifi_timeout_patch.py",
            directory / "runtime_guard.py",
        ]
        forbidden_commands = re.compile(
            r"\b(rmmod|insmod|modprobe|reboot|shutdown|ssh|adb|scp|curl|wget)\b",
            re.IGNORECASE,
        )
        forbidden_imports = {
            "subprocess",
            "socket",
            "urllib",
            "http",
            "requests",
            "paramiko",
            "ftplib",
            "telnetlib",
        }
        for path in production:
            source = path.read_text("utf-8")
            self.assertIsNone(forbidden_commands.search(source), path.name)
            tree = ast.parse(source)
            for node in ast.walk(tree):
                if isinstance(node, ast.Import):
                    names = [alias.name.split(".")[0] for alias in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [(node.module or "").split(".")[0]]
                else:
                    continue
                self.assertTrue(forbidden_imports.isdisjoint(names), (path.name, names))
        self.assertIsNone(forbidden_commands.search(guard.GUARDED_HOTPLUG.decode("ascii")))


if __name__ == "__main__":
    unittest.main()
