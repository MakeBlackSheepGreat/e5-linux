#!/usr/bin/env python3
"""Offline safety, transaction, rollback, and probe tests for wifi-align."""

from __future__ import annotations

import ast
import base64
import contextlib
import hashlib
import io
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import wifi_align as wa


HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
WORKSPACE = HERE.parents[3]
SCRIPT = HERE / "wifi_align.py"
PROBE = HERE / "probe-readonly.sh"
OWNER_SOURCE = WORKSPACE / "tools/nx-display/nx-hotspot.uc"
SECRET = "WifiPassphrase-NeverLeak-987!"
SSID = "NX302J-AlignFixture"


def write_file(root: Path, relative: str, data: bytes, mode: int = 0o644) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if os.name != "nt":
        os.chmod(path, mode)
    return path


def remove_path(root: Path, relative: str) -> None:
    path = root / relative
    if path.is_dir():
        shutil.rmtree(path)
    elif path.exists() or os.path.lexists(path):
        path.unlink()


def make_root(root: Path, changes: dict[str, bytes | None] | None = None) -> Path:
    defaults: dict[str, tuple[bytes, int]] = {
        wa.PROFILE: (wa.PROFILE_BYTES, 0o644),
        wa.WIRELESS: (wa.WIRELESS_SENTINEL, 0o644),
        wa.HOTPLUG: (wa.STANDALONE_WIFI_DETECT_GUARD, 0o644),
        wa.STANDALONE_COPY: (wa.WIRELESS_SENTINEL, 0o644),
        wa.STANDALONE_WIRELESS_BACKUP: (wa.LEGACY_WIRELESS_TEMPLATE, 0o644),
        wa.STANDALONE_HOTPLUG_BACKUP: (wa.UPSTREAM_WIFI_DETECT, 0o644),
        wa.OWNER_MODULE: (OWNER_SOURCE.read_bytes(), 0o644),
        wa.OWNER_SERVICE: (b"#!/bin/sh\nexit 0\n", 0o755),
        wa.OWNER_SUPERVISOR: (b"#!/bin/sh\nexit 0\n", 0o755),
        wa.NETWORK: (
            b"config device\n"
            b"\toption name 'br-lan'\n"
            b"\toption bridge_empty '1'\n"
            b"config interface 'lan'\n"
            b"\toption device 'br-lan'\n"
            b"\toption proto 'static'\n"
            b"\toption ipaddr '192.168.77.1'\n",
            0o644,
        ),
        wa.PERSISTENT_HOTSPOT: (
            (
                f"SSID={SSID}\nPSK={SECRET}\nBAND=5\nCHANNEL=36\n"
                "COUNTRY=CN\n"
            ).encode("utf-8"),
            0o600,
        ),
        wa.RUNTIME_HOSTAPD: (
            (
                "interface=wlan0\n"
                f"ssid={SSID}\n"
                "wpa=2\n"
                f"wpa_passphrase={SECRET}\n"
                "channel=36\n"
                "hw_mode=a\n"
                "ignore_broadcast_ssid=0\n"
                "country=CN\n"
            ).encode("utf-8"),
            0o600,
        ),
    }
    for relative, (data, mode) in defaults.items():
        write_file(root, relative, data, mode)
    for relative, data in (changes or {}).items():
        if data is None:
            remove_path(root, relative)
        else:
            mode = 0o755 if relative in (wa.OWNER_SERVICE, wa.OWNER_SUPERVISOR) else 0o644
            if relative in (wa.PERSISTENT_HOTSPOT, wa.RUNTIME_HOSTAPD):
                mode = 0o600
            write_file(root, relative, data, mode)
    return root


def add_hotspot_compat(root: Path) -> None:
    write_file(
        root,
        wa.UFI_HOTSPOT_UC,
        b"// NX302J_HOTSPOT_COMPAT_V1\nconst NX_MODULE = '/opt/nx-e5/nx-hotspot.uc';\n",
    )
    write_file(
        root,
        wa.UFI_HOTSPOT_BRIDGE,
        b"// NX302J_UFI_HOTSPOT_BRIDGE_V1\nhotspot.ufi_fields\n",
        0o755,
    )
    write_file(
        root,
        wa.UFI_HOTSPOT_ADAPTER,
        b"# NX302J_HOTSPOT_UFI_OVERLAY_V1\nMARKER = 'NX302J_HOTSPOT_UFI_OVERLAY_V1'\n",
    )
    write_file(
        root,
        wa.UFI_UI_COMPAT,
        (
            "# NX302J_HOTSPOT_UFI_OVERLAY_V1\n"
            "from . import nx_hotspot as _nx_hotspot\n"
        ).encode("utf-8"),
    )


def add_ufi_compat(root: Path) -> None:
    write_file(
        root,
        wa.UFI_ALTERNATE_BRIDGE,
        b"// NX302J_UFI_COMPAT_BRIDGE_V1\nconst OWNER = '/opt/nx-e5/nx-hotspot.uc';\n",
        0o755,
    )
    write_file(
        root,
        wa.UFI_ALTERNATE_ADAPTER,
        b"# NX302J_UFI_COMPAT_V1\nMARKER = 'NX302J_UFI_COMPAT_V1'\n",
    )
    write_file(
        root,
        wa.UFI_UI_COMPAT,
        "# NX302J_UFI_COMPAT_V1\nfrom . import nx_ufi as _nx_ufi\n".encode("utf-8"),
    )


def tree_state(root: Path) -> dict[str, tuple[str, int, str]]:
    state: dict[str, tuple[str, int, str]] = {}
    if not root.exists():
        return state
    for current, directories, files in os.walk(root, topdown=True, followlinks=False):
        directories.sort()
        files.sort()
        current_path = Path(current)
        for name in directories:
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                state[relative] = ("link", 0, os.readlink(path))
            else:
                state[relative] = ("dir", 0, "")
        for name in files:
            path = current_path / name
            relative = path.relative_to(root).as_posix()
            info = os.lstat(path)
            if stat.S_ISLNK(info.st_mode):
                state[relative] = ("link", 0, os.readlink(path))
                continue
            data = path.read_bytes()
            mode = stat.S_IMODE(info.st_mode) if os.name != "nt" else 0
            state[relative] = ("file", mode, hashlib.sha256(data).hexdigest())
    return state


def live_state(root: Path) -> dict[str, tuple[str, int, str]]:
    state = tree_state(root)
    return {
        key: value
        for key, value in state.items()
        if not key.startswith(wa.TARGET_DIR + "/") and key != wa.TARGET_DIR
    }


