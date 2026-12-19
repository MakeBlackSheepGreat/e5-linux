from __future__ import annotations

import ast
import base64
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import wireless_uci_align as align  # noqa: E402


WORKSPACE = HERE.parents[3]
PROBE = HERE / "probe-readonly.sh"
CAPTURE = HERE / "capture-live-readonly.ps1"
SCRIPT = HERE / "wireless_uci_align.py"
UCODE = HERE / "nx_wireless_uci_bridge.uc"
HARNESS = HERE / "ucode_harness.cjs"
LIVE_PROBE = HERE / "artifacts" / "live-readonly-20261218.txt"
UPSTREAM_FIRSTBOOT = (
    WORKSPACE / "e5-linux/openwrt/overlay/etc/uci-defaults/91-e5-wireless"
)
UPSTREAM_HOTSPOT = (
    WORKSPACE
    / "e5-linux/openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc"
)
# Constructed at runtime so no credential-shaped literal is stored in the repo.
SECRET = "unit-" + "fixture-" + "placeholder"


def live_sample() -> dict:
    return align.parse_probe(LIVE_PROBE.read_text(encoding="utf-8"))


def scalar(sample: dict, name: str, value: object) -> None:
    sample["scalars"][name] = str(value)


def section_json(sample: dict, name: str, value: object) -> None:
    sample["sections"][name] = json.dumps(value, ensure_ascii=False)


def build_report_for(sample: dict) -> dict:
    return align.evaluate_sample(sample)


