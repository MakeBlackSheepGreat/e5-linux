#!/usr/bin/env python3
"""Offline staging, ACL, vendor-patch and compatibility contract tests."""

from __future__ import annotations

import copy
import hashlib
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
REPO = HERE.parents[3]

import stage as rpc  # noqa: E402


LEGACY_DASH = (
    E5_ROOT
    / "devices/nx302j/vendor/mu300/rpcd/mu300dash"
)
LEGACY_ACL = (
    E5_ROOT
    / "devices/nx302j/vendor/mu300/acl/luci-app-mu300.json"
)
V1_ARCHIVE = (
    REPO / "artifacts/logs/c13v3-session6-1217/dash-card-a.tgz"
)
UPSTREAM_E5STATUS = (
    E5_ROOT
    / "openwrt/luci-app-t551m/root/usr/share/rpcd/ucode/e5status.uc"
)
UPSTREAM_E5_CPU_ACL = (
    E5_ROOT
    / "openwrt/luci-app-t551m/root/usr/share/rpcd/acl.d/e5-cpu.json"
)
UPSTREAM_E5_SMS_ACL = (
    E5_ROOT
    / "openwrt/overlay/usr/share/rpcd/acl.d/luci-app-e5-sms.json"
)
SMS_V1 = HERE.parent / "sms-compat/e5-sms.uc"
DASH_HARNESS = HERE / "support/dash_ucode_harness.cjs"

HASH_ORIGINAL_TO_COMBINED = (
    "28712103c499e02fd3f7c8a170f2788ec479ce0f31d92e2c330bc8e00b1b904d"
)
HASH_V1_TO_COMBINED = (
    "0898ea6690f5dc5bea4ef59fc8d3cd57cb32828449f3dab4db5ddb6185c143f0"
)

MANAGED_MODES = {
    "usr/libexec/rpcd/e5-cpu": 0o755,
    "usr/libexec/rpcd/e5-nv": 0o755,
    "usr/libexec/rpcd/mu300dash": 0o755,
    "usr/libexec/unisoc-modem/nx-sim-pin.uc": 0o644,
    "usr/libexec/unisoc-modem/sim-pin": 0o755,
    "usr/libexec/unisoc-modem/sim-pin.uc": 0o644,
    "usr/share/rpcd/acl.d/e5-cpu.json": 0o644,
    "usr/share/rpcd/acl.d/e5-nv.json": 0o644,
    "usr/share/rpcd/acl.d/luci-app-e5-sms.json": 0o644,
    "usr/share/rpcd/acl.d/luci-app-mu300.json": 0o644,
    "usr/share/rpcd/ucode/e5-sms.uc": 0o644,
    "usr/share/rpcd/ucode/e5status.uc": 0o644,
}


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def write(root: Path, relative: str, data: str | bytes) -> Path:
    path = root / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding="utf-8")
    else:
        path.write_bytes(data)
    return path