def run_cli(*arguments: object) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        [sys.executable, "-B", "-X", "utf8", str(SCRIPT), *[str(item) for item in arguments]],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        check=False,
    )


def try_symlink(link: Path, target: object) -> bool:
    try:
        os.symlink(target, link)
        return True
    except (OSError, NotImplementedError):
        return False


class BaselineInspectionTests(unittest.TestCase):
    def test_missing_and_non_directory_roots_are_refused(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            with self.assertRaisesRegex(wa.Refused, "missing root"):
                wa.inspect_root(base / "missing")
            file_root = base / "file"
            file_root.write_text("x", encoding="utf-8")
            with self.assertRaisesRegex(wa.Refused, "not a directory"):
                wa.inspect_root(file_root)

    def test_host_root_and_root_symlink_are_refused(self):
        host_root = Path(Path.cwd().anchor)
        with self.assertRaisesRegex(wa.Refused, "host root"):
            wa.inspect_root(host_root)
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            real = base / "real"
            real.mkdir()
            link = base / "link"
            if not try_symlink(link, real):
                self.skipTest("host cannot create symlinks")
            with self.assertRaisesRegex(wa.Refused, "root symlink"):
                wa.inspect_root(link)

    def test_ready_baseline_is_inspected_without_any_write(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_hotspot_compat(root)
            before = tree_state(root)
            report = wa.inspect_root(root)
            self.assertEqual(tree_state(root), before)
            self.assertEqual(report["status"], "ready")
            self.assertTrue(report["baseline_ok"])
            self.assertTrue(report["safe_to_stage"])
            self.assertEqual(report["blockers"], [])
            self.assertFalse(report["device_access"])
            self.assertFalse(report["network_access"])
            self.assertFalse(report["hardware_verified"])
            self.assertEqual(report["ownership"]["wireless_config_state"], "standalone-sentinel")
            self.assertEqual(report["ownership"]["hotplug_state"], "standalone-guard")
            self.assertEqual(report["ufi"]["adapter_detected"], "hotspot-compat")
            self.assertTrue(report["ufi"]["discovery_prerequisites_ready"])

    def test_profile_missing_or_different_blocks_stage(self):
        for profile in (None, b"other\n"):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as directory:
                root = make_root(Path(directory), {wa.PROFILE: profile})
                before = tree_state(root)
                report = wa.inspect_root(root)
                self.assertEqual(report["status"], "blocked")
                self.assertIn(
                    "profile_missing" if profile is None else "profile_mismatch",
                    report["blockers"],
                )
                with self.assertRaises(wa.Refused):
                    wa.stage(root)
                self.assertEqual(tree_state(root), before)

    def test_legacy_disabled_only_and_upstream_hotplug_require_isolation(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.WIRELESS: wa.LEGACY_WIRELESS_TEMPLATE,
                    wa.HOTPLUG: wa.UPSTREAM_WIFI_DETECT,
                    wa.STANDALONE_COPY: None,
                    wa.STANDALONE_WIRELESS_BACKUP: None,
                    wa.STANDALONE_HOTPLUG_BACKUP: None,
                },
            )
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "blocked")
            self.assertIn("legacy_isolation_required", report["blockers"])
            self.assertIn("c13-ap-standalone.py", report["isolation_hint"])
            with self.assertRaisesRegex(wa.Refused, "legacy_isolation_required"):
                wa.stage(root)
            self.assertFalse((root / wa.TARGET_DIR).exists())

    def test_unknown_uci_or_hotplug_never_passes_baseline(self):
        cases = (
            (wa.WIRELESS, b"config wifi-iface 'default_radio0'\n\toption mode 'ap'\n", "wireless_not_standalone_sentinel"),
            (wa.HOTPLUG, b"#!/bin/sh\n/sbin/wifi config\n", "hotplug_not_standalone_guard"),
        )
        for relative, data, code in cases:
            with self.subTest(relative=relative), tempfile.TemporaryDirectory() as directory:
                root = make_root(Path(directory), {relative: data})
                report = wa.inspect_root(root)
                self.assertIn(code, report["blockers"])
                with self.assertRaises(wa.Refused):
                    wa.stage(root)
                self.assertFalse((root / wa.TARGET_DIR).exists())

    def test_standalone_backup_set_must_match_pinned_bytes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory), {wa.STANDALONE_HOTPLUG_BACKUP: b"changed\n"}
            )
            report = wa.inspect_root(root)
            self.assertIn(
                "standalone_isolation_state_missing_or_changed", report["blockers"]
            )

    def test_owner_module_hash_and_executables_are_required(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory), {wa.OWNER_MODULE: wa.WIRELESS_SENTINEL}
            )
            report = wa.inspect_root(root)
            self.assertIn("owner_module_hash_mismatch", report["blockers"])
            remove_path(root, wa.OWNER_SERVICE)
            report = wa.inspect_root(root)
            self.assertIn("owner_service_missing_or_not_executable", report["blockers"])
        if os.name != "nt":
            with tempfile.TemporaryDirectory() as directory:
                root = make_root(Path(directory))
                os.chmod(root / wa.OWNER_SUPERVISOR, 0o644)
                report = wa.inspect_root(root)
                self.assertIn(
                    "owner_supervisor_missing_or_not_executable", report["blockers"]
                )

    def test_network_must_configure_the_existing_br_lan(self):
        cases = (
            (None, "network_config_missing"),
            (b"config interface 'lan'\n\toption proto 'static'\n", "network_br_lan_missing"),
        )
        for network, code in cases:
            with self.subTest(code=code), tempfile.TemporaryDirectory() as directory:
                root = make_root(Path(directory), {wa.NETWORK: network})
                report = wa.inspect_root(root)
                self.assertIn(code, report["blockers"])

    def test_board_wlan_is_reported_without_blocking_safe_guard(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {wa.BOARD: b'{"model":"nx302j","wlan":{"phy0":{"radios":[]}}}\n'},
            )
            report = wa.inspect_root(root)
            self.assertTrue(report["ownership"]["board_wlan_claim_present"])
            self.assertIn("board_wlan_claim_present", report["warnings"])
            self.assertEqual(report["status"], "ready")

    def test_upstream_firstboot_hazard_is_detected_in_both_forms(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {wa.E5_FIRSTBOOT: b"#!/bin/sh\nwifi config\n"},
            )
            self.assertIn(
                "upstream_firstboot_wireless_hazard",
                wa.inspect_root(root)["blockers"],
            )
            write_file(root, wa.E5_STAMP, b"")
            self.assertNotIn(
                "upstream_firstboot_wireless_hazard",
                wa.inspect_root(root)["blockers"],
            )
            write_file(root, wa.E5_WIFI_HOTPLUG, b"#!/bin/sh\nexit 0\n")
            self.assertIn(
                "upstream_firstboot_wireless_hazard",
                wa.inspect_root(root)["blockers"],
            )

    def test_networkmanager_hotspot_conflict_blocks_and_nmcli_only_warns(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            write_file(root, wa.NMCLI, b"")
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "ready")
            self.assertIn("networkmanager_runtime_present", report["warnings"])
            write_file(root, wa.NM_HOTSPOT, b"[connection]\nmode=ap\n")
            report = wa.inspect_root(root)
            self.assertIn("networkmanager_hotspot_conflict", report["blockers"])
            with self.assertRaises(wa.Refused):
                wa.stage(root)

    def test_symlink_component_is_refused_without_following_it(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base / "root")
            outside = base / "outside"
            outside.write_text("# outside\n", encoding="utf-8")
            wireless = root / wa.WIRELESS
            wireless.unlink()
            if not try_symlink(wireless, outside):
                self.skipTest("host cannot create symlinks")
            before = tree_state(root)
            report = wa.inspect_root(root)
            self.assertIn("unsafe_path:" + wa.WIRELESS, report["blockers"])
            with self.assertRaises(wa.Refused):
                wa.stage(root)
            self.assertEqual(tree_state(root), before)

    def test_inspect_and_check_never_invoke_write_helpers(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            with (
                mock.patch.object(wa, "_atomic_write_abs", side_effect=AssertionError("write")),
                mock.patch.object(wa, "_unlink_managed", side_effect=AssertionError("unlink")),
            ):
                report = wa.inspect_root(root)
                self.assertEqual(report["status"], "ready")
                output = io.StringIO()
                with contextlib.redirect_stdout(output):
                    code = wa.main(["stage", "--root", str(root), "--check"])
                self.assertEqual(code, 2)
                self.assertEqual(json.loads(output.getvalue())["result"], "check-failed")


class ProjectionAndUfiContractTests(unittest.TestCase):
    def test_projection_matches_upstream_wireless_shape_without_secret(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn(wa.SCHEMA_PROJECTION, projection)
            self.assertIn("DO NOT INSTALL AT /etc/config/wireless", projection)
            self.assertIn("config wifi-device 'radio0'", projection)
            self.assertIn("option path 'platform/sprd-marlin3/sprd-marlin3:wlan'", projection)
            self.assertIn("option band \"5g\"", projection)
            self.assertIn("option channel \"36\"", projection)
            self.assertIn("option htmode \"VHT80\"", projection)
            self.assertIn("option country \"CN\"", projection)
            self.assertIn("option cell_density '0'", projection)
            self.assertIn("config wifi-iface 'default_radio0'", projection)
            self.assertIn("option device 'radio0'", projection)
            self.assertIn("option mode 'ap'", projection)
            self.assertIn("option uapsd '0'", projection)
            self.assertIn("option network 'lan'", projection)
            self.assertIn("option ifname 'wlan0'", projection)
            self.assertIn("option wps_pushbutton '0'", projection)
            self.assertIn(f'option ssid "{SSID}"', projection)
            self.assertIn('option encryption "psk2+ccmp"', projection)
            self.assertNotIn(SECRET, projection)
            self.assertNotIn("wpa_passphrase", projection)
            self.assertNotIn("PSK=", projection)

    def test_persistent_config_fallback_supports_2g_and_open_network(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: None,
                    wa.PERSISTENT_HOTSPOT: (
                        b"SSID=OpenLab\nBAND=2.4\nCHANNEL=6\nCOUNTRY=CN\n"
                    ),
                },
            )
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn('option band "2g"', projection)
            self.assertIn('option channel "6"', projection)
            self.assertIn('option htmode "HT20"', projection)
            self.assertIn('option encryption "none"', projection)
            self.assertIn('option ssid "OpenLab"', projection)
            ownership = json.loads(
                (root / "etc/nx-wifi-align/ownership.json").read_text(encoding="utf-8")
            )
            self.assertEqual(ownership["projection"]["source"], "persistent-hotspot-config")
            self.assertIs(ownership["projection"]["secured"], False)

    def test_persistent_numeric_band_is_normalized_even_with_auto_channel(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: None,
                    wa.PERSISTENT_HOTSPOT: (
                        f"SSID=AutoBand\nPSK={SECRET}\nBAND=2\nCHANNEL=auto\n"
                    ).encode(),
                },
            )
            report = wa.inspect_root(root)
            self.assertEqual(report["projection"]["band"], "2g")
            self.assertTrue(report["projection"]["band_detected"])
            self.assertIs(report["projection"]["secured"], True)

    def test_runtime_wpa_field_marks_hotspot_secured_without_copying_key(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: (
                        b"ssid=NoPassphraseInFile\nwpa=2\nchannel=36\nhw_mode=a\n"
                    )
                },
            )
            report = wa.inspect_root(root)
            self.assertIs(report["projection"]["secured"], True)
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn('option encryption "psk2+ccmp"', projection)
            self.assertNotIn("wpa_passphrase", projection)

    def test_open_runtime_does_not_inherit_stale_persistent_psk(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: (
                        b"ssid=OpenRuntime\nwpa=0\nchannel=36\nhw_mode=a\n"
                    ),
                    wa.PERSISTENT_HOTSPOT: (
                        f"SSID=Stale\nPSK={SECRET}\nBAND=5\nCHANNEL=36\n"
                    ).encode(),
                },
            )
            report = wa.inspect_root(root)
            self.assertEqual(report["projection"]["source"], "runtime-hostapd-config")
            self.assertIs(report["projection"]["secured"], False)

    def test_runtime_2g_hidden_ssid_quotes_and_unicode_are_safely_quoted(self):
        ssid = '研究 "Lab"'
        with tempfile.TemporaryDirectory() as directory:
            runtime = (
                "interface=wlan0\n"
                f"ssid={ssid}\n"
                f"wpa_passphrase={SECRET}\n"
                "wpa=2\n"
                "channel=6\n"
                "hw_mode=g\n"
                "ignore_broadcast_ssid=1\n"
            ).encode("utf-8")
            root = make_root(Path(directory), {wa.RUNTIME_HOSTAPD: runtime})
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn('option band "2g"', projection)
            self.assertIn('option ssid "研究 \\"Lab\\""', projection)
            self.assertEqual(projection.count("\nconfig wifi-iface"), 1)
            ownership = json.loads(
                (root / "etc/nx-wifi-align/ownership.json").read_text(encoding="utf-8")
            )
            self.assertTrue(ownership["projection"]["band"] == "2g")
            self.assertIs(ownership["projection"]["secured"], True)

    def test_missing_owner_config_does_not_fabricate_an_interface(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {wa.RUNTIME_HOSTAPD: None, wa.PERSISTENT_HOTSPOT: None},
            )
            report = wa.inspect_root(root)
            self.assertIn("owner_config_unavailable", report["warnings"])
            self.assertFalse(report["projection"]["ssid_present"])
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertNotIn("config wifi-iface", projection)
            self.assertIn("option disabled '1'", projection)
            self.assertIn("not fabricated", projection)

    def test_runtime_and_persistent_ssid_mismatch_warns_and_runtime_wins(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: (
                        f"ssid=RuntimeAP\nwpa_passphrase={SECRET}\nchannel=36\nhw_mode=a\n"
                    ).encode("utf-8"),
                    wa.PERSISTENT_HOTSPOT: (
                        f"SSID=PersistentAP\nPSK={SECRET}\nBAND=5\nCHANNEL=149\n"
                    ).encode("utf-8"),
                },
            )
            report = wa.inspect_root(root)
            self.assertIn("owner_config_ssids_differ", report["warnings"])
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn('option ssid "RuntimeAP"', projection)
            self.assertNotIn("PersistentAP", projection)

    def test_invalid_ssid_is_not_projected(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.RUNTIME_HOSTAPD: (
                        f"ssid=Bad\x01SSID\nwpa_passphrase={SECRET}\nchannel=36\n"
                    ).encode("utf-8"),
                    wa.PERSISTENT_HOTSPOT: (
                        f"SSID=GoodAP\nPSK={SECRET}\nBAND=5\nCHANNEL=36\n"
                    ).encode("utf-8"),
                },
            )
            report = wa.inspect_root(root)
            self.assertIn("owner_config_ssids_differ", report["warnings"])
            wa.stage(root)
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text(
                encoding="utf-8"
            )
            self.assertIn('option ssid "GoodAP"', projection)
            self.assertNotIn("Bad", projection)

    def test_secret_never_appears_in_reports_or_staged_artifacts(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_hotspot_compat(root)
            encoded = base64.b64encode(SECRET.encode()).decode()
            report = wa.inspect_root(root)
            stage_result = wa.stage(root)
            rollback_result = wa.rollback(root)
            combined = (
                json.dumps(report, ensure_ascii=False)
                + json.dumps(stage_result, ensure_ascii=False)
                + json.dumps(rollback_result, ensure_ascii=False)
            )
            self.assertNotIn(SECRET, combined)
            self.assertNotIn(encoded, combined)
            # Re-stage long enough to scan every generated byte.
            wa.stage(root)
            for path in (root / wa.TARGET_DIR).rglob("*"):
                if path.is_file():
                    data = path.read_bytes()
                    self.assertNotIn(SECRET.encode(), data)
                    self.assertNotIn(encoded.encode(), data)
            self.assertNotIn(SECRET.encode(), (root / wa.WIRELESS).read_bytes())

    def test_stage_never_modifies_live_ownership_or_config_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = live_state(root)
            wa.stage(root)
            self.assertEqual(live_state(root), before)
            write_file(
                root,
                wa.RUNTIME_HOSTAPD,
                f"ssid=Changed\nwpa_passphrase={SECRET}\nchannel=44\nhw_mode=a\n".encode(),
                0o600,
            )
            after_change = live_state(root)
            wa.stage(root)
            self.assertEqual(live_state(root), after_change)
            wa.rollback(root)
            self.assertEqual(live_state(root), after_change)

    def test_ufi_contract_matches_hotspot_compat_and_owner_routes(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_hotspot_compat(root)
            wa.stage(root)
            ownership = json.loads(
                (root / "etc/nx-wifi-align/ownership.json").read_text(encoding="utf-8")
            )
            discovery = json.loads(
                (root / "etc/nx-wifi-align/ufi-discovery.json").read_text(encoding="utf-8")
            )
            self.assertEqual(ownership["selected_owner"]["hostapd_object"], "hostapd.wlan0")
            self.assertEqual(ownership["selected_owner"]["manager"], "nx-e5")
            self.assertIs(ownership["hardware_verified"], False)
            self.assertIs(discovery["hardware_verified"], False)
            self.assertFalse(ownership["netifd"]["may_own_wlan0"])
            self.assertFalse(ownership["network_manager"]["may_own_wlan0"])
            self.assertFalse(ownership["ufi"]["uses_network_manager"])
            self.assertFalse(ownership["ufi"]["uses_uci_wireless"])
            self.assertFalse(ownership["upstream_comparison"]["changxing60_openwrt"]["nx_compatible"])
            self.assertFalse(ownership["upstream_comparison"]["changxing60_debian"]["nx_compatible"])
            panel = discovery["panel_discovery"]
            self.assertEqual(panel["response_fields"], ["WiFiModuleSwitch", "ResponseList"])
            self.assertEqual(panel["actions"], wa.UFI_ACTIONS)
            self.assertEqual(panel["hotspot_compat_bridge"], "/" + wa.UFI_HOTSPOT_BRIDGE)
            self.assertEqual(
                panel["hotspot_compat_python_adapter"], "/" + wa.UFI_HOTSPOT_ADAPTER
            )
            self.assertEqual(panel["owner_module"], "/opt/nx-e5/nx-hotspot.uc")
            self.assertEqual(panel["password_source"], "owner:/wifi-key")
            self.assertFalse(panel["password_staged"])
            self.assertFalse(panel["uses_network_manager"])
            self.assertFalse(panel["uses_uci_wireless"])
            self.assertTrue(panel["ready"])
            self.assertIn("hotspot.ufi_fields", (root / wa.UFI_HOTSPOT_BRIDGE).read_text())
            self.assertIn(
                "NX302J_HOTSPOT_UFI_OVERLAY_V1",
                (root / wa.UFI_UI_COMPAT).read_text(encoding="utf-8"),
            )

    def test_both_verified_ufi_overlays_are_recognized_and_conflict_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_ufi_compat(root)
            report = wa.inspect_root(root)
            self.assertEqual(report["ufi"]["adapter_detected"], "ufi-compat")
            self.assertTrue(report["ufi"]["discovery_prerequisites_ready"])
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_hotspot_compat(root)
            add_ufi_compat(root)
            write_file(
                root,
                wa.UFI_UI_COMPAT,
                (
                    "# NX302J_HOTSPOT_UFI_OVERLAY_V1\n"
                    "# NX302J_UFI_COMPAT_V1\n"
                    "from . import nx_hotspot as _nx_hotspot\n"
                    "from . import nx_ufi as _nx_ufi\n"
                ).encode(),
            )
            report = wa.inspect_root(root)
            self.assertEqual(report["ufi"]["adapter_detected"], "conflict")
            self.assertIn("ufi_overlay_conflict", report["warnings"])
            self.assertIn("ufi_overlay_conflict", report["baseline_blockers"])
            self.assertEqual(report["status"], "blocked")


class StageAndRollbackTests(unittest.TestCase):
    def test_stage_installs_only_the_managed_slate_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before_live = live_state(root)
            first = wa.stage(root)
            self.assertEqual(first["result"], "staged")
            self.assertEqual(
                set(first["changed"]),
                set(wa.MANAGED_RELS),
            )
            self.assertEqual(live_state(root), before_live)
            target_files = sorted(
                path.relative_to(root).as_posix()
                for path in (root / wa.TARGET_DIR).rglob("*")
                if path.is_file()
            )
            self.assertEqual(target_files, sorted(wa.MANAGED_RELS))
            if os.name != "nt":
                for relative in wa.MANAGED_RELS:
                    self.assertEqual(stat.S_IMODE((root / relative).stat().st_mode), 0o644)
            staged_state = tree_state(root)
            second = wa.stage(root)
            self.assertEqual(second["result"], "already-staged")
            self.assertEqual(second["changed"], [])
            self.assertEqual(tree_state(root), staged_state)
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = wa.main(["stage", "--root", str(root), "--check"])
            self.assertEqual(code, 0)
            parsed = json.loads(output.getvalue())
            self.assertEqual(parsed["result"], "check-passed")
            self.assertEqual(parsed["status"], "staged")

    def test_config_change_marks_stale_and_stage_updates_without_losing_created_dirs(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            manifest = json.loads((root / wa.MANIFEST_REL).read_text(encoding="utf-8"))
            self.assertEqual(manifest["created_dirs"], [wa.TARGET_DIR])
            write_file(
                root,
                wa.RUNTIME_HOSTAPD,
                f"ssid=UpdatedAP\nwpa_passphrase={SECRET}\nchannel=40\nhw_mode=a\n".encode(),
                0o600,
            )
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "stale")
            self.assertEqual(report["staged"]["state"], "stale")
            updated = wa.stage(root)
            self.assertEqual(updated["result"], "updated")
            self.assertIn("etc/nx-wifi-align/wireless.projection", updated["changed"])
            projection = (root / "etc/nx-wifi-align/wireless.projection").read_text()
            self.assertIn('option ssid "UpdatedAP"', projection)
            self.assertIn('option channel "40"', projection)
            manifest_after = json.loads((root / wa.MANIFEST_REL).read_text(encoding="utf-8"))
            self.assertEqual(manifest_after["created_dirs"], [wa.TARGET_DIR])
            self.assertEqual(wa.inspect_root(root)["status"], "staged")

    def test_ufi_runtime_install_updates_adapter_metadata(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            first = wa.inspect_root(root)
            self.assertIn("ufi_runtime_not_installed", first["warnings"])
            wa.stage(root)
            add_hotspot_compat(root)
            self.assertEqual(wa.inspect_root(root)["status"], "stale")
            result = wa.stage(root)
            self.assertEqual(result["result"], "updated")
            ownership = json.loads(
                (root / "etc/nx-wifi-align/ownership.json").read_text(encoding="utf-8")
            )
            self.assertEqual(ownership["ufi"]["adapter_detected"], "hotspot-compat")
            self.assertTrue(ownership["ufi"]["panel_discovery_ready"])

    def test_existing_unknown_target_file_blocks_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            write_file(root, wa.TARGET_DIR + "/notes.txt", b"user data\n")
            before = tree_state(root)
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "blocked")
            self.assertIn("unknown_staged_files", report["blockers"])
            with self.assertRaises(wa.Refused):
                wa.stage(root)
            self.assertEqual(tree_state(root), before)

    def test_modified_managed_file_blocks_update_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            ownership = root / "etc/nx-wifi-align/ownership.json"
            ownership.write_bytes(ownership.read_bytes() + b"\n")
            before = tree_state(root)
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "blocked")
            self.assertIn("staged_files_modified", report["blockers"])
            with self.assertRaisesRegex(wa.Refused, "modified"):
                wa.stage(root)
            with self.assertRaisesRegex(wa.Refused, "modified"):
                wa.rollback(root)
            self.assertEqual(tree_state(root), before)

    def test_invalid_manifest_blocks_update_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            manifest = root / wa.MANIFEST_REL
            manifest.write_bytes(b"{not-json\n")
            report = wa.inspect_root(root)
            self.assertIn("manifest_invalid", report["blockers"])
            with self.assertRaisesRegex(wa.Refused, "manifest|staged"):
                wa.stage(root)
            with self.assertRaisesRegex(wa.Refused, "manifest"):
                wa.rollback(root)

    def test_preexisting_empty_target_directory_is_preserved_on_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            (root / wa.TARGET_DIR).mkdir(parents=True)
            wa.stage(root)
            manifest = json.loads((root / wa.MANIFEST_REL).read_text(encoding="utf-8"))
            self.assertEqual(manifest["created_dirs"], [])
            result = wa.rollback(root)
            self.assertEqual(result["result"], "rolled-back")
            self.assertTrue((root / wa.TARGET_DIR).is_dir())
            self.assertEqual(list((root / wa.TARGET_DIR).iterdir()), [])

    def test_rollback_removes_all_managed_files_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_state(root)
            wa.stage(root)
            result = wa.rollback(root)
            self.assertEqual(result["result"], "rolled-back")
            self.assertEqual(set(result["removed"]), set(wa.MANAGED_RELS))
            self.assertEqual(tree_state(root), before)
            again = wa.rollback(root)
            self.assertEqual(again["result"], "already-clean")
            self.assertEqual(again["removed"], [])

    def test_cli_inspect_stage_check_and_rollback(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            inspected = run_cli("inspect", "--root", root)
            self.assertEqual(inspected.returncode, 0, inspected.stderr)
            self.assertEqual(json.loads(inspected.stdout)["status"], "ready")
            checked = run_cli("stage", "--root", root, "--check")
            self.assertEqual(checked.returncode, 2)
            self.assertEqual(json.loads(checked.stdout)["result"], "check-failed")
            staged = run_cli("stage", "--root", root)
            self.assertEqual(staged.returncode, 0, staged.stderr)
            self.assertEqual(json.loads(staged.stdout)["result"], "staged")
            checked = run_cli("stage", "--root", root, "--check")
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertEqual(json.loads(checked.stdout)["result"], "check-passed")
            rolled = run_cli("rollback", "--root", root)
            self.assertEqual(rolled.returncode, 0, rolled.stderr)
            self.assertEqual(json.loads(rolled.stdout)["result"], "rolled-back")

    def test_cli_refuses_host_root(self):
        result = run_cli("inspect", "--root", Path(Path.cwd().anchor))
        self.assertEqual(result.returncode, 2)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["result"], "refused")
        self.assertIn("host root", payload["error"])

    def test_cli_recovers_interrupted_stage(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))

            def crash(event, _relative):
                if event == "after_write":
                    raise KeyboardInterrupt()

            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            self.assertEqual(wa.inspect_root(root)["status"], "transaction-pending")
            output = io.StringIO()
            with contextlib.redirect_stdout(output):
                code = wa.main(["recover", "--root", str(root)])
            self.assertEqual(code, 0)
            parsed = json.loads(output.getvalue())
            self.assertEqual(parsed["result"], "recovered")
            self.assertTrue(parsed["recovered"])
            self.assertEqual(wa.inspect_root(root)["status"], "ready")


