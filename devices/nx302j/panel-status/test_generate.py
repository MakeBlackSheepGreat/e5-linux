#!/usr/bin/env python3
"""Offline tests for the NX302J e5status compatibility increment."""

from __future__ import annotations

import json
import hashlib
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "generate.py"


def load_module():
    return runpy.run_path(str(MODULE_PATH))


def write(root: Path, name: str, data: str | bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def acl_text() -> str:
    return json.dumps(
        {
            "luci-app-mu300": {
                "description": "control centre",
                "read": {
                    "ubus": {
                        "mu300rates": ["rates"],
                        "mu300dash": ["sysinfo", "status"],
                        "mu300status": [
                            "status",
                            "cells",
                            "sysinfo",
                            "sms_head",
                        ],
                        "unisoc-battery-history": ["history"],
                    },
                    "uci": {"unisoc_modem": ["*"]},
                },
                "write": {
                    "ubus": {"mu300dash": ["*"]},
                    "uci": {"unisoc_modem": ["*"]},
                },
            }
        },
        ensure_ascii=False,
        indent=2,
    ) + "\n"


def make_root() -> Path:
    parent = Path(tempfile.mkdtemp(prefix="nx302j-status-"))
    root = parent / "root"
    root.mkdir()
    write(root, "etc/e5/device-profile", "nx302j\n")
    write(
        root,
        "usr/share/ucode/mu300/dash.uc",
        "export function status() { return {}; }\n",
    )
    write(
        root,
        "usr/share/rpcd/ucode/mu300status.uc",
        "return {mu300status:{}};\n",
    )
    write(root, "usr/share/rpcd/acl.d/luci-app-mu300.json", acl_text())
    write(
        root,
        "etc/config/unisoc_modem",
        "config unisoc_modem 'main'\n\toption sim_slots '1'\n",
    )
    return root


def snapshot(root: Path) -> dict[str, tuple[str, bytes | str | int]]:
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path))
        elif path.is_file():
            if os.name == "nt":
                result[relative] = ("file", path.read_bytes())
            else:
                result[relative] = (
                    "file",
                    path.read_bytes(),
                    stat.S_IMODE(path.stat().st_mode),
                )
    return result


NODE_HARNESS = r"""
'use strict';
const nodeFs = require('node:fs');
const payload = JSON.parse(nodeFs.readFileSync(0, 'utf8'));
const has = (object, key) =>
    Object.prototype.hasOwnProperty.call(object, key);
const calls = {status: [], info: [], sms_head: []};
const fsMock = {
    readfile(path) {
        return has(payload.files, path) ? payload.files[path] : null;
    },
    stat(path) {
        return has(payload.stats, path) ? payload.stats[path] : null;
    }
};
const cursor = () => ({
    get(file, section, option) {
        if (file !== 'unisoc_modem' || section !== 'main')
            return null;
        return has(payload.uci, option) ? payload.uci[option] : null;
    }
});
const dash = {
    status(slot, cells) {
        calls.status.push([slot, cells]);
        return {info: 'status-info', slot, cells};
    },
    info(slot) {
        calls.info.push(slot);
        return {source: 'sysinfo', slot};
    },
    sms_head(slot) {
        calls.sms_head.push(slot);
        return has(payload.smsHeads, slot)
            ? payload.smsHeads[slot]
            : {error: 'missing fixture slot'};
    }
};
const trim = value => String(value == null ? '' : value).trim();
const split = (value, separator) => String(value).split(separator);
const match = (value, expression) => String(value).match(expression);
const length = value => value == null ? 0 : value.length;
const int = value => Number.parseInt(value, 10);
const type = value => Array.isArray(value)
    ? 'array'
    : value === null
        ? 'null'
        : typeof value;
const body = payload.source.replace(/^import .*$/gm, '');
const plugin = new Function(
    'fs', 'cursor', 'dash', 'trim', 'split', 'match', 'length', 'int', 'type',
    body
)(
    fsMock, cursor, dash, trim, split, match, length, int, type
);
const api = plugin.e5status;
const invoke = (name, args) => api[name].call({args: args || {}});
console.log(JSON.stringify({
    statusDefault: invoke('status'),
    cellsDefault: invoke('cells'),
    statusInvalid: invoke('status', {slot: 'bad'}),
    cellsInvalid: invoke('cells', {slot: '9'}),
    sysinfoDefault: invoke('sysinfo'),
    sysinfoSlot1: invoke('sysinfo', {slot: '1'}),
    sysinfoInvalid: invoke('sysinfo', {slot: 'bad'}),
    ratesDefault: invoke('rates'),
    ratesSlot1: invoke('rates', {slot: '1'}),
    ratesInvalid: invoke('rates', {slot: 'bad'}),
    smsHead: invoke('sms_head'),
    calls
}));
"""


