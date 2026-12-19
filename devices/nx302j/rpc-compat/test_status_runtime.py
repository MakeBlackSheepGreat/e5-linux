#!/usr/bin/env python3
"""Offline runtime checks for the staged NX302J e5status payload."""

from __future__ import annotations

import json
from pathlib import Path
import shutil
import subprocess
import unittest


HERE = Path(__file__).resolve().parent
PAYLOAD = HERE / "payload/usr/share/rpcd/ucode/e5status.uc"
HARNESS = HERE / "support/status_ucode_harness.cjs"
NODE = shutil.which("node")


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
    stats: dict[str, object] = {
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


def default_sms_heads() -> dict[str, object]:
    return {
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
    }


class StatusRuntimeTests(unittest.TestCase):
    maxDiff = None

    def run_status(
        self,
        *,
        invokes: list[dict] | None = None,
        files: dict[str, str] | None = None,
        stats: dict[str, object] | None = None,
        uci: dict[str, str] | None = None,
        sms_heads: dict[str, object] | None = None,
        sms_heads_throw: bool = False,
    ) -> dict:
        if NODE is None:
            self.skipTest("Node.js is required for the offline harness")
        if files is None or stats is None:
            files, stats = base_files()
        payload = {
            "source": PAYLOAD.read_text(encoding="utf-8"),
            "files": files,
            "stats": stats,
            "uci": uci
            if uci is not None
            else {"sim_slots": "1", "data_sim": "0"},
            "smsHeads": sms_heads
            if sms_heads is not None
            else default_sms_heads(),
            "smsHeadsThrow": sms_heads_throw,
            "invokes": invokes or [],
        }
        completed = subprocess.run(
            [NODE, str(HARNESS)],
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            encoding="utf-8",
            capture_output=True,
            timeout=20,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        return json.loads(completed.stdout)

    @staticmethod
    def by_name(data: dict) -> dict[str, object]:
        return {item["name"]: item["result"] for item in data["results"]}

    def test_five_methods_return_compatible_data_and_validate_slots(self) -> None:
        data = self.run_status(
            invokes=[
                {"name": "status"},
                {"name": "cells"},
                {"name": "status", "args": {"slot": "bad"}},
                {"name": "cells", "args": {"slot": "9"}},
                {"name": "sysinfo"},
                {"name": "sysinfo", "args": {"slot": "1"}},
                {"name": "sysinfo", "args": {"slot": "bad"}},
                {"name": "rates"},
                {"name": "rates", "args": {"slot": "1"}},
                {"name": "rates", "args": {"slot": "bad"}},
                {"name": "sms_head"},
            ]
        )
        results = data["results"]
        self.assertEqual(
            results[0]["result"],
            {"info": "status-info", "slot": "0", "cells": False},
        )
        self.assertEqual(
            results[1]["result"],
            {"info": "status-info", "slot": "0", "cells": True},
        )
        self.assertEqual(results[2]["result"], {"error": "Invalid SIM slot"})
        self.assertEqual(results[3]["result"], {"error": "Invalid SIM slot"})
        self.assertEqual(
            results[4]["result"], {"source": "sysinfo", "slot": None}
        )
        self.assertEqual(
            results[5]["result"], {"source": "sysinfo", "slot": "1"}
        )
        self.assertEqual(results[6]["result"], {"error": "Invalid SIM slot"})
        self.assertEqual(
            results[7]["result"],
            {
                "card": 0,
                "ts": 123.4,
                "device": "sipa_eth0",
                "net": {"rx": 600, "tx": 60},
                "ifindex": 4,
            },
        )
        self.assertEqual(
            results[8]["result"],
            {
                "card": 1,
                "ts": 123.4,
                "device": "sipa_eth8",
                "net": {"rx": 8, "tx": 16},
                "ifindex": 12,
            },
        )
        self.assertEqual(results[9]["result"], {"error": "Invalid SIM slot"})
        self.assertEqual(
            results[10]["result"],
            {"source": "mu300-sms", "signature": "0:/etc/mu300/sms:22:22:123"},
        )
        self.assertEqual(data["calls"]["status"], [["0", False], ["0", True]])
        self.assertEqual(data["calls"]["info"], [None, "1"])
        self.assertEqual(data["calls"]["sms_head"], ["0"])

    def test_active_slot_precedence_and_unknown_marker(self) -> None:
        files, stats = base_files()
        files["/run/mu300-data-sim-actual"] = "1"
        files["/sys/module/sipc_wwan/parameters/card"] = "0"
        data = self.run_status(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "0"},
            invokes=[{"name": "status"}],
        )
        self.assertEqual(data["calls"]["status"], [["1", False]])

        files["/run/mu300-data-sim-actual"] = ""
        files["/sys/module/sipc_wwan/parameters/card"] = "1"
        data = self.run_status(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "0"},
            invokes=[{"name": "status"}],
        )
        self.assertEqual(data["calls"]["status"], [["1", False]])

        files["/sys/module/sipc_wwan/parameters/card"] = ""
        data = self.run_status(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "1"},
            invokes=[{"name": "status"}],
        )
        self.assertEqual(data["calls"]["status"], [["1", False]])

        files["/run/mu300-data-sim-actual"] = "1"
        stats["/run/mu300/sim-active-unknown"] = {}
        data = self.run_status(
            files=files,
            stats=stats,
            uci={"sim_slots": "2", "data_sim": "1"},
            invokes=[
                {"name": "status"},
                {"name": "cells"},
                {"name": "rates"},
            ],
        )
        self.assertEqual(
            self.by_name(data),
            {
                "status": {"error": "Invalid SIM slot"},
                "cells": {"error": "Invalid SIM slot"},
                "rates": {"error": "Invalid SIM slot"},
            },
        )
        self.assertEqual(data["calls"]["status"], [])

    def test_rates_fail_closed_on_missing_secondary_bad_counter_and_clock(self) -> None:
        files, stats = base_files()
        del stats["/sys/class/net/sipa_eth7"]
        data = self.run_status(
            files=files, stats=stats, invokes=[{"name": "rates"}]
        )
        self.assertEqual(data["results"][0]["result"]["net"], {"rx": 300, "tx": 30})

        files, stats = base_files()
        stats["/sys/class/net/sipa_eth1"] = {}
        files["/sys/class/net/sipa_eth1/statistics/rx_bytes"] = "bad\n"
        data = self.run_status(
            files=files, stats=stats, invokes=[{"name": "rates"}]
        )
        self.assertIsNone(data["results"][0]["result"]["net"])

        files, stats = base_files()
        files["/sys/class/net/sipa_eth1/statistics/rx_bytes"] = "-1\n"
        data = self.run_status(
            files=files, stats=stats, invokes=[{"name": "rates"}]
        )
        self.assertEqual(
            data["results"][0]["result"], {"error": "Counters unavailable"}
        )

        files, stats = base_files()
        files["/proc/uptime"] = "bad 1\n"
        data = self.run_status(
            files=files, stats=stats, invokes=[{"name": "rates"}]
        )
        self.assertEqual(
            data["results"][0]["result"], {"error": "Clock unavailable"}
        )

    def test_shared_inbox_signature_uses_metadata_only(self) -> None:
        files, stats = base_files()
        stats["/etc/e5-sms/inbox.json"] = {
            "dev": {"major": 8, "minor": 1},
            "inode": 77,
            "size": 99,
            "mtime": 1234,
        }
        data = self.run_status(
            files=files,
            stats=stats,
            invokes=[{"name": "sms_head"}],
        )
        self.assertEqual(
            data["results"][0]["result"],
            {"source": "e5-sms", "signature": "8:1:77:99:1234"},
        )
        self.assertEqual(data["calls"]["sms_head"], [])

    def test_two_legacy_sms_slots_aggregate_metadata_only(self) -> None:
        data = self.run_status(
            uci={"sim_slots": "2", "data_sim": "0"},
            invokes=[{"name": "sms_head"}],
        )
        self.assertEqual(
            data["results"][0]["result"],
            {
                "source": "mu300-sms",
                "signature": (
                    "0:/etc/mu300/sms:22:22:123|"
                    "1:/etc/mu300/sms/sim1:4:7:456"
                ),
            },
        )
        self.assertEqual(data["calls"]["sms_head"], ["0", "1"])

    def test_bad_legacy_sms_metadata_never_invents_signature(self) -> None:
        cases = (
            ({"0": {"adapter": True}}, {"error": "SMS metadata unavailable"}),
            ({"0": {}}, {"error": "SMS metadata unavailable"}),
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
                data = self.run_status(
                    sms_heads=heads, invokes=[{"name": "sms_head"}]
                )
                self.assertEqual(data["results"][0]["result"], expected)

    def test_source_stays_read_only_and_scoped_to_non_audio_rpc(self) -> None:
        source = PAYLOAD.read_text(encoding="utf-8")
        self.assertIn("// NX302J_E5STATUS_COMPAT_V1", source)
        for forbidden in (
            "fs.writefile",
            "fs.unlink",
            "system(",
            "popen(",
            "import * as uloop",
            "audio",
            "bluetooth",
            "bluez",
            "/dev/",
            "/opt/e5/nv",
            "nr_fixnv",
            "calinv",
        ):
            self.assertNotIn(forbidden, source.casefold())


if __name__ == "__main__":
    unittest.main()
