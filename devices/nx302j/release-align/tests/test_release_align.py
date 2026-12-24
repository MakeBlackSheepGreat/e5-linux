#!/usr/bin/env python3
"""Offline tests for NX302J release metadata, OTA alignment and update checking."""

from __future__ import annotations

import ast
import importlib.util
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
MODULE = HERE.parent
WORKSPACE = MODULE.parents[2]
STAGE_FILE = MODULE / "stage.py"
HARNESS = HERE / "ucode_update_harness.cjs"

SPEC = importlib.util.spec_from_file_location("nx302j_release_align", STAGE_FILE)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError("cannot load release-align stage.py")
release_align = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(release_align)

UPSTREAM_UPDATES = (
    WORKSPACE / "devices/common/infoscreen/base/updates.uc"
)
INSTALLER_RUNTIME = (
    WORKSPACE / "installer/runtime/luci-app-unisoc-ota"
)
OTA_NATIVE = WORKSPACE / "installer/ota-native"
KERNEL = "6.18.54-nx302j-lts3"
EPOCH = 1766000000


def run(*args: str) -> bytes:
    result = subprocess.run(args, capture_output=True, check=True)
    return result.stdout


def git_repo(parent: Path) -> Path:
    repo = parent / "repo"
    repo.mkdir()
    run("git", "-C", str(repo), "init")
    run("git", "-C", str(repo), "config", "user.email", "test@example.invalid")
    run("git", "-C", str(repo), "config", "user.name", "release-align test")
    (repo / "source.txt").write_text("release fixture\n", encoding="utf-8")
    run("git", "-C", str(repo), "add", "source.txt")
    run("git", "-C", str(repo), "commit", "-m", "fixture")
    return repo