def base_files() -> tuple[dict[str, str], dict[str, object]]:
    files = {
        "/run/mu300-data-sim-actual": "",
        "/sys/module/sipc_wwan/parameters/card": "",
        "/proc/uptime": "123.4 456.7\n",
        "/sys/class/net/sipa_eth0/ifindex": "4\n",
        "/sys/class/net/sipa_eth0/statistics/rx_bytes": "100\n",
        "/sys/class/net/sipa_eth0/statistics/tx_bytes": "10\n",
        "/sys/class/net/sipa_eth1/statistics/rx_bytes": "200\n",
        "/sys/class/net/sipa_eth1/statistics/tx_bytes": "20\n",
        "/sys/class/net/sipa_eth7/statistics/rx_bytes": "300\n",
        "/sys/class/net/sipa_eth7/statistics/tx_bytes": "30\n",
        "/sys/class/net/sipa_eth8/ifindex": "12\n",
    }
    stats = {
        "/sys/class/net/sipa_eth0": {},
        "/sys/class/net/sipa_eth1": {},
        "/sys/class/net/sipa_eth7": {},
        "/sys/class/net/sipa_eth8": {},
    }
    for index in range(8, 16):
        path = "/sys/class/net/sipa_eth" + str(index)
        stats[path] = {}
        files[path + "/statistics/rx_bytes"] = "1\n"
        files[path + "/statistics/tx_bytes"] = "2\n"
    return files, stats


def run_plugin(
    files: dict[str, str] | None = None,
    stats: dict[str, object] | None = None,
    uci: dict[str, str] | None = None,
    sms_heads: dict[str, object] | None = None,
) -> dict:
    node = shutil.which("node")
    if node is None:
        raise unittest.SkipTest("Node.js is required")
    if files is None or stats is None:
        files, stats = base_files()
    payload = {
        "source": load_module()["PLUGIN_TEXT"],
        "files": files,
        "stats": stats,
        "uci": uci or {"sim_slots": "1", "data_sim": "0"},
        "smsHeads": sms_heads
        or {
            "0": {
                "source": "/etc/mu300/sms",
                "next_id": 22,
                "count": 22,
                "mtime": 123,
            },
            "1": {
                "source": "/etc/mu300/sms/sim1",
                "next_id": 7,
                "count": 4,
                "mtime": 456,
            },
        },
    }
    with tempfile.TemporaryDirectory() as temporary:
        harness = Path(temporary) / "harness.js"
        harness.write_text(NODE_HARNESS, encoding="utf-8")
        result = subprocess.run(
            [node, str(harness)],
            input=json.dumps(payload),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=False,
        )
    if result.returncode != 0:
        raise AssertionError(result.stderr or result.stdout)
    return json.loads(result.stdout)


