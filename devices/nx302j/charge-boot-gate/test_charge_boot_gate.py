#!/usr/bin/env python3
"""Offline and synthetic-root tests for the NX302J charge boot gate candidate."""

from __future__ import annotations

import hashlib
import importlib.util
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
from unittest.mock import Mock, patch


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
NATIVE_DIR = WORKSPACE / "tools" / "nx-display"
NX_DIR = HERE.parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

import build_candidate  # noqa: E402
import candidate_lib  # noqa: E402
import install_candidate  # noqa: E402


CANDIDATE = HERE / "candidate"
NODE = shutil.which("node")
RAW_POLICY = runpy.run_path(str(NATIVE_DIR / "build_native_ui.py"))[
    "charge_policy"
]()
SCREEN_MODULE_PATH = NX_DIR / "screen-power-control" / "screen_power_control.py"
SCREEN_SPEC = importlib.util.spec_from_file_location(
    "nx_screen_power_control", SCREEN_MODULE_PATH
)
SCREEN_MODULE = importlib.util.module_from_spec(SCREEN_SPEC)
sys.modules[SCREEN_SPEC.name] = SCREEN_MODULE
SCREEN_SPEC.loader.exec_module(SCREEN_MODULE)


def tree_snapshot(root: Path, *, include_modes: bool = False) -> dict:
    snapshot = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            snapshot[relative] = ("symlink", os.readlink(path))
        elif path.is_file():
            details = (hashlib.sha256(path.read_bytes()).hexdigest(),)
            if include_modes and os.name != "nt":
                details += (stat.S_IMODE(path.stat().st_mode),)
            snapshot[relative] = ("file",) + details
        elif path.is_dir():
            snapshot[relative] = ("dir",)
    return snapshot


