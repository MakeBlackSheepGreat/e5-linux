#!/usr/bin/env python3
"""Offline regression tests for the NX302J SIM PIN staging generator."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / "generate.py"
REPO = HERE.parents[2]
WORKSPACE = REPO.parent
UPSTREAM_APP = REPO / "openwrt/luci-app-t551m/root"
UPSTREAM_DASH = UPSTREAM_APP / "usr/libexec/rpcd/mu300dash"
UPSTREAM_ACL = UPSTREAM_APP / "usr/share/rpcd/acl.d/luci-app-mu300.json"
UPSTREAM_SIM_PIN = UPSTREAM_APP / "usr/libexec/unisoc-modem/sim-pin"
UPSTREAM_SIM_PIN_UC = UPSTREAM_APP / "usr/libexec/unisoc-modem/sim-pin.uc"
OLD_DASH = (
    WORKSPACE
    / "mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/rpcd/mu300dash"
)
OLD_MU300_AT = WORKSPACE / "mu300-linux/rootfs/overlay/opt/mu300/bin/mu300-at"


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


def canonical(data: bytes) -> bytes:
    """Match devices/staging.py source_bytes() for deployed UTF-8 assets."""
    return data.replace(b"\r\n", b"\n")


def legacy_dash_bytes() -> bytes:
    if OLD_DASH.is_file():
        return OLD_DASH.read_bytes().replace(b"\r\n", b"\n")
    text = UPSTREAM_DASH.read_text(encoding="utf-8").replace("\r\n", "\n")
    lines = text.splitlines(keepends=True)
    first = next(
        index for index, line in enumerate(lines)
        if line.startswith("# Dedicated credential path:")
    )
    last = next(
        index for index in range(first, len(lines))
        if lines[index].startswith("fi")
    )
    lines = lines[:first] + lines[last + 1:]
    text = "".join(lines)
    text = "".join(
        line for line in text.splitlines(keepends=True)
        if not any(
            '"' + method + '"' in line
            for method in (
                "sim_pin_get",
                "sim_pin_set",
                "sim_pin_change",
                "sim_pin_unlock",
            )
        )
    )
    return text.encode("utf-8")


def legacy_acl_text() -> str:
    document = json.loads(UPSTREAM_ACL.read_text(encoding="utf-8"))
    methods = document["luci-app-mu300"]["read"]["ubus"]["mu300dash"]
    document["luci-app-mu300"]["read"]["ubus"]["mu300dash"] = [
        method for method in methods if not method.startswith("sim_pin_")
    ]
    return json.dumps(document, ensure_ascii=False, indent=2) + "\n"


def legacy_client_bytes() -> bytes:
    if OLD_MU300_AT.is_file():
        return OLD_MU300_AT.read_bytes()
    return (
        b"#!/bin/sh\n"
        b"DIR=${MU300_AT_DIR:-/run/mu300-at}\n"
        b"WAIT=${MU300_AT_LOCK_WAIT:-90}\n"
        b"[ \"${MU300_AT_DAEMON_ONLY:-0}\" = 1 ] || exit 1\n"
        b"printf '%s\\n' \"$3\"\n"
    )


def make_root(kind: str = "legacy", *, crlf: bool = False) -> Path:
    parent = Path(tempfile.mkdtemp(prefix="nx302j-panel-pin-"))
    root = parent / "root"
    root.mkdir()
    write(root, "etc/e5/device-profile", "nx302j\n")
    if kind == "upstream":
        def upstream(path: Path) -> bytes:
            data = canonical(path.read_bytes())
            return data.replace(b"\n", b"\r\n") if crlf else data

        write(root, "usr/libexec/rpcd/mu300dash", upstream(UPSTREAM_DASH))
        write(root, "usr/share/rpcd/acl.d/luci-app-mu300.json",
              upstream(UPSTREAM_ACL))
        write(root, "usr/libexec/unisoc-modem/sim-pin",
              upstream(UPSTREAM_SIM_PIN))
        write(root, "usr/libexec/unisoc-modem/sim-pin.uc",
              upstream(UPSTREAM_SIM_PIN_UC))
        write(root, "opt/e5/t551m-atd", b"placeholder\n")
        write(root, "etc/init.d/t551m-at", b"#!/bin/sh\n")
    else:
        write(root, "usr/libexec/rpcd/mu300dash", legacy_dash_bytes())
        write(root, "usr/share/rpcd/acl.d/luci-app-mu300.json",
              legacy_acl_text())
        if kind == "legacy":
            write(root, "opt/mu300/bin/mu300-at", legacy_client_bytes())
            write(root, "opt/mu300/bin/mobile-data", b"#!/bin/sh\n")
            write(root, "etc/init.d/mu300-atd", b"#!/bin/sh\n")
        elif kind == "t551m":
            write(root, "opt/e5/t551m-atd", b"placeholder\n")
            write(root, "etc/init.d/t551m-at", b"#!/bin/sh\n")
        elif kind != "none":
            raise ValueError(kind)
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


def strip_generator_dash_patch(data: bytes) -> bytes:
    text = data.decode("utf-8")
    pattern = (
        r"\n# NX302J_PANEL_PIN_V1: bypass generic AT history and method logging\.\n"
        r'if \[ "\$\{1:-\}" = call \]; then\n'
        r'    case "\$\{2:-\}" in\n'
        r"        sim_pin_get\|sim_pin_unlock\|sim_pin_set\|sim_pin_change\)\n"
        r'            exec /usr/bin/ucode "\$DASH/sim-pin" "\$2"\n'
        r"            ;;\n"
        r"    esac\n"
        r"fi"
    )
    import re
    text, count = re.subn(pattern, "", text, count=1)
    if count != 1:
        raise AssertionError("generator dispatch block missing")
    lines = text.splitlines(keepends=True)
    text = "".join(
        line for line in lines
        if not any(
            line.startswith('\t"' + method + '":')
            for method in (
                "sim_pin_get",
                "sim_pin_set",
                "sim_pin_change",
                "sim_pin_unlock",
            )
        )
    )
    return text.encode("utf-8")


class GeneratorTests(unittest.TestCase):
    def test_bundled_core_is_exact_e12e6b0_upstream(self):
        module = load_module()
        payload_core = (
            HERE / "payload/usr/libexec/unisoc-modem/sim-pin.uc"
        ).read_bytes()
        self.assertNotIn(b"\r\n", payload_core)
        self.assertEqual(payload_core, canonical(UPSTREAM_SIM_PIN_UC.read_bytes()))
        self.assertEqual(
            hashlib.sha256(payload_core).hexdigest(),
            module["UPSTREAM_SIM_PIN_UC_SHA256"],
        )
        self.assertEqual(
            hashlib.sha256(canonical(UPSTREAM_DASH.read_bytes())).hexdigest(),
            module["UPSTREAM_DASH_SHA256"],
        )
        self.assertEqual(
            hashlib.sha256(
                canonical(UPSTREAM_SIM_PIN.read_bytes())
            ).hexdigest(),
            module["UPSTREAM_SIM_PIN_RUNNER_SHA256"],
        )

    def test_legacy_stage_is_minimal_idempotent_and_preserves_functions(self):
        module = load_module()
        root = make_root("legacy")
        self.addCleanup(shutil.rmtree, root.parent, True)
        original_dash = (root / "usr/libexec/rpcd/mu300dash").read_bytes()
        original_acl = json.loads(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_text(
                encoding="utf-8"
            )
        )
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
            timeout=20,
            check=False,
        )
        self.assertEqual(checked.returncode, 0, checked.stdout + checked.stderr)
        self.assertIn("mu300dash", checked.stdout)
        self.assertIn("nx-sim-pin.uc", checked.stdout)
        self.assertEqual(snapshot(root), before)

        changed = module["stage"](root)
        self.assertEqual(len(changed), 5)
        self.assertEqual(
            [Path(item).resolve() for item in changed],
            [
                (root / "usr/libexec/rpcd/mu300dash").resolve(),
                (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").resolve(),
                (root / "usr/libexec/unisoc-modem/sim-pin").resolve(),
                (root / "usr/libexec/unisoc-modem/sim-pin.uc").resolve(),
                (root / "usr/libexec/unisoc-modem/nx-sim-pin.uc").resolve(),
            ],
        )

        dash_path = root / "usr/libexec/rpcd/mu300dash"
        dash_data = dash_path.read_bytes()
        self.assertEqual(strip_generator_dash_patch(dash_data), original_dash)
        dash_text = dash_data.decode("utf-8")
        self.assertLess(
            dash_text.index("NX302J_PANEL_PIN_V1"),
            dash_text.index("INPUT=$(cat"),
        )
        self.assertLess(
            dash_text.index("NX302J_PANEL_PIN_V1"),
            dash_text.index('case "${1:-}:${2:-}" in'),
        )
        for preserved in (
            "m_sms_list()",
            "wifi_sleep_get)",
            "traffic_policy_set)",
            "usb_set)",
            "sim_get)",
        ):
            self.assertIn(preserved, dash_text)
        declarations = module["_do_list_json"](dash_text)
        for method, schema in module["PIN_DECLARATIONS"].items():
            self.assertEqual(declarations[method], schema)
        self.assertIn("sysinfo", declarations)

        acl = json.loads(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_text(
                encoding="utf-8"
            )
        )
        expected_acl = json.loads(json.dumps(original_acl))
        expected_acl["luci-app-mu300"]["read"]["ubus"]["mu300dash"].append(
            "sim_pin_get"
        )
        self.assertEqual(acl, expected_acl)
        self.assertEqual(
            acl["luci-app-mu300"]["read"]["ubus"]["mu300dash"],
            original_acl["luci-app-mu300"]["read"]["ubus"]["mu300dash"]
            + ["sim_pin_get"],
        )
        self.assertEqual(
            acl["luci-app-mu300"]["write"]["ubus"]["mu300dash"],
            ["*"],
        )
        payload_core = (
            HERE / "payload/usr/libexec/unisoc-modem/sim-pin.uc"
        ).read_bytes()
        self.assertEqual(
            (root / "usr/libexec/unisoc-modem/sim-pin.uc").read_bytes(),
            payload_core,
        )
        if os.name != "nt":
            self.assertEqual(
                stat.S_IMODE((root / "usr/libexec/unisoc-modem/sim-pin").stat().st_mode),
                0o755,
            )
            self.assertEqual(
                stat.S_IMODE(
                    (root / "usr/libexec/unisoc-modem/nx-sim-pin.uc").stat().st_mode
                ),
                0o644,
            )

        after = snapshot(root)
        self.assertEqual(module["stage"](root), ())
        self.assertEqual(snapshot(root), after)
        second = subprocess.run(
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
            timeout=20,
            check=False,
        )
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertIn("changed: none", second.stdout)

    def test_upstream_root_keeps_upstream_dash_and_acl_bytes(self):
        module = load_module()
        root = make_root("upstream")
        self.addCleanup(shutil.rmtree, root.parent, True)
        before_dash = (root / "usr/libexec/rpcd/mu300dash").read_bytes()
        before_acl = (
            root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
        ).read_bytes()
        before_core = (
            root / "usr/libexec/unisoc-modem/sim-pin.uc"
        ).read_bytes()
        changed = module["stage"](root)
        self.assertEqual(
            {Path(item).name for item in changed},
            {"sim-pin", "nx-sim-pin.uc"},
        )
        self.assertEqual(
            (root / "usr/libexec/rpcd/mu300dash").read_bytes(), before_dash
        )
        self.assertEqual(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_bytes(),
            before_acl,
        )
        self.assertEqual(
            (root / "usr/libexec/unisoc-modem/sim-pin.uc").read_bytes(),
            before_core,
        )
        self.assertIn(
            b"NX302J_PANEL_PIN_V1",
            (root / "usr/libexec/unisoc-modem/nx-sim-pin.uc").read_bytes(),
        )
        self.assertEqual(module["stage"](root), ())

    def test_crlf_upstream_root_is_accepted_and_canonicalized(self):
        module = load_module()
        root = make_root("upstream", crlf=True)
        self.addCleanup(shutil.rmtree, root.parent, True)
        before_dash = (root / "usr/libexec/rpcd/mu300dash").read_bytes()
        before_acl = (
            root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
        ).read_bytes()
        changed = module["stage"](root)
        self.assertEqual(
            (root / "usr/libexec/rpcd/mu300dash").read_bytes(),
            before_dash,
        )
        self.assertEqual(
            (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_bytes(),
            before_acl,
        )
        self.assertEqual(
            (root / "usr/libexec/unisoc-modem/sim-pin.uc").read_bytes(),
            canonical(UPSTREAM_SIM_PIN_UC.read_bytes()),
        )
        self.assertEqual(
            {Path(item).name for item in changed},
            {"sim-pin", "sim-pin.uc", "nx-sim-pin.uc"},
        )
        self.assertEqual(module["stage"](root), ())

    def test_acl_adds_only_missing_explicit_write_methods(self):
        module = load_module()
        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        acl_path = root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
        document = json.loads(acl_path.read_text(encoding="utf-8"))
        role = document["luci-app-mu300"]
        role["read"]["ubus"]["mu300dash"] = ["sysinfo", "wifi_sleep_get"]
        role["write"]["ubus"]["mu300dash"] = ["wifi_sleep_set", "usb_set"]
        acl_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        module["stage"](root)
        after = json.loads(acl_path.read_text(encoding="utf-8"))[
            "luci-app-mu300"
        ]
        self.assertEqual(
            after["read"]["ubus"]["mu300dash"],
            ["sysinfo", "wifi_sleep_get", "sim_pin_get"],
        )
        self.assertEqual(
            after["write"]["ubus"]["mu300dash"],
            [
                "wifi_sleep_set",
                "usb_set",
                "sim_pin_unlock",
                "sim_pin_set",
                "sim_pin_change",
            ],
        )
        self.assertEqual(
            after["write"]["ubus"]["e5-charge"],
            ["configure", "full_once"],
        )
        self.assertEqual(module["stage"](root), ())

    def test_acl_handles_empty_method_lists(self):
        module = load_module()
        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        acl_path = root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
        document = json.loads(acl_path.read_text(encoding="utf-8"))
        role = document["luci-app-mu300"]
        role["read"]["ubus"]["mu300dash"] = []
        role["write"]["ubus"]["mu300dash"] = []
        acl_path.write_text(
            json.dumps(document, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )
        module["stage"](root)
        after = json.loads(acl_path.read_text(encoding="utf-8"))[
            "luci-app-mu300"
        ]
        self.assertEqual(after["read"]["ubus"]["mu300dash"], ["sim_pin_get"])
        self.assertEqual(
            after["write"]["ubus"]["mu300dash"],
            ["sim_pin_unlock", "sim_pin_set", "sim_pin_change"],
        )
        self.assertEqual(module["stage"](root), ())

    def test_archive_is_deterministic_and_matches_staged_files(self):
        module = load_module()
        root = make_root("legacy")
        self.addCleanup(shutil.rmtree, root.parent, True)
        archive_a = root.parent / "increment-a.tar"
        archive_b = root.parent / "increment-b.tar"
        module["stage"](root, archive=archive_a)
        module["stage"](root, archive=archive_b)
        self.assertEqual(archive_a.read_bytes(), archive_b.read_bytes())
        expected = {
            "usr/libexec/rpcd/mu300dash": 0o755,
            "usr/libexec/unisoc-modem/nx-sim-pin.uc": 0o644,
            "usr/libexec/unisoc-modem/sim-pin": 0o755,
            "usr/libexec/unisoc-modem/sim-pin.uc": 0o644,
            "usr/share/rpcd/acl.d/luci-app-mu300.json": 0o644,
        }
        with tarfile.open(archive_a, "r:") as archive:
            members = archive.getmembers()
            self.assertEqual([item.name for item in members], list(expected))
            for item in members:
                self.assertEqual(item.mtime, 0)
                self.assertEqual(item.uid, 0)
                self.assertEqual(item.gid, 0)
                self.assertEqual(item.mode, expected[item.name])
                payload = archive.extractfile(item).read()
                self.assertEqual(payload, (root / item.name).read_bytes())

    def test_rejects_unknown_or_unsafe_targets_without_partial_writes(self):
        module = load_module()
        cases = []

        root = make_root("legacy")
        self.addCleanup(shutil.rmtree, root.parent, True)
        write(root, "usr/libexec/unisoc-modem/sim-pin.uc", "foreign core\n")
        cases.append(root)

        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        dash = root / "usr/libexec/rpcd/mu300dash"
        dash.write_bytes(
            dash.read_bytes().replace(
                b'"sysinfo": { },',
                b'"sim_pin_get": { "slot": "String" },\n\t"sysinfo": { },',
                1,
            )
        )
        cases.append(root)

        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        write(root, "usr/libexec/unisoc-modem/sim-pin", "foreign runner\n")
        cases.append(root)

        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        module["stage"](root)
        dash = root / "usr/libexec/rpcd/mu300dash"
        dash.write_text(
            dash.read_text(encoding="utf-8").replace(
                '"sim_pin_get": {"slot": "String"}',
                '"sim_pin_get": {"slot": "Bool"}',
                1,
            ),
            encoding="utf-8",
        )
        cases.append(root)

        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        module["stage"](root)
        dash = root / "usr/libexec/rpcd/mu300dash"
        dash.write_text(
            dash.read_text(encoding="utf-8").replace(
                '\t"sim_pin_unlock":',
                '\t"sim_pin_extra": {},\n\t"sim_pin_unlock":',
                1,
            ),
            encoding="utf-8",
        )
        cases.append(root)

        for root in cases:
            before = snapshot(root)
            with self.assertRaises(ValueError):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

    def test_rejects_wrong_profile_missing_owner_and_unsafe_legacy_client(self):
        module = load_module()
        wrong = make_root("t551m")
        self.addCleanup(shutil.rmtree, wrong.parent, True)
        write(wrong, "etc/e5/device-profile", "changxing60\n")
        before = snapshot(wrong)
        with self.assertRaisesRegex(ValueError, "another board"):
            module["stage"](wrong)
        self.assertEqual(snapshot(wrong), before)

        missing = make_root("none")
        self.addCleanup(shutil.rmtree, missing.parent, True)
        with self.assertRaisesRegex(ValueError, "No safe AT owner"):
            module["stage"](missing)

        unsafe = make_root("legacy")
        self.addCleanup(shutil.rmtree, unsafe.parent, True)
        client = unsafe / "opt/mu300/bin/mu300-at"
        client.write_bytes(
            client.read_bytes().replace(b"MU300_AT_DAEMON_ONLY", b"UNUSED_FLAG")
        )
        with self.assertRaisesRegex(ValueError, "No safe AT owner"):
            module["stage"](unsafe)

        # A t551m owner makes the legacy client irrelevant at runtime.
        write(unsafe, "opt/e5/t551m-atd", b"placeholder\n")
        write(unsafe, "etc/init.d/t551m-at", b"#!/bin/sh\n")
        self.assertEqual(len(module["stage"](unsafe)), 5)

    def test_rejects_symlink_targets_and_nonfile_target(self):
        module = load_module()
        root = make_root("t551m")
        self.addCleanup(shutil.rmtree, root.parent, True)
        target = root / "usr/libexec/unisoc-modem/sim-pin"
        outside = root.parent / "outside"
        outside.write_text("do not replace\n", encoding="utf-8")
        try:
            target.symlink_to(outside)
        except (OSError, NotImplementedError) as error:
            self.skipTest("symlink unavailable: " + str(error))
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "symlink"):
            module["stage"](root)
        self.assertEqual(snapshot(root), before)
        self.assertEqual(outside.read_text(encoding="utf-8"), "do not replace\n")

        target.unlink()
        target.mkdir()
        before = snapshot(root)
        with self.assertRaisesRegex(ValueError, "not a file"):
            module["stage"](root)
        self.assertEqual(snapshot(root), before)

    def test_crlf_mu300dash_is_patched_without_mixed_newlines(self):
        module = load_module()
        root = make_root("legacy")
        self.addCleanup(shutil.rmtree, root.parent, True)
        dash = root / "usr/libexec/rpcd/mu300dash"
        dash.write_bytes(dash.read_bytes().replace(b"\n", b"\r\n"))
        module["stage"](root)
        data = dash.read_bytes()
        self.assertEqual(data.count(b"\n"), data.count(b"\r\n"))
        self.assertIn(b"\r\n    case \"${2:-}\" in\r\n", data)
        module["stage"](root)

    def test_cli_errors_are_nonzero_and_syntactically_bounded(self):
        root = make_root("none")
        self.addCleanup(shutil.rmtree, root.parent, True)
        before = snapshot(root)
        result = subprocess.run(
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
            timeout=20,
            check=False,
        )
        self.assertEqual(result.returncode, 2)
        self.assertIn("panel-pin:", result.stdout)
        self.assertEqual(snapshot(root), before)


if __name__ == "__main__":
    unittest.main()