class LiveObservationTests(unittest.TestCase):
    def test_live_probe_fixture_is_sanitized_and_complete(self) -> None:
        text = LIVE_PROBE.read_text(encoding="utf-8")
        sample = align.parse_probe(text)
        self.assertEqual(sample["scalars"]["probe_root"], "live")
        self.assertEqual(sample["scalars"]["profile"], "nx302j")
        self.assertEqual(sample["scalars"]["kernel"], "6.18.54-nx302j-lts3")
        for name in (
            "UCI_WIRELESS",
            "UBUS_NETWORK_WIRELESS_STATUS",
            "UBUS_HOSTAPD_WLAN0_STATUS",
            "IW_DEV_WLAN0_INFO",
            "BRCTL_SHOW_BR_LAN",
            "UCI_DHCP_SUBSET",
            "HOSTAPD_CONFIG_WHITELIST",
        ):
            self.assertIn(name, sample["sections"])
        self.assertNotIn("wpa_passphrase", text)
        self.assertNotIn("PSK=", text)
        self.assertNotIn("link/ether", text)
        status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
        self.assertEqual(status["bssid"], "<redacted>")

    def test_live_sample_is_safe_and_observations_match_all_sources(self) -> None:
        report = build_report_for(live_sample())
        self.assertEqual(report["status"], "ready_for_projection")
        self.assertTrue(report["safe_to_project"])
        self.assertTrue(report["hardware_verified"])
        self.assertFalse(report["raw_standard_uci_aligned"])
        self.assertEqual(report["safety"]["blockers"], [])
        self.assertIn(
            "board_wlan_claim_present_blocks_real_uci_installation",
            report["safety"]["warnings"],
        )
        self.assertFalse(report["safety"]["real_uci_installation_allowed"])
        self.assertFalse(report["safety"]["hardware_write_performed"])
        self.assertFalse(report["safety"]["wlan_module_actions_performed"])

        observed = report["observed"]
        self.assertTrue(observed["raw_uci_wireless"]["empty"])
        self.assertEqual(
            observed["raw_uci_wireless"]["config_sha256"],
            align.WIRELESS_SENTINEL_SHA256,
        )
        self.assertEqual(observed["raw_uci_wireless"]["config_size"], 33)
        self.assertTrue(observed["raw_network_wireless"]["empty"])
        self.assertTrue(observed["ownership"]["healthy"])
        self.assertTrue(observed["ownership"]["board_wlan_claim_present"])
        self.assertFalse(observed["ownership"]["firstboot_hazard"])

        hostapd = observed["hostapd"]
        self.assertEqual(hostapd["status"], "ENABLED")
        self.assertEqual(hostapd["driver"], "nl80211")
        self.assertEqual(hostapd["phy"], "phy0")
        self.assertEqual(hostapd["channel"], 36)
        self.assertEqual(hostapd["freq_mhz"], 5180)
        self.assertEqual(hostapd["process_count"], 1)
        self.assertEqual(hostapd["managed_process_count"], 1)
        self.assertEqual(
            hostapd["security"]["derived_uci_encryption"], "psk2+ccmp"
        )

        iw = observed["iw"]
        self.assertEqual(iw["interface"], "wlan0")
        self.assertEqual(iw["type"], "AP")
        self.assertEqual(iw["channel"], 36)
        self.assertEqual(iw["freq"], 5180)
        self.assertEqual(iw["width_mhz"], 80)
        self.assertEqual(iw["reg_country"], "CN")
        self.assertEqual(iw["phy0_path"], align.EXPECTED_PHY_PATH)
        self.assertEqual(iw["sysfs_wlan_driver"], "wlan")

        bridge = observed["bridge"]
        self.assertTrue(bridge["wlan0_member"])
        self.assertEqual(bridge["wlan0_master"], "br-lan")
        self.assertEqual(bridge["wlan0_operstate"], "up")
        self.assertIn("wlan0", bridge["brlan_members"])
        self.assertIn("usb0", bridge["brlan_members"])
        self.assertTrue(bridge["network_lan_configured"])

        dhcp = observed["dhcp"]
        self.assertGreaterEqual(dhcp["dnsmasq_processes"], 1)
        self.assertTrue(dhcp["lease_file_present"])
        self.assertEqual(dhcp["lease_count"], 2)
        self.assertEqual(dhcp["lan_interface"], "lan")
        self.assertEqual(dhcp["lan_dhcpv4"], "server")

        projection = report["projection"]
        self.assertFalse(projection["installable_uci"])
        self.assertFalse(projection["live_uci_sections"])
        self.assertEqual(projection["authority"], "hostapd.wlan0")
        self.assertEqual(projection["radio"]["band"], "5g")
        self.assertEqual(projection["radio"]["channel"], "36")
        self.assertEqual(projection["radio"]["channel_number"], 36)
        self.assertEqual(projection["radio"]["freq_mhz"], 5180)
        self.assertEqual(projection["radio"]["htmode"], "VHT80")
        self.assertEqual(projection["radio"]["country"], "CN")
        self.assertEqual(
            projection["radio"]["path_observed"], align.EXPECTED_PHY_PATH
        )
        self.assertIsNone(projection["radio"]["uci_type"])
        self.assertFalse(projection["radio"]["uci_type_emitted"])
        self.assertIsNone(projection["radio"]["cell_density"])
        self.assertFalse(projection["radio"]["cell_density_emitted"])
        self.assertEqual(projection["interface"]["device"], "radio0")
        self.assertTrue(projection["interface"]["device_is_synthetic_alias"])
        self.assertEqual(projection["interface"]["mode"], "ap")
        self.assertEqual(projection["interface"]["ifname"], "wlan0")
        self.assertEqual(projection["interface"]["network"], "lan")
        self.assertTrue(projection["interface"]["network_is_derived_from_bridge"])
        self.assertEqual(projection["interface"]["encryption"], "psk2+ccmp")
        self.assertFalse(projection["interface"]["key_emitted"])
        self.assertIsNone(projection["interface"]["uapsd"])
        self.assertFalse(projection["interface"]["uapsd_emitted"])
        self.assertIsNone(projection["interface"]["wps_pushbutton"])
        self.assertFalse(projection["interface"]["wps_pushbutton_emitted"])

    def test_upstream_reference_source_matches_the_comparison_model(self) -> None:
        firstboot = UPSTREAM_FIRSTBOOT.read_text(encoding="utf-8")
        for expected in (
            "set wireless.radio0.band='5g'",
            "set wireless.radio0.channel='${E5_WIFI_CHANNEL}'",
            "set wireless.radio0.htmode='VHT80'",
            "set wireless.radio0.country='CN'",
            "set wireless.radio0.cell_density='0'",
            "set wireless.default_radio0=wifi-iface",
            "set wireless.default_radio0.device='radio0'",
            "set wireless.default_radio0.mode='ap'",
            "set wireless.default_radio0.uapsd='0'",
            "set wireless.default_radio0.network='lan'",
            "set wireless.default_radio0.ifname='wlan0'",
            "set wireless.default_radio0.wps_pushbutton='0'",
            "set wireless.default_radio0.encryption='psk2+ccmp'",
        ):
            self.assertIn(expected, firstboot)
        hotspot = UPSTREAM_HOTSPOT.read_text(encoding="utf-8")
        self.assertIn("c.foreach('wireless','wifi-iface'", hotspot)
        self.assertIn("let radio=ap.device", hotspot)
        self.assertIn("c.commit('wireless')", hotspot)
        self.assertIn("(wifi reload)", hotspot)
        fields = {row["field"] for row in build_report_for(live_sample())["comparison"]}
        for expected in (
            "wireless.radio0.type",
            "wireless.radio0.path",
            "wireless.radio0.band",
            "wireless.radio0.channel",
            "wireless.radio0.htmode",
            "wireless.radio0.country",
            "wireless.radio0.cell_density",
            "wireless.default_radio0.device",
            "wireless.default_radio0.network",
            "wireless.default_radio0.encryption",
            "wireless.default_radio0.key",
            "wireless.default_radio0.uapsd",
        ):
            self.assertIn(expected, fields)


