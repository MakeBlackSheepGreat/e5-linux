"""Offline NX302J ModemManager/Unisoc integration regressions."""
import ast
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import subprocess
import sys
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
SCRIPT = HERE / "mm-lts.py"
API = runpy.run_path(str(SCRIPT))

MODEM_SCRIPT = """#!/bin/sh
proto_modemmanager_init_config() {
\t:
}

modemmanager_connected_method_dhcp_ipv6() {
\tlocal interface="$1"
\tlocal wwan="$2"
\tlocal metric="$3"

\tproto_init_update "${wwan}" 1
\tproto_set_keep 1
\tproto_send_update "${interface}"

\tjson_init
\tjson_add_string name "${interface}_6"
\tjson_add_string proto "dhcpv6"
\tproto_add_dynamic_defaults
\tjson_close_object
}

proto_modemmanager_setup() {
\tlocal bearermethod_ipv6
\tcase "${bearermethod_ipv6}" in
\t\t"dhcp")
\t\t\tmodemmanager_connected_method_dhcp_ipv6 "${interface}" "${beareriface}" "${metric}"
\t\t\t;;
\t\t"static")
\t\t\t: ;;
\tesac
}
"""


def digest(data):
    return hashlib.sha256(data).hexdigest()


def module_blob(release, depends=""):
    return (b"\x7fELF\0dummy\0vermagic=" + release.encode("ascii")
            + b" SMP preempt mod_unload aarch64\0depends="
            + depends.encode("ascii") + b"\0")


def make_candidate(root, release=None, config_extra=(), drop_config=None):
    """Build a small archive-valid candidate with real kernel metadata probes."""
    release = release or API["target_release"]()
    candidate = Path(root) / "candidate"
    candidate.mkdir(parents=True)
    sipc_wwan = module_blob(release, "sipc-core") + (
        b"\0parm=cmd_ring:sbuf ring of the AT command channel "
        b"(default: 1, or 4 for card 1) (int)"
        b"\0parm=urc_ring:receive-only sbuf ring with the URCs "
        b"(default: 0, or 3 for card 1) (int)"
        b"\0parm=drain_rings:receive-only rings to read and drop (array of int)"
    )
    modules = {
        "unisoc-mailbox.ko": module_blob(release),
        "sprd_power_manager.ko": module_blob(release),
        "sipc-core.ko": module_blob(release, "unisoc-mailbox,sprd_power_manager"),
        "sipc_wwan.ko": sipc_wwan,
        "spipe.ko": module_blob(release, "sipc-core"),
        "sipa-core.ko": module_blob(release),
        "sipa_eth.ko": module_blob(release, "sipa-core"),
        "unrelated.ko": module_blob(release),
    }
    config_lines = [
        "CONFIG_WWAN=y",
        "CONFIG_UNISOC_SIPC=m",
        "CONFIG_UNISOC_SIPC_WWAN=m",
        "CONFIG_UNISOC_SIPC_SPIPE=m",
        "CONFIG_UNISOC_SIPA_V3=m",
        "CONFIG_UNISOC_SIPA_ETH=m",
        *config_extra,
    ]
    if drop_config:
        config_lines = [line for line in config_lines if not line.startswith(drop_config + "=")]
    (candidate / "kernel.release").write_text(release + "\n", encoding="utf-8")
    (candidate / "config").write_text("\n".join(config_lines) + "\n", encoding="utf-8")
    names = sorted(modules)
    (candidate / "modules.in-tree").write_text("\n".join(names) + "\n", encoding="utf-8")
    with tarfile.open(candidate / "modules.tar", "w") as archive:
        for name in names:
            info = tarfile.TarInfo("lib/modules/" + release + "/" + name)
            info.size = len(modules[name])
            archive.addfile(info, io.BytesIO(modules[name]))
    files = {
        "config": (candidate / "config").read_bytes(),
        "kernel.release": (candidate / "kernel.release").read_bytes(),
        "modules.in-tree": (candidate / "modules.in-tree").read_bytes(),
        "modules.tar": (candidate / "modules.tar").read_bytes(),
    }
    hashes = {name: digest(data) for name, data in files.items()}
    hashes.update({"modules/" + name: digest(data) for name, data in modules.items()})
    (candidate / "container-support.json").write_text(
        json.dumps({"release": release, "sha256": hashes}, indent=2) + "\n",
        encoding="utf-8")
    return candidate, modules, release


