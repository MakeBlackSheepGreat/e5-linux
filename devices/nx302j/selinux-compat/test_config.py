"""Offline tests for the NX302J SELinux capability overlay."""
from pathlib import Path
from contextlib import redirect_stderr, redirect_stdout
import io
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
API = runpy.run_path(str(HERE / "apply-config.py"))
BASELINE = (HERE / "fixtures/nx302j-candidate13-security-excerpt.config").read_text(
    encoding="utf-8"
)


class ApplyConfig(unittest.TestCase):
    def test_enables_selinux_mechanism_and_keeps_permissive_boot_policy(self):
        output = API["apply_config"](BASELINE)
        self.assertIn("CONFIG_AUDIT=y", output)
        self.assertIn("CONFIG_AUDITSYSCALL=y", output)
        self.assertIn("CONFIG_SECURITY=y", output)
        self.assertIn("CONFIG_SECURITYFS=y", output)
        self.assertIn("CONFIG_SECURITY_NETWORK=y", output)
        self.assertIn("CONFIG_NETWORK_SECMARK=y", output)
        self.assertIn("CONFIG_SECURITY_SELINUX=y", output)
        self.assertIn("CONFIG_SECURITY_SELINUX_BOOTPARAM=y", output)
        self.assertIn("CONFIG_SECURITY_SELINUX_DEVELOP=y", output)
        self.assertIn("CONFIG_SECURITY_SELINUX_AVC_STATS=y", output)
        self.assertIn("CONFIG_DEFAULT_SECURITY_SELINUX=y", output)
        self.assertNotIn("CONFIG_DEFAULT_SECURITY_DAC=y", output)
        self.assertIn(
            'CONFIG_LSM="landlock,lockdown,yama,loadpin,safesetid,selinux,ipe,bpf"',
            output,
        )
        self.assertEqual(
            output.count('CONFIG_LSM="landlock,lockdown,yama,loadpin,safesetid,selinux,ipe,bpf"'),
            1,
        )

    def test_preserves_nx302j_identity_and_boot_stabilizers(self):
        output = API["apply_config"](BASELINE)
        self.assertIn('CONFIG_LOCALVERSION="-nx302j-lts3"', output)
        self.assertIn("CONFIG_TRUSTY=y", output)
        self.assertIn("CONFIG_SECCOMP=y", output)
        self.assertIn("CONFIG_SECCOMP_FILTER=y", output)
        self.assertIn("CONFIG_IKCONFIG_PROC=y", output)
        original = next(
            line for line in BASELINE.splitlines() if line.startswith("CONFIG_CMDLINE=")
        )
        self.assertIn(original, output.splitlines())
        self.assertIn("CONFIG_CMDLINE_FORCE=y", output)
        self.assertNotIn("enforcing=1", output)

    def test_idempotent(self):
        first = API["apply_config"](BASELINE)
        second = API["apply_config"](first)
        self.assertEqual(first, second)
        self.assertEqual(
            first.count("CONFIG_SECURITY_SELINUX=y"),
            1,
        )

    def test_preserves_existing_stackable_lsm_order(self):
        baseline = BASELINE.replace(
            'CONFIG_LSM="landlock,lockdown,yama,loadpin,safesetid,ipe,bpf"',
            'CONFIG_LSM="landlock,integrity,lockdown,ipe,bpf"',
        )
        output = API["apply_config"](baseline)
        self.assertIn(
            'CONFIG_LSM="landlock,integrity,lockdown,selinux,ipe,bpf"',
            output,
        )

    def test_rejects_missing_kconfig_dependencies(self):
        replacements = {
            "CONFIG_SYSFS=y": "# CONFIG_SYSFS is not set",
            "CONFIG_MULTIUSER=y": "# CONFIG_MULTIUSER is not set",
            "CONFIG_NET=y": "# CONFIG_NET is not set",
            "CONFIG_INET=y": "# CONFIG_INET is not set",
            "CONFIG_SECCOMP=y": "# CONFIG_SECCOMP is not set",
            "CONFIG_SECCOMP_FILTER=y": "# CONFIG_SECCOMP_FILTER is not set",
            "CONFIG_CMDLINE_FORCE=y": "# CONFIG_CMDLINE_FORCE is not set",
        }
        for old, new in replacements.items():
            with self.subTest(old=old):
                with self.assertRaises(ValueError):
                    API["apply_config"](BASELINE.replace(old, new))

    def test_rejects_enforcing_and_unsafe_android_boot_arguments(self):
        original = next(
            line for line in BASELINE.splitlines() if line.startswith("CONFIG_CMDLINE=")
        )
        for extra in (" enforcing=1", " androidboot.selinux=enforcing", " enforcing"):
            with self.subTest(extra=extra):
                changed = original[:-1] + extra + '"'
                with self.assertRaisesRegex(ValueError, "forbidden|unsafe"):
                    API["apply_config"](BASELINE.replace(original, changed))

    def test_rejects_second_exclusive_major_lsm(self):
        changed = BASELINE.replace(
            "# CONFIG_SECURITY_SMACK is not set", "CONFIG_SECURITY_SMACK=y"
        )
        with self.assertRaisesRegex(ValueError, "second exclusive major LSM"):
            API["apply_config"](changed)

    def test_rejects_duplicate_entries(self):
        with self.assertRaisesRegex(ValueError, "duplicate"):
            API["apply_config"](BASELINE + "\nCONFIG_SECURITY=y\n")

    def test_verify_rejects_complete_or_post_build_regressions(self):
        applied = API["apply_config"](BASELINE)
        summary = API["validate_config"](applied)
        self.assertEqual(summary["default_mode_without_enforcing_arg"], "permissive")
        self.assertEqual(summary["enforcing_boot_argument"], "absent")
        broken = applied.replace("CONFIG_SECURITY_SELINUX_DEVELOP=y", "")
        with self.assertRaisesRegex(ValueError, "SECURITY_SELINUX_DEVELOP"):
            API["validate_config"](broken)

    def test_verify_accepts_olddefconfig_choice_normalization(self):
        applied = API["apply_config"](BASELINE)
        post_olddefconfig = applied.replace(
            "# CONFIG_DEFAULT_SECURITY_DAC is not set\n", ""
        )
        self.assertNotIn("CONFIG_DEFAULT_SECURITY_DAC", post_olddefconfig)
        summary = API["validate_config"](post_olddefconfig)
        self.assertEqual(summary["selinux"], "built-in")
        with self.assertRaisesRegex(ValueError, "another legacy default LSM"):
            API["validate_config"](
                post_olddefconfig.replace(
                    "CONFIG_DEFAULT_SECURITY_SELINUX=y",
                    "CONFIG_DEFAULT_SECURITY_SMACK=y\n"
                    "CONFIG_DEFAULT_SECURITY_SELINUX=y",
                )
            )

    def test_cli_refuses_in_place_edit(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "baseline.config"
            source.write_text(BASELINE, encoding="utf-8")
            before = source.read_bytes()
            with redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                API["main"](["--input", str(source), "--output", str(source)])
            self.assertEqual(source.read_bytes(), before)

    def test_cli_writes_separate_file_and_verifies_it(self):
        with tempfile.TemporaryDirectory() as folder:
            source = Path(folder) / "baseline.config"
            target = Path(folder) / "candidate-selinux.config"
            source.write_text(BASELINE, encoding="utf-8")
            before = source.read_bytes()
            with redirect_stdout(io.StringIO()):
                self.assertEqual(
                    API["main"](["--input", str(source), "--output", str(target)]),
                    0,
                )
            self.assertEqual(source.read_bytes(), before)
            with redirect_stdout(io.StringIO()):
                self.assertEqual(API["main"](["--verify", str(target)]), 0)
            self.assertTrue(target.read_text(encoding="utf-8").endswith("\n"))

    def test_nx302j_build_config_merge_preserves_applied_overlay(self):
        applied = API["apply_config"](BASELINE)
        prepare = runpy.run_path(str(HERE.parent / "prepare-lts.py"))
        builder = runpy.run_path(
            str(HERE.parents[1] / "yuanhang41s" / "build-kernel.py")
        )
        platform = prepare["platform_config"](applied)
        merged = builder["config"](platform, HERE.parent)
        summary = API["validate_config"](merged)
        self.assertEqual(summary["selinux"], "built-in")
        self.assertIn(
            'CONFIG_LSM="landlock,lockdown,yama,loadpin,safesetid,selinux,ipe,bpf"',
            merged,
        )
        self.assertIn('CONFIG_LOCALVERSION="-nx302j-lts3"', merged)


if __name__ == "__main__":
    unittest.main()