class ProjectionArtifactTests(unittest.TestCase):
    def test_uci_projection_is_marked_non_live_and_omits_unverified_fields(self) -> None:
        report = build_report_for(live_sample())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            written = align.write_artifacts(report, output)
            self.assertEqual(set(written), set(align.ARTIFACT_NAMES))
            uci = (output / "wireless.compat.uci").read_text(encoding="utf-8")
            self.assertIn(align.SCHEMA_UCI, uci)
            self.assertIn("NON-LIVE COMPATIBILITY PROJECTION. DO NOT INSTALL OR COMMIT.", uci)
            self.assertIn("config wifi-device 'radio0'", uci)
            self.assertIn(f"option path \"{align.EXPECTED_PHY_PATH}\"", uci)
            self.assertIn('option band "5g"', uci)
            self.assertIn('option channel "36"', uci)
            self.assertIn('option htmode "VHT80"', uci)
            self.assertIn('option country "CN"', uci)
            self.assertIn("option disabled \"0\"", uci)
            self.assertNotRegex(uci, r"(?m)^\s*option\s+type\s")
            self.assertNotRegex(uci, r"(?m)^\s*option\s+cell_density\s")
            self.assertIn("config wifi-iface 'default_radio0'", uci)
            self.assertIn("option device 'radio0'", uci)
            self.assertIn("option mode 'ap'", uci)
            self.assertIn("option ifname 'wlan0'", uci)
            self.assertIn("option network 'lan'", uci)
            self.assertIn('option ssid "NX302J-4BDC"', uci)
            self.assertIn('option encryption "psk2+ccmp"', uci)
            self.assertNotRegex(uci, r"(?m)^\s*option\s+key\s")
            self.assertNotRegex(uci, r"(?m)^\s*option\s+uapsd\s")
            self.assertNotRegex(uci, r"(?m)^\s*option\s+wps_pushbutton\s")
            self.assertIn("Synthetic alias", uci)
            self.assertIn("Wi-Fi key is intentionally omitted", uci)

            compat = json.loads(
                (output / "network-wireless.compat.json").read_text(encoding="utf-8")
            )
            self.assertTrue(compat["synthetic"])
            self.assertTrue(compat["not_netifd"])
            self.assertFalse(compat["installable_as_ubus_response"])
            self.assertEqual(list(compat["status"]), ["radio0"])
            radio = compat["status"]["radio0"]
            self.assertTrue(radio["up"])
            self.assertFalse(radio["pending"])
            self.assertTrue(radio["synthetic"])
            self.assertTrue(radio["not_netifd"])
            self.assertEqual(radio["config"]["band"], "5g")
            self.assertEqual(radio["config"]["channel"], "36")
            self.assertEqual(radio["config"]["htmode"], "VHT80")
            self.assertEqual(radio["config"]["country"], "CN")
            self.assertEqual(len(radio["interfaces"]), 1)
            iface = radio["interfaces"][0]
            self.assertEqual(iface["section"], "default_radio0")
            self.assertEqual(iface["ifname"], "wlan0")
            self.assertEqual(iface["config"]["mode"], "ap")
            self.assertEqual(iface["config"]["network"], "lan")
            self.assertEqual(iface["config"]["encryption"], "psk2+ccmp")
            self.assertNotIn("key", iface["config"])

            manifest = json.loads(
                (output / "manifest.json").read_text(encoding="utf-8")
            )
            self.assertFalse(manifest["real_uci_installation_allowed"])
            for entry in manifest["files"]:
                data = (output / entry["path"]).read_bytes()
                self.assertEqual(hashlib.sha256(data).hexdigest(), entry["sha256"])
                self.assertEqual(len(data), entry["size"])
            ok, errors = align.check_artifacts(report, output)
            self.assertTrue(ok, errors)

    def test_writer_refuses_unmanaged_or_modified_output(self) -> None:
        report = build_report_for(live_sample())
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            align.write_artifacts(report, output)
            (output / "wireless.compat.uci").write_text("tampered\n", encoding="utf-8")
            ok, errors = align.check_artifacts(report, output)
            self.assertFalse(ok)
            self.assertIn("mismatch:wireless.compat.uci", errors)
            with self.assertRaises(align.Refused):
                align.write_artifacts(report, output)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            (output / "unmanaged.txt").write_text("keep", encoding="utf-8")
            with self.assertRaises(align.Refused):
                align.write_artifacts(report, output)

    def test_writer_refuses_system_locations(self) -> None:
        for candidate in (
            Path("/"),
            Path("/etc"),
            Path("/etc/config"),
            Path("/etc/config/wireless"),
            Path("/usr/share/nx-compat"),
            Path("/run/nx-compat"),
        ):
            with self.subTest(candidate=candidate):
                self.assertIsNotNone(align._unsafe_output_reason(candidate))

    def test_secret_values_never_enter_report_or_artifacts(self) -> None:
        sample = live_sample()
        sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] += (
            f"\nwpa_passphrase={SECRET}\nkey={SECRET}\n"
        )
        status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
        status["wpa_passphrase"] = SECRET
        status["key"] = SECRET
        section_json(sample, "UBUS_HOSTAPD_WLAN0_STATUS", status)
        report = build_report_for(sample)
        self.assertTrue(report["safe_to_project"])
        encoded = base64.b64encode(SECRET.encode()).decode()
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory)
            align.write_artifacts(report, output)
            combined = json.dumps(report, ensure_ascii=False)
            for path in output.iterdir():
                combined += path.read_text(encoding="utf-8")
        self.assertNotIn(SECRET, combined)
        self.assertNotIn(encoded, combined)

        raw_sample = live_sample()
        raw_sample["sections"]["UCI_WIRELESS"] = (
            "wireless.radio0=wifi-device\n"
            "wireless.default_radio0=wifi-iface\n"
            f"wireless.default_radio0.key='{SECRET}'\n"
        )
        blocked = build_report_for(raw_sample)
        self.assertEqual(blocked["status"], "blocked")
        self.assertNotIn(SECRET, json.dumps(blocked, ensure_ascii=False))