def normalize_lf(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def v1_dash_bytes() -> bytes:
    if not V1_ARCHIVE.is_file():
        raise unittest.SkipTest("V1 dash archive is unavailable")
    with tarfile.open(V1_ARCHIVE, "r:gz") as archive:
        member = archive.getmember("usr/libexec/rpcd/mu300dash")
        stream = archive.extractfile(member)
        if stream is None:
            raise AssertionError("missing V1 dash member")
        return normalize_lf(stream.read())


def legacy_acl_document() -> dict:
    return json.loads(LEGACY_ACL.read_text(encoding="utf-8"))


def make_root(
    base: Path,
    *,
    owner: str = "legacy",
    dash_kind: str = "original",
    acl_style: str = "base",
) -> Path:
    root = base / "root"
    root.mkdir(parents=True)
    write(root, "etc/e5/device-profile", "nx302j\n")

    if dash_kind == "original":
        dash = normalize_lf(LEGACY_DASH.read_bytes())
    elif dash_kind == "v1":
        dash = v1_dash_bytes()
    else:
        raise ValueError(dash_kind)
    write(root, "usr/libexec/rpcd/mu300dash", dash)

    document = legacy_acl_document()
    role = document["luci-app-mu300"]
    if acl_style == "explicit":
        role["read"]["ubus"]["mu300dash"] = [
            "sysinfo",
            "status",
            "sim_get",
            "data_sim_get",
            "data_sim_status",
        ]
        role["write"]["ubus"]["mu300dash"] = [
            "wifi_sleep_set",
            "usb_set",
        ]
    elif acl_style == "deployed-e5status":
        role["read"]["ubus"]["e5status"] = [
            "status",
            "cells",
            "rates",
            "sysinfo",
            "sms_head",
        ]
    elif acl_style != "base":
        raise ValueError(acl_style)
    acl_bytes = (
        LEGACY_ACL.read_bytes()
        if acl_style == "base"
        else (json.dumps(document, ensure_ascii=False, indent=2) + "\n").encode()
    )
    write(root, "usr/share/rpcd/acl.d/luci-app-mu300.json", acl_bytes)

    if owner == "legacy":
        write(
            root,
            "opt/mu300/bin/mu300-at",
            "#!/bin/sh\n"
            "MU300_AT_DIR=${MU300_AT_DIR:-/run/mu300-at}\n"
            "MU300_AT_DAEMON_ONLY=1\n"
            "MU300_AT_LOCK_WAIT=1\n",
        )
        write(root, "opt/mu300/bin/mobile-data", "#!/bin/sh\n")
        write(root, "etc/init.d/mu300-atd", "#!/bin/sh\n")
    elif owner == "t551m":
        write(root, "opt/e5/t551m-atd", "placeholder\n")
        write(root, "etc/init.d/t551m-at", "#!/bin/sh\n")
    elif owner != "none":
        raise ValueError(owner)
    return root


def snapshot(root: Path) -> dict[str, tuple[str, bytes | str]]:
    result: dict[str, tuple[str, bytes | str]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path))
        elif path.is_file():
            result[relative] = ("file", path.read_bytes())
    return result


def archive_members(path: Path) -> dict[str, tuple[int, bytes]]:
    result = {}
    with tarfile.open(path, "r:") as archive:
        for member in archive.getmembers():
            stream = archive.extractfile(member)
            if stream is None:
                raise AssertionError("non-file archive member")
            result[member.name] = (member.mode, stream.read())
    return result


def find_posix_shell() -> str | None:
    candidates = []
    git = shutil.which("git")
    if git:
        git_root = Path(git).resolve().parent.parent
        candidates.extend(
            [
                git_root / "bin/sh.exe",
                git_root / "usr/bin/sh.exe",
                git_root / "bin/bash.exe",
            ]
        )
    candidates.extend(
        [
            Path(r"C:\Program Files\Git\bin\sh.exe"),
            Path(r"C:\Program Files\Git\usr\bin\sh.exe"),
        ]
    )
    for candidate in candidates:
        if candidate.is_file():
            return str(candidate)
    return shutil.which("sh")


def run_dash_ucode(
    source_name: str,
    input_text: str,
    *,
    env: dict[str, str] | None = None,
    files: dict[str, str] | None = None,
    dirs: list[str] | None = None,
    uci: dict[str, str] | None = None,
) -> tuple[int, str]:
    node = shutil.which("node")
    if not node:
        raise unittest.SkipTest("Node.js is required for the offline harness")
    dash_patch = rpc._load_vendor_module("dash_patch")
    request = {
        "source": getattr(dash_patch, source_name),
        "input": input_text,
        "env": env or {},
        "files": files or {},
        "dirs": dirs or [],
        "uci": uci or {},
    }
    completed = subprocess.run(
        [node, str(DASH_HARNESS)],
        input=json.dumps(request, ensure_ascii=False),
        text=True,
        encoding="utf-8",
        capture_output=True,
        timeout=20,
        check=True,
    )
    response = json.loads(completed.stdout)
    if response["error"] is not None:
        raise AssertionError(response["error"])
    return response["code"], response["stdout"]


