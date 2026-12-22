from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import unittest

import stage_extra


HERE = Path(__file__).resolve().parent
GUARD = HERE / "root/usr/libexec/nx-boot-compat/nx-trial-guard"
SYNC = HERE / "root/usr/libexec/nx-boot-compat/nx-handoff-sync"
ANDROID_RETURN = HERE / "android-return/nx-android-return.sh"

LINUX_HEX = "5f61000042434142010200002f009e00000000000000000000000000fea6e768"
LINUX_CONSUMED_HEX = "5f61000042434142010200001f009e000000000000000000000000001de3ff99"
LINUX_LEGACY_HEX = "5f61000042434142010200002f001e000000000000000000000000001c4994eb"
LINUX_LEGACY_CONSUMED_HEX = "5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a"
ANDROID_HEX = "5f62000042434142010200001e009f0000000000000000000000000039be0c19"
BOOT_ID = "26b05348-7e51-49d7-9f9a-f196e75a1a30"
FILL = bytes((index * 37 + 11) & 0xFF for index in range(4096))
TEST_TMP_BASE = HERE / ".test-tmp-return"


@contextmanager
def local_temp(prefix: str):
    TEST_TMP_BASE.mkdir(exist_ok=True)
    try:
        with tempfile.TemporaryDirectory(prefix=prefix, dir=TEST_TMP_BASE) as temp:
            yield Path(temp)
    finally:
        try:
            TEST_TMP_BASE.rmdir()
        except OSError:
            pass


