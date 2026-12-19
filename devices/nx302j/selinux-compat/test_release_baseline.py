"""Offline tests for the Changxing60 SELinux release-base findings."""
from pathlib import Path
import runpy
import unittest


HERE = Path(__file__).resolve().parent
AUDIT = runpy.run_path(str(HERE / "audit-baseline.py"))


class ReleaseBaseline(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.result = AUDIT["audit"]()

    def test_changxing60_has_no_releasable_selinux_baseline(self):
        self.assertEqual(self.result["verdict"], "no-upstream-baseline")
        self.assertFalse(
            self.result["selinux_is_changxing60_release_feature"]
        )
        self.assertEqual(
            self.result["changxing60"]["enabled_selinux_keys"],
            [],
        )
        self.assertFalse(
            self.result["changxing60"][
                "kernel_or_rootfs_implementation_found"
            ]
        )

    def test_openwrt_base_manifest_is_pinned_and_has_no_selinux_packages(self):
        rootfs = self.result["openwrt_base_rootfs"]
        self.assertEqual(
            rootfs["manifest_sha256"],
            rootfs["expected_sha256"],
        )
        self.assertEqual(
            rootfs["archive_expected_sha256"],
            "493336e176fdc1d6a377763e87a58c5854c24f51e83e586b209783e4bb648d42",
        )
        self.assertGreater(rootfs["package_count"], 100)
        self.assertEqual(rootfs["selinux_packages"], [])

    def test_generic_boot_default_does_not_become_release_policy(self):
        boot = self.result["release_boot"]
        self.assertTrue(boot["generic_builder_default_mentions_selinux"])
        self.assertTrue(boot["release_builder_passes_explicit_cmdline"])
        self.assertTrue(boot["release_builder_asserts_e5_part_v_2"])
        self.assertFalse(boot["release_builder_mentions_selinux"])

    def test_nx302j_gap_is_not_ui_only(self):
        missing = self.result["nx302j_missing"]
        self.assertFalse(self.result["nx302j_is_ui_only"])
        self.assertTrue(missing["kernel_configuration"])
        self.assertTrue(missing["userspace"])
        self.assertTrue(missing["policy_and_boot_hooks"])

    def test_nx302j_candidates_match_local_evidence_when_present(self):
        candidate13 = self.result["nx302j_candidates"]["candidate13"]
        candidate14 = self.result["nx302j_candidates"]["candidate14"]
        if not candidate13["present"] or not candidate14["present"]:
            self.skipTest("compiled candidate configs are unavailable")
        self.assertEqual(candidate13["sha256"], candidate14["sha256"])
        self.assertEqual(candidate13["enabled_selinux_keys"], [])
        self.assertEqual(candidate14["enabled_selinux_keys"], [])


if __name__ == "__main__":
    unittest.main()