class StageTests(unittest.TestCase):
    maxDiff = None

    def test_stage_installs_all_payloads_is_idempotent_and_archives(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-") as folder:
            base = Path(folder)
            root = make_root(base)
            before = snapshot(root)
            archive_a = base / "rpc-compat-a.tar"
            archive_b = base / "rpc-compat-b.tar"

            changed = rpc.stage(root, archive=archive_a)
            self.assertEqual(len(changed), 12)
            self.assertEqual(
                {
                    Path(item).resolve().relative_to(root.resolve()).as_posix()
                    for item in changed
                },
                set(MANAGED_MODES),
            )
            self.assertEqual(rpc.check(root), ())
            self.assertEqual(rpc.stage(root, archive=archive_b), ())
            self.assertEqual(archive_a.read_bytes(), archive_b.read_bytes())

            after = snapshot(root)
            for relative, before_entry in before.items():
                if relative not in MANAGED_MODES:
                    self.assertEqual(after[relative], before_entry, relative)

            members = archive_members(archive_a)
            self.assertEqual(list(members), sorted(MANAGED_MODES))
            self.assertEqual(
                {
                    name: mode
                    for name, (mode, _data) in members.items()
                },
                MANAGED_MODES,
            )
            for name, (_mode, data) in members.items():
                self.assertEqual(
                    data,
                    (root / name).read_bytes(),
                    name,
                )
                folded = name.casefold()
                for forbidden in (
                    "audio",
                    "bluetooth",
                    "bluez",
                    "a2dp",
                    "hfp",
                    "misc",
                    "calibration",
                    "cert",
                    "super",
                    "opt/e5/nv",
                ):
                    self.assertNotIn(forbidden, folded, name)

            dash_bytes = (root / "usr/libexec/rpcd/mu300dash").read_bytes()
            self.assertEqual(sha256(dash_bytes), HASH_ORIGINAL_TO_COMBINED)
            dash_text = dash_bytes.decode("utf-8")
            self.assertEqual(
                dash_text.count("NX302J_MU300DASH_COMPAT_V2"), 1
            )
            self.assertEqual(dash_text.count("NX302J_PANEL_PIN_V1"), 1)
            self.assertEqual(dash_text.count("m_nx_sim_set()"), 1)
            pin_patch = rpc._load_vendor_module("panel_pin_patch")
            declarations = pin_patch._do_list_json(dash_text)
            for method in (
                "sim_set",
                "sim_status",
                "sim_pin_get",
                "sim_pin_unlock",
                "sim_pin_set",
                "sim_pin_change",
                "data_sim_get",
                "data_sim_set",
                "data_sim_status",
                "sim_get",
                "cpu_get",
                "cpu_apply",
                "cpu_voltage_get",
                "cpu_voltage_save",
                "sms_send",
                "button_set",
                "wifi_sleep_get",
                "traffic_get",
                "usb_get",
            ):
                self.assertIn(method, declarations)
            self.assertEqual(declarations["rates"], {"slot": "String"})
            self.assertEqual(
                declarations["button_set"],
                {
                    "long": "String",
                    "long_command": "String",
                    "double": "String",
                    "double_command": "String",
                    "power_double": "String",
                    "power_double_command": "String",
                },
            )
            self.assertTrue(
                pin_patch._has_direct_pin_dispatch(dash_text)
            )

            acl = json.loads(
                (root / "usr/share/rpcd/acl.d/luci-app-mu300.json").read_text(
                    encoding="utf-8"
                )
            )["luci-app-mu300"]
            self.assertEqual(
                acl["read"]["ubus"]["e5status"],
                list(rpc.E5STATUS_METHODS),
            )
            self.assertNotIn("e5status", acl["write"]["ubus"])
            self.assertEqual(acl["read"]["ubus"]["e5-cpu"], ["get"])
            self.assertEqual(
                acl["write"]["ubus"]["e5-cpu"], ["apply", "reset"]
            )
            self.assertNotIn("e5-nv", acl["read"]["ubus"])
            self.assertNotIn("e5-nv", acl["write"]["ubus"])
            original = legacy_acl_document()["luci-app-mu300"]
            self.assertEqual(
                acl["read"]["ubus"]["mu300dash"][
                    : len(original["read"]["ubus"]["mu300dash"])
                ],
                original["read"]["ubus"]["mu300dash"],
            )
            self.assertIn("sim_status", acl["read"]["ubus"]["mu300dash"])
            self.assertIn("sim_pin_get", acl["read"]["ubus"]["mu300dash"])
            self.assertEqual(acl["write"]["ubus"]["mu300dash"], ["*"])
            self.assertEqual(
                acl["write"]["ubus"]["mu300-charge"],
                original["write"]["ubus"]["mu300-charge"],
            )
            self.assertEqual(
                acl["read"]["uci"], original["read"]["uci"]
            )

            cpu_acl = json.loads(
                (root / "usr/share/rpcd/acl.d/e5-cpu.json").read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(
                cpu_acl,
                json.loads(UPSTREAM_E5_CPU_ACL.read_text(encoding="utf-8")),
            )
            sms_acl_path = (
                root / "usr/share/rpcd/acl.d/luci-app-e5-sms.json"
            )
            self.assertEqual(
                sms_acl_path.read_bytes(),
                normalize_lf(UPSTREAM_E5_SMS_ACL.read_bytes()),
            )
            nv_acl = json.loads(
                (root / "usr/share/rpcd/acl.d/e5-nv.json").read_text(
                    encoding="utf-8"
                )
            )["e5-nv"]
            self.assertEqual(
                nv_acl["read"]["ubus"], {"e5-nv": ["status"]}
            )
            self.assertEqual(nv_acl["write"], {})
            self.assertNotIn("file", nv_acl["read"])
            self.assertNotIn("cgi-io", nv_acl["read"])

            if os.name != "nt":
                for name, mode in MANAGED_MODES.items():
                    self.assertEqual(
                        stat.S_IMODE((root / name).stat().st_mode),
                        mode,
                        name,
                    )

    def test_v1_dash_upgrades_to_the_known_combined_digest(self) -> None:
        v1_data = v1_dash_bytes()
        self.assertEqual(
            sha256(v1_data),
            "d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60",
        )
        patched = rpc._patch_mu300dash(v1_data)
        self.assertEqual(sha256(patched), HASH_V1_TO_COMBINED)

        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-v1-") as folder:
            root = make_root(Path(folder), dash_kind="v1")
            rpc.stage(root)
            self.assertEqual(
                sha256((root / "usr/libexec/rpcd/mu300dash").read_bytes()),
                HASH_V1_TO_COMBINED,
            )
            self.assertEqual(rpc.stage(root), ())

    def test_explicit_acl_additions_preserve_existing_fields(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-acl-") as folder:
            root = make_root(
                Path(folder), acl_style="deployed-e5status"
            )
            acl_path = (
                root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
            )
            before = json.loads(acl_path.read_text(encoding="utf-8"))
            rpc.stage(root)
            after = json.loads(acl_path.read_text(encoding="utf-8"))
            self.assertEqual(
                after["luci-app-mu300"]["description"],
                before["luci-app-mu300"]["description"],
            )
            self.assertEqual(
                after["luci-app-mu300"]["read"]["ubus"]["e5status"],
                list(rpc.E5STATUS_METHODS),
            )
            self.assertEqual(
                after["luci-app-mu300"]["read"]["uci"],
                before["luci-app-mu300"]["read"]["uci"],
            )

        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-acl2-") as folder:
            root = make_root(Path(folder), acl_style="explicit")
            acl_path = (
                root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
            )
            rpc.stage(root)
            role = json.loads(acl_path.read_text(encoding="utf-8"))[
                "luci-app-mu300"
            ]
            self.assertEqual(
                role["read"]["ubus"]["mu300dash"],
                [
                    "sysinfo",
                    "status",
                    "sim_get",
                    "data_sim_get",
                    "data_sim_status",
                    "sim_status",
                    "sim_pin_get",
                ],
            )
            self.assertEqual(
                role["write"]["ubus"]["mu300dash"],
                [
                    "wifi_sleep_set",
                    "usb_set",
                    "sim_set",
                    "sim_pin_unlock",
                    "sim_pin_set",
                    "sim_pin_change",
                ],
            )

    def test_acl_merge_handles_compact_json_empty_lists_and_order(self) -> None:
        compact = (
            '{"luci-app-mu300":{"read":{"ubus":{"mu300dash":[]}},'
            '"write":{"ubus":{"mu300dash":[]}}}}'
        )
        merged = rpc._merge_acl(compact)
        self.assertEqual(rpc._merge_acl(merged), merged)
        role = json.loads(merged)["luci-app-mu300"]
        self.assertEqual(
            set(role["read"]["ubus"]["e5status"]),
            set(rpc.E5STATUS_METHODS),
        )
        self.assertEqual(role["read"]["ubus"]["e5-cpu"], ["get"])
        self.assertEqual(
            role["write"]["ubus"]["e5-cpu"], ["apply", "reset"]
        )
        self.assertEqual(
            set(role["read"]["ubus"]["mu300dash"]),
            set(rpc.DASH_READ_ADDITIONS),
        )
        self.assertEqual(
            set(role["write"]["ubus"]["mu300dash"]),
            set(rpc.DASH_WRITE_ADDITIONS),
        )

        ordered = copy.deepcopy(role)
        ordered["read"]["ubus"]["e5status"] = [
            "sms_head",
            "sysinfo",
            "rates",
            "cells",
            "status",
        ]
        ordered["read"]["ubus"]["e5-cpu"] = ["get"]
        ordered["write"]["ubus"]["e5-cpu"] = ["reset", "apply"]
        ordered["read"]["ubus"]["mu300dash"] = [
            "sim_pin_get",
            "sim_status",
        ]
        ordered["write"]["ubus"]["mu300dash"] = list(
            rpc.DASH_WRITE_ADDITIONS
        )
        before = (
            '{"luci-app-mu300":'
            + json.dumps(
                {
                    "read": ordered["read"],
                    "write": ordered["write"],
                },
                separators=(",", ":"),
            )
            + "}"
        )
        self.assertEqual(rpc._merge_acl(before), before)

    def test_acl_rejects_widening_duplicate_keys_and_bad_structure(self) -> None:
        base = legacy_acl_document()
        cases = []

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["write"]["ubus"]["e5status"] = [
            "status"
        ]
        cases.append(("e5status must not have write", document))

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["write"]["ubus"]["e5-nv"] = ["sync"]
        cases.append(("must not grant e5-nv writes", document))

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["read"]["ubus"]["e5status"] = [
            *rpc.E5STATUS_METHODS,
            "run",
        ]
        cases.append(("Unexpected existing e5status", document))

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["read"]["ubus"]["e5-nv"] = [
            "status",
            "backups",
        ]
        cases.append(("Unexpected existing e5-nv", document))

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["read"]["ubus"]["e5-cpu"] = [
            "get",
            "apply",
        ]
        cases.append(("Unexpected existing e5-cpu", document))

        document = copy.deepcopy(base)
        document["luci-app-mu300"]["write"]["ubus"]["e5-cpu"] = [
            "apply",
            "reset",
            "*",
        ]
        cases.append(("Unexpected existing e5-cpu", document))

        for message, document in cases:
            with self.subTest(message=message):
                with self.assertRaisesRegex(rpc.StageError, message):
                    rpc._merge_acl(
                        json.dumps(document, ensure_ascii=False)
                    )
        with self.assertRaisesRegex(rpc.StageError, "Duplicate JSON key"):
            rpc._merge_acl(
                '{"luci-app-mu300":{},"luci-app-mu300":{}}'
            )
        with self.assertRaisesRegex(rpc.StageError, "ACL JSON"):
            rpc._merge_acl("{bad")
        with self.assertRaisesRegex(rpc.StageError, "ACL role"):
            rpc._merge_acl("{}")

    def test_known_legacy_payloads_are_upgraded_but_unknown_markers_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-known-") as folder:
            root = make_root(Path(folder))
            write(
                root,
                "usr/share/rpcd/ucode/e5status.uc",
                normalize_lf(UPSTREAM_E5STATUS.read_bytes()),
            )
            write(
                root,
                "usr/share/rpcd/ucode/e5-sms.uc",
                normalize_lf(SMS_V1.read_bytes()),
            )
            changed = {Path(item).name for item in rpc.stage(root)}
            self.assertIn("e5status.uc", changed)
            self.assertIn("e5-sms.uc", changed)
            self.assertEqual(rpc.stage(root), ())

        targets = (
            "usr/share/rpcd/ucode/e5status.uc",
            "usr/libexec/rpcd/e5-cpu",
            "usr/libexec/rpcd/e5-nv",
            "usr/share/rpcd/ucode/e5-sms.uc",
            "usr/libexec/unisoc-modem/sim-pin",
            "usr/libexec/unisoc-modem/nx-sim-pin.uc",
            "usr/libexec/unisoc-modem/sim-pin.uc",
        )
        for relative in targets:
            with self.subTest(relative=relative):
                with tempfile.TemporaryDirectory(
                    prefix="nx302j-rpc-unknown-"
                ) as folder:
                    root = make_root(Path(folder))
                    write(
                        root,
                        relative,
                        "// NX302J_E5STATUS_COMPAT_V1\n"
                        "// NX302J_E5_SMS_COMPAT_V2\n"
                        "// NX302J_PANEL_PIN_V1\n"
                        "print(\"foreign\");\n",
                    )
                    before = snapshot(root)
                    with self.assertRaisesRegex(
                        rpc.StageError, "Refusing to overwrite unexpected"
                    ):
                        rpc.stage(root)
                    self.assertEqual(snapshot(root), before)

    def test_wrong_profile_missing_inputs_and_unsafe_owner_fail_before_write(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-bad-") as folder:
            base = Path(folder)
            cases = []

            root = make_root(base / "profile")
            write(root, "etc/e5/device-profile", "changxing60\n")
            cases.append((root, "expected nx302j"))

            root = make_root(base / "no-dash")
            (root / "usr/libexec/rpcd/mu300dash").unlink()
            cases.append((root, "Missing existing mu300dash"))

            root = make_root(base / "no-acl")
            (
                root / "usr/share/rpcd/acl.d/luci-app-mu300.json"
            ).unlink()
            cases.append((root, "Missing existing luci-app-mu300"))

            root = make_root(base / "no-owner", owner="none")
            cases.append((root, "No safe AT owner"))

            root = make_root(base / "unsafe-legacy")
            client = root / "opt/mu300/bin/mu300-at"
            client.write_bytes(
                client.read_bytes().replace(
                    b"MU300_AT_DAEMON_ONLY", b"REMOVED_FLAG"
                )
            )
            cases.append((root, "No safe AT owner"))

            for root, message in cases:
                with self.subTest(case=root.name):
                    before = snapshot(root)
                    with self.assertRaisesRegex(rpc.StageError, message):
                        rpc.stage(root)
                    self.assertEqual(snapshot(root), before)

    def test_t551m_owner_is_accepted_and_nonfile_targets_are_rejected(
        self,
    ) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-t551m-") as folder:
            root = make_root(Path(folder), owner="t551m")
            self.assertEqual(len(rpc.stage(root)), 12)

        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-dir-") as folder:
            root = make_root(Path(folder))
            target = root / "usr/libexec/rpcd/e5-nv"
            target.mkdir(parents=True)
            before = snapshot(root)
            with self.assertRaisesRegex(
                rpc.StageError, "Target is not a regular file"
            ):
                rpc.stage(root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-link-") as folder:
            base = Path(folder)
            root = make_root(base)
            target = root / "usr/libexec/unisoc-modem/sim-pin"
            target.parent.mkdir(parents=True, exist_ok=True)
            outside = base / "outside"
            outside.write_text("do not replace\n", encoding="utf-8")
            try:
                target.symlink_to(outside)
            except (OSError, NotImplementedError) as error:
                self.skipTest("symlink unavailable: " + str(error))
            before = snapshot(root)
            with self.assertRaisesRegex(rpc.StageError, "symlink"):
                rpc.stage(root)
            self.assertEqual(snapshot(root), before)
            self.assertEqual(
                outside.read_text(encoding="utf-8"), "do not replace\n"
            )

    def test_preflight_rejects_all_cases_before_any_target_write(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-atomic-") as folder:
            root = make_root(Path(folder))
            write(root, "usr/libexec/rpcd/e5-nv", "foreign\n")
            before = snapshot(root)
            with self.assertRaisesRegex(
                rpc.StageError, "Refusing to overwrite unexpected"
            ):
                rpc.stage(root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-temp-") as folder:
            root = make_root(Path(folder))
            temporary = (
                root / "usr/libexec/rpcd/.mu300dash.rpc-compat.tmp"
            )
            write(root, temporary.relative_to(root).as_posix(), "occupied\n")
            before = snapshot(root)
            with self.assertRaisesRegex(
                rpc.StageError, "Temporary staging file already exists"
            ):
                rpc.stage(root)
            self.assertEqual(snapshot(root), before)

    def test_cli_check_stage_archive_and_errors(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-cli-") as folder:
            base = Path(folder)
            root = make_root(base)
            before = snapshot(root)
            command = [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(HERE / "stage.py"),
            ]
            checked = subprocess.run(
                [*command, "--check", str(root)],
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)
            self.assertIn("changed:", checked.stdout)
            self.assertIn("mu300dash", checked.stdout)
            self.assertEqual(snapshot(root), before)

            archive = base / "overlay.tar"
            staged = subprocess.run(
                [*command, "--root", str(root), "--archive", str(archive)],
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(staged.returncode, 0, staged.stderr)
            self.assertIn("archive:", staged.stdout)
            self.assertTrue(archive.is_file())

            again = subprocess.run(
                [*command, "--check", str(root)],
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(again.returncode, 0, again.stderr)
            self.assertEqual(again.stdout.strip(), "changed: none")

            bad = subprocess.run(
                [*command, "--root", str(base / "missing")],
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(bad.returncode, 2)
            self.assertIn("rpc-compat:", bad.stderr)

    def test_mu300dash_patch_has_valid_shell_and_confirmation_gate(self) -> None:
        with tempfile.TemporaryDirectory(prefix="nx302j-rpc-sh-") as folder:
            root = make_root(Path(folder))
            rpc.stage(root)
            dash_text = (
                root / "usr/libexec/rpcd/mu300dash"
            ).read_text(encoding="utf-8")
            self.assertEqual(dash_text.count('m_nx_sim_set()'), 1)
            self.assertIn("exec /usr/bin/ucode \"$DASH/sim-pin\" \"$2\"", dash_text)
            pin_dispatch = dash_text.index(
                'exec /usr/bin/ucode "$DASH/sim-pin" "$2"'
            )
            input_read = dash_text.index("INPUT=$(cat 2>/dev/null)")
            sms_library = dash_text.index("MU300_SMS_POOL_LIB")
            self.assertLess(pin_dispatch, input_read)
            self.assertLess(input_read, sms_library)
            self.assertIn("call:sim_set) m_nx_sim_set ;;", dash_text)
            self.assertIn("call:sim_status) m_nx_sim_status ;;", dash_text)
            self.assertIn(
                'data_sim_get) "$DASH/data-sim" get ;;', dash_text
            )
            self.assertIn(
                'data_sim_set) "$DASH/data-sim" start "$(inp \'@.target\')" ;;',
                dash_text,
            )
            self.assertNotIn('data-sim" set', dash_text)
            shell = find_posix_shell()
            if not shell:
                self.skipTest("POSIX sh is unavailable")
            checked = subprocess.run(
                [shell, "-n", str(root / "usr/libexec/rpcd/mu300dash")],
                text=True,
                encoding="utf-8",
                errors="replace",
                capture_output=True,
                timeout=20,
                check=False,
            )
            self.assertEqual(checked.returncode, 0, checked.stderr)

        code, stdout = run_dash_ucode(
            "SIM_VALIDATE_UCODE",
            json.dumps(
                {"slot": "1", "current": "0", "confirm": True}
            ),
        )
        self.assertEqual(code, 0)
        self.assertEqual(stdout, "1 0\n")

        for invalid in (
            {"slot": "1", "current": "0", "confirm": False},
            {"slot": "1", "current": "0", "confirm": "true"},
            {"slot": 1, "current": "0", "confirm": True},
            {"slot": "2", "current": "0", "confirm": True},
        ):
            with self.subTest(invalid=invalid):
                code, stdout = run_dash_ucode(
                    "SIM_VALIDATE_UCODE", json.dumps(invalid)
                )
                self.assertEqual(code, 1)
                result = json.loads(stdout)
                self.assertFalse(result["ok"])
                self.assertEqual(result["state"], "error")
                self.assertTrue(result["error"])

        code, stdout = run_dash_ucode(
            "SIM_GET_CHECK_UCODE",
            json.dumps({"ok": 1, "actual_sim": 1, "saved_sim": 0}),
            env={"MU300_REQUEST_CURRENT": "0", "MU300_REQUEST_TARGET": "1"},
        )
        self.assertEqual(code, 1)
        self.assertEqual(
            json.loads(stdout)["error"],
            "Data SIM changed; refresh before switching",
        )

    def test_mu300dash_sim_start_status_and_rates_ucode(self) -> None:
        dash_patch = rpc._load_vendor_module("dash_patch")
        alphabet = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz"
        legacy = "abcDEF0123"
        token = "".join(
            format(alphabet.index(char), "02x") for char in legacy
        ) + "0" * 12
        self.assertEqual(len(token), 32)

        code, stdout = run_dash_ucode(
            "SIM_START_UCODE",
            json.dumps({"ok": 1, "started": 1, "id": legacy, "kind": "data"}),
            env={"MU300_REQUEST_TARGET": "1"},
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(stdout),
            {"ok": True, "state": "running", "id": token, "target": "1"},
        )

        code, stdout = run_dash_ucode(
            "SIM_STATUS_ID_UCODE", json.dumps({"id": token})
        )
        self.assertEqual(code, 0)
        self.assertEqual(stdout, legacy + " " + token + "\n")

        code, stdout = run_dash_ucode(
            "SIM_STATUS_UCODE",
            json.dumps({"id": legacy, "state": "queued", "ok": 1}),
            env={"MU300_LEGACY_ID": legacy, "MU300_PUBLIC_ID": token},
        )
        self.assertEqual(code, 0)
        self.assertEqual(
            json.loads(stdout),
            {"ok": True, "state": "running", "id": token},
        )
        self.assertIsNotNone(dash_patch.RATES_UCODE)

        files = {
            "/proc/uptime": "123.4 456.7\n",
            "/proc/sys/kernel/random/boot_id": "boot-id\n",
            "/sys/class/net/sipa_eth0/ifindex": "4\n",
        }
        dirs = ["/sys/class/net/sipa_eth" + str(index) for index in range(8)]
        for index in range(8):
            files[f"/sys/class/net/sipa_eth{index}/statistics/rx_bytes"] = (
                str(index + 1) + "\n"
            )
            files[f"/sys/class/net/sipa_eth{index}/statistics/tx_bytes"] = (
                str((index + 1) * 10) + "\n"
            )
        code, stdout = run_dash_ucode(
            "RATES_UCODE",
            json.dumps({"slot": "0"}),
            files=files,
            dirs=dirs,
            uci={"unisoc_modem.main.data_sim": "1"},
        )
        self.assertEqual(code, 0)
        result = json.loads(stdout)
        self.assertEqual(
            {
                key: result[key]
                for key in (
                    "card",
                    "ts",
                    "device",
                    "available",
                    "ifindex",
                    "boot_id",
                    "net",
                    "rx",
                    "tx",
                )
            },
            {
                "card": 0,
                "ts": 123.4,
                "device": "sipa_eth0",
                "available": True,
                "ifindex": 4,
                "boot_id": "boot-id",
                "net": {"rx": 36, "tx": 360},
                "rx": 36,
                "tx": 360,
            },
        )


class UpstreamComparisonTests(unittest.TestCase):
    def test_payload_copies_match_reviewed_component_sources(self) -> None:
        pairs = {
            "usr/libexec/rpcd/e5-cpu": HERE.parent / "cpu-compat/e5-cpu.py",
            "usr/libexec/rpcd/e5-nv": HERE.parent / "nv-compat/e5_nv.py",
            "usr/libexec/unisoc-modem/sim-pin.uc": (
                E5_ROOT
                / "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/sim-pin.uc"
            ),
            "usr/libexec/unisoc-modem/sim-pin": (
                HERE.parent / "panel-pin/payload/usr/libexec/unisoc-modem/sim-pin"
            ),
        }
        for payload_name, source in pairs.items():
            with self.subTest(payload=payload_name):
                payload = HERE / "payload" / payload_name
                self.assertEqual(
                    payload.read_bytes(),
                    normalize_lf(source.read_bytes()),
                )

        modem_pin = (
            HERE / "payload/usr/libexec/unisoc-modem/nx-sim-pin.uc"
        ).read_text(encoding="utf-8")
        self.assertIn("/opt/nx-e5/nx-mm-control.py", modem_pin)
        self.assertIn("function atModemManager", modem_pin)

        vendored = {
            "vendor/dash_patch.py": HERE.parent / "dash-compat/patch-mu300dash.py",
            "vendor/panel_pin_patch.py": HERE.parent / "panel-pin/generate.py",
            "support/dash_ucode_harness.cjs": (
                HERE.parent / "dash-compat/ucode_logic_harness.cjs"
            ),
            "support/sms_ucode_harness.cjs": (
                HERE.parent / "sms-compat/ucode_harness.cjs"
            ),
        }
        for copied_name, source in vendored.items():
            with self.subTest(copied=copied_name):
                copied = HERE / copied_name
                self.assertEqual(
                    copied.read_bytes().replace(b"\r\n", b"\n"),
                    source.read_bytes().replace(b"\r\n", b"\n"),
                )

        import runpy

        generator = runpy.run_path(
            str(HERE.parent / "panel-status/generate.py")
        )
        self.assertEqual(
            (HERE / "payload/usr/share/rpcd/ucode/e5status.uc").read_text(
                encoding="utf-8"
            ),
            normalize_lf(generator["PLUGIN_TEXT"].encode("utf-8")).decode(
                "utf-8"
            ),
        )


if __name__ == "__main__":
    unittest.main()
