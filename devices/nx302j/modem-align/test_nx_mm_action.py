from __future__ import annotations

import importlib.machinery
import importlib.util
import json
from pathlib import Path
import subprocess
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
LOADER = importlib.machinery.SourceFileLoader("nx_mm_action", str(HERE / "nx-mm-action"))
SPEC = importlib.util.spec_from_loader(LOADER.name, LOADER)
MODULE = importlib.util.module_from_spec(SPEC)
assert SPEC and SPEC.loader
LOADER.exec_module(MODULE)


class NxMmActionTests(unittest.TestCase):
    def completed(self, returncode=0, stdout="", stderr=""):
        return subprocess.CompletedProcess([], returncode, stdout, stderr)

    def test_status_uses_fixed_mmcli_json(self):
        payload = {
            "modem": {
                "generic": {
                    "state": "connected",
                    "power-state": "on",
                    "signal-quality": {"value": "82"},
                },
                "3gpp": {"registration-state": "home"},
                "sim": {"path": "/org/freedesktop/ModemManager1/SIM/0"},
            }
        }
        with mock.patch.object(MODULE, "run", return_value=self.completed(stdout=json.dumps(payload))) as run:
            self.assertEqual(MODULE.modem_status()["state"], "connected")
        run.assert_called_once_with(
            ["mmcli", "-J", "-m", "any", "--timeout=20"], 30
        )

    def test_radio_and_data_use_fixed_argv(self):
        with mock.patch.object(MODULE, "run", return_value=self.completed()) as run:
            self.assertTrue(MODULE.set_radio(False)["ok"])
            self.assertTrue(MODULE.set_data(True)["ok"])
        self.assertEqual(run.call_args_list[0].args[0], [
            "mmcli", "-m", "any", "--timeout=45", "--disable"
        ])
        self.assertEqual(run.call_args_list[1].args[0], [
            "ubus", "call", "network.interface.wan", "up"
        ])

    def test_failures_are_static_and_do_not_echo_backend_output(self):
        with mock.patch.object(
            MODULE, "run", return_value=self.completed(1, "secret backend output", "error")
        ):
            value = MODULE.reset_modem()
        self.assertEqual(value, {"ok": False, "error": "modem_reset_failed"})


if __name__ == "__main__":
    unittest.main()