def write(root, relative, data, mode=None):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode("utf-8")
    path.write_bytes(data)
    if mode is not None:
        path.chmod(mode)
    return path


def make_root(root, modules, release):
    root = Path(root)
    write(root, "etc/e5/device-profile", "nx302j\n")
    write(root, "etc/config/network",
          "config interface 'lan'\n option proto 'static'\n option ipaddr '192.168.9.1'\n")
    (root / "etc/rc.d").mkdir(parents=True)
    write(root, "etc/init.d/dbus", "#!/bin/sh /etc/rc.common\nSTART=19\n", 0o755)
    write(root, "etc/init.d/modemmanager",
          "#!/bin/sh /etc/rc.common\nSTART=70\n", 0o755)
    write(root, "usr/sbin/ModemManager", b"\x7fELFdummy ModemManager\n", 0o755)
    write(root, "usr/sbin/e5-modemd", b"modemd\n", 0o755)
    write(root, "usr/bin/mmcli", b"mmcli\n", 0o755)
    write(root, "usr/bin/dbus-daemon", b"dbus-daemon\n", 0o755)
    write(root, "usr/lib/ModemManager/libmm-plugin-unisoc.so", b"\x7fELFuniscoc\n")
    write(root, "lib/netifd/proto/modemmanager.sh",
          MODEM_SCRIPT, 0o755)
    write(root, "lib/udev/rules.d/77-mm-unisoc-sipc.rules",
          'SUBSYSTEM=="wwan", DRIVERS=="sprd-spipe", ENV{ID_MM_UNISOC_SIPC}="1"\n'
          'SUBSYSTEM=="net", KERNEL=="sipa_eth0", ENV{ID_MM_UNISOC_SIPC}="1"\n')
    for name in ("sipc-core.ko", "sipc_wwan.ko", "spipe.ko", "sipa-core.ko",
                 "sipa_eth.ko", "unisoc-mailbox.ko", "sprd_power_manager.ko"):
        write(root, "lib/modules/" + release + "/" + name, modules[name])
    return root