class SafetyBlockingTests(unittest.TestCase):
    def test_existing_raw_uci_or_nonempty_netifd_is_blocked(self) -> None:
        sample = live_sample()
        sample["sections"]["UCI_WIRELESS"] = "\n".join(
            [
                "wireless.radio0=wifi-device",
                "wireless.radio0.band='5g'",
                "wireless.radio0.channel='36'",
                "wireless.radio0.htmode='VHT80'",
                "wireless.radio0.country='CN'",
                "wireless.radio0.disabled='0'",
                "wireless.default_radio0=wifi-iface",
                "wireless.default_radio0.device='radio0'",
                "wireless.default_radio0.mode='ap'",
                "wireless.default_radio0.network='lan'",
                "wireless.default_radio0.ssid='Other'",
                "wireless.default_radio0.encryption='psk2+ccmp'",
                f"wireless.default_radio0.key='{SECRET}'",
                "wireless.default_radio0.disabled='0'",
            ]
        )
        section_json(
            sample,
            "UBUS_NETWORK_WIRELESS_STATUS",
            {"radio0": {"up": True, "interfaces": []}},
        )
        report = build_report_for(sample)
        self.assertEqual(report["status"], "blocked")
        self.assertFalse(report["safe_to_project"])
        self.assertIn("raw_uci_wireless_sections_present", report["safety"]["blockers"])
        self.assertIn(
            "network_wireless_status_nonempty", report["safety"]["blockers"]
        )
        self.assertTrue(report["raw_standard_uci_aligned"])
        with tempfile.TemporaryDirectory() as directory:
            with self.assertRaises(align.Refused):
                align.write_artifacts(report, Path(directory))

    def test_conflicting_or_missing_evidence_blocks_projection(self) -> None:
        cases: list[tuple[str, callable, str]] = []

        def disabled(sample: dict) -> None:
            status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
            status["status"] = "DISABLED"
            section_json(sample, "UBUS_HOSTAPD_WLAN0_STATUS", status)

        cases.append(("hostapd_hotspot_not_enabled", disabled, "hostapd_hotspot_not_enabled"))

        def ssid_conflict(sample: dict) -> None:
            section = sample["sections"]["IW_DEV_WLAN0_INFO"]
            sample["sections"]["IW_DEV_WLAN0_INFO"] = section.replace(
                "ssid NX302J-4BDC", "ssid DifferentSSID"
            )

        cases.append(("ssid_evidence_conflict", ssid_conflict, "ssid_evidence_conflict"))

        def channel_conflict(sample: dict) -> None:
            status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
            status["channel"] = 44
            section_json(sample, "UBUS_HOSTAPD_WLAN0_STATUS", status)

        cases.append(
            ("channel_evidence_conflict", channel_conflict, "channel_evidence_conflict")
        )

        def htmode_conflict(sample: dict) -> None:
            lines = []
            for line in sample["sections"]["HOSTAPD_CONFIG_WHITELIST"].splitlines():
                if line.startswith("ieee80211ac="):
                    line = "ieee80211ac=0"
                elif line.startswith("ht_capab="):
                    line = "ht_capab=[SHORT-GI-20]"
                lines.append(line)
            sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] = "\n".join(lines)

        cases.append(("htmode_evidence_conflict", htmode_conflict, "htmode_evidence_conflict"))

        def band_conflict(sample: dict) -> None:
            sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] = sample[
                "sections"
            ]["HOSTAPD_CONFIG_WHITELIST"].replace("hw_mode=a", "hw_mode=g")

        cases.append(("band_evidence_conflict", band_conflict, "band_evidence_conflict"))

        def country_conflict(sample: dict) -> None:
            sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] = sample[
                "sections"
            ]["HOSTAPD_CONFIG_WHITELIST"].replace("country_code=CN", "country_code=US")

        cases.append(
            ("country_evidence_conflict", country_conflict, "country_evidence_conflict")
        )

        def bridge_missing(sample: dict) -> None:
            scalar(sample, "bridge_member", 0)
            scalar(sample, "wlan0_master", "")

        cases.append(
            ("wlan0_bridge_path_not_verified", bridge_missing, "wlan0_bridge_path_not_verified")
        )

        def duplicate_hostapd(sample: dict) -> None:
            scalar(sample, "hostapd_process_count", 2)

        cases.append(
            ("hostapd_process_count_not_one", duplicate_hostapd, "hostapd_process_count_not_one")
        )

        def teardown_seen(sample: dict) -> None:
            scalar(sample, "netifd_teardown_log_count", 1)

        cases.append(
            ("netifd_teardown_log_observed", teardown_seen, "netifd_teardown_log_observed")
        )

        def dhcp_down(sample: dict) -> None:
            scalar(sample, "dnsmasq_process_count", 0)

        cases.append(("dhcp_dnsmasq_not_running", dhcp_down, "dhcp_dnsmasq_not_running"))

        def path_missing(sample: dict) -> None:
            scalar(sample, "phy0_path", "")

        cases.append(("phy0_sysfs_path_unverified", path_missing, "phy0_sysfs_path_unverified"))

        # A literal control character is rejected by _valid_ssid.
        def bad_ssid_control(sample: dict) -> None:
            sample["sections"]["IW_DEV_WLAN0_INFO"] = sample["sections"][
                "IW_DEV_WLAN0_INFO"
            ].replace("ssid NX302J-4BDC", "ssid Bad\x01SSID")
            status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
            status["ssid"] = "Bad\x01SSID"
            section_json(sample, "UBUS_HOSTAPD_WLAN0_STATUS", status)
            sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] = sample[
                "sections"
            ]["HOSTAPD_CONFIG_WHITELIST"].replace("ssid=NX302J-4BDC", "ssid=Bad\x01SSID")

        cases.append(("ssid_invalid", bad_ssid_control, "ssid_invalid"))

        def no_encryption(sample: dict) -> None:
            lines = []
            for line in sample["sections"]["HOSTAPD_CONFIG_WHITELIST"].splitlines():
                if line.startswith(
                    (
                        "wpa=",
                        "wpa_key_mgmt=",
                        "rsn_pairwise=",
                        "auth_algs=",
                    )
                ):
                    continue
                lines.append(line)
            sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] = "\n".join(lines)

        cases.append(("encryption_not_projectable", no_encryption, "encryption_not_projectable"))

        for name, mutator, blocker in cases:
            with self.subTest(name=name):
                sample = live_sample()
                mutator(sample)
                report = build_report_for(sample)
                self.assertEqual(report["status"], "blocked")
                self.assertFalse(report["safe_to_project"])
                self.assertIn(blocker, report["safety"]["blockers"])

    def test_owner_isolation_hazards_block_projection(self) -> None:
        mutations = (
            ("wifi_config_sha256", "0" * 64, "wireless_sentinel_mismatch"),
            (
                "hotplug_guard_sha256",
                align.UPSTREAM_HOTPLUG_SHA256,
                "netifd_retry_guard_missing",
            ),
            ("owner_module_sha256", "0" * 64, "owner_module_missing_or_hash_mismatch"),
            ("firstboot_hazard", "1", "upstream_firstboot_wireless_hazard"),
            ("network_manager_hotspot_present", "1", "networkmanager_hotspot_conflict"),
        )
        for key, value, blocker in mutations:
            with self.subTest(key=key):
                sample = live_sample()
                scalar(sample, key, value)
                report = build_report_for(sample)
                self.assertFalse(report["safe_to_project"])
                self.assertIn(blocker, report["safety"]["blockers"])


