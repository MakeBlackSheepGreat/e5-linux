#!/usr/bin/env python3
"""Offline checks for NX302J first-boot networking and boot readiness."""
from __future__ import annotations

import os
from pathlib import Path
import re
import runpy
import secrets
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
NETWORK_DEFAULTS = (
    TOP / "openwrt/overlay/etc/uci-defaults/90-e5-nx302j-network"
)
WIRELESS_DEFAULTS = (
    TOP / "openwrt/overlay/etc/uci-defaults/98-e5-nx302j-wireless"
)
STAGE_PATH = HERE / "stage.py"


FAKE_UCI = r'''#!/usr/bin/env python3
import os
from pathlib import Path
import re
import shlex
import sys

try:
    sys.stdout.reconfigure(newline="\n")
    sys.stderr.reconfigure(newline="\n")
except AttributeError:
    pass

ROOT = Path(os.environ["NX302J_ROOT"])
CONFIG_DIR = ROOT / "etc" / "config"


def quote(value):
    return "'" + str(value).replace("'", "'\\''") + "'"


def parse(path):
    sections = []
    current = None
    if not path.exists():
        return sections
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#"):
            continue
        tokens = shlex.split(line)
        if not tokens:
            continue
        if tokens[0] == "config":
            kind = tokens[1]
            name = tokens[2] if len(tokens) > 2 else None
            current = {"kind": kind, "name": name, "rows": []}
            sections.append(current)
        elif tokens[0] in ("option", "list") and current is not None:
            key = tokens[1]
            values = tokens[2:]
            if tokens[0] == "option":
                value = values[0] if len(values) == 1 else " ".join(values)
                current["rows"].append(("option", key, value))
            else:
                current["rows"].append(("list", key, values))
    return sections


def save(path, sections):
    lines = []
    for section in sections:
        header = "config " + section["kind"]
        if section["name"] is not None:
            header += " " + quote(section["name"])
        lines.append(header)
        for kind, key, value in section["rows"]:
            if kind == "option":
                lines.append(" option " + key + " " + quote(value))
            else:
                for item in value:
                    lines.append(" list " + key + " " + quote(item))
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="\n") as stream:
        stream.write("\n".join(lines) + ("\n" if lines else ""))


def resolve(sections, ident):
    match = re.fullmatch(r"@([^\[\]]+)\[(\d+)\]", ident)
    if match:
        kind = match.group(1)
        index = int(match.group(2))
        matches = [item for item in sections if item["kind"] == kind]
        return matches[index] if index < len(matches) else None
    for section in sections:
        if section["name"] == ident:
            return section
    return None


def show_ident(sections, target):
    if target["name"] is not None:
        return target["name"]
    index = 0
    for section in sections:
        if section is target:
            return "@" + target["kind"] + "[" + str(index) + "]"
        if section["name"] is None and section["kind"] == target["kind"]:
            index += 1
    return target["kind"]


def split_path(value):
    config, dot, rest = value.partition(".")
    if not config or not dot:
        raise ValueError("missing configuration name")
    return config, rest


def main(argv):
    quiet = False
    if argv and argv[0] == "-q":
        quiet = True
        argv = argv[1:]
    if not argv:
        return 1
    command = argv[0]
    if command == "add":
        config, kind = argv[1], argv[2]
        path = CONFIG_DIR / config
        sections = parse(path)
        ident = "cfg" + format(len(sections) + 1, "06x")
        sections.append({"kind": kind, "name": ident, "rows": []})
        save(path, sections)
        print(ident)
        return 0
    if command == "commit":
        return 0
    if command == "changes":
        return 0
    if command == "revert":
        return 0
    if command == "show":
        config = argv[1].split(".", 1)[0]
        path = CONFIG_DIR / config
        sections = parse(path)
        filter_ident = argv[1].split(".", 1)[1] if "." in argv[1] else None
        for section in sections:
            ident = show_ident(sections, section)
            if filter_ident is not None and ident != filter_ident:
                continue
            print(config + "." + ident + "=" + section["kind"])
            for kind, key, value in section["rows"]:
                if kind == "option":
                    rendered = quote(value)
                else:
                    rendered = " ".join(quote(item) for item in value)
                print(config + "." + ident + "." + key + "=" + rendered)
        return 0
    if len(argv) < 2:
        return 1
    config, rest = split_path(argv[1])
    path = CONFIG_DIR / config
    sections = parse(path)
    if command == "get":
        if "." not in rest:
            section = resolve(sections, rest)
            if section is None:
                return 1
            print(section["kind"])
            return 0
        ident, key = rest.split(".", 1)
        section = resolve(sections, ident)
        if section is None:
            return 1
        for kind, row_key, value in section["rows"]:
            if row_key != key:
                continue
            print(" ".join(value) if kind == "list" else value)
            return 0
        return 1
    if command == "set":
        assignment = argv[1]
        if "=" not in assignment:
            return 1
        path_value, value = assignment.split("=", 1)
        config, rest = split_path(path_value)
        path = CONFIG_DIR / config
        sections = parse(path)
        if "." not in rest:
            section = resolve(sections, rest)
            if section is None:
                sections.append(
                    {"kind": value, "name": rest, "rows": []}
                )
            else:
                section["kind"] = value
            save(path, sections)
            return 0
        ident, key = rest.split(".", 1)
        section = resolve(sections, ident)
        if section is None:
            return 1
        rows = []
        replaced = False
        for kind, row_key, row_value in section["rows"]:
            if row_key == key:
                if not replaced:
                    rows.append(("option", key, value))
                    replaced = True
                continue
            rows.append((kind, row_key, row_value))
        if not replaced:
            rows.append(("option", key, value))
        section["rows"] = rows
        save(path, sections)
        return 0
    if command == "add_list":
        assignment = argv[1]
        if "=" not in assignment:
            return 1
        path_value, value = assignment.split("=", 1)
        config, rest = split_path(path_value)
        path = CONFIG_DIR / config
        sections = parse(path)
        if "." not in rest:
            return 1
        ident, key = rest.split(".", 1)
        section = resolve(sections, ident)
        if section is None:
            return 1
        rows = []
        found = False
        for kind, row_key, row_value in section["rows"]:
            if row_key == key:
                if not found:
                    existing = row_value if kind == "list" else [row_value]
                    rows.append(("list", key, existing + [value]))
                    found = True
                continue
            rows.append((kind, row_key, row_value))
        if not found:
            rows.append(("list", key, [value]))
        section["rows"] = rows
        save(path, sections)
        return 0
    if command == "delete":
        if "." not in rest:
            section = resolve(sections, rest)
            if section is None:
                return 1
            sections.remove(section)
        else:
            ident, key = rest.split(".", 1)
            section = resolve(sections, ident)
            if section is None:
                return 1
            section["rows"] = [
                row for row in section["rows"] if row[1] != key
            ]
        save(path, sections)
        return 0
    if not quiet:
        print("unsupported command: " + command, file=sys.stderr)
    return 1


if __name__ == "__main__":
    try:
        raise SystemExit(main(sys.argv[1:]))
    except Exception as exc:
        print("fake uci error: " + type(exc).__name__, file=sys.stderr)
        raise SystemExit(1)
'''