def snapshot(root):
    result = {}
    for path in sorted(Path(root).rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            result[relative] = ("dir", None)
        else:
            result[relative] = ("file", path.read_bytes())
    return result


def set_rings(root, cmd="1", urc="0", drain="3"):
    base = Path(root) / "sys/module/sipc_wwan/parameters"
    base.mkdir(parents=True, exist_ok=True)
    (base / "cmd_ring").write_text(str(cmd) + "\n", encoding="utf-8")
    (base / "urc_ring").write_text(str(urc) + "\n", encoding="utf-8")
    (base / "drain_rings").write_text(str(drain) + "\n", encoding="utf-8")


class Integration(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(prefix="nx302j-mm-")
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)
        self.candidate, self.modules, self.release = make_candidate(self.base)
        self.root = make_root(self.base / "root", self.modules, self.release)

    def test_candidate_rejects_wrong_config_release_and_manifest(self):
        bad_config, _, _ = make_candidate(
            self.base / "bad-config", release=self.release, drop_config="CONFIG_UNISOC_SIPC_WWAN")
        with self.assertRaisesRegex(ValueError, "SIPC/SIPA"):
            API["validate_candidate"](bad_config, release=self.release)
        with self.assertRaisesRegex(ValueError, "release"):
            API["validate_candidate"](self.candidate, release="9.9.9-not-nx302j")
        manifest = self.candidate / "container-support.json"
        data = json.loads(manifest.read_text(encoding="utf-8"))
        data["sha256"]["modules/sipc_wwan.ko"] = "0" * 64
        manifest.write_text(json.dumps(data), encoding="utf-8")
        with self.assertRaisesRegex(ValueError, "container-support"):
            API["validate_candidate"](self.candidate, release=self.release)

    def test_clean_preflight_reuses_upstream_services_without_writes(self):
        before = snapshot(self.root)
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertEqual(report["blockers"], [])
        self.assertFalse(report["applied"])
        services = report["owners"]["services"]
        self.assertEqual({name: item["start"] for name, item in services.items()}, {
            "dbus": 19, "modemmanager": 70, "e5-modemd": 22, "e5-sipc-wwan": 23,
            "e5-mm-state": 30, "e5-apn-auto": 96, "e5-network-recovery": 96,
        })
        planned = {item["path"] for item in report["writes"]}
        self.assertIn("etc/rc.d/S70modemmanager", planned)
        self.assertIn("etc/rc.d/S23e5-sipc-wwan", planned)
        self.assertIn("lib/udev/rules.d/78-mm-e5-sipc.rules", planned)
        self.assertIn("usr/libexec/e5-mm-report-ports", planned)
        self.assertIn("etc/config/network", planned)
        self.assertIn("lib/netifd/proto/modemmanager.sh", planned)
        self.assertEqual(snapshot(self.root), before)

    def test_ipv6_dns_patch_adds_bearer_dns_once(self):
        patched = API["patch_modemmanager_ipv6_dns"](MODEM_SCRIPT)
        self.assertIn(API["IPV6_DNS_MARKER"], patched)
        self.assertIn(
            'dns1=$(modemmanager_get_field "${bearerstatus}" '
            '"bearer.ipv6-config.dns.value\\[1\\]")',
            patched,
        )
        self.assertIn(
            'modemmanager_connected_method_dhcp_ipv6 "${interface}" '
            '"${beareriface}" "${metric}" "${dns1}" "${dns2}"',
            patched,
        )
        self.assertEqual(API["patch_modemmanager_ipv6_dns"](patched), patched)
        with self.assertRaisesRegex(ValueError, "unknown upstream"):
            API["patch_modemmanager_ipv6_dns"](
                "#!/bin/sh\nproto_modemmanager_init_config() { :; }\n"
            )

    def test_all_legacy_owners_and_runtime_markers_block(self):
        for relative in ("etc/rc.d/S19legacy-atd", "etc/rc.d/S18e5-atd",
                         "etc/rc.d/S66unisoc-cpd", "run/legacy-at4/owner.lock",
                         "run/e5-at/cmd", "run/unisoc-cpd/cmd.sock"):
            write(self.root, relative, "owned\n")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        joined = "\n".join(report["blockers"])
        for expected in ("legacy-atd", "e5-atd", "unisoc-cpd", "run/legacy-at4",
                         "run/e5-at", "run/unisoc-cpd/cmd.sock"):
            self.assertIn(expected, joined)
        # Multiple conflicts are reported together rather than stopping at one.
        self.assertGreaterEqual(len(report["blockers"]), 6)

    def test_seatd_is_not_treated_as_a_legacy_at_owner(self):
        write(self.root, "etc/rc.d/S90seatd", "display seat\n")
        report = API["preflight"](
            self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertFalse(
            any("seatd" in blocker for blocker in report["blockers"]))

    def test_offline_ring_defaults_require_verified_candidate_metadata(self):
        write(self.root, "etc/rc.d/S81t551m-at", "service\n")
        write(
            self.root,
            "etc/init.d/t551m-at",
            "for channel in 2 6 7; do t551m-atd --serve --channel \"$channel\"; done\n",
        )
        report = API["preflight"](
            self.root,
            self.candidate,
            release=self.release,
            allow_offline_defaults=True,
        )
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertEqual(
            report["rings"]["source"], "offline-module-defaults")
        self.assertEqual(report["rings"]["owned"], [0, 1, 3, 4])
        self.assertTrue(report["owners"]["secondary"]["disjoint"])

        without_defaults = API["preflight"](
            self.root, self.candidate, release=self.release)
        self.assertEqual(without_defaults["status"], "blocked")
        self.assertTrue(any(
            "ring-metadata-unavailable" in blocker
            for blocker in without_defaults["blockers"]
        ))

    def test_legacy_wan_recipe_blocks_until_migrated(self):
        write(self.root, "etc/config/network",
              "config interface 'wan'\n option proto 'legacycell'\n")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        self.assertIn("legacy-owner: wan proto legacycell", report["blockers"])

    def test_t551m_coexists_only_when_channels_are_disjoint_from_sipc_rings(self):
        write(self.root, "etc/rc.d/S81t551m-at", "service\n")
        write(self.root, "etc/init.d/t551m-at",
              "for channel in 2 6 7; do t551m-atd --serve --channel \"$channel\"; done\n")
        (self.root / "run/t551m-at2").mkdir(parents=True)
        set_rings(self.root, "1", "0", "3")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "ready", report["blockers"])
        secondary = report["owners"]["secondary"]
        self.assertTrue(secondary["enabled"])
        self.assertEqual(secondary["channels"], [2, 6, 7])
        self.assertTrue(secondary["disjoint"])

        set_rings(self.root, "1", "0", "3,6")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(any("ring-conflict: t551m-at nr6" in item
                            for item in report["blockers"]))

        set_rings(self.root, "1", "-1", "3")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "ready", report["blockers"])
        self.assertEqual(report["rings"]["owned"], [1, 3])

        params = self.root / "sys/module/sipc_wwan/parameters"
        (params / "urc_ring").unlink()
        (params / "cmd_ring").unlink()
        (params / "drain_rings").unlink()
        params.rmdir()
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        self.assertTrue(any("ring-metadata-unavailable" in item
                            for item in report["blockers"]))

    def test_invalid_ring_metadata_blocks(self):
        write(self.root, "etc/rc.d/S81t551m-at", "service\n")
        for cmd, urc, drain in (("unknown", "0", "3"), ("1", "40", "3"),
                                ("1", "1", "3"), ("1", "0", "3,x")):
            with self.subTest(cmd=cmd, urc=urc, drain=drain):
                set_rings(self.root, cmd, urc, drain)
                report = API["preflight"](self.root, self.candidate,
                                          release=self.release)
                self.assertEqual(report["status"], "blocked")
                self.assertTrue(any("ring-metadata-invalid" in item
                                    for item in report["blockers"]))

    def test_network_update_preserves_user_wan_settings_and_lan(self):
        original = """config interface 'lan'
 option proto 'static'

config interface 'wan'
 option proto 'modemmanager'
 option device 'unisoc-sipc'
 option apn 'corp.example'
 option init_epsbearer 'default'
 option metric '10'

config interface 'wan6'
 option proto 'dhcpv6'
"""
        updated, info = API["update_network"](original)
        self.assertEqual(info["action"], "add-options")
        self.assertIn("apn_auto", info["missing_options"])
        self.assertNotIn("proto", info["missing_options"])
        self.assertNotIn("device", info["missing_options"])
        self.assertEqual(info["preserved"], ["init_epsbearer"])
        self.assertIn("option apn 'corp.example'", updated)
        self.assertIn("option init_epsbearer 'default'", updated)
        self.assertEqual(updated.count("option proto 'modemmanager'"), 1)
        self.assertEqual(updated.count("option device 'unisoc-sipc'"), 1)
        self.assertIn("option sourcefilter '0'", updated)
        self.assertIn("config interface 'wan6'", updated)
        keep_text, keep = API["update_network"](updated)
        self.assertEqual(keep["action"], "keep")
        self.assertEqual(keep_text, updated)

        appended, append = API["update_network"]("config interface 'lan'\n option proto 'static'\n")
        self.assertEqual(append["action"], "append")
        self.assertIn("config interface 'wan'\n option proto 'modemmanager'", appended)
        self.assertIn("option init_epsbearer 'keep'", appended)

        conflict, blocked = API["update_network"](
            "config interface 'wan'\n option proto 'legacycell'\n")
        self.assertEqual(blocked["action"], "append")
        self.assertEqual(blocked["conflict"], "legacy-owner: wan proto legacycell")
        self.assertEqual(conflict, "config interface 'wan'\n option proto 'legacycell'\n")

    def test_missing_package_assets_and_rotten_root_modules_block(self):
        for relative in ("usr/sbin/ModemManager", "lib/netifd/proto/modemmanager.sh",
                         "usr/lib/ModemManager/libmm-plugin-unisoc.so",
                         "lib/udev/rules.d/77-mm-unisoc-sipc.rules",
                         "lib/modules/" + self.release + "/sipa_eth.ko"):
            (self.root / relative).unlink()
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        joined = "\n".join(report["blockers"])
        for expected in ("missing-upstream: usr/sbin/ModemManager",
                         "missing-unisoc-plugin", "missing-unisoc-rule",
                         "root-module-missing: sipa_eth.ko"):
            self.assertIn(expected, joined)

    def test_root_module_hash_mismatch_blocks(self):
        module = self.root / "lib/modules" / self.release / "sipc_wwan.ko"
        module.write_bytes(module_blob(self.release, "sipc-core") + b"changed")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertEqual(report["status"], "blocked")
        self.assertIn("root-module-mismatch: sipc_wwan.ko", report["blockers"])

    def test_wrong_profile_foreign_links_and_modified_upstream_block(self):
        wrong = self.base / "wrong"
        write(wrong, "etc/e5/device-profile", "changxing60\n")
        with self.assertRaisesRegex(ValueError, "nx302j"):
            API["preflight"](wrong, self.candidate, release=self.release)

        write(self.root, "etc/rc.d/S22e5-modemd", "foreign\n")
        report = API["preflight"](self.root, self.candidate, release=self.release)
        self.assertIn("service-link-conflict: etc/rc.d/S22e5-modemd",
                      report["blockers"])
        self.assertEqual((self.root / "etc/rc.d/S22e5-modemd").read_text(),
                         "foreign\n")

        foreign = self.base / "foreign"
        foreign_modules = self.modules
        make_root(foreign, foreign_modules, self.release)
        write(foreign, "etc/init.d/e5-sipc-wwan", "different upstream copy\n")
        report = API["preflight"](foreign, self.candidate, release=self.release)
        self.assertIn("upstream-conflict: etc/init.d/e5-sipc-wwan differs from upstream",
                      report["blockers"])

    def test_cli_json_exit_codes(self):
        ready = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--root", str(self.root),
             "--candidate", str(self.candidate), "--release", self.release, "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(ready.returncode, 0, ready.stderr)
        self.assertEqual(json.loads(ready.stdout)["status"], "ready")

        write(self.root, "etc/rc.d/S19legacy-atd", "legacy\n")
        blocked = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--root", str(self.root),
             "--candidate", str(self.candidate), "--release", self.release, "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(blocked.returncode, 1, blocked.stderr)
        payload = json.loads(blocked.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(payload["blockers"])

        missing = subprocess.run(
            [sys.executable, "-B", "-X", "utf8", str(SCRIPT), "--root", str(self.root),
             "--candidate", str(self.base / "missing"), "--json"],
            text=True, capture_output=True, check=False)
        self.assertEqual(missing.returncode, 2)
        self.assertEqual(json.loads(missing.stdout)["status"], "error")

    def test_script_has_no_process_network_or_device_backend_imports(self):
        tree = ast.parse(SCRIPT.read_text(encoding="utf-8"))
        imports = set()
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                imports.update(alias.name.split(".")[0] for alias in node.names)
            elif isinstance(node, ast.ImportFrom) and node.module:
                imports.add(node.module.split(".")[0])
        forbidden = {"subprocess", "socket", "urllib", "http", "requests", "paramiko"}
        self.assertFalse(imports & forbidden, imports & forbidden)

    def test_apply_is_idempotent_and_blocked_apply_writes_nothing(self):
        report = API["integrate"](self.root, self.candidate, apply=True,
                                  release=self.release)
        self.assertEqual(report["status"], "applied", report["blockers"])
        self.assertTrue(report["applied"])
        self.assertGreater(report["applied_writes"], 0)
        for name, target in {
            "S19dbus": "../init.d/dbus",
            "S22e5-modemd": "../init.d/e5-modemd",
            "S23e5-sipc-wwan": "../init.d/e5-sipc-wwan",
            "S30e5-mm-state": "../init.d/e5-mm-state",
            "S70modemmanager": "../init.d/modemmanager",
            "S96e5-apn-auto": "../init.d/e5-apn-auto",
            "S96e5-network-recovery": "../init.d/e5-network-recovery",
        }.items():
            link = self.root / "etc/rc.d" / name
            self.assertTrue(link.is_symlink(), name)
            self.assertEqual(os.readlink(link), target)
        network = (self.root / "etc/config/network").read_text(encoding="utf-8")
        self.assertIn("option proto 'modemmanager'", network)
        self.assertIn("option device 'unisoc-sipc'", network)
        proto = (self.root / "lib/netifd/proto/modemmanager.sh").read_text(
            encoding="utf-8"
        )
        self.assertIn(API["IPV6_DNS_MARKER"], proto)
        self.assertIn('proto_add_dns_server "${dns1}"', proto)
        self.assertEqual(
            (self.root / "etc/init.d/e5-sipc-wwan").read_bytes(),
            (API["OVERLAY"] / "etc/init.d/e5-sipc-wwan").read_bytes().replace(b"\r\n", b"\n"))
        again = API["integrate"](self.root, self.candidate, apply=True,
                                 release=self.release)
        self.assertEqual(again["status"], "applied")
        self.assertEqual(again["applied_writes"], 0)

        write(self.root, "etc/rc.d/S19legacy-atd", "legacy\n")
        before = snapshot(self.root)
        blocked = API["integrate"](self.root, self.candidate, apply=True,
                                   release=self.release)
        self.assertEqual(blocked["status"], "blocked")
        self.assertEqual(snapshot(self.root), before)


if __name__ == "__main__":
    unittest.main()