class CliAndBoundaryTests(unittest.TestCase):
    @staticmethod
    def run_cli(*arguments: object) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), *map(str, arguments)],
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_cli_inspect_evaluate_and_check(self) -> None:
        inspected = self.run_cli("inspect", "--probe", LIVE_PROBE)
        self.assertEqual(inspected.returncode, 0, inspected.stderr)
        report = json.loads(inspected.stdout)
        self.assertEqual(report["status"], "ready_for_projection")
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "compat"
            evaluated = self.run_cli(
                "evaluate", "--probe", LIVE_PROBE, "--output", output
            )
            self.assertEqual(evaluated.returncode, 0, evaluated.stderr)
            self.assertTrue((output / "wireless.compat.uci").is_file())
            checked = self.run_cli("check", "--probe", LIVE_PROBE, "--output", output)
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertTrue(json.loads(checked.stdout)["ok"])

    def test_cli_blocked_probe_does_not_write_artifacts(self) -> None:
        sample = live_sample()
        scalar(sample, "owner_module_sha256", "0" * 64)
        text = ["schema=" + sample["scalars"]["schema"]]
        for key, value in sample["scalars"].items():
            if key != "schema":
                text.append(f"{key}={value}")
        for name, body in sample["sections"].items():
            text.append(f"=== {name} ===")
            text.append(body)
        with tempfile.TemporaryDirectory() as directory:
            probe_path = Path(directory) / "blocked.txt"
            probe_path.write_text("\n".join(text) + "\n", encoding="utf-8")
            output = Path(directory) / "compat"
            result = self.run_cli(
                "evaluate", "--probe", probe_path, "--output", output
            )
            self.assertEqual(result.returncode, 2, result.stderr)
            self.assertFalse(output.exists())
            self.assertIn(
                "owner_module_missing_or_hash_mismatch",
                json.loads(result.stdout)["safety"]["blockers"],
            )

    def test_python_tool_boundary_has_no_device_or_network_api(self) -> None:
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
        self.assertTrue(
            all(name in align.ARTIFACT_NAMES for name in ("manifest.json",))
        )

    def test_probe_is_read_only_and_has_no_device_mutators(self) -> None:
        text = PROBE.read_text(encoding="utf-8")
        executable = [
            line.strip()
            for line in text.splitlines()
            if line.strip() and not line.lstrip().startswith("#")
        ]
        joined = "\n".join(executable)
        for forbidden in (
            "wifireload",
            "wifi reload",
            "wifi config",
            "network.wireless retry",
            "uci set",
            "uci delete",
            "uci commit",
            "uci add",
            "uci batch",
            "rmmod",
            "modprobe",
            "kill ",
            "iw dev wlan0 del",
            "iw phy",
            "ip link set",
            "brctl addif",
            "brctl delif",
            "hostapd /",
            "sed -i",
            "mkdir ",
            "touch ",
            "tee ",
        ):
            self.assertNotIn(forbidden, joined)
        for forbidden in (
            r"(?<![A-Za-z0-9_])cp(?:\.exe)?\s",
            r"(?<![A-Za-z0-9_])mv(?:\.exe)?\s",
            r"(?<![A-Za-z0-9_])rm(?:\.exe)?\s",
        ):
            self.assertIsNone(re.search(forbidden, joined), forbidden)
        for line in executable:
            scrubbed = re.sub(r"\d?>\s*/dev/null", "", line)
            scrubbed = (
                scrubbed.replace("2>&1", "")
                .replace("<redacted>", "")
                .replace("<bridge-id>", "")
            )
            self.assertNotIn(">", scrubbed, line)
        self.assertIn("uci -q show wireless", joined)
        self.assertIn("ubus", joined)
        self.assertIn("hostapd.wlan0", joined)
        self.assertIn("iw reg get", joined)
        self.assertIn("iw dev wlan0 info", joined)
        self.assertIn("brctl", joined)
        self.assertIn("dhcp.leases", joined)

    def test_safe_bridge_ucode_is_read_only(self) -> None:
        text = UCODE.read_text(encoding="utf-8")
        executable = "\n".join(
            line for line in text.splitlines() if not line.lstrip().startswith("//")
        )
        self.assertIn("NX302J_WIRELESS_UCI_COMPAT_BRIDGE_V1", text)
        self.assertIn("const HOSTAPD_OBJECT = 'hostapd.wlan0';", executable)
        self.assertIn("bus.call(HOSTAPD_OBJECT, 'get_status', {})", executable)
        for forbidden in (
            "require('uci')",
            "writefile",
            "mkdir",
            "unlink",
            "rename",
            "chmod",
            "popen",
            "system(",
            "kill ",
            "rmmod",
            "modprobe",
            "wifi reload",
            "wifi config",
            "network.wireless retry",
            "bus.call('network.wireless'",
            "set_hotspot",
            "uci commit",
        ):
            self.assertNotIn(forbidden, executable)
        self.assertIn("synthetic: true", executable)
        self.assertIn("not_netifd: true", executable)
        self.assertIn("live_uci: false", executable)
        self.assertIn("key_exposed: false", executable)
        self.assertIn("uci_type: null", executable)
        self.assertNotIn("wpa_passphrase", executable)

    def test_capture_script_uses_authorized_helper_and_stays_local(self) -> None:
        text = CAPTURE.read_text(encoding="utf-8")
        self.assertIn("tools\\nx302j-ssh.ps1", text)
        self.assertIn("probe-readonly.sh", text)
        self.assertIn("RedirectStandardInput = $true", text)
        self.assertIn("Output must stay under", text)
        for forbidden in (
            "ssh.exe",
            "plink",
            "adb ",
            "wifi reload",
            "wifi config",
            "network.wireless retry",
            "uci set",
            "uci commit",
            "rmmod",
            "modprobe",
        ):
            self.assertNotIn(forbidden, text)


