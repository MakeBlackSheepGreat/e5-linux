"""Offline regressions for the NX302J cellular alignment candidate."""
from __future__ import annotations

import ast
import hashlib
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "nx-ipv6-align.py"
API = runpy.run_path(str(SCRIPT))


def write(root: Path, relative: str, data: str | bytes,
          mode: int = 0o644) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    path.write_bytes(raw)
    path.chmod(mode)
    return path


def snapshot(root: Path) -> dict:
    result = {}
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path).replace("\\", "/"))
        elif path.is_file():
            result[relative] = ("file", hashlib.sha256(
                path.read_bytes()).hexdigest())
    return result


NETWORK = """config interface 'loopback'
 option device 'lo'
 option proto 'static'

config device
 option name 'br-lan'
 option type 'bridge'
 option bridge_empty '1'

config interface 'lan'
 option device 'br-lan'
 option proto 'static'
 option ip6assign '60'
 option netmask '255.255.255.0'
 option ipaddr '192.168.77.1'

config interface 'wan'
 option proto 'modemmanager'
 option pdptype 'IPV4V6'
"""

DHCP = """config dnsmasq
 option domain 'lan'
 option resolvfile '/tmp/resolv.conf.d/resolv.conf.auto'

config dhcp 'lan'
 option interface 'lan'
 option start '100'
 option limit '150'
 option leasetime '12h'
 option dhcpv4 'server'
 option dhcpv6 'relay'
 option ra 'relay'
 option ra_slaac '1'
 list ra_flags 'managed-config' 'other-config'
 option ndp 'relay'

config dhcp 'wan'
 option interface 'wan'
 option ignore '1'
 option master '1'
 option ra 'relay'
 option dhcpv6 'relay'
 option ndp 'relay'
"""

FIREWALL = """config defaults
 option input 'REJECT'
 option output 'ACCEPT'
 option forward 'REJECT'

config zone
 option name 'lan'
 option network 'lan'
 option input 'ACCEPT'
 option output 'ACCEPT'
 option forward 'ACCEPT'

config zone
 option name 'wan'
 list network 'wan' 'wan6'
 option input 'REJECT'
 option output 'ACCEPT'
 option forward 'DROP'
 option masq '1'
 option mtu_fix '1'
 option masq6 '1'

config forwarding
 option src 'lan'
 option dest 'wan'
"""


def add_modemmanager(root: Path) -> None:
    write(root, "usr/sbin/ModemManager",
          b"\x7fELF dummy ModemManager unisoc-sipc\n", 0o755)
    write(root, "usr/bin/mmcli", b"#!/bin/sh\nexit 0\n", 0o755)
    write(root, "usr/bin/dbus-daemon", b"\x7fELF dbus\n", 0o755)
    write(root, "etc/init.d/dbus", "#!/bin/sh /etc/rc.common\nSTART=19\n",
          0o755)
    write(root, "etc/init.d/modemmanager",
          "#!/bin/sh /etc/rc.common\nSTART=70\n", 0o755)
    write(
        root,
        "lib/netifd/proto/modemmanager.sh",
        "#!/bin/sh\n"
        "proto_modemmanager_init_config() { :; }\n"
        "# unisoc-apn-selection:\n"
        "# unisoc-pdp-connect-retry:\n"
        "# T551M: preserve initial EPS\n",
        0o755,
    )
    write(
        root,
        "lib/udev/rules.d/77-mm-unisoc-sipc.rules",
        'SUBSYSTEM=="wwan", DRIVERS=="sprd-spipe", '
        'ENV{ID_MM_UNISOC_SIPC}="1"\n'
        'SUBSYSTEM=="net", KERNEL=="sipa_eth0", '
        'ENV{ID_MM_UNISOC_SIPC}="1"\n',
    )


def make_root(base: Path, with_modemmanager: bool = True) -> Path:
    root = base / "root"
    write(root, "etc/e5/device-profile", "nx302j\n")
    write(root, "etc/config/network", NETWORK)
    write(root, "etc/config/dhcp", DHCP)
    write(root, "etc/config/firewall", FIREWALL)
    write(root, "etc/config/unisoc_apn",
          "config profile 'automatic'\n"
          " option name 'SIM default'\n"
          " option pdptype 'IPV4V6'\n")
    write(root, "usr/libexec/unisoc-modem/apn", "old legacy apn\n", 0o755)
    write(root, "usr/libexec/unisoc-modem/apn.uc", "old legacy apn.uc\n")
    (root / "etc/rc.d").mkdir(parents=True, exist_ok=True)
    if with_modemmanager:
        add_modemmanager(root)
    return root