class Fixture(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name)
        self.root = self.base / "device"
        (self.root / "etc/e5").mkdir(parents=True)
        (self.root / "etc/e5/device-profile").write_text("nx302j\n", encoding="ascii")
        infoscreen = self.root / "usr/share/e5-infoscreen"
        infoscreen.mkdir(parents=True)
        shutil.copyfile(UPSTREAM_UPDATES, infoscreen / "updates.uc")
        self.repo = git_repo(self.base)

    def stage(self, **changes: object) -> dict:
        options = {
            "root": self.root,
            "repo": self.repo,
            "kernel_release": KERNEL,
            "openwrt": "25.12.5",
            "epoch": EPOCH,
            "version": None,
            "image_form": None,
        }
        options.update(changes)
        return release_align.stage(**options)

    def read_json(self, relative: str) -> dict:
        return json.loads((self.root / relative).read_text(encoding="utf-8"))

    def run_guard(
        self,
        *,
        files: dict[str, str] | None = None,
        uci: dict[str, str] | None = None,
        action: dict | None = None,
        upstream: dict | None = None,
    ) -> dict:
        request = {
            "source": (MODULE / "runtime/updates.uc").read_text(encoding="utf-8"),
            "scenario": {
                "files": files or {},
                "uci": uci or {},
                "upstream": upstream or {},
            },
            "action": action or {"method": "state", "args": []},
        }
        completed = subprocess.run(
            ["node", str(HARNESS)],
            input=json.dumps(request),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        return json.loads(completed.stdout)


class ReleaseMetadataTests(Fixture):
    def test_metadata_matches_upstream_identity_schema_and_ota_identity(self) -> None:
        (self.root / "etc/e5/feature-port.json").write_text(
            json.dumps({"staged_features": ["aurora", "smart-view"]}) + "\n",
            encoding="utf-8",
        )
        report = self.stage()
        expected = __import__("runpy").run_path(
            str(WORKSPACE / "tools/release-identity.py")
        )["identify"](
            self.repo,
            "nx302j",
            KERNEL,
            "25.12.5",
            epoch=EPOCH,
            version=None,
        )
        self.assertEqual(report["release"], expected)
        self.assertEqual(self.read_json("etc/e5/release.json"), expected)
        self.assertEqual(
            (self.root / "etc/e5/image-version").read_text(encoding="ascii"),
            expected["image_version"] + "\n",
        )
        self.assertEqual(
            (self.root / "etc/e5/build-time").read_text(encoding="ascii"),
            str(EPOCH) + "\n",
        )
        build = self.read_json("etc/e5/build.json")
        self.assertEqual(build["profile"], "nx302j")
        self.assertEqual(build["source_commit"], expected["source_commit"])
        self.assertEqual(build["source_fingerprint"], expected["source_fingerprint"])
        self.assertFalse(build["image_assembled"])
        self.assertFalse(build["installer_assembled"])
        self.assertFalse(build["ota_payload_assembled"])
        self.assertFalse(build["release_ready"])
        self.assertIn("not validated", build["hardware_validation"])
        feature = self.read_json("etc/e5/feature-port.json")
        self.assertEqual(feature["profile"], "nx302j")
        self.assertEqual(feature["status"], "release-metadata-staged")
        self.assertEqual(feature["staged_features"], ["aurora", "smart-view"])
        self.assertFalse(feature["release_ready"])
        self.assertEqual(
            (self.root / "etc/e5/device-model").read_text(encoding="utf-8"),
            "努比亚小牛 NX302J\n",
        )
        self.assertEqual(
            (self.root / "etc/e5/device-hostname").read_text(encoding="ascii"),
            "Xiaoniu\n",
        )
        self.assertEqual(
            (self.root / "etc/e5/image-form").read_text(encoding="ascii"),
            "standalone\n",
        )
        self.assertEqual(
            (self.root / "usr/share/e5-infoscreen/ADAPTATION").read_text(
                encoding="ascii"
            ),
            "nx302j-mobile-v1\n",
        )
        engine_path = self.root / "usr/lib/unisoc-ota/engine.py"
        engine_spec = importlib.util.spec_from_file_location(
            "nx302j_staged_ota_engine", engine_path
        )
        if engine_spec is None or engine_spec.loader is None:
            self.fail("cannot load staged OTA engine")
        engine_module = importlib.util.module_from_spec(engine_spec)
        engine_spec.loader.exec_module(engine_module)
        identity = engine_module.Engine(self.root).identity()
        self.assertEqual(identity["family"], "e5")
        self.assertEqual(identity["profile"], "nx302j")
        self.assertEqual(identity["version"], expected["image_version"])
        self.assertEqual(identity["kernel_release"], KERNEL)

    def test_stage_ota_matches_pinned_installer_runtime(self) -> None:
        self.stage()
        comparisons = {
            "etc/init.d/unisoc-ota": "root/etc/init.d/unisoc-ota",
            "usr/lib/unisoc-ota/engine.py": "root/usr/lib/unisoc-ota/engine.py",
            "usr/lib/unisoc-ota/proxy.sh": "root/usr/lib/unisoc-ota/proxy.sh",
            "usr/share/rpcd/acl.d/unisoc-ota.json": "root/usr/share/rpcd/acl.d/unisoc-ota.json",
            "usr/share/luci/menu.d/unisoc-ota.json": "root/usr/share/luci/menu.d/unisoc-ota.json",
            "www/luci-static/resources/view/system/unisoc-ota.js": "htdocs/luci-static/resources/view/system/unisoc-ota.js",
            "www/luci-static/resources/unisoc-ota/errors.js": "htdocs/luci-static/resources/unisoc-ota/errors.js",
        }
        for target, source in comparisons.items():
            expected = (INSTALLER_RUNTIME / source).read_bytes().replace(b"\r\n", b"\n")
            self.assertEqual((self.root / target).read_bytes(), expected, target)
        upstream_rpc = (
            (INSTALLER_RUNTIME / "root/usr/lib/unisoc-ota/rpc.py").read_bytes()
            .replace(b"\r\n", b"\n")
            .decode("utf-8")
        )
        self.assertEqual(upstream_rpc.count("        source = STATE/runtime\n"), 1)
        expected_rpc = upstream_rpc.replace(
            "        source = STATE/runtime\n",
            "        source = STATE / runtime\n",
        )
        self.assertEqual(
            (self.root / "usr/lib/unisoc-ota/rpc.py").read_text(encoding="utf-8"),
            expected_rpc,
        )
        staged_boot = (self.root / "usr/lib/unisoc-ota/boot.py").read_text(
            encoding="utf-8"
        )
        self.assertIn(release_align.OTA_RECOVERY_VERSION, staged_boot)
        self.assertIn(
            '"backup":"backup-[0-9][0-9]*"', staged_boot
        )
        self.assertNotIn(
            "cp -a /newroot/etc/unisoc-ota/runtime/.", staged_boot
        )
        self.assertEqual(
            (self.root / "usr/lib/unisoc-ota/lz4raw-aarch64.so").read_bytes(),
            (OTA_NATIVE / "lz4raw-aarch64.so").read_bytes(),
        )
        self.assertEqual(
            (self.root / "usr/lib/unisoc-ota/build.json").read_bytes(),
            (OTA_NATIVE / "build.json").read_bytes(),
        )
        methods = ast.literal_eval(
            next(
                node.value
                for node in ast.parse(
                    (self.root / "usr/lib/unisoc-ota/rpc.py").read_text(encoding="utf-8")
                ).body
                if isinstance(node, ast.Assign)
                and any(
                    isinstance(target, ast.Name) and target.id == "METHODS"
                    for target in node.targets
                )
            )
        )
        self.assertEqual(len(methods), 14)
        for name in (
            "generate",
            "build_status",
            "inspect_begin",
            "inspect_status",
            "start_generated",
            "discard_generated",
        ):
            self.assertIn(name, methods)
        link = self.root / "etc/rc.d/S06unisoc-ota"
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), "../init.d/unisoc-ota")
        if os.name != "nt":
            self.assertEqual(
                stat.S_IMODE((self.root / "etc/unisoc-ota").stat().st_mode), 0o700
            )
            self.assertEqual(
                stat.S_IMODE((self.root / "etc/unisoc-ota/builder").stat().st_mode),
                0o700,
            )
        engine = (self.root / "usr/lib/unisoc-ota/engine.py").read_text(encoding="utf-8")
        self.assertIn("'etc/e5-nv'", engine)
        self.assertIn("INDEX_RUNTIME", engine)
        acl = self.read_json("usr/share/rpcd/acl.d/unisoc-ota.json")
        grant = acl["luci-app-unisoc-ota"]
        self.assertIn("generate", grant["write"]["ubus"]["unisoc-ota"])
        self.assertIn("inspect_begin", grant["write"]["ubus"]["unisoc-ota"])

    def test_ota_boot_recovery_uses_current_runtime_and_migrates_v2(self) -> None:
        self.stage()
        boot_path = self.root / "usr/lib/unisoc-ota/boot.py"
        spec = importlib.util.spec_from_file_location(
            "nx302j_staged_ota_boot_recovery", boot_path
        )
        if spec is None or spec.loader is None:
            self.fail("cannot load staged OTA boot helper")
        boot_module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(boot_module)
        hook = boot_module.HOOK
        self.assertTrue(
            hook.lstrip().startswith(release_align.OTA_RECOVERY_VERSION)
        )
        self.assertNotIn("# unisoc-ota-recovery-v2", hook)
        self.assertIn(
            'cp -a "/newroot/etc/unisoc-ota/$ota_runtime/." "$ota_ram/"',
            hook,
        )
        self.assertIn("ota_recovery_fail()", hook)
        self.assertIn("|| ota_recovery_fail runtime", hook)
        self.assertIn(
            'mount --bind /dev "$ota_ram/target/dev" || ota_recovery_fail target-dev',
            hook,
        )
        self.assertIn("|| ota_recovery_fail recover", hook)
        self.assertNotIn("|| exec /bin/sh", hook)
        self.assertIn("persist 2>/dev/null", hook)
        self.assertIn("restore_slot_a 2>/dev/null", hook)
        self.assertIn(
            "write_misc_bc /etc/misc-bc-slot-b-trial.bin ota-recovery-rearm",
            hook,
        )
        self.assertIn("reboot -f", hook)

        # Run the exact runtime-selection lines from the boot hook.  The
        # journal has a nested previous transaction and two existing backup
        # runtimes; only the top-level current transaction may be selected.
        fixture = self.base / "hook-shell"
        current_backup = fixture / "newroot/etc/unisoc-ota/backup-200"
        previous_backup = fixture / "newroot/etc/unisoc-ota/backup-100"
        (current_backup / "runtime/ota").mkdir(parents=True)
        (previous_backup / "runtime/ota").mkdir(parents=True)
        journal = fixture / "newroot/etc/unisoc-ota/journal.json"
        journal.write_text(
            json.dumps(
                {
                    "backup": "backup-200",
                    "previous_transaction": {
                        "backup": "backup-100",
                        "runtime": "backup-100/runtime",
                        "status": "rolled_back",
                    },
                    "runtime": "backup-200/runtime",
                    "status": "applying",
                },
                sort_keys=True,
                separators=(",", ":"),
            )
            + "\n",
            encoding="utf-8",
        )
        lines = hook.splitlines()
        start = next(
            index
            for index, line in enumerate(lines)
            if line.strip() == "ota_runtime=runtime"
        )
        end = next(
            index
            for index, line in enumerate(lines)
            if index > start and line.startswith("    cp -a ")
        )
        snippet = (
            "\n".join(lines[start:end])
            + '\nprintf "%s\\n" "$ota_runtime"\n'
        ).replace("/newroot", str(fixture.as_posix()) + "/newroot")
        shell = shutil.which("bash") or shutil.which("sh")
        if shell is None:
            git_bash = Path(r"C:\Program Files\Git\bin\bash.exe")
            git_sh = Path(r"C:\Program Files\Git\usr\bin\sh.exe")
            if git_bash.is_file():
                shell = str(git_bash)
            elif git_sh.is_file():
                shell = str(git_sh)
        if shell is None:
            self.skipTest("POSIX shell is unavailable for boot hook syntax test")
        syntax = subprocess.run(
            [shell, "-n"],
            input=(
                "#!/bin/sh\n"
                "log() { :; }\n"
                "persist() { :; }\n"
                + hook
                + '\n    log "stage=switch-root root=$rootdir init=$init"\n'
            ),
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        self.assertEqual(
            syntax.returncode,
            0,
            syntax.stderr,
        )
        selected = subprocess.run(
            [shell, "-eu", "-c", snippet],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(selected.stdout.strip(), "backup-200/runtime")

        journal.write_text(
            '{"status":"applying","runtime":"runtime"}\n',
            encoding="utf-8",
        )
        legacy = subprocess.run(
            [shell, "-eu", "-c", snippet],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=True,
        )
        self.assertEqual(legacy.stdout.strip(), "runtime")

        old_v2 = """#!/bin/sh

# unisoc-ota-recovery-v2
if [ -s /newroot/etc/unisoc-ota/journal.json ] && grep -Eq '"status":"(applying|rolling_back)"' /newroot/etc/unisoc-ota/journal.json; then
    touch /run/stay
    kill ${persist_job:-} ${timer_job:-} $(jobs -p) 2>/dev/null || :
    ota_ram=/run/unisoc-ota-recovery
    mkdir -p "$ota_ram"
    mount -t tmpfs -o mode=700 tmpfs "$ota_ram" || exec /bin/sh
    cp -a /newroot/etc/unisoc-ota/runtime/. "$ota_ram/" || exec /bin/sh
    mkdir -p "$ota_ram/target" "$ota_ram/dev" "$ota_ram/proc"
    mount --bind /newroot "$ota_ram/target" || exec /bin/sh
    mount --bind /dev "$ota_ram/dev" || exec /bin/sh
    mount --bind /dev "$ota_ram/target/dev" || exec /bin/sh
    mount -t proc proc "$ota_ram/proc" || exec /bin/sh
    chroot "$ota_ram" /usr/bin/python3 /ota/engine.py recover --root /target || exec /bin/sh
    sync
    reboot -f
    exec /bin/sh
fi

    log "stage=switch-root root=$rootdir init=$init"
"""
        boot_module.metadata = lambda image, family, wanted: {
            "init": (old_v2.encode("utf-8"), stat.S_IFREG | 0o755)
        }
        boot_module.layout = lambda image, family: (
            4096,
            1024,
            65536,
            64,
            56 << 20,
        )
        binder = boot_module.Binder(bytes(4096), "e5")
        self.assertTrue(binder.needs_guard)
        _, extra, _, _, _, _ = binder.parts(bytes(65536), original=True)
        cpio = b"".join(boot_module.archives(extra))
        staged = {
            name: data
            for name, data, mode in boot_module.entries(cpio)
        }
        migrated = staged["init"].decode("utf-8")
        self.assertEqual(migrated.count(release_align.OTA_RECOVERY_VERSION), 1)
        self.assertNotIn("# unisoc-ota-recovery-v2", migrated)
        self.assertIn('mount --bind /dev "$ota_ram/target/dev"', migrated)
        self.assertIn("ota_runtime=runtime", migrated)
        self.assertIn('log "stage=switch-root root=', migrated)

        old_v4 = (
            release_align.OTA_RECOVERY_HOOK.replace(
                release_align.OTA_RECOVERY_VERSION,
                "# unisoc-ota-recovery-v4",
            )
            .replace(
                "    command -v write_misc_bc >/dev/null 2>&1 && "
                "write_misc_bc /etc/misc-bc-slot-b-trial.bin ota-recovery-rearm || "
                "ota_recovery_fail rearm\n",
                "",
            )
            + '\n    log "stage=switch-root root=$rootdir init=$init"\n'
        )
        boot_module.metadata = lambda image, family, wanted: {
            "init": (old_v4.encode("utf-8"), stat.S_IFREG | 0o755)
        }
        binder = boot_module.Binder(bytes(4096), "e5")
        self.assertTrue(binder.needs_guard)
        _, extra, _, _, _, _ = binder.parts(bytes(65536), original=True)
        cpio = b"".join(boot_module.archives(extra))
        staged = {
            name: data
            for name, data, mode in boot_module.entries(cpio)
        }
        migrated_v4 = staged["init"].decode("utf-8")
        self.assertEqual(
            migrated_v4.count(release_align.OTA_RECOVERY_VERSION), 1
        )
        self.assertNotIn("# unisoc-ota-recovery-v4", migrated_v4)
        self.assertIn(
            "write_misc_bc /etc/misc-bc-slot-b-trial.bin ota-recovery-rearm",
            migrated_v4,
        )

    def test_guard_preserves_upstream_and_is_idempotent(self) -> None:
        original = (self.root / "usr/share/e5-infoscreen/updates.uc").read_bytes()
        normalized = original.replace(b"\r\n", b"\n")
        guard = (MODULE / "runtime/updates.uc").read_bytes().replace(b"\r\n", b"\n")
        first = self.stage()
        self.assertIn("usr/share/e5-infoscreen/updates.uc", first["changed"])
        self.assertEqual(
            (self.root / "usr/share/e5-infoscreen/updates.upstream.uc").read_bytes(),
            normalized,
        )
        self.assertEqual(
            (self.root / "usr/share/e5-infoscreen/updates.uc").read_bytes(), guard
        )
        second = self.stage()
        self.assertEqual(second["changed"], [])
        self.assertEqual(
            (self.root / "usr/share/e5-infoscreen/updates.upstream.uc").read_bytes(),
            normalized,
        )
        third = self.stage(epoch=EPOCH + 1)
        self.assertIn("etc/e5/release.json", third["changed"])
        self.assertIn("etc/e5/image-version", third["changed"])
        self.assertIn("etc/e5/build-time", third["changed"])
        self.assertEqual(
            (self.root / "usr/share/e5-infoscreen/updates.upstream.uc").read_bytes(),
            normalized,
        )

    def test_refusals_leave_offline_root_unchanged(self) -> None:
        cases = []
        wrong = self.base / "wrong"
        (wrong / "etc/e5").mkdir(parents=True)
        (wrong / "etc/e5/device-profile").write_text("changxing60\n", encoding="ascii")
        (wrong / "usr/share/e5-infoscreen").mkdir(parents=True)
        shutil.copyfile(UPSTREAM_UPDATES, wrong / "usr/share/e5-infoscreen/updates.uc")
        cases.append((wrong, {"kernel_release": KERNEL}))

        missing = self.base / "missing"
        (missing / "etc/e5").mkdir(parents=True)
        (missing / "etc/e5/device-profile").write_text("nx302j\n", encoding="ascii")
        (missing / "usr/share/e5-infoscreen").mkdir(parents=True)
        cases.append((missing, {"kernel_release": KERNEL}))

        active = self.base / "active"
        (active / "etc/e5").mkdir(parents=True)
        (active / "etc/e5/device-profile").write_text("nx302j\n", encoding="ascii")
        (active / "usr/share/e5-infoscreen").mkdir(parents=True)
        shutil.copyfile(UPSTREAM_UPDATES, active / "usr/share/e5-infoscreen/updates.uc")
        (active / "etc/unisoc-ota").mkdir(parents=True)
        (active / "etc/unisoc-ota/journal.json").write_text(
            '{"status":"applying"}\n', encoding="utf-8"
        )
        cases.append((active, {"kernel_release": KERNEL}))

        cases.append((self.root, {"kernel_release": "6.18.54-changxing60-test"}))
        for root, changes in cases:
            with self.subTest(root=root.name):
                with self.assertRaises(release_align.StageError):
                    release_align.stage(
                        root,
                        repo=self.repo,
                        openwrt="25.12.5",
                        epoch=EPOCH,
                        **changes,
                    )
                self.assertFalse((root / "etc/e5/release.json").exists())
                if root != active:
                    self.assertFalse((root / "usr/lib/unisoc-ota").exists())

    def test_symlink_target_and_running_root_are_rejected(self) -> None:
        outside = self.base / "outside.json"
        outside.write_text("keep\n", encoding="utf-8")
        (self.root / "etc/e5/release.json").symlink_to(outside)
        with self.assertRaises(release_align.StageError):
            self.stage()
        self.assertEqual(outside.read_text(encoding="utf-8"), "keep\n")
        self.assertFalse((self.root / "usr/lib/unisoc-ota").exists())
        anchor = Path(Path.cwd().anchor)
        with self.assertRaises(release_align.StageError):
            release_align.stage(
                anchor,
                repo=self.repo,
                kernel_release=KERNEL,
                epoch=EPOCH,
            )

    def test_commit_failure_rolls_back_existing_and_new_files(self) -> None:
        (self.root / "etc/e5/image-form").write_text("partition\n", encoding="ascii")
        updates = self.root / "usr/share/e5-infoscreen/updates.uc"
        original_updates = updates.read_bytes()
        real_write = release_align._atomic_write
        count = {"value": 0}

        def flaky(path: Path, data: bytes, mode: int) -> None:
            count["value"] += 1
            if count["value"] == 3:
                raise OSError("simulated staging failure")
            real_write(path, data, mode)

        with mock.patch.object(release_align, "_atomic_write", side_effect=flaky):
            with self.assertRaises(OSError):
                self.stage()
        self.assertEqual(updates.read_bytes(), original_updates)
        self.assertEqual(
            (self.root / "etc/e5/image-form").read_text(encoding="ascii"),
            "partition\n",
        )
        self.assertFalse((self.root / "etc/e5/release.json").exists())
        self.assertFalse((self.root / "usr/lib/unisoc-ota").exists())
        self.assertFalse((self.root / "etc/unisoc-ota").exists())

    def test_kernel_release_can_be_discovered_from_offline_modules(self) -> None:
        modules = self.root / "lib/modules" / KERNEL
        modules.mkdir(parents=True)
        report = self.stage(kernel_release=None)
        self.assertEqual(report["release"]["kernel_release"], KERNEL)


class UpdateGuardTests(Fixture):
    def ready_files(self) -> dict[str, str]:
        return {
            "/usr/libexec/e5-infoscreen/update-job": "#!/bin/sh\n",
            "/usr/libexec/e5-infoscreen/update": "#!/bin/sh\n",
            "/usr/share/e5-infoscreen/VERSION": "1.2.0\n",
            "/usr/share/e5-infoscreen/ADAPTATION": "nx302j-mobile-v1\n",
            "/etc/e5/release.json": json.dumps(
                {
                    "format": 1,
                    "profile": "nx302j",
                    "image_version": "nx302j-r1",
                    "kernel_release": KERNEL,
                }
            ),
        }

    def ready_uci(self) -> dict[str, str]:
        return {
            "e5-infoscreen.main.update_url": "https://updates.example.invalid/nx302j/latest.json"
        }

    def test_update_url_regex_is_safe_for_ucode_paths_with_s(self) -> None:
        source = (MODULE / "runtime/updates.uc").read_text(encoding="utf-8")
        self.assertIn(
            r"/^https:\/\/[A-Za-z0-9.-]+(:[0-9]+)?\/[!-~]*$/",
            source,
        )
        self.assertNotIn(r"[^\s]*$", source)

    def test_missing_component_degrades_without_loading_or_spawning(self) -> None:
        request = self.run_guard(
            action={"method": "state", "args": []},
            upstream={"state": {"busy": True}},
        )
        self.assertIsNone(request["error"])
        self.assertEqual(request["loadfileCalls"], 0)
        self.assertEqual(request["upstreamCalls"], [])
        self.assertFalse(request["result"]["supported"])
        self.assertEqual(
            request["result"]["component_error"], "update_component_missing"
        )
        self.assertFalse(request["result"]["busy"])
        start = self.run_guard(action={"method": "start", "args": ["check"]})
        self.assertEqual(start["result"], "update_component_missing")
        self.assertEqual(start["loadfileCalls"], 0)
        auto = self.run_guard(action={"method": "auto_check", "args": []})
        self.assertEqual(auto["loadfileCalls"], 0)
        self.assertEqual(auto["result"]["component_error"], "update_component_missing")

    def test_invalid_version_adaptation_release_or_source_degrades_closed(self) -> None:
        variants = [
            ("update_version_invalid", {"/usr/share/e5-infoscreen/VERSION": "1.x\n"}),
            (
                "update_adaptation_invalid",
                {"/usr/share/e5-infoscreen/ADAPTATION": "e5-device-ui-v1\n"},
            ),
            ("release_identity_missing", {"/etc/e5/release.json": "null\n"}),
            (
                "release_identity_invalid",
                {
                    "/etc/e5/release.json": json.dumps(
                        {
                            "format": 1,
                            "profile": "changxing60",
                            "image_version": "changxing60-r1",
                            "kernel_release": KERNEL,
                        }
                    )
                },
            ),
        ]
        for expected, change in variants:
            files = self.ready_files()
            files.update(change)
            with self.subTest(expected=expected):
                state = self.run_guard(
                    files=files,
                    uci=self.ready_uci(),
                    action={"method": "state", "args": []},
                )
                self.assertFalse(state["result"]["supported"])
                self.assertEqual(state["result"]["component_error"], expected)
                self.assertEqual(state["loadfileCalls"], 0)

        state = self.run_guard(files=self.ready_files(), action={"method": "state", "args": []})
        self.assertEqual(state["result"]["component_error"], "update_source_missing")
        bad = self.ready_uci()
        bad["e5-infoscreen.main.update_url"] = "http://updates.example.invalid/latest.json"
        state = self.run_guard(
            files=self.ready_files(),
            uci=bad,
            action={"method": "state", "args": []},
        )
        self.assertEqual(state["result"]["component_error"], "update_source_invalid")
        creds = self.ready_uci()
        creds["e5-infoscreen.main.update_url"] = (
            "https://user:pass@updates.example.invalid/latest.json"
        )
        state = self.run_guard(
            files=self.ready_files(),
            uci=creds,
            action={"method": "state", "args": []},
        )
        self.assertEqual(state["result"]["component_error"], "update_source_invalid")

    def test_degraded_state_retains_last_snapshot_and_previous_check_time(self) -> None:
        files = {
            "/usr/share/e5-infoscreen/VERSION": "1.2.0\n",
            "/tmp/run/e5-infoscreen/latest.json": json.dumps(
                {"version": "1.3.0", "adaptation": "nx302j-mobile-v1"}
            ),
            "/tmp/run/e5-infoscreen/update-checked-at": "1699999999\n",
            "/etc/e5-infoscreen/update-backup.tar.gz": "backup",
        }
        state = self.run_guard(files=files)
        self.assertFalse(state["result"]["supported"])
        self.assertEqual(state["result"]["current"], "1.2.0")
        self.assertEqual(state["result"]["latest"]["version"], "1.3.0")
        self.assertEqual(state["result"]["checked_at"], 1699999999)
        self.assertFalse(state["result"]["available"])
        self.assertTrue(state["result"]["backup"])

    def test_healthy_component_delegates_check_only_and_maps_errors(self) -> None:
        files = self.ready_files()
        uci = self.ready_uci()
        state = self.run_guard(files=files, uci=uci)
        self.assertTrue(state["result"]["supported"])
        self.assertIsNone(state["result"]["component_error"])
        self.assertEqual(state["loadfileCalls"], 1)

        checked = self.run_guard(
            files=files,
            uci=uci,
            action={"method": "start", "args": ["check"]},
            upstream={"startResult": None},
        )
        self.assertIsNone(checked["result"])
        self.assertIn(["start", "check"], checked["upstreamCalls"])
        self.assertNotIn(["start", "apply"], checked["upstreamCalls"])
        self.assertNotIn(["start", "rollback"], checked["upstreamCalls"])

        busy = self.run_guard(
            files=files,
            uci=uci,
            action={"method": "start", "args": ["check"]},
            upstream={"state": {"checking": True}},
        )
        self.assertEqual(busy["result"], "update_busy")
        self.assertNotIn(["start", "check"], busy["upstreamCalls"])

        failed = self.run_guard(
            files=files,
            uci=uci,
            action={"method": "start", "args": ["check"]},
            upstream={"startResult": "An update task is already running"},
        )
        self.assertEqual(failed["result"], "update_start_failed")

        thrown = self.run_guard(
            files=files,
            uci=uci,
            action={"method": "start", "args": ["check"]},
            upstream={"startThrows": True},
        )
        self.assertEqual(thrown["result"], "update_start_failed")

        applied = self.run_guard(
            files=files,
            uci=uci,
            action={"method": "start", "args": ["apply", "1.3.0"]},
            upstream={"state": {"available": True}, "startResult": None},
        )
        self.assertIsNone(applied["result"])
        self.assertIn(["start", "apply", "1.3.0"], applied["upstreamCalls"])

    def test_upstream_state_failure_returns_safe_fallback(self) -> None:
        files = self.ready_files()
        state = self.run_guard(
            files=files,
            uci=self.ready_uci(),
            upstream={"stateThrows": True},
        )
        self.assertFalse(state["result"]["supported"])
        self.assertEqual(state["result"]["component_error"], "update_status_failed")
        self.assertFalse(state["result"]["busy"])
        self.assertFalse(state["result"]["checking"])
        self.assertEqual(state["result"]["current"], "1.2.0")

        load = self.run_guard(
            files=files,
            uci=self.ready_uci(),
            upstream={"loadThrows": True},
        )
        self.assertEqual(load["result"]["component_error"], "update_status_failed")
        self.assertEqual(load["result"]["current"], "1.2.0")


if __name__ == "__main__":
    unittest.main()