def write_file(root: Path, relative: str, data: bytes, mode: int = 0o644) -> Path:
    path = root.joinpath(*relative.split("/"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    if os.name != "nt":
        os.chmod(path, mode)
    return path


def make_root(temp_dir: Path, *, uci: bytes | None = None) -> Path:
    root = temp_dir / "root"
    root.mkdir()
    baseline = (
        uci
        if uci is not None
        else (CANDIDATE / "uci" / "e5-charge.baseline").read_bytes()
    )
    write_file(root, "etc/config/e5-charge", baseline, 0o644)
    init_bytes = (CANDIDATE / "root/etc/init.d/nx-charge-mode").read_bytes()
    write_file(root, "etc/init.d/nx-charge-mode", init_bytes, 0o755)
    write_file(
        root,
        "opt/nx-e5/nx-charge.uc",
        b"old policy\n",
        0o644,
    )
    write_file(root, "etc/e5/device-profile", b"nx302j\n")
    (root / "etc/rc.d").mkdir(parents=True, exist_ok=True)
    write_file(
        root,
        "sys/firmware/devicetree/base/chosen/bootargs",
        b"androidboot.mode=normal\x00",
    )
    for relative in install_candidate.REQUIRED_EXECUTABLES:
        write_file(root, relative, b"#!/bin/sh\n", 0o755)
    write_file(
        root,
        "sys/class/power_supply/bq256xx-charger/type",
        b"USB\n",
    )
    write_file(
        root,
        "sys/class/power_supply/bq256xx-charger/online",
        b"1\n",
    )
    write_file(
        root,
        "sys/class/power_supply/sc27xx-fgu/type",
        b"Battery\n",
    )
    write_file(
        root,
        "sys/class/power_supply/sc27xx-fgu/capacity",
        b"92\n",
    )
    write_file(
        root,
        "sys/class/input/event0/device/capabilities/key",
        b"1c000000000000 0\n",
    )
    return root


def run_candidate_policy(
    argv: list[str],
    *,
    config: dict,
    access_paths: list[str] | None = None,
    files: dict | None = None,
) -> dict:
    if not NODE:
        raise AssertionError("node is required for the policy harness")
    policy_harness = runpy.run_path(
        str(NATIVE_DIR / "test_nx_charge_main.py")
    )
    scenario = {
        "source": (
            (CANDIDATE / "root/usr/libexec/e5-charge-core.uc").read_text(
                encoding="utf-8"
            )
            + "\n"
            + (CANDIDATE / "root/opt/nx-e5/nx-charge.uc").read_text(
                encoding="utf-8"
            )
        ),
        "argv": argv,
        "files": (
            policy_harness["make_files"]() if files is None else files
        ),
        "config": config,
        "controlPath": policy_harness["CHG"] + "/charge_type",
        "controlReplies": [],
        "accessPaths": access_paths or [],
        "env": {
            "E5_CHARGE_DEVICE": "nx302j",
            "E5_CHARGE_STATE": policy_harness["STATE"],
        },
        "glob": [],
    }
    completed = subprocess.run(
        [NODE, "-e", policy_harness["NODE_HARNESS"]],
        input=json.dumps(scenario, ensure_ascii=False).encode("utf-8"),
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
    )
    if completed.returncode:
        raise AssertionError(
            completed.stderr.decode("utf-8", errors="replace")
        )
    result = json.loads(completed.stdout.decode("utf-8"))
    result["result"] = json.loads(result["output"])
    return result


class CandidateTests(unittest.TestCase):
    def test_manifest_hashes_modes_and_symlink_contract(self):
        manifest, files = candidate_lib.verify_candidate(CANDIDATE)
        self.assertEqual(manifest["profile"], "nx302j")
        self.assertEqual(
            files["opt/nx-e5/nx-charge-mode.py"]["mode"], "0755"
        )
        self.assertEqual(
            files["opt/nx-e5/nx-charge.uc"]["mode"], "0644"
        )
        self.assertEqual(
            files["etc/init.d/nx-charge-mode"]["mode"], "0755"
        )
        self.assertEqual(
            files["etc/rc.d/S08nx-charge-mode"]["target"],
            "../init.d/nx-charge-mode",
        )
        self.assertEqual(
            (CANDIDATE / "uci/e5-charge.baseline").read_bytes(),
            build_candidate.OBSERVED_UCI.encode("utf-8"),
        )
        self.assertEqual(
            candidate_lib.sha256_file(CANDIDATE / "uci/e5-charge.baseline"),
            manifest["inputs"]["sha256"]["uci_baseline"],
        )
        core = (
            CANDIDATE / "root/usr/libexec/e5-charge-core.uc"
        ).read_text(encoding="utf-8")
        self.assertNotIn("MU300_CHARGE_", core)
        self.assertNotIn("/run/mu300/device", core)
        self.assertNotIn("mu300-charge", core)
        cli = (
            CANDIDATE / "root/opt/nx-e5/nx-charge.uc"
        ).read_text(encoding="utf-8")
        self.assertIn("/etc/rc.d/S08nx-charge-mode", core)
        self.assertIn(
            "import { controller } from '/usr/libexec/e5-charge-core.uc';",
            cli,
        )
        self.assertNotIn("export ", cli)
        self.assertNotIn("function applyCharge(", cli)

    def test_rebuild_is_byte_identical_and_archive_contains_symlink(self):
        with tempfile.TemporaryDirectory() as directory:
            rebuilt = Path(directory) / "candidate"
            result = build_candidate.build(rebuilt)
            self.assertEqual(
                result["archive_sha256"]
                and candidate_lib.sha256_file(
                    CANDIDATE / "nx302j-charge-boot-gate-candidate.tgz"
                ),
                result["archive_sha256"],
            )
            committed_tree = tree_snapshot(CANDIDATE)
            rebuilt_tree = tree_snapshot(rebuilt)
            self.assertEqual(rebuilt_tree, committed_tree)
            archive = rebuilt / "nx302j-charge-boot-gate-candidate.tgz"
            with tarfile.open(archive, "r:gz") as stream:
                members = {member.name: member for member in stream.getmembers()}
                link = members["root/etc/rc.d/S08nx-charge-mode"]
                self.assertTrue(link.issym())
                self.assertEqual(link.linkname, "../init.d/nx-charge-mode")
                self.assertIn("manifest.json", members)

    def test_runtime_dependencies_are_pinned_to_live_helpers(self):
        old_files = runpy.run_path(
            str(NX_DIR / "charge-stage.py")
        )["files"](RAW_POLICY)
        e5_helper = old_files["usr/libexec/rpcd/e5-charge"][0]
        e5_charge = old_files["usr/lib/e5/e5_charge.py"][0]
        self.assertNotIn("usr/libexec/rpcd/mu300-charge", old_files)
        self.assertIn(b"from e5_charge import METHODS, dispatch", e5_helper)
        self.assertIn(b"/usr/libexec/e5-charge-cli.uc", e5_charge)
        self.assertIn(b"NX302J board dispatch extension", e5_charge)
        self.assertNotIn(b"/opt/nx-e5/nx-charge.uc", e5_charge)


class GateScriptTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        source = (CANDIDATE / "root/opt/nx-e5/nx-charge-mode.py").read_bytes()
        scope = {"__name__": "offline"}
        with patch.dict(sys.modules, {"fcntl": Mock()}):
            exec(compile(source, "nx-charge-mode.py", "exec"), scope)
        cls.source = source
        cls.scope = scope

    def test_normal_boot_bypasses_all_hardware_access(self):
        callback = Mock()
        for bootargs in (
            "",
            "androidboot.mode=normal",
            "sprdboot.mode=normal",
            "sprdboot.mode=chargerx",
            "xandroidboot.mode=charger",
        ):
            self.assertEqual(
                self.scope["gate"](
                    bootargs, callback, callback, callback
                ),
                "normal",
            )
        callback.assert_not_called()

    def test_charger_boot_requires_supply_and_power_key(self):
        wait = Mock(return_value="power-key")
        for prefix in ("sprdboot", "androidboot"):
            bootargs = prefix + ".mode=charger"
            self.assertEqual(
                self.scope["gate"](bootargs, lambda: None, None, wait),
                "no-supply",
            )
            self.assertEqual(
                self.scope["gate"](
                    bootargs,
                    lambda: True,
                    lambda: ([], []),
                    wait,
                ),
                "no-key",
            )
            self.assertEqual(
                self.scope["gate"](bootargs, lambda: True, lambda: ([42], []), wait),
                "power-key",
            )
        self.assertEqual(wait.call_args_list, [unittest.mock.call([42])] * 2)

    def test_power_hold_requires_one_point_five_seconds(self):
        hold = self.scope["PowerHold"]()
        hold.event(0, 1, 116, 1, 10.0)
        hold.event(0, 1, 116, 0, 10.4)
        self.assertFalse(hold.ready(20.0))
        hold.event(0, 1, 116, 1, 20.0)
        hold.event(0, 1, 116, 2, 20.8)
        self.assertFalse(hold.ready(21.4))
        self.assertTrue(hold.ready(21.5))
        hold.event(0, 0, 3, 0, 21.6)
        self.assertFalse(hold.ready(30.0))

    def test_live_key_bitmap_matches_linux_word_size(self):
        with patch.object(self.scope["struct"], "calcsize", return_value=8):
            self.assertTrue(
                self.scope["bitmap_has"]("1c000000000000 0", 116)
            )
            self.assertFalse(
                self.scope["bitmap_has"]("0 0", 116)
            )

    def test_bounded_gate_never_reschedules_or_writes_boot_chain(self):
        text = self.source
        self.assertIn(b"signal.alarm(25)", text)
        self.assertIn(b"bounded trial may never wait forever", text)
        for forbidden in (
            b"next-boot",
            b"poweroff",
            b"reboot(",
            b"/dev/block",
            b"remount",
            b"misc",
            b"sysdump",
        ):
            self.assertNotIn(forbidden, text)
        init = (
            CANDIDATE / "root/etc/init.d/nx-charge-mode"
        ).read_text(encoding="utf-8")
        self.assertIn("START=08", init)
        self.assertIn(
            '[ "$(uci -q get e5-charge.main.nx_gate)" = 1 ] || return 0',
            init,
        )
        self.assertIn(
            '[ "$(uci -q get e5-charge.main.power_on)" = 0 ] || return 0',
            init,
        )
        self.assertIn(
            "/usr/bin/python3 /opt/nx-e5/nx-charge-mode.py || logger",
            init,
        )
        self.assertIn("start() { return 0; }", init)

    def test_gate_reports_state_without_touching_hardware(self):
        state = Mock()
        with patch.dict(self.scope, {"STATE": state}):
            self.scope["report"]("normal", "unit")
        written = state.write_text.call_args.args[0]
        self.assertIn('"state": "normal"', written)
        self.assertIn('"reason": "unit"', written)


class UciTests(unittest.TestCase):
    def test_baseline_exact_bytes_and_activation_preserves_options(self):
        baseline = (
            CANDIDATE / "uci/e5-charge.baseline"
        ).read_text(encoding="utf-8")
        activation = candidate_lib.render_uci_activation(baseline)
        self.assertEqual(
            activation.encode("utf-8"),
            (CANDIDATE / "uci/e5-charge.activation").read_bytes(),
        )
        before = candidate_lib.parse_uci_main(baseline)
        after = candidate_lib.parse_uci_main(activation)
        self.assertEqual(after["nx_gate"], "1")
        self.assertEqual(
            {key: value for key, value in before.items() if key != "nx_gate"},
            {key: value for key, value in after.items() if key != "nx_gate"},
        )
        self.assertTrue(activation.endswith("\n"))

    def test_custom_values_are_preserved_when_nx_gate_absent_or_zero(self):
        custom = (
            "\nconfig charge 'main'\n"
            "\toption enabled '0'\n"
            "\toption start '65'\n"
            "\toption stop '85'\n"
            "\toption paused '1'\n"
            "\toption full_once '1'\n"
            "\toption power_on '1'\n"
            "\n"
        )
        activated = candidate_lib.render_uci_activation(custom)
        options = candidate_lib.parse_uci_main(activated)
        self.assertEqual(options["enabled"], "0")
        self.assertEqual(options["start"], "65")
        self.assertEqual(options["stop"], "85")
        self.assertEqual(options["paused"], "1")
        self.assertEqual(options["full_once"], "1")
        self.assertEqual(options["power_on"], "1")
        self.assertEqual(options["nx_gate"], "1")
        existing_zero = custom.replace(
            "\toption power_on '1'\n",
            "\toption power_on '1'\n\toption nx_gate '0' # keep comment\n",
        )
        replaced = candidate_lib.render_uci_activation(existing_zero)
        self.assertEqual(candidate_lib.parse_uci_main(replaced)["nx_gate"], "1")
        self.assertIn("# keep comment", replaced)

    def test_invalid_uci_is_rejected_without_rewrite(self):
        invalid = (
            "\nconfig charge 'main'\n"
            "\toption enabled '1'\n"
            "\toption start '80'\n"
            "\toption stop '70'\n"
            "\toption power_on '0'\n"
        )
        with self.assertRaises(candidate_lib.CandidateError):
            candidate_lib.render_uci_activation(invalid)


class InstallerTests(unittest.TestCase):
    def test_install_reads_back_backs_up_and_can_restore(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            before = tree_snapshot(root)
            backup = base / "backup"
            summary = install_candidate.install_candidate(
                CANDIDATE, root, backup_dir=backup
            )
            self.assertTrue(summary["changed"])
            self.assertEqual(
                set(summary["changed_files"]),
                {
                    "opt/nx-e5/nx-charge-mode.py",
                    "opt/nx-e5/nx-charge.uc",
                    "usr/libexec/e5-charge-core.uc",
                    "etc/rc.d/S08nx-charge-mode",
                },
            )
            self.assertEqual(
                summary["unchanged_files"],
                ["etc/init.d/nx-charge-mode"],
            )
            self.assertTrue(summary["uci_changed"])
            self.assertTrue(
                (root / "etc/rc.d/S08nx-charge-mode").is_symlink()
            )
            self.assertEqual(
                os.readlink(root / "etc/rc.d/S08nx-charge-mode"),
                "../init.d/nx-charge-mode",
            )
            self.assertEqual(
                candidate_lib.sha256_file(
                    root / "opt/nx-e5/nx-charge-mode.py"
                ),
                "951553fd55ff2997594e815de5097ddc0e3bdc971005ca32386f7186201bbde0",
            )
            self.assertEqual(
                candidate_lib.sha256_file(root / "opt/nx-e5/nx-charge.uc"),
                "a15a76fa6b3c79232b5fd51349ca369a1572167ad9913fed75126cefa25cd86c",
            )
            self.assertEqual(
                candidate_lib.sha256_file(
                    root / "usr/libexec/e5-charge-core.uc"
                ),
                "5f8ace40b4f54425f703c9b4da9b553aa6dd1fb24c834d83fd9ebdb59b9cd229",
            )
            self.assertEqual(
                (root / "etc/config/e5-charge").read_bytes(),
                (CANDIDATE / "uci/e5-charge.activation").read_bytes(),
            )
            manifest = json.loads((backup / "backup.json").read_text("utf-8"))
            entries = manifest["entries"]
            self.assertFalse(
                entries["opt/nx-e5/nx-charge-mode.py"]["existed"]
            )
            self.assertFalse(
                entries["etc/rc.d/S08nx-charge-mode"]["existed"]
            )
            self.assertEqual(
                entries["opt/nx-e5/nx-charge.uc"]["sha256"],
                "a003c871b61ce95638a7dcc0aa4a80794f94e2a055bdcd8d08ab9d54a99e0841",
            )
            self.assertEqual(
                entries["etc/config/e5-charge"]["sha256"],
                "49348890c90e05b5ecc4d0695ba3b44eaaa83cca6b7e419c9aaff6082ffed112",
            )
            rollback = install_candidate.rollback_from_backup(root, backup)
            self.assertTrue(rollback["ok"])
            self.assertEqual(tree_snapshot(root), before)

    def test_second_install_is_idempotent_without_new_backup(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            first_backup = base / "backup-first"
            install_candidate.install_candidate(
                CANDIDATE, root, backup_dir=first_backup
            )
            second_backup = base / "backup-second"
            summary = install_candidate.install_candidate(
                CANDIDATE, root, backup_dir=second_backup
            )
            self.assertFalse(summary["changed"])
            self.assertFalse(second_backup.exists())

    def test_dry_run_and_preflight_failures_never_write(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            before = tree_snapshot(root)
            backup = base / "dry-backup"
            summary = install_candidate.install_candidate(
                CANDIDATE, root, dry_run=True, backup_dir=backup
            )
            self.assertFalse(summary["changed"])
            self.assertFalse(backup.exists())
            self.assertEqual(tree_snapshot(root), before)
            (root / "sys/firmware/devicetree/base/chosen/bootargs").write_bytes(
                b"sprdboot.mode=charger\x00"
            )
            with self.assertRaises(install_candidate.InstallError):
                install_candidate.install_candidate(
                    CANDIDATE, root, backup_dir=backup
                )
            self.assertFalse(backup.exists())

    def test_preflight_refuses_wrong_device_and_missing_key(self):
        for mutation in ("profile", "key"):
            with self.subTest(mutation=mutation), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = make_root(base)
                if mutation == "profile":
                    (root / "etc/e5/device-profile").write_text("other\n")
                else:
                    (root / "sys/class/input/event0/device/capabilities/key").write_text(
                        "0 0\n"
                    )
                with self.assertRaises(install_candidate.InstallError):
                    install_candidate.install_candidate(
                        CANDIDATE, root, backup_dir=base / "backup"
                    )

    def test_every_write_and_readback_failure_rolls_back_exactly(self):
        stages = [
            ("after_write", "opt/nx-e5/nx-charge-mode.py"),
            ("after_write", "opt/nx-e5/nx-charge.uc"),
            ("after_write", "usr/libexec/e5-charge-core.uc"),
            ("after_write", "etc/rc.d/S08nx-charge-mode"),
            ("after_write", "etc/config/e5-charge"),
            ("before_verify", None),
            ("after_verify", None),
        ]
        for stage_name, relative in stages:
            with self.subTest(stage=stage_name, relative=relative):
                with tempfile.TemporaryDirectory() as directory:
                    base = Path(directory)
                    root = make_root(base)
                    before = tree_snapshot(root)
                    backup = base / "backup"

                    def fault(stage, changed_relative):
                        if stage == stage_name and (
                            relative is None or changed_relative == relative
                        ):
                            raise OSError("injected-" + stage)

                    with self.assertRaises(install_candidate.InstallError) as caught:
                        install_candidate.install_candidate(
                            CANDIDATE,
                            root,
                            backup_dir=backup,
                            hook=fault,
                        )
                    self.assertTrue(
                        caught.exception.details["rollback"]["ok"]
                    )
                    self.assertTrue(backup.is_dir())
                    self.assertEqual(tree_snapshot(root), before)

    def test_rollback_restores_preexisting_conflicting_entries(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            write_file(
                root,
                "opt/nx-e5/nx-charge-mode.py",
                b"old helper\n",
                0o700,
            )
            write_file(root, "opt/nx-e5/nx-charge.uc", b"old policy\n", 0o600)
            other = root / "etc/init.d/other-charge-mode"
            write_file(root, "etc/init.d/other-charge-mode", b"other\n", 0o755)
            os.symlink(
                "../init.d/other-charge-mode",
                root / "etc/rc.d/S08nx-charge-mode",
            )
            old_uci = (
                "\nconfig charge 'main'\n"
                "\toption enabled '0'\n"
                "\toption start '65'\n"
                "\toption stop '85'\n"
                "\toption paused '1'\n"
                "\toption full_once '0'\n"
                "\toption power_on '1'\n"
                "\toption nx_gate '0'\n"
                "\n"
            ).encode()
            (root / "etc/config/e5-charge").write_bytes(old_uci)

            def fault(stage, _relative):
                if stage == "after_write" and _relative == install_candidate.UCI_RELATIVE:
                    raise OSError("injected-after-uci")

            before = tree_snapshot(root, include_modes=True)
            backup = base / "backup"
            with self.assertRaises(install_candidate.InstallError) as caught:
                install_candidate.install_candidate(
                    CANDIDATE, root, backup_dir=backup, hook=fault
                )
            self.assertTrue(caught.exception.details["rollback"]["ok"])
            self.assertEqual(
                tree_snapshot(root, include_modes=True),
                before,
            )
            self.assertEqual(
                os.readlink(root / "etc/rc.d/S08nx-charge-mode"),
                "../init.d/other-charge-mode",
            )
            self.assertTrue(other.exists())

    def test_rollback_write_failure_is_reported_not_hidden(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            backup = base / "backup"

            def fault(stage, relative):
                if stage == "before_verify":
                    raise OSError("injected-before-verify")
                if (
                    stage == "after_rollback_write"
                    and relative == install_candidate.UCI_RELATIVE
                ):
                    raise OSError("injected-rollback-failure")

            with self.assertRaises(install_candidate.InstallError) as caught:
                install_candidate.install_candidate(
                    CANDIDATE, root, backup_dir=backup, hook=fault
                )
            self.assertIn("rollback failed", str(caught.exception))
            self.assertFalse(caught.exception.details["rollback"]["ok"])
            self.assertTrue(backup.is_dir())


class PolicyContractTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node is required for the ucode policy harness")
    def test_power_on_write_fails_closed_without_executable_gate(self):
        config = {
            "e5-charge": {
                "main": {
                    "enabled": "1",
                    "start": "70",
                    "stop": "80",
                    "paused": "0",
                    "full_once": "0",
                    "power_on": "0",
                    "nx_gate": "1",
                }
            }
        }
        original = json.loads(json.dumps(config))
        run = run_candidate_policy(
            ["configure", "1", "70", "80", "1"], config=config
        )
        self.assertEqual(
            run["result"],
            {"ok": False, "error": "charge_unavailable", "saved": False},
        )
        self.assertEqual(run["config"], original)
        self.assertEqual(run["controlWrites"], [])

    @unittest.skipUnless(NODE, "node is required for the ucode policy harness")
    def test_gate_present_toggle_true_false_persists_power_on_and_nx_gate(self):
        gate_path = "/etc/rc.d/S08nx-charge-mode"
        config = {
            "e5-charge": {
                "main": {
                    "enabled": "1",
                    "start": "70",
                    "stop": "80",
                    "paused": "0",
                    "full_once": "0",
                    "power_on": "0",
                    "nx_gate": "1",
                }
            }
        }
        enabled = run_candidate_policy(
            ["configure", "1", "70", "80", "1"],
            config=config,
            access_paths=[gate_path],
        )
        self.assertIs(enabled["result"]["ok"], True)
        self.assertIs(enabled["result"]["power_on"], True)
        self.assertIs(enabled["result"]["nx_gate"], True)
        main = enabled["config"]["e5-charge"]["main"]
        self.assertEqual(
            (main["power_on"], main["nx_gate"], main["enabled"]), ("1", "1", "1")
        )
        self.assertEqual((main["start"], main["stop"]), ("70", "80"))
        disabled = run_candidate_policy(
            ["configure", "1", "70", "80", "0"],
            config=enabled["config"],
            access_paths=[gate_path],
        )
        self.assertIs(disabled["result"]["ok"], True)
        self.assertIs(disabled["result"]["power_on"], False)
        self.assertIs(disabled["result"]["nx_gate"], True)
        main = disabled["config"]["e5-charge"]["main"]
        self.assertEqual((main["power_on"], main["nx_gate"]), ("0", "1"))

    @unittest.skipUnless(NODE, "node is required for the ucode policy harness")
    def test_unchanged_power_on_does_not_claim_nx_gate(self):
        config = {
            "e5-charge": {
                "main": {
                    "enabled": "1",
                    "start": "70",
                    "stop": "80",
                    "paused": "0",
                    "full_once": "0",
                    "power_on": "0",
                    "nx_gate": "0",
                }
            }
        }
        run = run_candidate_policy(
            ["configure", "1", "70", "80", "0"], config=config
        )
        self.assertIs(run["result"]["ok"], True)
        self.assertEqual(
            run["config"]["e5-charge"]["main"]["nx_gate"], "0"
        )


class ScreenPowerControlIntegrationTests(unittest.TestCase):
    @unittest.skipUnless(NODE, "node is required for the ucode policy harness")
    def test_read_only_before_gate_then_writable_and_reversible_after_install(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            gate = root / "etc/rc.d/S08nx-charge-mode"

            class PolicyRpc:
                def __init__(self, options, gate_path):
                    self.config = {
                        "e5-charge": {"main": dict(options)}
                    }
                    self.gate_path = gate_path

                def call(self, object_name, method, payload):
                    self.assertion = object_name
                    if method == "get":
                        argv = ["get"]
                    elif method == "configure":
                        argv = [
                            "configure",
                            str(payload["enabled"]),
                            str(payload["start"]),
                            str(payload["stop"]),
                            str(payload["power_on"]),
                        ]
                    else:
                        raise AssertionError("unexpected method: " + method)
                    access = (
                        ["/etc/rc.d/S08nx-charge-mode"]
                        if self.gate_path.is_symlink()
                        else []
                    )
                    run = run_candidate_policy(
                        argv,
                        config=json.loads(json.dumps(self.config)),
                        access_paths=access,
                    )
                    self.config = run["config"]
                    return run["result"]

            baseline_options = candidate_lib.parse_uci_main(
                (root / "etc/config/e5-charge").read_text(encoding="utf-8")
            )
            rpc = PolicyRpc(baseline_options, gate)
            control = SCREEN_MODULE.ScreenPowerControl(
                rpc,
                gate=gate,
                gate_checker=lambda path: (
                    path.is_symlink()
                    and os.readlink(path) == "../init.d/nx-charge-mode"
                    and (path.parent / os.readlink(path)).resolve().is_file()
                ),
            )
            unavailable = control.read()
            self.assertIs(unavailable["ok"], True)
            self.assertIs(unavailable["available"], False)
            self.assertEqual(
                unavailable["error"], "screen_power_boot_gate_missing"
            )
            install_candidate.install_candidate(
                CANDIDATE, root, backup_dir=base / "backup"
            )
            installed_options = candidate_lib.parse_uci_main(
                (root / "etc/config/e5-charge").read_text(encoding="utf-8")
            )
            rpc = PolicyRpc(installed_options, gate)

            def restore_gate(value):
                rpc.config["e5-charge"]["main"]["nx_gate"] = (
                    "1" if value else "0"
                )

            control = SCREEN_MODULE.ScreenPowerControl(
                rpc,
                gate=gate,
                gate_checker=lambda path: (
                    path.is_symlink()
                    and os.readlink(path) == "../init.d/nx-charge-mode"
                    and (path.parent / os.readlink(path)).resolve().is_file()
                ),
                gate_restorer=restore_gate,
            )
            readable = control.read()
            self.assertIs(readable["available"], True)
            self.assertIs(readable["value"], False)
            self.assertIs(readable["readback"]["nx_gate"], True)

            enabled = control.write(True)
            self.assertIs(enabled["ok"], True)
            self.assertIs(enabled["changed"], True)
            self.assertIs(enabled["readback"]["power_on"], True)
            self.assertIs(enabled["readback"]["nx_gate"], True)
            main = rpc.config["e5-charge"]["main"]
            self.assertEqual((main["power_on"], main["nx_gate"]), ("1", "1"))
            self.assertEqual((main["start"], main["stop"]), ("70", "80"))

            disabled = control.write(False)
            self.assertIs(disabled["ok"], True)
            self.assertIs(disabled["changed"], True)
            self.assertIs(disabled["readback"]["power_on"], False)
            self.assertIs(disabled["readback"]["nx_gate"], True)
            main = rpc.config["e5-charge"]["main"]
            self.assertEqual((main["power_on"], main["nx_gate"]), ("0", "1"))


class DeploymentVerificationTests(unittest.TestCase):
    def test_native_ui_inputs_and_runtime_link_select_the_nx_gate(self):
        native = runpy.run_path(str(NATIVE_DIR / "build_native_ui.py"))
        assets = native["assets"]()
        self.assertEqual(
            assets["etc/init.d/nx-charge-mode"],
            (CANDIDATE / "root/etc/init.d/nx-charge-mode").read_bytes(),
        )
        self.assertEqual(
            assets["opt/nx-e5/nx-charge-mode.py"],
            (CANDIDATE / "root/opt/nx-e5/nx-charge-mode.py").read_bytes(),
        )
        self.assertEqual(
            assets["opt/nx-e5/nx-charge.uc"],
            (CANDIDATE / "root/opt/nx-e5/nx-charge.uc").read_bytes(),
        )
        self.assertEqual(
            assets["opt/nx-e5/nx-voltage.uc"],
            (NATIVE_DIR / "nx-voltage.uc").read_bytes(),
        )
        init = assets["etc/init.d/nx-charge-mode"].decode("utf-8")
        self.assertIn("/etc/e5/device-profile", init)
        self.assertIn("e5-charge.main.nx_gate", init)
        self.assertIn("e5-charge.main.power_on", init)
        self.assertNotIn("/run/mu300/device", init)
        self.assertNotIn("mu300-charge.main", init)

        runtime = runpy.run_path(str(NX_DIR / "stage-runtime.py"))
        self.assertEqual(
            runtime["SERVICE_LINKS"]["etc/init.d/nx-charge-mode"],
            (("S08nx-charge-mode", "../init.d/nx-charge-mode"),),
        )

    def test_old_deployment_upgrade_and_post_install_readback(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            old_init = (
                b"#!/bin/sh /etc/rc.common\n"
                b"START=08\n"
                b"boot() {\n"
                b'    [ "$(cat /run/mu300/device 2>/dev/null)" = nx302j ] || return 0\n'
                b'    [ "$(uci -q get mu300-charge.main.nx_gate)" = 1 ] || return 0\n'
                b"    return 0\n"
                b"}\n"
                b"start() { return 0; }\n"
            )
            write_file(root, "etc/init.d/nx-charge-mode", old_init, 0o755)
            write_file(root, "opt/nx-e5/nx-charge-mode.py", b"old gate\n", 0o755)
            write_file(root, "opt/nx-e5/nx-charge.uc", b"old cli\n", 0o644)
            write_file(root, "usr/libexec/e5-charge-core.uc", b"old core\n", 0o644)
            self.assertFalse(
                os.path.lexists(root / "etc/rc.d/S08nx-charge-mode")
            )

            before = tree_snapshot(root)
            preflight = install_candidate.install_candidate(
                CANDIDATE,
                root,
                backup_dir=base / "dry-pre",
                dry_run=True,
            )
            self.assertFalse(preflight["changed"])
            self.assertTrue(preflight["uci_changed"])
            self.assertEqual(
                set(preflight["changed_files"]),
                set(candidate_lib.REQUIRED_PATHS),
            )
            self.assertEqual(tree_snapshot(root), before)

            installed = install_candidate.install_candidate(
                CANDIDATE,
                root,
                backup_dir=base / "backup",
            )
            self.assertTrue(installed["changed"])
            readback = installed["readback"]
            self.assertEqual(
                readback["etc/rc.d/S08nx-charge-mode"],
                {"target": "../init.d/nx-charge-mode"},
            )
            for relative in candidate_lib.REQUIRED_PATHS - {
                "etc/rc.d/S08nx-charge-mode"
            }:
                manifest_entry = next(
                    item
                    for item in json.loads(
                        (CANDIDATE / "manifest.json").read_text(encoding="utf-8")
                    )["files"]
                    if item["path"] == relative
                )
                self.assertEqual(
                    readback[relative]["sha256"],
                    manifest_entry["sha256"],
                )
                if os.name != "nt":
                    self.assertEqual(
                        readback[relative]["mode"],
                        manifest_entry["mode"],
                    )
            self.assertTrue(
                (root / "etc/rc.d/S08nx-charge-mode").is_symlink()
            )
            self.assertEqual(
                os.readlink(root / "etc/rc.d/S08nx-charge-mode"),
                "../init.d/nx-charge-mode",
            )
            self.assertEqual(
                candidate_lib.parse_uci_main(
                    (root / "etc/config/e5-charge").read_text(encoding="utf-8")
                )["nx_gate"],
                "1",
            )

            after = tree_snapshot(root)
            verification = install_candidate.install_candidate(
                CANDIDATE,
                root,
                backup_dir=base / "dry-post",
                dry_run=True,
            )
            self.assertFalse(verification["changed"])
            self.assertEqual(verification["changed_files"], [])
            self.assertFalse(verification["uci_changed"])
            self.assertEqual(
                set(verification["unchanged_files"]),
                set(candidate_lib.REQUIRED_PATHS),
            )
            self.assertEqual(tree_snapshot(root), after)


class LiveEvidenceTests(unittest.TestCase):
    def test_readonly_device_evidence_matches_candidate_inputs(self):
        evidence = json.loads(
            (HERE / "evidence/live-readonly-20261218.json").read_text(
                encoding="utf-8"
            )
        )
        self.assertEqual(evidence["identity"]["device_marker"], "nx302j")
        self.assertEqual(evidence["boot"]["androidboot_mode"], "normal")
        self.assertIsNone(evidence["boot"]["sprdboot_mode"])
        self.assertFalse(evidence["boot"]["charger_boot_observed"])
        self.assertFalse(
            evidence["paths"]["/etc/rc.d/S08nx-charge-mode"]["present"]
        )
        self.assertEqual(
            evidence["paths"]["/opt/nx-e5/nx-charge-mode.py"]["sha256"],
            "951553fd55ff2997594e815de5097ddc0e3bdc971005ca32386f7186201bbde0",
        )
        self.assertEqual(
            evidence["paths"]["/etc/init.d/nx-charge-mode"]["sha256"],
            "361dbe9017623d3d9d51d4dcefded7d197bdf8b2fdbb5a56fc0251f9820f2a56",
        )
        self.assertEqual(
            evidence["paths"]["/opt/nx-e5/nx-charge.uc"]["sha256"],
            "e80c14c129e3914cb28401e9076e1ca1f9920f8f4c6fd7c54b15bf4622189860",
        )
        self.assertEqual(
            evidence["paths"]["/etc/config/mu300-charge"]["sha256"],
            "50f99c68cc8ffa8e0606e3ef75e0217c2b104b37c02b6b75beeac71e125f7921",
        )
        self.assertEqual(
            evidence["power_supply"]["bq256xx-charger"]["driver"],
            "bq256xx-charger",
        )
        self.assertEqual(
            evidence["power_supply"]["sc27xx-fgu"]["driver"],
            "sc27xx-fgu",
        )
        self.assertTrue(
            evidence["input"]["event0"][
                "has_key_power_116_linux_bitmap"
            ]
        )
        self.assertFalse(evidence["rpc"]["mu300-charge"]["power_on"])
        self.assertFalse(evidence["rpc"]["mu300-charge"]["nx_gate"])
        self.assertEqual(
            evidence["rpc"]["screen_settings_charge_get"]["power_on_error"],
            "screen_power_boot_gate_missing",
        )


if __name__ == "__main__":
    unittest.main(verbosity=2)