class GeneratorTests(unittest.TestCase):
    def test_stage_is_minimal_idempotent_and_preserves_legacy_rpcs(self):
        module = load_module()
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        before = snapshot(root)
        before_acl = json.loads(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_text(
                encoding="utf-8"
            )
        )

        changed = module["stage"](root)
        self.assertEqual(len(changed), 2)
        self.assertEqual(
            Path(changed[0]),
            (root / "usr/share/rpcd/ucode/e5status.uc").resolve(),
        )
        self.assertEqual(
            Path(changed[1]),
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").resolve(),
        )

        plugin = (root / "usr/share/rpcd/ucode/e5status.uc").read_text(
            encoding="utf-8"
        )
        self.assertIn(module["MARKER"], plugin)
        self.assertIn("import * as dash from 'mu300.dash';", plugin)
        for method in module["ACL_METHODS"]:
            self.assertIn(method + ":", plugin)
        for forbidden in (
            "import * as uloop",
            "popen",
            "system(",
            "fs.writefile",
            "fs.unlink",
            "uci commit",
            "reboot",
        ):
            self.assertNotIn(forbidden, plugin)

        acl = json.loads(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_text(
                encoding="utf-8"
            )
        )
        role = acl["luci-app-mu300"]
        self.assertEqual(
            set(role["read"]["ubus"]["e5status"]),
            set(module["ACL_METHODS"]),
        )
        self.assertNotIn("e5status", role["write"]["ubus"])
        self.assertEqual(
            role["read"]["ubus"]["mu300status"],
            ["status", "cells", "sysinfo", "sms_head"],
        )
        after_role = acl["luci-app-mu300"]
        del after_role["read"]["ubus"]["e5status"]
        self.assertEqual(acl, before_acl)

        original_plugin = before[
            "usr/share/rpcd/ucode/mu300status.uc"
        ]
        original_dash = before["usr/share/ucode/mu300/dash.uc"]
        after = snapshot(root)
        self.assertEqual(
            after["usr/share/rpcd/ucode/mu300status.uc"],
            original_plugin,
        )
        self.assertEqual(
            after["usr/share/ucode/mu300/dash.uc"],
            original_dash,
        )
        for name, value in before.items():
            if name != "usr/share/rpcd/acl.d/luci-app-mu300.json":
                self.assertEqual(after[name], value, name)
        self.assertEqual(module["stage"](root), ())
        self.assertEqual(module["check"](root), ())

        if os.name != "nt":
            mode = stat.S_IMODE(
                (root / "usr/share/rpcd/ucode/e5status.uc").stat().st_mode
            )
            self.assertEqual(mode, 0o644)

    def test_existing_exact_acl_entry_is_not_reformatted(self):
        module = load_module()
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        acl_path = root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
        document = json.loads(acl_path.read_text(encoding="utf-8"))
        document["luci-app-mu300"]["read"]["ubus"]["e5status"] = list(
            reversed(module["ACL_METHODS"])
        )
        acl_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        before = acl_path.read_bytes()

        changed = module["stage"](root)
        self.assertEqual(len(changed), 1)
        self.assertEqual(acl_path.read_bytes(), before)

    def test_wrong_profile_is_rejected_without_writes(self):
        module = load_module()
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        (root / "etc/e5/device-profile").write_text(
            "changxing60\n", encoding="utf-8"
        )
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "another board"):
            module["stage"](root)
        self.assertEqual(snapshot(root), before)

    def test_foreign_plugin_is_rejected_before_acl_write(self):
        module = load_module()
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        write(
            root,
            "usr/share/rpcd/ucode/e5status.uc",
            "return {foreign:true};\n",
        )
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "Unexpected existing"):
            module["stage"](root)
        self.assertEqual(snapshot(root), before)

    def test_exact_upstream_plugin_baseline_is_replaced(self):
        module = load_module()
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        upstream = (
            HERE.parents[2]
            / "openwrt/luci-app-t551m/root/usr/share/rpcd/ucode/e5status.uc"
        )
        plugin = write(
            root,
            "usr/share/rpcd/ucode/e5status.uc",
            upstream.read_bytes(),
        )
        self.assertEqual(
            hashlib.sha256(plugin.read_bytes()).hexdigest(),
            module["UPSTREAM_PLUGIN_SHA256"],
        )

        changed = module["stage"](root)

        self.assertEqual(len(changed), 2)
        self.assertIn(module["MARKER"], plugin.read_text(encoding="utf-8"))

    def test_bad_or_overbroad_acl_is_rejected(self):
        module = load_module()
        for acl in (
            "{not-json\n",
            json.dumps(
                {
                    "luci-app-mu300": {
                        "description": "broken",
                        "read": {},
                    }
                }
            ),
            json.dumps(
                {
                    "luci-app-mu300": {
                        "description": "overbroad",
                        "read": {
                            "ubus": {
                                "e5status": [
                                    "status",
                                    "cells",
                                    "rates",
                                    "sysinfo",
                                    "sms_head",
                                    "run",
                                ]
                            }
                        },
                    }
                }
            ),
        ):
            with self.subTest(acl=acl[:30]):
                root = make_root()
                self.addCleanup(shutil.rmtree, root.parent, True)
                write(
                    root,
                    "usr/share/rpcd/acl.d/luci-app-mu300.json",
                    acl,
                )
                before = snapshot(root)
                with self.assertRaises(ValueError):
                    module["stage"](root)
                self.assertEqual(snapshot(root), before)


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class RpcContractTests(unittest.TestCase):
    def test_status_sysinfo_rates_and_legacy_sms_schema(self):
        data = run_plugin()
        self.assertEqual(
            data["statusDefault"],
            {"info": "status-info", "slot": "0", "cells": False},
        )
        self.assertEqual(
            data["cellsDefault"],
            {"info": "status-info", "slot": "0", "cells": True},
        )
        self.assertEqual(
            data["sysinfoDefault"],
            {"source": "sysinfo", "slot": None},
        )
        self.assertEqual(
            data["sysinfoSlot1"],
            {"source": "sysinfo", "slot": "1"},
        )
        self.assertEqual(
            data["sysinfoInvalid"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["statusInvalid"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["cellsInvalid"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["ratesDefault"],
            {
                "card": 0,
                "ts": 123.4,
                "device": "sipa_eth0",
                "net": {"rx": 600, "tx": 60},
                "ifindex": 4,
            },
        )
        self.assertEqual(
            data["ratesSlot1"],
            {
                "card": 1,
                "ts": 123.4,
                "device": "sipa_eth8",
                "net": {"rx": 8, "tx": 16},
                "ifindex": 12,
            },
        )
        self.assertEqual(
            data["ratesInvalid"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["smsHead"],
            {
                "source": "mu300-sms",
                "signature":
                    "0:/etc/mu300/sms:22:22:123",
            },
        )
        self.assertEqual(
            data["calls"]["status"],
            [["0", False], ["0", True]],
        )
        self.assertEqual(
            data["calls"]["info"],
            [None, "1"],
        )
        self.assertEqual(data["calls"]["sms_head"], ["0"])

    def test_check_is_read_only_and_cli_is_idempotent(self):
        root = make_root()
        self.addCleanup(shutil.rmtree, root.parent, True)
        before = snapshot(root)

        checked = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(MODULE_PATH),
                "--check",
                str(root),
            ],
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stderr)
        self.assertIn("e5status.uc", checked.stdout)
        self.assertIn("luci-app-mu300.json", checked.stdout)
        self.assertEqual(snapshot(root), before)

        staged = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(MODULE_PATH),
                "--root",
                str(root),
            ],
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(staged.returncode, 0, staged.stderr)
        self.assertIn("e5status.uc", staged.stdout)

        checked_again = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(MODULE_PATH),
                "--check",
                str(root),
            ],
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(checked_again.returncode, 0, checked_again.stderr)
        self.assertEqual(
            checked_again.stdout.strip(),
            "changed: none",
        )

    def test_active_slot_fallbacks_match_nx_runtime(self):
        files, stats = base_files()
        files["/run/mu300-data-sim-actual"] = "1"
        files["/sys/module/sipc_wwan/parameters/card"] = "0"
        data = run_plugin(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "0"},
        )
        self.assertEqual(data["calls"]["status"][0][0], "1")

        files["/run/mu300-data-sim-actual"] = ""
        files["/sys/module/sipc_wwan/parameters/card"] = "1"
        data = run_plugin(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "0"},
        )
        self.assertEqual(data["calls"]["status"][0][0], "1")

        files["/sys/module/sipc_wwan/parameters/card"] = ""
        data = run_plugin(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "1"},
        )
        self.assertEqual(data["calls"]["status"][0][0], "1")

    def test_unknown_active_slot_is_not_replaced_by_saved_preference(self):
        files, stats = base_files()
        files["/run/mu300-data-sim-actual"] = "1"
        stats["/run/mu300/sim-active-unknown"] = {}
        data = run_plugin(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "1"},
        )
        self.assertEqual(
            data["statusDefault"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["cellsDefault"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(
            data["ratesDefault"],
            {"error": "Invalid SIM slot"},
        )
        self.assertEqual(data["calls"]["status"], [])

    def test_shared_inbox_signature_uses_metadata_only(self):
        files, stats = base_files()
        stats["/etc/e5-sms/inbox.json"] = {
            "dev": {"major": 8, "minor": 1},
            "inode": 77,
            "size": 99,
            "mtime": 1234,
        }
        data = run_plugin(files=files, stats=stats)
        self.assertEqual(
            data["smsHead"],
            {
                "source": "e5-sms",
                "signature": "8:1:77:99:1234",
            },
        )
        self.assertEqual(data["calls"]["sms_head"], [])

    def test_two_legacy_sms_slots_are_aggregated_without_body_reads(self):
        data = run_plugin(
            uci={"sim_slots": "2", "data_sim": "0"},
        )
        self.assertEqual(
            data["smsHead"]["signature"],
            "0:/etc/mu300/sms:22:22:123|"
            "1:/etc/mu300/sms/sim1:4:7:456",
        )
        self.assertEqual(data["calls"]["sms_head"], ["0", "1"])
        self.assertNotIn("SECRET", json.dumps(data))

    def test_bad_legacy_sms_metadata_never_invents_signature(self):
        cases = (
            (
                {"0": {"adapter": True}},
                {"error": "SMS metadata unavailable"},
            ),
            (
                {"0": {}},
                {"error": "SMS metadata unavailable"},
            ),
            (
                {
                    "0": {
                        "source": "/etc/mu300/sms",
                        "count": -1,
                        "next_id": 2,
                        "mtime": 3,
                    }
                },
                {"error": "SMS metadata unavailable"},
            ),
            (
                {
                    "0": {
                        "source": "",
                        "count": 1,
                        "next_id": 2,
                        "mtime": 3,
                    }
                },
                {"error": "SMS metadata unavailable"},
            ),
            (
                {"0": {"error": "SMS pool unavailable"}},
                {"error": "SMS pool unavailable"},
            ),
        )
        for heads, expected in cases:
            with self.subTest(heads=heads):
                data = run_plugin(sms_heads=heads)
                self.assertEqual(data["smsHead"], expected)

    def test_invalid_counters_never_report_invented_traffic(self):
        files, stats = base_files()
        files["/sys/class/net/sipa_eth1/statistics/rx_bytes"] = "bad\n"
        data = run_plugin(files=files, stats=stats)
        self.assertIsNone(data["ratesDefault"]["net"])

        files["/sys/class/net/sipa_eth1/statistics/rx_bytes"] = "-1\n"
        data = run_plugin(files=files, stats=stats)
        self.assertEqual(
            data["ratesDefault"],
            {"error": "Counters unavailable"},
        )


if __name__ == "__main__":
    unittest.main()