def write(root, relative, data, mode=0o644):
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = data.encode("utf-8") if isinstance(data, str) else data
    with path.open("wb") as stream:
        stream.write(raw)
    path.chmod(mode)
    return path


def snapshot(root):
    result = {}
    for path in sorted(root.rglob("*"), key=lambda item: item.as_posix()):
        if path.is_file():
            result[path.relative_to(root).as_posix()] = path.read_bytes()
    return result


def find_shell():
    candidates = [shutil.which("sh")]
    if os.name == "nt":
        candidates.extend((
            r"C:\Program Files\Git\usr\bin\sh.exe",
            r"C:\Program Files\Git\bin\sh.exe",
        ))
    else:
        candidates.extend(("/bin/sh", "/usr/bin/sh"))
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return str(Path(candidate))
    return None


SHELL = find_shell()


def msys_path(path):
    resolved = Path(path).resolve()
    if os.name != "nt":
        return resolved.as_posix()
    drive = resolved.drive[:1].lower()
    return "/" + drive + resolved.as_posix().split(":", 1)[1]


class ShellHarness:
    def __init__(self, base, root):
        self.base = Path(base)
        self.root = Path(root)
        self.bin_dir = self.base / "bin"
        self.bin_dir.mkdir(parents=True, exist_ok=True)
        self.fake_uci = self.base / "fake_uci.py"
        with self.fake_uci.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(FAKE_UCI)
        self.python = Path(sys.executable).resolve().as_posix()
        self._stub(
            "uci",
            "#!/bin/sh\n"
            "exec "
            + shlex.quote(self.python)
            + " "
            + shlex.quote(self.fake_uci.resolve().as_posix())
            + ' "$@"\n',
        )

    def _stub(self, name, content):
        path = self.bin_dir / name
        with path.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(content)
        path.chmod(0o755)
        return path

    def install_wifi_stub(self):
        python = shlex.quote(self.python)
        fake = shlex.quote(self.fake_uci.resolve().as_posix())
        commands = [
            "wireless.radio0=wifi-device",
            "wireless.radio0.type=mac80211",
            "wireless.radio0.band=2g",
            "wireless.radio0.channel=1",
            "wireless.radio0.disabled=1",
            "wireless.default_radio0=wifi-iface",
            "wireless.default_radio0.device=radio0",
            "wireless.default_radio0.network=lan",
            "wireless.default_radio0.mode=ap",
            "wireless.default_radio0.ssid=OpenWrt",
            "wireless.default_radio0.encryption=none",
            "wireless.default_radio0.disabled=1",
        ]
        lines = [
            "#!/bin/sh",
            '[ "$1" = config ] || exit 0',
        ]
        lines.extend(
            f"{python} {fake} -q set {shlex.quote(item)} || exit 1"
            for item in commands
        )
        lines.append("exit 0")
        self._stub("wifi", "\n".join(lines) + "\n")

    def run(self, script, env_extra=None):
        env = os.environ.copy()
        env["NX302J_ROOT"] = self.root.resolve().as_posix()
        if env_extra:
            env.update(env_extra)
        command = (
            'PATH="$1:/usr/bin:/bin"; export PATH; . "$2"'
        )
        return subprocess.run(
            [
                SHELL,
                "-c",
                command,
                "nx-test",
                msys_path(self.bin_dir),
                msys_path(script),
            ],
            cwd=str(self.base),
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )


class DefaultScriptTests(unittest.TestCase):
    def setUp(self):
        if SHELL is None:
            self.skipTest("POSIX shell is unavailable")
        self.temporary = tempfile.TemporaryDirectory(
            prefix="nx302j-network-defaults-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)

    def harness(self, name="root"):
        root = self.base / name
        root.mkdir()
        return ShellHarness(self.base, root), root

    def test_network_defaults_preserve_existing_fields_and_own_bridge(self):
        harness, root = self.harness()
        password = secrets.token_hex(16)
        write(
            root,
            "etc/config/network",
            "config interface 'loopback'\n"
            " option device 'lo'\n"
            " option proto 'static'\n"
            "\n"
            "config device 'br_lan'\n"
            " option name 'br-lan'\n"
            " option type 'bridge'\n"
            " option bridge_empty '0'\n"
            " option macaddr '02:00:00:00:00:99'\n"
            " option custom_device 'keep-device'\n"
            " list ports 'usb0'\n"
            " list ports 'eth9'\n"
            "\n"
            "config interface 'lan'\n"
            " option device 'br-lan'\n"
            " option proto 'dhcp'\n"
            " option ipaddr '10.20.30.1/24'\n"
            " option ip6assign '60'\n"
            " option custom_lan 'keep-lan'\n"
            "\n"
            "config interface 'wan'\n"
            " option proto 'modemmanager'\n"
            " option device 'unisoc-sipc'\n"
            " option apn 'user.example'\n"
            " option apn_auto '0'\n"
            " option iptype 'ipv4v6'\n"
            " option metric '10'\n"
            " option signalrate '30'\n"
            " option init_epsbearer 'keep'\n"
            " option sourcefilter '0'\n"
            " option username 'user-name'\n"
            " option password '" + password + "'\n"
            " option custom_wan 'keep-wan'\n",
        )
        write(
            root,
            "sys/kernel/config/usb_gadget/linux/functions/"
            "ncm.usb0/dev_addr",
            b"AA:BB:CC:DD:EE:10\x00\n",
        )
        write(
            root,
            "sys/class/net/usb0/address",
            "aa:bb:cc:dd:ee:20\n",
        )

        result = harness.run(NETWORK_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (root / "etc/config/network").read_text(encoding="utf-8")
        for expected in (
            " option bridge_empty '1'",
            " option macaddr 'aa:bb:cc:dd:ee:10'",
            " option custom_device 'keep-device'",
            " option proto 'static'",
            " option ipaddr '192.168.77.1/24'",
            " option ip6assign '64'",
            " option custom_lan 'keep-lan'",
            " option apn 'user.example'",
            " option apn_auto '0'",
            " option username 'user-name'",
            " option custom_wan 'keep-wan'",
            " option init_epsbearer 'keep'",
            " option sourcefilter '0'",
        ):
            self.assertIn(expected, text)
        self.assertNotIn("ports 'usb0'", text)
        self.assertNotIn("ports 'eth9'", text)
        self.assertTrue(
            " option password '" + password + "'" in text,
            "existing WAN password was not preserved",
        )
        self.assertNotIn(password, result.stdout + result.stderr)
        self.assertTrue((root / "etc/e5/configured.network").is_file())

        before = snapshot(root)
        second = harness.run(NETWORK_DEFAULTS)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(snapshot(root), before)

    def test_network_mac_priority_and_fallback(self):
        cases = (
            (
                b"AA:BB:CC:DD:EE:10\x00\n",
                "aa:bb:cc:dd:ee:20\n",
                "aa:bb:cc:dd:ee:10",
            ),
            (None, "AA:BB:CC:DD:EE:20\n", "aa:bb:cc:dd:ee:20"),
            (None, None, "02:50:f6:bb:77:01"),
        )
        for index, (gadget, netdev, expected) in enumerate(cases):
            with self.subTest(case=index):
                harness, root = self.harness("mac-" + str(index))
                write(
                    root,
                    "etc/config/network",
                    "config device\n"
                    " option name 'br-lan'\n"
                    " option type 'bridge'\n"
                    "\n"
                    "config interface 'lan'\n"
                    " option device 'br-lan'\n"
                    " option proto 'static'\n",
                )
                if gadget is not None:
                    write(
                        root,
                        "sys/kernel/config/usb_gadget/linux/functions/"
                        "ncm.usb0/dev_addr",
                        gadget,
                    )
                if netdev is not None:
                    write(root, "sys/class/net/usb0/address", netdev)
                result = harness.run(NETWORK_DEFAULTS)
                self.assertEqual(result.returncode, 0, result.stderr)
                text = (root / "etc/config/network").read_text(
                    encoding="utf-8"
                )
                self.assertIn(" option macaddr '" + expected + "'", text)
                self.assertIn(" option bridge_empty '1'", text)
                self.assertNotIn("ports", text)

    def test_network_wan_defaults_only_fill_missing_or_openwrt_placeholder(self):
        base_config = (
            "config device\n"
            " option name 'br-lan'\n"
            " option type 'bridge'\n"
            "\n"
            "config interface 'lan'\n"
            " option device 'br-lan'\n"
            " option proto 'static'\n"
        )
        cases = (
            (
                "missing",
                "",
                (
                    "config interface 'wan'",
                    " option proto 'modemmanager'",
                    " option device 'unisoc-sipc'",
                    " option apn_auto '1'",
                    " option iptype 'ipv4v6'",
                    " option init_epsbearer 'keep'",
                    " option sourcefilter '0'",
                    " option metric '10'",
                    " option signalrate '30'",
                ),
            ),
            (
                "placeholder",
                "config interface 'wan'\n"
                " option device 'eth0'\n"
                " option proto 'dhcp'\n"
                " option custom_keep 'yes'\n",
                (
                    " option proto 'modemmanager'",
                    " option device 'unisoc-sipc'",
                    " option apn_auto '1'",
                    " option custom_keep 'yes'",
                ),
            ),
            (
                "custom",
                "config interface 'wan'\n"
                " option device 'eth0'\n"
                " option proto 'static'\n"
                " option gateway '10.0.0.1'\n",
                (
                    " option proto 'static'",
                    " option device 'eth0'",
                    " option gateway '10.0.0.1'",
                ),
            ),
        )
        for index, (name, wan, expected) in enumerate(cases):
            with self.subTest(case=name):
                harness, root = self.harness("wan-" + str(index))
                write(root, "etc/config/network", base_config + wan)
                result = harness.run(NETWORK_DEFAULTS)
                self.assertEqual(result.returncode, 0, result.stderr)
                text = (root / "etc/config/network").read_text(
                    encoding="utf-8"
                )
                for item in expected:
                    self.assertIn(item, text)
                if name == "custom":
                    self.assertNotIn("modemmanager", text)

    def test_network_defaults_leave_clean_root_without_e5_config(self):
        harness, root = self.harness()
        result = harness.run(NETWORK_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((root / "etc/config/network").exists())
        self.assertFalse((root / "etc/e5/configured.network").exists())
        self.assertNotIn("192.168.77.1", result.stdout + result.stderr)

    def test_network_defaults_align_ipv6_firewall_and_lan_dhcp(self):
        harness, root = self.harness()
        write(
            root,
            "etc/config/network",
            "config interface 'lan'\n"
            " option proto 'static'\n"
            " option ipaddr '192.168.9.1/24'\n"
            "\n"
            "config device 'br_lan'\n"
            " option name 'br-lan'\n"
            " option type 'bridge'\n",
        )
        write(
            root,
            "etc/config/firewall",
            "config defaults\n"
            " option syn_flood '1'\n"
            "\n"
            "config zone\n"
            " option name 'lan'\n"
            " list network 'lan'\n"
            "\n"
            "config zone\n"
            " option name 'wan'\n"
            " list network 'wan6'\n"
            " option masq '1'\n",
        )
        write(
            root,
            "etc/config/dhcp",
            "config dhcp 'lan'\n"
            " option interface 'lan'\n"
            " option ra 'relay'\n"
            " option dhcpv6 'relay'\n"
            " option ndp 'relay'\n"
            " list ra_flags 'managed-config'\n"
            " list ra_flags 'other-config'\n"
            "\n"
            "config dhcp 'wan6'\n"
            " option interface 'wan6'\n",
        )
        result = harness.run(NETWORK_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        firewall = (root / "etc/config/firewall").read_text(encoding="utf-8")
        dhcp = (root / "etc/config/dhcp").read_text(encoding="utf-8")
        self.assertIn(" list network 'wan_6'", firewall)
        self.assertNotIn(" list network 'wan6'", firewall)
        self.assertIn(" option auto_helper '0'", firewall)
        self.assertIn(" option ra 'server'", dhcp)
        self.assertIn(" option dhcpv6 'server'", dhcp)
        self.assertIn(" option ndp 'disabled'", dhcp)
        self.assertEqual(dhcp.count(" list ra_flags 'other-config'"), 1)
        self.assertNotIn(" list ra_flags 'managed-config'", dhcp)
        self.assertNotIn("config dhcp 'wan6'", dhcp)

    def test_wireless_clean_root_stays_disabled_without_key(self):
        harness, root = self.harness()
        result = harness.run(WIRELESS_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse((root / "etc/config/wireless").exists())

        harness, root = self.harness("template")
        template = (
            "config wifi-device 'radio0'\n"
            " option type 'mac80211'\n"
            " option band '2g'\n"
            " option channel '1'\n"
            " option disabled '0'\n"
            "\n"
            "config wifi-iface 'default_radio0'\n"
            " option device 'radio0'\n"
            " option network 'lan'\n"
            " option mode 'ap'\n"
            " option ssid 'OpenWrt'\n"
            " option encryption 'none'\n"
            " option disabled '0'\n"
        )
        write(root, "etc/config/wireless", template)
        write(root, "etc/e5/install.conf", "E5_APN=example\n")
        result = harness.run(WIRELESS_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        text = (root / "etc/config/wireless").read_text(encoding="utf-8")
        self.assertIn(" option disabled '1'", text)
        self.assertNotIn("option key", text)
        self.assertNotIn("Xiaoniu-OpenWrt", text)
        self.assertNotIn("E5" + "-Linux", text)
        before = snapshot(root)
        second = harness.run(WIRELESS_DEFAULTS)
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(snapshot(root), before)

    def test_wireless_existing_custom_config_is_never_rewritten(self):
        harness, root = self.harness()
        custom_key = secrets.token_hex(16)
        install_key = secrets.token_hex(16)
        custom = (
            "config wifi-device 'radio0'\n"
            " option type 'mac80211'\n"
            " option band '5g'\n"
            " option channel '36'\n"
            " option htmode 'VHT80'\n"
            " option disabled '0'\n"
            "\n"
            "config wifi-iface 'custom_ap'\n"
            " option device 'radio0'\n"
            " option network 'lan'\n"
            " option mode 'ap'\n"
            " option ssid 'Private-Lab'\n"
            " option encryption 'psk2+ccmp'\n"
            " option key '" + custom_key + "'\n"
            " option disabled '0'\n"
        )
        write(root, "etc/config/wireless", custom)
        write(
            root,
            "etc/e5/install.conf",
            "E5_WIFI_KEY='" + install_key + "'\n",
        )
        before = snapshot(root)
        result = harness.run(WIRELESS_DEFAULTS)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(snapshot(root), before)
        self.assertNotIn(custom_key, result.stdout + result.stderr)
        self.assertNotIn(install_key, result.stdout + result.stderr)

    def test_wireless_key_configures_secured_nx_default(self):
        for name, initial in (("template", True), ("empty", False)):
            with self.subTest(case=name):
                harness, root = self.harness("wireless-" + name)
                harness.install_wifi_stub()
                if initial:
                    write(
                        root,
                        "etc/config/wireless",
                        "config wifi-device 'radio0'\n"
                        " option type 'mac80211'\n"
                        " option band '2g'\n"
                        " option channel '1'\n"
                        " option disabled '1'\n"
                        "\n"
                        "config wifi-iface 'default_radio0'\n"
                        " option device 'radio0'\n"
                        " option network 'lan'\n"
                        " option mode 'ap'\n"
                        " option ssid 'OpenWrt'\n"
                        " option encryption 'none'\n"
                        " option disabled '1'\n",
                    )
                else:
                    write(root, "etc/config/wireless", "")
                key = secrets.token_hex(16)
                write(
                    root,
                    "etc/e5/install.conf",
                    "E5_WIFI_KEY='" + key + "'\n",
                )
                result = harness.run(WIRELESS_DEFAULTS)
                self.assertEqual(result.returncode, 0, result.stderr)
                text = (root / "etc/config/wireless").read_text(
                    encoding="utf-8"
                )
                for expected in (
                    " option band '5g'",
                    " option channel '149'",
                    " option htmode 'VHT80'",
                    " option ssid 'Xiaoniu-OpenWrt'",
                    " option encryption 'psk2+ccmp'",
                    " option uapsd '0'",
                    " option wps_pushbutton '0'",
                ):
                    self.assertIn(expected, text)
                self.assertTrue(
                    " option key '" + key + "'" in text,
                    "installation wireless key was not applied",
                )
                self.assertNotIn(key, result.stdout + result.stderr)
                self.assertNotIn("E5" + "-Linux", text)
                before = snapshot(root)
                second = harness.run(WIRELESS_DEFAULTS)
                self.assertEqual(second.returncode, 0, second.stderr)
                self.assertEqual(snapshot(root), before)


class BootReadyProgramTests(unittest.TestCase):
    def setUp(self):
        if SHELL is None:
            self.skipTest("POSIX shell is unavailable")
        self.module = runpy.run_path(str(STAGE_PATH))
        self.temporary = tempfile.TemporaryDirectory(
            prefix="nx302j-boot-ready-"
        )
        self.addCleanup(self.temporary.cleanup)
        self.base = Path(self.temporary.name)

    def _run(
        self,
        *,
        usb_state="up\n",
        bridge_member=False,
        master_target=None,
        ipv4=True,
        dropbear=True,
        health_boot=None,
        current_boot="boot-current",
    ):
        root = self.base / "root"
        root.mkdir()
        bin_dir = self.base / "bin"
        bin_dir.mkdir()
        write(root, "etc/e5linux/default-boot", "openwrt\n")
        write(root, "proc/sys/kernel/random/boot_id", current_boot + "\n")
        write(root, "run/.trial-guard/keep", "")
        write(root, "sys/class/net/usb0/operstate", usb_state)
        if bridge_member:
            write(root, "sys/class/net/br-lan/brif/usb0", "")
        if master_target is not None:
            write(root, "sys/class/net/usb0/master", master_target + "\n")
        if health_boot is not None:
            write(
                root,
                "run/.trial-guard/health-ok",
                "NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot="
                + health_boot
                + "\n",
            )
        rearm_marker = root / "rearmed"
        write(
            root,
            "opt/e5/e5-next-boot",
            "#!/bin/sh\n"
            "printf 'rearmed\\n' > "
            + shlex.quote(msys_path(rearm_marker))
            + "\n",
            0o755,
        )

        def stub(name, content):
            path = bin_dir / name
            with path.open("w", encoding="utf-8", newline="\n") as stream:
                stream.write(content)
            path.chmod(0o755)

        stub(
            "ip",
            "#!/bin/sh\n"
            'case "$*" in\n'
            '  *"addr show dev br-lan scope global"*)\n'
            '    [ "${NX_TEST_IPV4:-0}" = 1 ] && '
            "printf '2: br-lan inet 192.168.77.1/24 scope global br-lan\\n'\n"
            "    ;;\n"
            "esac\n"
            "exit 0\n",
        )
        stub(
            "pidof",
            "#!/bin/sh\n"
            '[ "${NX_TEST_DROPBEAR:-0}" = 1 ] && exit 0\n'
            "exit 1\n",
        )
        stub("logger", "#!/bin/sh\nexit 0\n")
        stub("sleep", "#!/bin/sh\nexit 0\n")
        stub("sync", "#!/bin/sh\nexit 0\n")

        program = self.module["BOOT_READY_PROGRAM"]
        program = program.replace(
            'while [ "$i" -lt 75 ]; do',
            'while [ "$i" -lt 1 ]; do',
        )
        root_posix = msys_path(root)
        program = re.sub(
            r"(?<![A-Za-z0-9_.-])(/(?:etc|run|sys|proc|opt/e5)/)",
            lambda match: root_posix + match.group(1),
            program,
        )
        script = self.base / "boot-ready.sh"
        with script.open("w", encoding="utf-8", newline="\n") as stream:
            stream.write(program)
        env = os.environ.copy()
        env["NX_TEST_IPV4"] = "1" if ipv4 else "0"
        env["NX_TEST_DROPBEAR"] = "1" if dropbear else "0"
        result = subprocess.run(
            [
                SHELL,
                "-c",
                'PATH="$1:/usr/bin:/bin"; export PATH; . "$2"',
                "nx-test",
                msys_path(bin_dir),
                msys_path(script),
            ],
            cwd=str(self.base),
            env=env,
            text=True,
            capture_output=True,
            timeout=30,
            check=False,
        )
        return result, root, rearm_marker

    def test_management_channel_requires_all_conditions(self):
        cases = (
            ("all-via-brif", {"bridge_member": True}, 0),
            ("all-via-master", {"master_target": "../../br-lan"}, 0),
            ("usb-down", {"usb_state": "down\n", "bridge_member": True}, 1),
            ("no-bridge", {}, 1),
            ("no-ipv4", {"bridge_member": True, "ipv4": False}, 1),
            ("no-dropbear", {"bridge_member": True, "dropbear": False}, 1),
        )
        for name, options, expected in cases:
            with self.subTest(case=name):
                sub = tempfile.TemporaryDirectory()
                self.addCleanup(sub.cleanup)
                self.base = Path(sub.name)
                result, root, rearm = self._run(**options)
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual((root / "run/stay").is_file(), expected == 0)
                self.assertEqual(rearm.is_file(), expected == 0)

    def test_health_marker_requires_current_boot_id(self):
        for name, marker_boot, expected in (
            ("matching", "boot-current", 0),
            ("stale", "boot-old", 1),
        ):
            with self.subTest(case=name):
                sub = tempfile.TemporaryDirectory()
                self.addCleanup(sub.cleanup)
                self.base = Path(sub.name)
                result, root, rearm = self._run(
                    ipv4=False,
                    dropbear=False,
                    health_boot=marker_boot,
                )
                self.assertEqual(result.returncode, expected, result.stderr)
                self.assertEqual((root / "run/stay").is_file(), expected == 0)
                self.assertEqual(rearm.is_file(), expected == 0)


if __name__ == "__main__":
    unittest.main()