def can_symlink(base: Path) -> bool:
    source = base / "symlink-source"
    target = base / "symlink-target"
    source.write_text("x", encoding="utf-8")
    try:
        target.symlink_to(source.name)
    except OSError:
        return False
    target.unlink()
    return True


class CandidatePlanTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="nx-ipv6-align-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = make_root(self.base)

    def test_plan_is_read_only_and_matches_changxing60_shape(self):
        before = snapshot(self.root)
        report, actions, root = API["build_plan"](self.root)
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertEqual(root, self.root.resolve())
        self.assertEqual(snapshot(self.root), before)
        self.assertFalse(report.get("applied"))
        details = report["details"]
        self.assertEqual(details["network"]["proto_before"], "modemmanager")
        self.assertEqual(details["network"]["proto_after"], "modemmanager")
        self.assertEqual(details["network"]["apn_policy"], "auto")
        self.assertEqual(details["network"]["iptype"], "ipv4v6")
        self.assertEqual(details["network"]["lan_ip6assign"], "64")
        self.assertEqual(details["dhcp"]["lan_ra"], "server")
        self.assertEqual(details["dhcp"]["lan_dhcpv6"], "server")
        self.assertEqual(details["dhcp"]["lan_ndp"], "disabled")
        self.assertEqual(details["dhcp"]["lan_ra_flags"], ["other-config"])
        self.assertEqual(details["firewall"]["wan_zone_networks"],
                         ["wan", "wan_6"])
        paths = {item.path for item in actions}
        self.assertIn("etc/config/network", paths)
        self.assertIn("etc/config/dhcp", paths)
        self.assertIn("etc/config/firewall", paths)
        for relative, _, _ in API["ASSETS"]:
            self.assertIn(relative, paths)

    def test_netifd_usb0_without_hotplug_is_blocked_without_writes(self):
        for index, ports in enumerate(
            (" list ports 'usb0'\n", " option ports 'usb0'\n")
        ):
            with self.subTest(ports=ports.strip()):
                root = make_root(self.base / ("danger-" + str(index)))
                network = root / "etc/config/network"
                network.write_text(
                    network.read_text(encoding="utf-8").replace(
                        " option bridge_empty '1'\n",
                        " option bridge_empty '1'\n" + ports,
                    ),
                    encoding="utf-8",
                )
                before = snapshot(root)
                report, _, _ = API["build_plan"](root)
                self.assertEqual(report["status"], "blocked")
                self.assertIn(
                    "dangerous-usb0-ownership: "
                    "netifd-port-without-hotplug",
                    report["blockers"],
                )
                blocked = API["apply_candidate"](root, "must-not-write")
                self.assertEqual(blocked["status"], "blocked")
                self.assertIsNone(blocked["transaction"])
                self.assertEqual(snapshot(root), before)

    def test_netifd_usb0_is_allowed_when_hotplug_owner_is_present(self):
        network = self.root / "etc/config/network"
        network.write_text(
            network.read_text(encoding="utf-8").replace(
                " option bridge_empty '1'\n",
                " option bridge_empty '1'\n list ports 'usb0'\n",
            ),
            encoding="utf-8",
        )
        write(
            self.root,
            "etc/hotplug.d/iface/10-e5-usb0",
            "#!/bin/sh\nexit 0\n",
            0o644,
        )
        report, _, _ = API["build_plan"](self.root)
        self.assertEqual(report["status"], "ready", report["blockers"])

    def test_network_patch_preserves_unrelated_sections_and_credentials(self):
        original = """config interface 'lan'
 option proto 'static'
 option ip6assign '60'
 option ipaddr '192.168.77.1'

config interface 'wan'
 option proto 'modemmanager'
 option apn 'corp.example'
 option username 'private-user'
 option password 'TOPSECRET'
 option pdptype 'IPV4V6'
 option peerdns '1'

config route
 option interface 'lan'
 option target '10.0.0.0/8'
"""
        updated, info, blockers = API["patch_network"](original)
        self.assertEqual(blockers, [])
        self.assertEqual(info["apn_policy"], "explicit")
        for expected in (
            "option proto 'modemmanager'",
            "option device 'unisoc-sipc'",
            "option apn_auto '0'",
            "option iptype 'ipv4v6'",
            "option init_epsbearer 'keep'",
            "option sourcefilter '0'",
            "option apn 'corp.example'",
            "option username 'private-user'",
            "option password 'TOPSECRET'",
            "option peerdns '1'",
            "option ip6assign '64'",
            "config route",
            "option target '10.0.0.0/8'",
        ):
            self.assertIn(expected, updated)
        self.assertNotIn("pdptype", updated)
        self.assertEqual(updated.count("config interface 'wan'"), 1)

    def test_pinned_zero_auto_is_preserved_without_inventing_an_apn(self):
        original = NETWORK.replace(
            " option pdptype 'IPV4V6'\n",
            " option pdptype 'IPV4V6'\n option apn_auto '0'\n")
        updated, info, blockers = API["patch_network"](original)
        self.assertEqual(blockers, [])
        self.assertEqual(info["apn_policy"], "pinned-default")
        self.assertIn("option apn_auto '0'", updated)
        self.assertNotIn("option apn '", updated)

    def test_blank_apn_option_is_removed_only_for_auto_policy(self):
        original = NETWORK.replace(
            " option pdptype 'IPV4V6'\n",
            " option pdptype 'IPV4V6'\n option apn ''\n")
        updated, info, blockers = API["patch_network"](original)
        self.assertEqual(blockers, [])
        self.assertEqual(info["apn_policy"], "auto")
        self.assertNotIn("option apn ''", updated)
        self.assertIn("option apn_auto '1'", updated)

    def test_foreign_proto_or_device_blocks_without_rewriting(self):
        for old, new, issue in (
            ("option proto 'modemmanager'", "option proto 'dhcp'", "foreign-wan-proto"),
            ("option proto 'modemmanager'",
             "option proto 'modemmanager'\n option device 'eth9'",
             "foreign-wan-device"),
        ):
            original = NETWORK.replace(old, new)
            updated, _, blockers = API["patch_network"](original)
            self.assertEqual(updated, original)
            self.assertIn(issue, blockers)

    def test_standard_wan6_is_removed_but_custom_wan6_is_protected(self):
        standard = NETWORK + (
            "\nconfig interface 'wan6'\n"
            " option proto 'dhcpv6'\n"
            " option device '@wan'\n"
            " option reqaddress 'try'\n"
            " option reqprefix 'auto'\n"
        )
        updated, info, blockers = API["patch_network"](standard)
        self.assertEqual(blockers, [])
        self.assertTrue(info["wan6_removed"])
        self.assertNotIn("config interface 'wan6'", updated)

        custom = standard.replace(
            " option reqprefix 'auto'\n",
            " option reqprefix 'auto'\n option username 'custom'\n")
        updated, _, blockers = API["patch_network"](custom)
        self.assertEqual(updated, custom)
        self.assertIn("custom-network-wan6", blockers)

    def test_duplicate_named_sections_block(self):
        duplicate = NETWORK + (
            "\nconfig interface 'wan'\n option proto 'modemmanager'\n")
        updated, _, blockers = API["patch_network"](duplicate)
        self.assertEqual(updated, duplicate)
        self.assertIn("duplicate-interface-wan", blockers)

    def test_firewall_preserves_extra_zone_networks_and_dhcp_wan(self):
        firewall = FIREWALL.replace(
            " list network 'wan' 'wan6'",
            " list network 'wan' 'wan6' 'guest' 'wan_6'")
        updated, info, blockers = API["patch_firewall"](firewall)
        self.assertEqual(blockers, [])
        self.assertEqual(info["wan_zone_networks"],
                         ["wan", "wan_6", "guest"])
        self.assertEqual(updated.count("list network"), 3)
        self.assertNotIn("'wan6'", updated)
        self.assertIn(" option name 'lan'", updated)

        dhcp, info, blockers = API["patch_dhcp"](DHCP)
        self.assertEqual(blockers, [])
        self.assertIn("config dhcp 'wan'", dhcp)
        self.assertIn(" option master '1'", dhcp)
        self.assertIn(" list ra_flags 'other-config'", dhcp)
        self.assertNotIn("managed-config", dhcp)
        self.assertEqual(dhcp.count("option ra 'server'"), 1)
        self.assertEqual(dhcp.count("option ra 'relay'"), 1)
        self.assertEqual(dhcp.count("option dhcpv6 'server'"), 1)
        self.assertEqual(dhcp.count("option dhcpv6 'relay'"), 1)
        self.assertEqual(dhcp.count("option ndp 'disabled'"), 1)
        self.assertEqual(dhcp.count("option ndp 'relay'"), 1)
        self.assertIn("option start '100'", dhcp)
        self.assertIn("option limit '150'", dhcp)

    def test_crlf_config_is_preserved(self):
        for function, text in (
            (API["patch_network"], NETWORK),
            (API["patch_dhcp"], DHCP),
            (API["patch_firewall"], FIREWALL),
        ):
            original = text.replace("\n", "\r\n")
            updated, _, blockers = function(original)
            self.assertEqual(blockers, [])
            self.assertNotIn("\n", updated.replace("\r\n", ""))

    def test_missing_modemmanager_assets_block_without_writes(self):
        root = make_root(self.base / "without-mm", with_modemmanager=False)
        before = snapshot(root)
        report, _, _ = API["build_plan"](root)
        self.assertEqual(report["status"], "blocked")
        joined = "\n".join(report["blockers"])
        self.assertIn("missing-modemmanager-asset: usr/sbin/ModemManager", joined)
        self.assertIn("missing-modemmanager-asset: usr/bin/mmcli", joined)
        self.assertIn("missing-modemmanager-asset: "
                      "lib/netifd/proto/modemmanager.sh", joined)
        self.assertIn("missing-unisoc-modemmanager-plugin", joined)
        self.assertEqual(snapshot(root), before)
        self.assertEqual(API["apply_candidate"](root, "blocked")["status"],
                         "blocked")
        self.assertEqual(snapshot(root), before)

    def test_partial_modemmanager_hooks_are_rejected(self):
        proto = self.root / "lib/netifd/proto/modemmanager.sh"
        proto.write_text("proto_modemmanager_init_config() { :; }\n",
                         encoding="utf-8")
        report, _, _ = API["build_plan"](self.root)
        joined = "\n".join(report["blockers"])
        self.assertIn("missing-modemmanager-hook: # unisoc-apn-selection:",
                      joined)
        self.assertIn("missing-modemmanager-hook: # unisoc-pdp-connect-retry:",
                      joined)
        self.assertIn("missing-modemmanager-hook: T551M: preserve initial EPS",
                      joined)

    def test_live_legacy_services_and_runtime_markers_block(self):
        for service in (
            "legacy-atd", "legacy-network-recovery", "legacy-ndp",
            "legacy-post", "legacy-sipa",
        ):
            link = self.root / "etc/rc.d" / ("S19" + service)
            link.symlink_to("../init.d/" + service)
        write(self.root, "run/legacy-at/cmd", "fifo snapshot\n")
        write(self.root, "run/legacycell-wan.events", "runtime\n")
        before = snapshot(self.root)
        report, _, _ = API["build_plan"](self.root)
        self.assertEqual(report["status"], "blocked")
        joined = "\n".join(report["blockers"])
        self.assertIn("legacy-owner-enabled: etc/rc.d/S19legacy-atd", joined)
        self.assertIn("legacy-owner-enabled: etc/rc.d/S19legacy-post", joined)
        self.assertIn("legacy-owner-runtime: run/legacy-at", joined)
        self.assertIn("legacy-owner-runtime: run/legacycell-wan.events", joined)
        self.assertEqual(snapshot(self.root), before)

    def test_wrong_profile_and_filesystem_root_are_refused(self):
        wrong = self.base / "wrong"
        write(wrong, "etc/e5/device-profile", "changxing60\n")
        with self.assertRaisesRegex(API["AlignError"], "nx302j"):
            API["build_plan"](wrong)
        root = Path("/")
        if root.resolve().parent == root.resolve():
            with self.assertRaisesRegex(API["AlignError"], "filesystem root"):
                API["build_plan"](root)

    def test_script_has_no_process_network_or_device_imports(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        forbidden = {"subprocess", "socket", "urllib", "http", "requests",
                     "paramiko"}
        self.assertFalse(imports & forbidden, imports & forbidden)


class CandidateTransactionTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="nx-ipv6-align-tx-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.root = make_root(self.base)
        if not can_symlink(self.base):
            self.skipTest("symlink creation is not available on this host")

    def test_apply_matches_upstream_assets_and_rollback_restores_bytes(self):
        tracked = snapshot(self.root)
        report = API["apply_candidate"](self.root, "align-001")
        self.assertEqual(report["status"], "applied", report["blockers"])
        self.assertEqual(report["transaction"], "align-001")
        self.assertEqual(report["applied_actions"], len(report["changes"]))

        network = (self.root / "etc/config/network").read_text(encoding="utf-8")
        for expected in (
            "option proto 'modemmanager'",
            "option device 'unisoc-sipc'",
            "option apn_auto '1'",
            "option iptype 'ipv4v6'",
            "option metric '10'",
            "option signalrate '30'",
            "option disable_modem '0'",
            "option init_epsbearer 'keep'",
            "option sourcefilter '0'",
            "option ip6assign '64'",
            "option ipaddr '192.168.77.1'",
        ):
            self.assertIn(expected, network)
        self.assertNotIn("pdptype", network)

        dhcp = (self.root / "etc/config/dhcp").read_text(encoding="utf-8")
        self.assertIn("option ra 'server'", dhcp)
        self.assertIn("option dhcpv6 'server'", dhcp)
        self.assertIn("option ndp 'disabled'", dhcp)
        self.assertIn("list ra_flags 'other-config'", dhcp)
        self.assertNotIn("managed-config", dhcp)

        firewall = (self.root / "etc/config/firewall").read_text(
            encoding="utf-8")
        self.assertIn("list network 'wan'", firewall)
        self.assertIn("list network 'wan_6'", firewall)
        self.assertNotIn("'wan6'", firewall)

        for relative, source_relative, _ in API["ASSETS"]:
            expected = API["_asset_bytes"](source_relative)
            self.assertEqual((self.root / relative).read_bytes(), expected)
        apn = (self.root / "usr/libexec/unisoc-modem/apn").read_text(
            encoding="utf-8")
        self.assertIn("mmcli", apn)
        self.assertIn("Shared APN entrypoint", apn)
        recovery = (
            self.root / "usr/libexec/e5-network-recovery").read_text(
                encoding="utf-8")
        self.assertIn("class Recovery", recovery)
        self.assertIn("NO_DEVICE", recovery)
        roaming = (
            self.root / "usr/libexec/unisoc-modem/roaming").read_text(
                encoding="utf-8")
        self.assertIn("ModemManager remains the only AT/bearer owner",
                      roaming)
        self.assertIn("allow_roaming", roaming)
        radio_allowed = (
            self.root / "usr/libexec/unisoc-modem/radio-allowed").read_text(
                encoding="utf-8")
        self.assertIn("/etc/e5/sim-radio", radio_allowed)

        for relative, target in API["SERVICE_LINKS"]:
            path = self.root / relative
            self.assertTrue(path.is_symlink(), relative)
            self.assertEqual(os.readlink(path).replace("\\", "/"), target)
        self.assertTrue(
            (self.root / "etc/nx-ipv6-align/transactions/align-001/"
             "manifest.json").is_file())

        rolled = API["rollback_candidate"](self.root, "align-001")
        self.assertEqual(rolled["status"], "rolled-back", rolled["blockers"])
        for relative, original in tracked.items():
            path = self.root / relative
            if original[0] == "file":
                self.assertEqual(
                    hashlib.sha256(path.read_bytes()).hexdigest(),
                    original[1], relative)
            else:
                self.assertTrue(path.is_symlink(), relative)
                self.assertEqual(os.readlink(path).replace("\\", "/"),
                                 original[1])
        for relative, _, _ in API["ASSETS"]:
            if relative not in tracked:
                self.assertFalse(os.path.lexists(self.root / relative),
                                 relative)
        for relative, _ in API["SERVICE_LINKS"]:
            self.assertFalse(os.path.lexists(self.root / relative), relative)
        manifest = json.loads((
            self.root / "etc/nx-ipv6-align/transactions/align-001/"
            "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(manifest["state"], "rolled-back")

    def test_second_apply_is_idempotent_and_does_not_new_transaction(self):
        first = API["apply_candidate"](self.root, "align-one")
        self.assertEqual(first["status"], "applied", first["blockers"])
        after_first = snapshot(self.root)
        second = API["apply_candidate"](self.root, "align-two")
        self.assertEqual(second["status"], "unchanged", second["blockers"])
        self.assertIsNone(second["transaction"])
        self.assertEqual(snapshot(self.root), after_first)
        status = API["transaction_status"](self.root)
        self.assertEqual([item["transaction"] for item in
                          status["transactions"]], ["align-one"])

    def test_rollback_refuses_modified_files_and_changes_nothing(self):
        report = API["apply_candidate"](self.root, "align-edit")
        self.assertEqual(report["status"], "applied", report["blockers"])
        network = self.root / "etc/config/network"
        network.write_bytes(network.read_bytes() + b"# post-apply edit\n")
        before = snapshot(self.root)
        blocked = API["rollback_candidate"](self.root, "align-edit")
        self.assertEqual(blocked["status"], "blocked")
        self.assertIn("modified-since-apply: etc/config/network",
                      blocked["blockers"])
        self.assertEqual(snapshot(self.root), before)

    def test_explicit_apn_and_password_remain_unchanged_and_unreported(self):
        original = NETWORK.replace(
            " option pdptype 'IPV4V6'\n",
            " option pdptype 'IPV4V6'\n"
            " option apn 'private.example'\n"
            " option username 'secret-user'\n"
            " option password 'TOPSECRET-VALUE'\n")
        (self.root / "etc/config/network").write_text(original,
                                                       encoding="utf-8")
        report = API["apply_candidate"](self.root, "align-private")
        self.assertEqual(report["status"], "applied", report["blockers"])
        public = json.dumps(report, ensure_ascii=False)
        self.assertNotIn("TOPSECRET-VALUE", public)
        self.assertNotIn("secret-user", public)
        updated = (self.root / "etc/config/network").read_text(
            encoding="utf-8")
        self.assertEqual(report["details"]["network"]["apn_policy"],
                         "explicit")
        for expected in (
            "option apn_auto '0'",
            "option apn 'private.example'",
            "option username 'secret-user'",
            "option password 'TOPSECRET-VALUE'",
        ):
            self.assertIn(expected, updated)
        self.assertNotIn("TOPSECRET-VALUE", json.dumps(
            API["build_plan"](self.root)[0], ensure_ascii=False))

    def test_symlink_target_conflicts_are_blocked_before_any_write(self):
        conflict = self.root / "etc/rc.d/S96e5-network-recovery"
        conflict.symlink_to("../init.d/something-else")
        before = snapshot(self.root)
        report = API["apply_candidate"](self.root, "must-block")
        self.assertEqual(report["status"], "blocked")
        self.assertIn("foreign-service-link: "
                      "etc/rc.d/S96e5-network-recovery", report["blockers"])
        self.assertEqual(snapshot(self.root), before)

    def test_existing_correct_links_are_not_rewritten(self):
        for relative, target in API["SERVICE_LINKS"]:
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.symlink_to(target)
        report, actions, _ = API["build_plan"](self.root)
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertFalse(any(item.kind == "symlink" for item in actions))

    def test_cli_json_and_exit_codes(self):
        planned = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT),
             "plan", "--root", str(self.root), "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(planned.returncode, 0, planned.stderr)
        self.assertEqual(json.loads(planned.stdout)["status"], "ready")

        applied = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT),
             "apply", "--root", str(self.root),
             "--transaction", "cli-one", "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(applied.returncode, 0, applied.stderr)
        self.assertEqual(json.loads(applied.stdout)["status"], "applied")

        rolled = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT),
             "rollback", "--root", str(self.root),
             "--transaction", "cli-one", "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(rolled.returncode, 0, rolled.stderr)
        self.assertEqual(json.loads(rolled.stdout)["status"], "rolled-back")

        missing = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT),
             "plan", "--root", str(self.base / "missing"), "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stdout)["status"], "error")


if __name__ == "__main__":
    unittest.main()