def find_shell() -> str | None:
    for candidate in (
        r"C:\Program Files\Git\usr\bin\sh.exe",
        r"C:\Program Files\Git\bin\bash.exe",
        "/bin/sh",
        "/usr/bin/sh",
        shutil.which("sh"),
        shutil.which("bash"),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    return None


def find_posix_bin() -> Path | None:
    path = Path(r"C:\Program Files\Git\usr\bin")
    return path if path.is_dir() else None


SHELL = find_shell()
POSIX_BIN = find_posix_bin()
CYGPATH = POSIX_BIN / "cygpath.exe" if POSIX_BIN else None


def shell_path(value: Path | str) -> str:
    text = str(value)
    if os.name == "nt" and CYGPATH and CYGPATH.is_file():
        result = subprocess.run(
            [str(CYGPATH), "-u", text],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return text


def page(block_hex: str) -> bytes:
    value = bytearray(FILL)
    value[0x800:0x820] = bytes.fromhex(block_hex)
    return bytes(value)


def run_script(script: Path, env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    assert SHELL is not None
    merged = dict(os.environ)
    merged.update(env)
    if POSIX_BIN:
        merged["PATH"] = str(POSIX_BIN) + os.pathsep + merged.get("PATH", "")
    return subprocess.run(
        [SHELL, str(script)],
        cwd=script.parent,
        env=merged,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )


@unittest.skipIf(SHELL is None, "requires a POSIX shell")
class HandoffSyncTests(unittest.TestCase):
    def setup_fixture(self, root: Path) -> dict[str, str]:
        marker = root / "runtime-marker"
        persistent = root / "etc/e5linux/android-once"
        conf = root / "etc/e5linux/default-boot"
        conf.parent.mkdir(parents=True)
        conf.write_text("linux\n", encoding="ascii", newline="\n")
        return {
            "NX_HANDOFF_RUNTIME_MARKER": shell_path(marker),
            "NX_HANDOFF_PERSISTENT_MARKER": shell_path(persistent),
            "NX_HANDOFF_CONF": shell_path(conf),
            "NX_HANDOFF_LOCK": shell_path(root / "lock"),
            "NX_HANDOFF_ONCE": "1",
            "NX_HANDOFF_REQUEST_ID": "request-0001",
        }

    def test_mirrors_and_removes_android_once_request(self) -> None:
        with local_temp("nx-handoff-") as root:
            env = self.setup_fixture(root)
            marker = root / "runtime-marker"
            persistent = root / "etc/e5linux/android-once"
            marker.write_text(
                "destination=android\npersistent_default=linux\nautomatic_return=false\n",
                encoding="ascii",
                newline="\n",
            )
            result = run_script(SYNC, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                persistent.read_text(encoding="ascii"),
                "destination=android\npersistent_default=linux\n"
                "automatic_return=agent\nrequest_id=request-0001\n",
            )

            marker.unlink()
            env["NX_HANDOFF_REQUEST_ID"] = "request-0002"
            result = run_script(SYNC, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(persistent.exists())

    def test_invalid_runtime_marker_never_overwrites_persistent_request(self) -> None:
        with local_temp("nx-handoff-") as root:
            env = self.setup_fixture(root)
            marker = root / "runtime-marker"
            persistent = root / "etc/e5linux/android-once"
            persistent.write_text(
                "destination=android\npersistent_default=linux\n"
                "automatic_return=agent\nrequest_id=request-0001\n",
                encoding="ascii",
                newline="\n",
            )
            marker.write_text("destination=android\n", encoding="ascii", newline="\n")
            result = run_script(SYNC, env)
            self.assertNotEqual(result.returncode, 0)
            self.assertIn("request_id=request-0001", persistent.read_text(encoding="ascii"))

    def test_android_default_clears_stale_request(self) -> None:
        with local_temp("nx-handoff-") as root:
            env = self.setup_fixture(root)
            marker = root / "runtime-marker"
            persistent = root / "etc/e5linux/android-once"
            persistent.write_text(
                "destination=android\npersistent_default=linux\n"
                "automatic_return=agent\nrequest_id=request-0001\n",
                encoding="ascii",
                newline="\n",
            )
            marker.write_text(
                "destination=android\npersistent_default=linux\nautomatic_return=false\n",
                encoding="ascii",
                newline="\n",
            )
            (root / "etc/e5linux/default-boot").write_text(
                "android\n", encoding="ascii", newline="\n"
            )
            result = run_script(SYNC, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertFalse(persistent.exists())

    def test_default_poll_interval_uses_integer_sleep_for_busybox(self) -> None:
        with local_temp("nx-handoff-") as root:
            env = self.setup_fixture(root)
            env.pop("NX_HANDOFF_ONCE")
            env.pop("NX_HANDOFF_REQUEST_ID")
            bindir = root / "bin"
            bindir.mkdir()
            fake_sleep = bindir / "sleep"
            fake_sleep.write_text(
                '#!/bin/sh\nprintf "%s\\n" "$*" > "$NX_SLEEP_LOG"\nexit 1\n',
                encoding="ascii",
                newline="\n",
            )
            try:
                fake_sleep.chmod(0o755)
            except OSError:
                pass
            sleep_log = root / "sleep.log"
            env["NX_SLEEP_LOG"] = shell_path(sleep_log)
            fake_flock = bindir / "flock"
            fake_flock.write_text(
                '#!/bin/sh\nexit 0\n',
                encoding="ascii",
                newline="\n",
            )
            try:
                fake_flock.chmod(0o755)
            except OSError:
                pass
            merged = dict(os.environ)
            merged.update(env)
            merged["PATH"] = os.pathsep.join(
                part
                for part in (
                    shell_path(bindir),
                    str(POSIX_BIN) if POSIX_BIN else "",
                    merged.get("PATH", ""),
                )
                if part
            )
            assert SHELL is not None
            result = subprocess.run(
                [SHELL, str(SYNC)],
                cwd=SYNC.parent,
                env=merged,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual(sleep_log.read_text(encoding="ascii").strip(), "1")


@unittest.skipIf(SHELL is None, "requires a POSIX shell")
class TrialGuardTests(unittest.TestCase):
    def run_guard(
        self,
        root: Path,
        *,
        block_hex: str = LINUX_HEX,
        healthy: bool = False,
        unknown_boot_id: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], dict[str, str]]:
        misc = root / "misc.bin"
        misc.write_bytes(page(block_hex))
        conf = root / "default-boot"
        conf.write_text("linux\n", encoding="ascii", newline="\n")
        fake_bin = root / "bin"
        fake_bin.mkdir()
        flock = fake_bin / "flock"
        flock.write_text("#!/bin/sh\nexit 0\n", encoding="ascii", newline="\n")
        try:
            flock.chmod(0o755)
        except OSError:
            pass
        guard_dir = root / "guard"
        reboot_log = root / "reboot.log"
        if healthy:
            guard_dir.mkdir(parents=True, exist_ok=True)
            (guard_dir / "health-ok").write_text(
                "NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot="
                + ("11111111-2222-3333-4444-555555555555" if unknown_boot_id else BOOT_ID)
                + "\n",
                encoding="ascii",
                newline="\n",
            )
        env = {
            "NX_TRIAL_GUARD_DIR": shell_path(guard_dir),
            "NX_TRIAL_GUARD_HEALTH": shell_path(guard_dir / "health-ok"),
            "NX_TRIAL_GUARD_STAY": shell_path(root / "stay"),
            "NX_TRIAL_GUARD_CONF": shell_path(conf),
            "NX_TRIAL_GUARD_MISC": shell_path(misc),
            "NX_TRIAL_GUARD_MISC_FILE": shell_path(root / "missing-misc-dev"),
            "NX_TRIAL_GUARD_LOCK": shell_path(root / "lock"),
            "NX_TRIAL_GUARD_BOOT_ID": BOOT_ID,
            "NX_TRIAL_GUARD_HELPER": shell_path(root / "missing-helper"),
            "NX_TRIAL_GUARD_TEST": "1",
            "NX_TRIAL_GUARD_TEST_SECONDS": "1",
            "NX_TRIAL_GUARD_TEST_SLEEP": "0",
            "NX_TRIAL_GUARD_TEST_REBOOT_LOG": shell_path(reboot_log),
            "TMPDIR": shell_path(root),
            "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
        }
        result = run_script(GUARD, env)
        return result, env

    def test_valid_health_marker_satisfies_gate_without_misc_write(self) -> None:
        with local_temp("nx-guard-") as root:
            before = page(LINUX_HEX)
            result, _ = self.run_guard(root, healthy=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "misc.bin").read_bytes(), before)
            self.assertFalse((root / "reboot.log").exists())
            self.assertTrue((root / "stay").exists())
            self.assertIn("NX302J_HEALTH_GUARD_V2", (root / "guard/run").read_text())
            self.assertEqual((root / "guard/boot-id").read_text().strip(), BOOT_ID)

    def test_stale_boot_health_marker_fails_closed_and_falls_back_to_android(self) -> None:
        with local_temp("nx-guard-") as root:
            before = page(LINUX_HEX)
            result, _ = self.run_guard(root, healthy=True, unknown_boot_id=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            after = (root / "misc.bin").read_bytes()
            self.assertEqual(len(after), 4096)
            self.assertEqual(after[0x800:0x820], bytes.fromhex(ANDROID_HEX))
            self.assertEqual(after[:0x800], before[:0x800])
            self.assertEqual(after[0x820:], before[0x820:])
            self.assertIn("reboot -f", (root / "reboot.log").read_text())
            cancelled = (root / "guard/cancelled").read_text()
            self.assertIn("result=health_timeout", cancelled)
            self.assertIn("misc_changed=1", cancelled)

    def test_consumed_linux_page_is_replaced_with_verified_android_fallback(self) -> None:
        with local_temp("nx-guard-") as root:
            before = page(LINUX_CONSUMED_HEX)
            result, _ = self.run_guard(root, block_hex=LINUX_CONSUMED_HEX)
            self.assertEqual(result.returncode, 0, result.stderr)
            after = (root / "misc.bin").read_bytes()
            self.assertEqual(after[0x800:0x820], bytes.fromhex(ANDROID_HEX))
            self.assertEqual(after[:0x800], before[:0x800])
            self.assertEqual(after[0x820:], before[0x820:])

    def test_already_android_page_reboots_without_rewriting_misc(self) -> None:
        with local_temp("nx-guard-") as root:
            before = page(ANDROID_HEX)
            result, _ = self.run_guard(root, block_hex=ANDROID_HEX)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "misc.bin").read_bytes(), before)
            self.assertIn("reboot -f", (root / "reboot.log").read_text())
            self.assertIn("misc_changed=0", (root / "guard/cancelled").read_text())

    def test_unknown_control_never_reboots_or_writes_misc(self) -> None:
        with local_temp("nx-guard-") as root:
            before = page("00" * 32)
            result, _ = self.run_guard(root, block_hex="00" * 32)
            self.assertNotEqual(result.returncode, 0)
            self.assertEqual((root / "misc.bin").read_bytes(), before)
            self.assertFalse((root / "reboot.log").exists())
            self.assertIn("result=fallback_failed", (root / "guard/cancelled").read_text())

    @unittest.skipIf(os.name == "nt", "symlink creation is optional on Windows")
    def test_symlinked_health_marker_cannot_satisfy_gate(self) -> None:
        with local_temp("nx-guard-") as root:
            misc = root / "misc.bin"
            misc.write_bytes(page(LINUX_HEX))
            guard_dir = root / "guard"
            guard_dir.mkdir()
            target = root / "fake-health"
            target.write_text(
                f"NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot={BOOT_ID}\n",
                encoding="ascii",
                newline="\n",
            )
            (guard_dir / "health-ok").symlink_to(target)
            conf = root / "default-boot"
            conf.write_text("linux\n", encoding="ascii", newline="\n")
            fake_bin = root / "bin"
            fake_bin.mkdir()
            flock = fake_bin / "flock"
            flock.write_text("#!/bin/sh\nexit 0\n", encoding="ascii", newline="\n")
            flock.chmod(0o755)
            env = {
                "NX_TRIAL_GUARD_DIR": shell_path(guard_dir),
                "NX_TRIAL_GUARD_HEALTH": shell_path(guard_dir / "health-ok"),
                "NX_TRIAL_GUARD_STAY": shell_path(root / "stay"),
                "NX_TRIAL_GUARD_CONF": shell_path(conf),
                "NX_TRIAL_GUARD_MISC": shell_path(misc),
                "NX_TRIAL_GUARD_LOCK": shell_path(root / "lock"),
                "NX_TRIAL_GUARD_BOOT_ID": BOOT_ID,
                "NX_TRIAL_GUARD_HELPER": shell_path(root / "missing-helper"),
                "NX_TRIAL_GUARD_TEST": "1",
                "NX_TRIAL_GUARD_TEST_SECONDS": "1",
                "NX_TRIAL_GUARD_TEST_SLEEP": "0",
                "NX_TRIAL_GUARD_TEST_REBOOT_LOG": shell_path(root / "reboot.log"),
                "TMPDIR": shell_path(root),
                "PATH": str(fake_bin) + os.pathsep + os.environ.get("PATH", ""),
            }
            result = run_script(GUARD, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual(
                misc.read_bytes()[0x800:0x820], bytes.fromhex(ANDROID_HEX)
            )
            self.assertIn("reboot -f", (root / "reboot.log").read_text())


@unittest.skipIf(SHELL is None, "requires a POSIX shell")
class AndroidReturnTests(unittest.TestCase):
    def setup_root(self, root: Path, request_id: str = "request-0001") -> tuple[Path, Path, dict[str, str]]:
        e5root = root / "e5root"
        (e5root / "etc/e5linux").mkdir(parents=True)
        (e5root / "etc/e5linux/default-boot").write_text(
            "linux\n", encoding="ascii", newline="\n"
        )
        (e5root / "etc/e5linux/android-once").write_text(
            "destination=android\npersistent_default=linux\n"
            f"automatic_return=agent\nrequest_id={request_id}\n",
            encoding="ascii",
            newline="\n",
        )
        misc = root / "misc.bin"
        misc.write_bytes(page(ANDROID_HEX))
        state = root / "state"
        reboot_log = root / "reboot.log"
        env = {
            "NX_ANDROID_RETURN_TEST": "1",
            "NX_ANDROID_RETURN_TEST_STATE": shell_path(state),
            "NX_ANDROID_RETURN_TEST_MISC": shell_path(misc),
            "NX_ANDROID_RETURN_TEST_E5ROOT": shell_path(e5root),
            "NX_ANDROID_RETURN_TEST_REBOOT_LOG": shell_path(reboot_log),
            "NX_ANDROID_RETURN_TEST_SLOT": "_b",
            "NX_ANDROID_RETURN_TEST_MODEL": "NX302J",
            "NX_ANDROID_RETURN_TEST_BOARD": "ums9620_2h10",
            "NX_ANDROID_RETURN_TEST_BOOT_COMPLETED": "1",
            "NX_ANDROID_RETURN_TEST_DELAY": "0",
        }
        return e5root, state, env

    def test_android_agent_arms_linux_a_and_deduplicates_request(self) -> None:
        with local_temp("nx-android-return-") as root:
            e5root, state, env = self.setup_root(root)
            misc = root / "misc.bin"
            before = misc.read_bytes()
            result = run_script(ANDROID_RETURN, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            after = misc.read_bytes()
            self.assertEqual(after[0x800:0x820], bytes.fromhex(LINUX_HEX))
            self.assertEqual(after[:0x800], before[:0x800])
            self.assertEqual(after[0x820:], before[0x820:])
            self.assertEqual((state / "consumed").read_text().strip(), "request-0001")
            self.assertEqual(
                (root / "reboot.log").read_text().splitlines(),
                ["reboot request_id=request-0001"],
            )
            backup = state / "misc-before-request-0001.page"
            self.assertEqual(backup.read_bytes(), before)

            second = run_script(ANDROID_RETURN, env)
            self.assertEqual(second.returncode, 0, second.stderr)
            self.assertEqual(misc.read_bytes(), after)
            self.assertEqual(
                (root / "reboot.log").read_text().splitlines(),
                ["reboot request_id=request-0001"],
            )
            self.assertEqual((state / "last-result").read_text().strip(), "already_consumed")

    def test_android_default_and_invalid_marker_are_no_ops(self) -> None:
        for case in ("android_default", "invalid_marker", "wrong_slot"):
            with self.subTest(case=case), local_temp("nx-android-return-") as root:
                e5root, state, env = self.setup_root(root)
                if case == "android_default":
                    (e5root / "etc/e5linux/default-boot").write_text(
                        "android\n", encoding="ascii", newline="\n"
                    )
                elif case == "invalid_marker":
                    (e5root / "etc/e5linux/android-once").write_text(
                        "destination=android\n", encoding="ascii", newline="\n"
                    )
                else:
                    env["NX_ANDROID_RETURN_TEST_SLOT"] = "_a"
                before = (root / "misc.bin").read_bytes()
                result = run_script(ANDROID_RETURN, env)
                self.assertEqual(result.returncode, 0, result.stderr)
                self.assertEqual((root / "misc.bin").read_bytes(), before)
                self.assertFalse((root / "reboot.log").exists())
                self.assertFalse((state / "consumed").exists())

    def test_unknown_control_and_consumed_linux_refuse_to_reboot(self) -> None:
        for case, block in (
            ("unknown", "00" * 32),
            ("consumed_linux", LINUX_CONSUMED_HEX),
            ("consumed_legacy_linux", LINUX_LEGACY_CONSUMED_HEX),
        ):
            with self.subTest(case=case), local_temp("nx-android-return-") as root:
                _e5root, state, env = self.setup_root(root)
                misc = root / "misc.bin"
                before = page(block)
                misc.write_bytes(before)
                result = run_script(ANDROID_RETURN, env)
                self.assertNotEqual(result.returncode, 0)
                self.assertEqual(misc.read_bytes(), before)
                self.assertFalse((root / "reboot.log").exists())
                self.assertTrue((state / "last-result").exists())

    @unittest.skipIf(os.name == "nt", "symlink creation is optional on Windows")
    def test_symlinked_handoff_marker_is_rejected(self) -> None:
        with local_temp("nx-android-return-") as root:
            e5root, _state, env = self.setup_root(root)
            marker = e5root / "etc/e5linux/android-once"
            target = root / "outside-request"
            target.write_bytes(marker.read_bytes())
            marker.unlink()
            marker.symlink_to(target)
            before = (root / "misc.bin").read_bytes()
            result = run_script(ANDROID_RETURN, env)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertEqual((root / "misc.bin").read_bytes(), before)
            self.assertFalse((root / "reboot.log").exists())


class StaticSafetyTests(unittest.TestCase):
    def test_misc_writes_always_use_4096_byte_pages(self) -> None:
        for source in (GUARD, ANDROID_RETURN):
            text = source.read_text(encoding="utf-8")
            for line in text.splitlines():
                if 'of="$MISC"' in line:
                    self.assertIn("bs=4096", line, f"{source.name}: {line}")

    def test_android_side_never_writes_boot_b_or_persistent_intent(self) -> None:
        text = ANDROID_RETURN.read_text(encoding="utf-8")
        for forbidden in (
            "boot_b",
            "/dev/block/by-name/super",
            "fastboot",
            "set_active",
            "bootctl",
        ):
            self.assertNotIn(forbidden, text)
        self.assertNotIn('of="$CONF"', text)
        self.assertNotIn('> "$CONF"', text)
        self.assertIn("LINUX_HEX=5f61000042434142010200002f009e", text)
        self.assertIn("ANDROID_LEGACY_HEX", text)
        self.assertIn("misc readback mismatch; original page restored", text)
        self.assertIn(
            '[ -b /dev/block/by-name/boot_a ] || [ "$TEST_MODE" = 1 ]',
            text,
        )
        self.assertNotIn(
            '[ ! -b /dev/block/by-name/boot_a ] || [ "$TEST_MODE" = 1 ]',
            text,
        )

    def test_all_three_components_carry_review_markers(self) -> None:
        self.assertIn("NX302J_HEALTH_GUARD_V2", GUARD.read_text(encoding="utf-8"))
        self.assertIn("NX302J_ANDROID_HANDOFF_SYNC_V1", SYNC.read_text(encoding="utf-8"))
        self.assertIn("NX302J_ANDROID_RETURN_V1", ANDROID_RETURN.read_text(encoding="utf-8"))

    def test_magisk_module_is_scoped_to_nx302j_android_b(self) -> None:
        module = HERE / "android-return"
        self.assertIn(
            "id=nx302j_boot_return",
            (module / "module.prop").read_text(encoding="utf-8"),
        )
        install = (module / "customize.sh").read_text(encoding="utf-8")
        self.assertIn("[ \"$(getprop ro.product.model)\" = NX302J ]", install)
        self.assertIn(
            "[ \"$(getprop ro.product.board)\" = ums9620_2h10 ]", install
        )
        self.assertIn("[ \"$(getprop ro.boot.slot_suffix)\" = _b ]", install)
        service = (module / "service.sh").read_text(encoding="utf-8")
        self.assertIn("nx-android-return.sh", service)


@unittest.skipIf(SHELL is None, "requires a POSIX shell")
class CrossComponentFlowTests(unittest.TestCase):
    def test_persist_android_once_agent_return_and_linux_cleanup(self) -> None:
        with local_temp("nx-boot-return-flow-") as root:
            e5root = root / "e5root"
            runtime_marker = root / "run/e5linux/android-once"
            persistent_marker = e5root / "etc/e5linux/android-once"
            conf = e5root / "etc/e5linux/default-boot"
            runtime_marker.parent.mkdir(parents=True)
            conf.parent.mkdir(parents=True)
            conf.write_text("linux\n", encoding="ascii", newline="\n")
            runtime_marker.write_text(
                "destination=android\npersistent_default=linux\nautomatic_return=false\n",
                encoding="ascii",
                newline="\n",
            )
            misc = root / "misc.bin"
            misc.write_bytes(page(ANDROID_HEX))

            sync_env = {
                "NX_HANDOFF_RUNTIME_MARKER": shell_path(runtime_marker),
                "NX_HANDOFF_PERSISTENT_MARKER": shell_path(persistent_marker),
                "NX_HANDOFF_CONF": shell_path(conf),
                "NX_HANDOFF_LOCK": shell_path(root / "sync.lock"),
                "NX_HANDOFF_ONCE": "1",
                "NX_HANDOFF_REQUEST_ID": "cross-request-01",
            }
            synced = run_script(SYNC, sync_env)
            self.assertEqual(synced.returncode, 0, synced.stderr)
            self.assertIn("request_id=cross-request-01", persistent_marker.read_text())

            reboot_log = root / "reboot.log"
            agent_env = {
                "NX_ANDROID_RETURN_TEST": "1",
                "NX_ANDROID_RETURN_TEST_STATE": shell_path(root / "android-state"),
                "NX_ANDROID_RETURN_TEST_MISC": shell_path(misc),
                "NX_ANDROID_RETURN_TEST_E5ROOT": shell_path(e5root),
                "NX_ANDROID_RETURN_TEST_REBOOT_LOG": shell_path(reboot_log),
                "NX_ANDROID_RETURN_TEST_DELAY": "0",
            }
            returned = run_script(ANDROID_RETURN, agent_env)
            self.assertEqual(returned.returncode, 0, returned.stderr)
            self.assertEqual(misc.read_bytes()[0x800:0x820], bytes.fromhex(LINUX_HEX))
            self.assertIn("reboot request_id=cross-request-01", reboot_log.read_text())

            # Next OpenWrt boot has no /run marker, so the persistent mirror is
            # removed after the Android side has already consumed the request.
            runtime_marker.unlink()
            cleaned = run_script(SYNC, sync_env)
            self.assertEqual(cleaned.returncode, 0, cleaned.stderr)
            self.assertFalse(persistent_marker.exists())


class StageExtraTests(unittest.TestCase):
    def test_stage_is_complete_idempotent_and_profile_guarded(self) -> None:
        with local_temp("nx-boot-extra-") as root:
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii", newline="\n"
            )
            first = stage_extra.stage(root)
            self.assertEqual(set(first), set(stage_extra.FILES) | set(stage_extra.LINKS))
            self.assertEqual(stage_extra.stage(root), ())
            self.assertEqual(stage_extra.check(root), ())
            for relative, (source, mode) in stage_extra.FILES.items():
                target = root / relative
                self.assertEqual(
                    target.read_bytes(),
                    source.read_bytes().replace(b"\r\n", b"\n"),
                )
                if os.name != "nt":
                    self.assertEqual(target.stat().st_mode & 0o777, mode)
            for relative, expected in stage_extra.LINKS.items():
                target = root / relative
                self.assertTrue(target.is_symlink())
                self.assertEqual(os.readlink(target).replace("\\", "/"), expected)
            (root / "usr/share/nx302j/android-return/module.prop").write_text(
                "changed\n", encoding="ascii", newline="\n"
            )
            self.assertIn(
                "usr/share/nx302j/android-return/module.prop",
                stage_extra.check(root),
            )
            (root / "etc/e5/device-profile").write_text(
                "other\n", encoding="ascii", newline="\n"
            )
            with self.assertRaises(stage_extra.StageError):
                stage_extra.stage(root)


if __name__ == "__main__":
    unittest.main()