class TransactionRecoveryTests(unittest.TestCase):
    def test_write_failure_after_first_file_restores_or_removes_it(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_state(root)
            calls = {"after": 0}

            def hook(event, _relative):
                if event == "after_write":
                    calls["after"] += 1
                    if calls["after"] == 2:
                        raise OSError("injected write failure")

            with self.assertRaisesRegex(OSError, "injected"):
                wa.stage(root, _hook=hook)
            self.assertEqual(tree_state(root), before)
            self.assertFalse((root / wa.TARGET_DIR).exists())
            self.assertEqual(list(root.rglob("*wifi-align.tmp")), [])

    def test_corrupted_readback_triggers_automatic_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_state(root)
            original = wa._atomic_write_abs
            corrupted = {"done": False}

            def corrupt_once(path, data, mode):
                if path.name == "wireless.projection" and not corrupted["done"]:
                    corrupted["done"] = True
                    return original(path, data + b"corrupt", mode)
                return original(path, data, mode)

            with mock.patch.object(wa, "_atomic_write_abs", side_effect=corrupt_once):
                with self.assertRaisesRegex(wa.Refused, "readback content mismatch"):
                    wa.stage(root)
            self.assertTrue(corrupted["done"])
            self.assertEqual(tree_state(root), before)
            self.assertEqual(list(root.rglob("*wifi-align.tmp")), [])

    def test_interrupted_stage_is_pending_then_explicitly_recoverable(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_state(root)
            crashed = {"done": False}

            def crash(event, _relative):
                if event == "after_write" and not crashed["done"]:
                    crashed["done"] = True
                    raise KeyboardInterrupt()

            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            pending_tree = tree_state(root)
            report = wa.inspect_root(root)
            self.assertEqual(report["status"], "transaction-pending")
            self.assertTrue(report["staged"]["pending_transaction"])
            self.assertEqual(tree_state(root), pending_tree)
            recovered = wa._recover_transaction(root)
            self.assertTrue(recovered["recovered"])
            self.assertEqual(tree_state(root), before)
            self.assertEqual(wa.inspect_root(root)["status"], "ready")
            second = wa._recover_transaction(root)
            self.assertEqual(second["result"], "clean")

    def test_stage_and_rollback_automatically_recover_pending_transaction(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = tree_state(root)

            def crash(event, _relative):
                if event == "after_write":
                    raise KeyboardInterrupt()

            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            result = wa.stage(root)
            self.assertEqual(result["result"], "staged")
            self.assertEqual(wa.inspect_root(root)["status"], "staged")
            wa.rollback(root)
            self.assertEqual(tree_state(root), before)
            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            rolled = wa.rollback(root)
            self.assertEqual(rolled["result"], "already-clean")
            self.assertTrue(rolled["recovered"])
            self.assertEqual(tree_state(root), before)

    def test_crash_during_rollback_is_recoverable_and_does_not_hide_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            installed = tree_state(root)
            original = wa._unlink_managed
            calls = {"count": 0}

            def crash_after_unlink(root_path, relative, hook=None):
                original(root_path, relative, hook)
                calls["count"] += 1
                if calls["count"] == 1:
                    raise KeyboardInterrupt()

            with mock.patch.object(wa, "_unlink_managed", side_effect=crash_after_unlink):
                with self.assertRaises(KeyboardInterrupt):
                    wa.rollback(root)
            self.assertEqual(calls["count"], 1)
            pending = wa.inspect_root(root)
            self.assertEqual(pending["status"], "transaction-pending")
            recovered = wa._recover_transaction(root)
            self.assertTrue(recovered["recovered"])
            self.assertEqual(tree_state(root), installed)
            rolled = wa.rollback(root)
            self.assertEqual(rolled["result"], "rolled-back")
            self.assertFalse((root / wa.TARGET_DIR).exists())

    def test_rollback_write_failure_auto_restores_installed_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            wa.stage(root)
            installed = tree_state(root)
            original = wa._unlink_managed
            calls = {"count": 0}

            def fail_once(root_path, relative, hook=None):
                original(root_path, relative, hook)
                calls["count"] += 1
                if calls["count"] == 1:
                    raise OSError("injected rollback failure")

            with mock.patch.object(wa, "_unlink_managed", side_effect=fail_once):
                with self.assertRaisesRegex(OSError, "injected rollback"):
                    wa.rollback(root)
            self.assertTrue(calls["count"] >= 1)
            self.assertEqual(tree_state(root), installed)
            self.assertEqual(wa.inspect_root(root)["status"], "staged")

    def test_recovery_refuses_to_clobber_changed_transaction_target(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            crashed = {"done": False}

            def crash(event, _relative):
                if event == "after_write" and not crashed["done"]:
                    crashed["done"] = True
                    raise KeyboardInterrupt()

            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            ownership = root / "etc/nx-wifi-align/ownership.json"
            ownership.write_bytes(b"manual replacement\n")
            before = tree_state(root)
            with self.assertRaisesRegex(wa.Refused, "changed content"):
                wa._recover_transaction(root)
            self.assertEqual(tree_state(root), before)

    def test_recovery_rejects_unknown_file_in_transaction_state(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))

            def crash(event, _relative):
                if event == "after_write":
                    raise KeyboardInterrupt()

            with self.assertRaises(KeyboardInterrupt):
                wa.stage(root, _hook=crash)
            write_file(root, wa.STATE_REL + "/unexpected", b"x")
            with self.assertRaisesRegex(wa.Refused, "unexpected|unknown"):
                wa._recover_transaction(root)


class StaticBoundaryTests(unittest.TestCase):
    def test_python_tool_uses_only_local_stdlib_file_apis(self):
        source = SCRIPT.read_text(encoding="utf-8")
        tree = ast.parse(source)
        imports: set[str] = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        self.assertTrue(
            imports
            <= {
                "__future__",
                "argparse",
                "hashlib",
                "json",
                "os",
                "pathlib",
                "re",
                "stat",
                "sys",
                "tempfile",
                "typing",
            }
        )
        for forbidden in (
            "subprocess",
            "socket",
            "urllib",
            "http.client",
            "os.system",
            "os.popen",
            "Popen(",
        ):
            self.assertNotIn(forbidden, source)
        self.assertTrue(all(relative.startswith(wa.TARGET_DIR + "/") for relative in wa.MANAGED_RELS))

    def test_shell_probe_is_read_only_and_has_no_device_mutators(self):
        text = PROBE.read_text(encoding="utf-8")
        executable = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        joined = "\n".join(executable)
        for forbidden in (
            "wifi reload",
            "wifi config",
            "network.wireless retry",
            "rmmod",
            "modprobe",
            "reboot",
            "poweroff",
            "brctl addif",
            "hostapd /",
        ):
            self.assertNotIn(forbidden, joined)
        self.assertNotIn(">\"$R", joined)
        self.assertNotIn(" > $R", joined)
        self.assertNotIn("sed -i", joined)
        self.assertNotIn("rm -", joined)

    def test_hotspot_compat_remains_the_live_ufi_route_owner(self):
        hotspot = (NX_ROOT / "hotspot-compat/hotspot.uc").read_text(encoding="utf-8")
        standard = (NX_ROOT / "hotspot-compat/hotspot-standard-uci.uc").read_text(
            encoding="utf-8"
        )
        bridge = (NX_ROOT / "hotspot-compat/hotspot-bridge.uc").read_text(
            encoding="utf-8"
        )
        self.assertIn("NX302J_HOTSPOT_COMPAT_V1", hotspot)
        self.assertIn("DEPRECATED", hotspot)
        self.assertNotIn("loadfile", hotspot)
        self.assertIn("NX302J standard UCI/netifd hotspot backend.", standard)
        self.assertIn("radio0", standard)
        self.assertIn("default_radio0", standard)
        self.assertIn("export function ufi_fields", hotspot)
        self.assertIn("export function ufi_action", hotspot)
        for action in wa.UFI_ACTIONS:
            self.assertIn("'" + action + "'", plane := standard)
        self.assertNotIn("import * as uci", bridge)


def shell_available() -> str | None:
    candidates = [
        r"C:\Program Files\Git\bin\sh.exe",
        r"C:\Program Files\Git\bin\bash.exe",
        "/bin/sh",
        shutil.which("sh"),
        shutil.which("bash"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


class ShellProbeTests(unittest.TestCase):
    def _write_executable(self, path: Path, text: str) -> None:
        path.write_text(text, encoding="utf-8", newline="\n")
        if os.name != "nt":
            os.chmod(path, 0o755)

    def _run_probe(
        self,
        root: Path,
        *,
        ubus_output: str = "hostapd.wlan0\nnetwork.wireless\n",
        hostapd_json: str = '{"status":"ENABLED","ssid":"MustNotPrint"}\n',
        wireless_json: str = "{}\n",
        port_open: bool = True,
    ) -> str:
        shell = shell_available()
        if shell is None:
            self.skipTest("no POSIX shell available")
        with tempfile.TemporaryDirectory() as tools_dir:
            tools = Path(tools_dir)
            ubus = tools / "ubus"
            self._write_executable(
                ubus,
                "#!/bin/sh\n"
                'if [ "$1" = "list" ]; then\n'
                f"    printf '%s' '{ubus_output}'\n"
                'elif [ "$1" = "call" ] && [ "$2" = "hostapd.wlan0" ]; then\n'
                f"    printf '%s' '{hostapd_json}'\n"
                'elif [ "$1" = "call" ] && [ "$2" = "network.wireless" ]; then\n'
                f"    printf '%s' '{wireless_json}'\n"
                "fi\n",
            )
            ss = tools / "ss"
            listen = (
                "LISTEN 0 32 0.0.0.0:2333 0.0.0.0:*\n"
                if port_open
                else "LISTEN 0 32 0.0.0.0:2334 0.0.0.0:*\n"
            )
            self._write_executable(
                ss,
                "#!/bin/sh\n"
                "printf '%s' 'State Recv-Q Send-Q Local Address:Port Peer Address:Port\n"
                + listen
                + "'\n",
            )
            environment = os.environ.copy()
            environment.update(
                {
                    "NX_WIFI_ALIGN_ROOT": root.as_posix(),
                    "WIFI_ALIGN_UBUS": ubus.as_posix(),
                    "WIFI_ALIGN_TIMEOUT": "",
                    "WIFI_ALIGN_SHA256SUM": "sha256sum",
                    "WIFI_ALIGN_SS": ss.as_posix(),
                }
            )
            completed = subprocess.run(
                [shell, PROBE.as_posix()],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=environment,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr + completed.stdout)
            return completed.stdout

    @staticmethod
    def _key_values(output: str) -> dict[str, str]:
        result = {}
        for line in output.splitlines():
            if "=" in line:
                key, value = line.split("=", 1)
                result[key] = value
        return result

    def test_probe_reports_ready_standalone_and_ufi_discovery_without_secrets(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            add_hotspot_compat(root)
            write_file(root, "sys/module/sprd_wlan_combo/.keep", b"")
            write_file(root, "sys/module/wcn_bsp/.keep", b"")
            write_file(root, "sys/class/net/wlan0/.keep", b"")
            write_file(root, "sys/class/net/br-lan/brif/wlan0/.keep", b"")
            before = tree_state(root)
            output = self._run_probe(root)
            values = self._key_values(output)
            self.assertEqual(tree_state(root), before)
            self.assertEqual(values["hardware_verified"], "0")
            self.assertEqual(values["profile_ok"], "1")
            self.assertEqual(values["wireless_state"], "standalone-sentinel")
            self.assertEqual(values["hotplug_state"], "standalone-guard")
            self.assertEqual(values["standalone_state_complete"], "1")
            self.assertEqual(values["owner_module_ok"], "1")
            self.assertEqual(values["ufi_adapter_detected"], "hotspot-compat")
            self.assertEqual(values["ufi_discovery_prerequisites"], "1")
            self.assertEqual(values["hostapd_status"], "ENABLED")
            self.assertEqual(values["network_wireless_owner_state"], "empty")
            self.assertEqual(values["hostapd_instances"], "0")
            self.assertEqual(values["port_2333_listening"], "1")
            self.assertEqual(values["module_sprd_wlan_combo_present"], "1")
            self.assertEqual(values["module_wcn_bsp_present"], "1")
            self.assertEqual(values["file_owner_risk"], "0")
            self.assertEqual(values["dual_owner_risk"], "0")
            self.assertEqual(values["safe_standalone_files"], "1")
            self.assertNotIn("MustNotPrint", output)
            self.assertNotIn(SECRET, output)

    def test_probe_reports_legacy_and_nonempty_network_wireless_risks(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(
                Path(directory),
                {
                    wa.WIRELESS: wa.LEGACY_WIRELESS_TEMPLATE,
                    wa.HOTPLUG: wa.UPSTREAM_WIFI_DETECT,
                },
            )
            write_file(root, wa.NM_HOTSPOT, b"[connection]\n")
            output = self._run_probe(
                root,
                wireless_json='{"radio0":{"up":true}}\n',
                port_open=False,
            )
            values = self._key_values(output)
            self.assertEqual(values["wireless_state"], "legacy-disabled-only")
            self.assertEqual(values["hotplug_state"], "upstream-retry")
            self.assertEqual(values["networkmanager_hotspot_conflict"], "1")
            self.assertEqual(values["network_wireless_owner_state"], "nonempty")
            self.assertEqual(values["port_2333_listening"], "0")
            self.assertEqual(values["file_owner_risk"], "1")
            self.assertEqual(values["dual_owner_risk"], "1")
            self.assertEqual(values["safe_standalone_files"], "0")

    def test_probe_handles_absent_ubus_and_partial_ufi_without_failing(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            write_file(
                root,
                wa.UFI_UI_COMPAT,
                b"# not-patched\n",
            )
            shell = shell_available()
            if shell is None:
                self.skipTest("no POSIX shell available")
            environment = os.environ.copy()
            environment.update(
                {
                    "NX_WIFI_ALIGN_ROOT": root.as_posix(),
                    "WIFI_ALIGN_UBUS": "/nonexistent/ubus",
                    "WIFI_ALIGN_TIMEOUT": "",
                    "WIFI_ALIGN_SHA256SUM": "sha256sum",
                    "WIFI_ALIGN_SS": "/nonexistent/ss",
                    "WIFI_ALIGN_NETSTAT": "/nonexistent/netstat",
                }
            )
            completed = subprocess.run(
                [shell, PROBE.as_posix()],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=environment,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            values = self._key_values(completed.stdout)
            self.assertEqual(values["ubus_available"], "0")
            self.assertEqual(values["ufi_adapter_detected"], "partial")
            self.assertEqual(values["network_wireless_owner_state"], "unknown")
            self.assertEqual(values["dual_owner_risk"], "unknown")
            self.assertEqual(values["probe_result"], "ok")

    def test_probe_never_claims_no_dual_owner_when_ubus_is_absent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            shell = shell_available()
            if shell is None:
                self.skipTest("no POSIX shell available")
            environment = os.environ.copy()
            environment.update(
                {
                    "NX_WIFI_ALIGN_ROOT": root.as_posix(),
                    "WIFI_ALIGN_UBUS": "/nonexistent/ubus",
                    "WIFI_ALIGN_TIMEOUT": "",
                    "WIFI_ALIGN_SHA256SUM": "sha256sum",
                    "WIFI_ALIGN_SS": "/nonexistent/ss",
                    "WIFI_ALIGN_NETSTAT": "/nonexistent/netstat",
                }
            )
            completed = subprocess.run(
                [shell, PROBE.as_posix()],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=environment,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            values = self._key_values(completed.stdout)
            self.assertEqual(values["ubus_available"], "0")
            self.assertEqual(values["dual_owner_risk"], "unknown")

    def test_probe_never_claims_no_dual_owner_when_ubus_list_fails(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            shell = shell_available()
            if shell is None:
                self.skipTest("no POSIX shell available")
            failing_ubus = Path(directory) / "ubus"
            self._write_executable(failing_ubus, "#!/bin/sh\nexit 1\n")
            environment = os.environ.copy()
            environment.update(
                {
                    "NX_WIFI_ALIGN_ROOT": root.as_posix(),
                    "WIFI_ALIGN_UBUS": failing_ubus.as_posix(),
                    "WIFI_ALIGN_TIMEOUT": "",
                    "WIFI_ALIGN_SHA256SUM": "sha256sum",
                    "WIFI_ALIGN_SS": "/nonexistent/ss",
                    "WIFI_ALIGN_NETSTAT": "/nonexistent/netstat",
                }
            )
            completed = subprocess.run(
                [shell, PROBE.as_posix()],
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                env=environment,
                check=False,
            )
            self.assertEqual(completed.returncode, 0, completed.stderr)
            values = self._key_values(completed.stdout)
            self.assertEqual(values["ubus_available"], "0")
            self.assertEqual(values["network_wireless_owner_state"], "unknown")
            self.assertEqual(values["dual_owner_risk"], "unknown")


if __name__ == "__main__":
    unittest.main()