class UcodeHarnessTests(unittest.TestCase):
    @staticmethod
    def run_bridge(
        sample: dict,
        *,
        status: dict | None,
        config_text: str,
        bridge_exists: bool,
        connect_throws: bool = False,
    ) -> dict:
        node = shutil.which("node")
        if node is None:
            raise unittest.SkipTest("node is unavailable for ucode logic harness")
        scenario = {
            "source": UCODE.read_text(encoding="utf-8"),
            "hostapdStatus": status,
            "files": {"/run/mu300-hostapd.conf": config_text},
            "exists": ["/sys/class/net/br-lan/brif/wlan0"] if bridge_exists else [],
            "connectThrows": connect_throws,
        }
        completed = subprocess.run(
            [node, str(HARNESS)],
            input=json.dumps(scenario),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            check=False,
        )
        if completed.returncode != 0:
            raise AssertionError(completed.stderr + completed.stdout)
        return json.loads(completed.stdout)

    def fixture_inputs(self) -> tuple[dict, str]:
        sample = live_sample()
        status = json.loads(sample["sections"]["UBUS_HOSTAPD_WLAN0_STATUS"])
        config_text = sample["sections"]["HOSTAPD_CONFIG_WHITELIST"] + (
            f"\nwpa_passphrase={SECRET}\nkey={SECRET}\n"
        )
        return status, config_text

    def test_ucode_bridge_maps_read_only_standard_shape(self) -> None:
        status, config_text = self.fixture_inputs()
        result = self.run_bridge(
            live_sample(),
            status=status,
            config_text=config_text,
            bridge_exists=True,
        )
        self.assertEqual(result["writeAttempts"], [])
        self.assertEqual(len(result["busCalls"]), 1)
        self.assertEqual(
            result["busCalls"][0],
            {"object": "hostapd.wlan0", "method": "get_status", "args": {}},
        )
        projection = result["projection"]
        self.assertTrue(projection["synthetic"])
        self.assertFalse(projection["live_uci"])
        self.assertTrue(projection["available"])
        self.assertTrue(projection["projectable"])
        self.assertEqual(projection["owner"], "hostapd.wlan0")
        self.assertEqual(projection["ssid"], "NX302J-4BDC")
        self.assertEqual(projection["channel"], 36)
        self.assertEqual(projection["band"], "5g")
        self.assertEqual(projection["htmode"], "VHT80")
        self.assertEqual(projection["country"], "CN")
        self.assertEqual(projection["encryption"], "psk2+ccmp")
        self.assertEqual(projection["driver"], "nl80211")
        self.assertEqual(projection["phy"], "phy0")
        self.assertTrue(projection["bridge_member"])
        self.assertEqual(projection["network"], "lan")
        self.assertEqual(projection["conflicts"], [])
        self.assertIsNone(projection["uci_type"])
        self.assertIsNone(projection["path_observed"])

        wireless = result["wirelessStatus"]
        self.assertEqual(list(wireless), ["radio0"])
        radio = wireless["radio0"]
        self.assertTrue(radio["up"])
        self.assertFalse(radio["pending"])
        self.assertTrue(radio["synthetic"])
        self.assertTrue(radio["not_netifd"])
        self.assertEqual(radio["owner"], "hostapd.wlan0")
        self.assertEqual(radio["config"]["band"], "5g")
        self.assertEqual(radio["config"]["channel"], "36")
        self.assertEqual(radio["config"]["disabled"], "0")
        self.assertEqual(len(radio["interfaces"]), 1)
        iface = radio["interfaces"][0]
        self.assertEqual(iface["section"], "default_radio0")
        self.assertEqual(iface["ifname"], "wlan0")
        self.assertEqual(iface["config"]["mode"], "ap")
        self.assertEqual(iface["config"]["network"], "lan")
        self.assertEqual(iface["config"]["encryption"], "psk2+ccmp")
        self.assertNotIn("key", iface["config"])

        hotspot = result["hotspotConfig"]
        self.assertTrue(hotspot["available"])
        self.assertTrue(hotspot["read_only"])
        self.assertEqual(hotspot["iface"], "default_radio0")
        self.assertEqual(hotspot["radio"], "radio0")
        self.assertEqual(hotspot["device"], "radio0")
        self.assertEqual(hotspot["ssid"], "NX302J-4BDC")
        self.assertIsNone(hotspot["key"])
        self.assertFalse(hotspot["key_exposed"])
        self.assertNotIn(SECRET, json.dumps(result, ensure_ascii=False))

    def test_ucode_bridge_fails_closed_when_owner_unavailable(self) -> None:
        result = self.run_bridge(
            live_sample(),
            status=None,
            config_text="",
            bridge_exists=False,
        )
        self.assertEqual(result["writeAttempts"], [])
        self.assertFalse(result["projection"]["available"])
        self.assertFalse(result["projection"]["projectable"])
        radio = result["wirelessStatus"]["radio0"]
        self.assertFalse(radio["up"])
        self.assertTrue(radio["disabled"])
        self.assertEqual(radio["interfaces"], [])
        self.assertEqual(radio["errors"][0]["code"], "nx_compat_owner_unavailable")
        self.assertFalse(result["hotspotConfig"]["available"])

    def test_ucode_bridge_marks_conflicts_and_never_reports_healthy(self) -> None:
        status, config_text = self.fixture_inputs()
        status["ssid"] = "DifferentSSID"
        result = self.run_bridge(
            live_sample(),
            status=status,
            config_text=config_text,
            bridge_exists=True,
        )
        self.assertIn("ssid", result["projection"]["conflicts"])
        self.assertFalse(result["projection"]["projectable"])
        radio = result["wirelessStatus"]["radio0"]
        self.assertFalse(radio["up"])
        self.assertEqual(radio["interfaces"], [])
        self.assertEqual(result["writeAttempts"], [])

    def test_ucode_bridge_handles_bus_failure_read_only(self) -> None:
        result = self.run_bridge(
            live_sample(),
            status=None,
            config_text="",
            bridge_exists=False,
            connect_throws=True,
        )
        self.assertEqual(result["writeAttempts"], [])
        self.assertFalse(result["projection"]["available"])
        self.assertEqual(result["busCalls"], [])


if __name__ == "__main__":
    unittest.main()
