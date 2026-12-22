from __future__ import annotations

import contextlib
import importlib.util
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
import unittest


HERE = Path(__file__).resolve().parent
PROTOCOL = HERE / "protocol-test.py"


def load_protocol_module():
    spec = importlib.util.spec_from_file_location(
        "nx302j_ufi_protocol_for_tests",
        PROTOCOL,
    )
    if spec is None or spec.loader is None:
        raise RuntimeError("cannot load protocol-test.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


protocol = load_protocol_module()


@unittest.skipUnless(protocol.NODE, "Node.js is required for the bridge harness")
class ProtocolRuntimeTests(unittest.TestCase):
    maxDiff = None

    def test_cli_smoke_passes_on_2333_without_claiming_hardware(self):
        environment = os.environ.copy()
        environment["PYTHONDONTWRITEBYTECODE"] = "1"
        completed = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(PROTOCOL),
            ],
            cwd=str(protocol.E5_ROOT),
            env=environment,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
            timeout=60,
        )
        stdout = completed.stdout.decode("utf-8", "replace")
        stderr = completed.stderr.decode("utf-8", "replace")
        self.assertEqual(completed.returncode, 0, stderr)
        self.assertIn("port=2333", stdout)
        self.assertIn("checks=%d" % len(protocol.CHECK_NAMES), stdout)
        self.assertIn("hardware_verified=false", stdout)
        for secret in (
            protocol.TEST_PASSPHRASE,
            protocol.PASSWORD,
            protocol.NEW_PASSWORD,
            protocol.B64_PASSWORD,
            protocol.B64_NEW_PASSWORD,
        ):
            self.assertNotIn(secret, stdout)
            self.assertNotIn(secret, stderr)

    def test_staged_config_and_real_http_auth_status_error_paths(self):
        with tempfile.TemporaryDirectory(prefix="nx302j-protocol-unit-") as directory:
            base = Path(directory)
            root = base / "root"
            protocol._stage_runtime(root)
            protocol._stage_overlay(root)

            config_path = root / protocol.RUNTIME_CONFIG
            config = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(config["port"], 2333)
            self.assertEqual(config["bind"], "0.0.0.0")
            self.assertIs(config["login_token_enabled"], True)
            self.assertIs(config["kano_weak_token"], False)
            self.assertEqual(config["login_token"], protocol.TEST_TOKEN_HASH)
            init_script = (root / "etc/init.d/ufi-tools").read_text(encoding="utf-8")
            self.assertIn("ufi-tools-launch.py", init_script)
            self.assertIn("PYTHONDONTWRITEBYTECODE=1", init_script)
            launcher = (
                root / "usr/libexec/nx302j/ufi-tools-launch.py"
            ).read_text(encoding="utf-8")
            self.assertIn('"-m", "ufitools", "serve"', launcher)
            self.assertIn("os.umask(0o077)", launcher)

            trace_path = base / "trace.json"
            fields_path = "/api/ui/fields"
            query = "?cmd=queryWiFiModuleSwitch,queryAccessPointInfo"
            with protocol._staged_application(root) as (app, nx_ufi):
                self.assertEqual(nx_ufi.TIMEOUT_SECONDS, 75.0)
                server = app.make_server(
                    bind="127.0.0.1",
                    port=2333,
                    quiet=True,
                )
                thread = threading.Thread(
                    target=server.serve_forever,
                    kwargs={"poll_interval": 0.05},
                    name="nx302j-protocol-runtime-test",
                    daemon=True,
                )
                thread.start()
                try:
                    protocol._set_scenario(
                        protocol._scenario(
                            snapshot=protocol._owner_snapshot(),
                            trace_path=trace_path,
                        )
                    )

                    status, payload, _headers = protocol._http(
                        server.server_address[1],
                        "GET",
                        fields_path + query,
                    )
                    self.assertEqual(status, 401)
                    self.assertEqual(payload, b"")

                    status, payload, _headers = protocol._http(
                        server.server_address[1],
                        "GET",
                        fields_path + query,
                        headers=protocol._signed_headers("GET", fields_path),
                    )
                    self.assertEqual(status, 200)
                    fields = protocol._json_body(payload)
                    self.assertEqual(fields["WiFiModuleSwitch"], "1")
                    self.assertEqual(
                        fields["ResponseList"][0]["AccessPointSwitchStatus"],
                        "1",
                    )
                    self.assertEqual(fields["ResponseList"][0]["SSID"], protocol.SSID)

                    protocol._set_scenario(
                        protocol._scenario(
                            snapshot=protocol._owner_snapshot(up=False, freq=None),
                            trace_path=trace_path,
                        )
                    )
                    status, payload, _headers = protocol._http(
                        server.server_address[1],
                        "GET",
                        fields_path + query,
                        headers=protocol._signed_headers("GET", fields_path),
                    )
                    self.assertEqual(status, 200)
                    down_fields = protocol._json_body(payload)
                    self.assertEqual(down_fields["WiFiModuleSwitch"], "0")
                    self.assertEqual(
                        down_fields["ResponseList"][0]["AccessPointSwitchStatus"],
                        "0",
                    )

                    protocol._set_scenario(
                        protocol._scenario(
                            snapshot=protocol._owner_snapshot(),
                            responses={
                                "POST /settings/hotspot": [{
                                    "status": 503,
                                    "ok": False,
                                    "error": "热点配置重载未确认",
                                }],
                            },
                            trace_path=trace_path,
                        )
                    )
                    status, payload = protocol._post_action(
                        server.server_address[1],
                        {
                            "action": "setAccessPointInfo",
                            "SSID": protocol.SSID,
                            "AuthMode": "WPA2PSK",
                            "EncrypType": "CCMP",
                            "Password": protocol.B64_NEW_PASSWORD,
                            "ApMaxStationNumber": "8",
                            "ApBroadcastDisabled": "0",
                            "ApIsolate": "0",
                            "ChipIndex": "1",
                            "AccessPointIndex": "0",
                        },
                    )
                    self.assertEqual(status, 500)
                    failure = protocol._json_body(payload)
                    self.assertNotIn("result", failure)
                    self.assertEqual(failure["error"], "热点配置重载未确认")
                    self.assertNotIn(protocol.NEW_PASSWORD, payload.decode("utf-8"))
                    self.assertNotIn(
                        protocol.B64_NEW_PASSWORD,
                        payload.decode("utf-8"),
                    )
                finally:
                    server.shutdown()
                    server.server_close()
                    thread.join(timeout=5)

            self.assertEqual(list(root.rglob("__pycache__")), [])
            self.assertEqual(list(root.rglob("*.pyc")), [])

    def test_protocol_port_zero_is_rejected_before_starting_a_server(self):
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with self.assertRaises(SystemExit) as raised:
                protocol.main(["--port", "0"])
        self.assertEqual(raised.exception.code, 2)
        self.assertIn("between 1 and 65535", stderr.getvalue())


if __name__ == "__main__":
    unittest.main()
