"""Integration coverage for staging the NX302J charger boot gate."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
import runpy
import tempfile
import unittest


STAGE_PATH = Path(__file__).resolve().parent / "stage.py"
CANDIDATE = Path(__file__).resolve().parent / "charge-boot-gate" / "candidate"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest()


class ChargeGateStageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.temporary = tempfile.TemporaryDirectory(prefix="nx-charge-stage-")
        self.addCleanup(self.temporary.cleanup)
        self.root = Path(self.temporary.name)
        (self.root / "etc/e5").mkdir(parents=True)
        (self.root / "etc/e5/device-profile").write_text(
            "nx302j\n", encoding="utf-8"
        )
        (self.root / "etc/config").mkdir(parents=True)
        (self.root / "etc/config/e5-charge").write_text(
            "config charge 'main'\n"
            "\toption power_on '0'\n"
            "\toption enabled '0'\n"
            "\toption stop '80'\n"
            "\toption start '70'\n"
            "\toption full_once '0'\n",
            encoding="utf-8",
        )
        self.stage = runpy.run_path(str(STAGE_PATH))

    def test_installs_gate_and_activates_fresh_uci_once(self) -> None:
        report = self.stage["stage_charge_boot_gate"](self.root)
        manifest = json.loads(
            (CANDIDATE / "manifest.json").read_text(encoding="utf-8")
        )
        self.assertEqual(set(report["files"]), {
            item["path"] for item in manifest["files"]
        })
        for item in manifest["files"]:
            path = self.root / item["path"]
            if item["type"] == "symlink":
                self.assertTrue(path.is_symlink())
                self.assertEqual(path.readlink().as_posix(), item["target"])
            else:
                self.assertTrue(path.is_file())
                self.assertEqual(sha256(path), item["sha256"])
        uci = (self.root / "etc/config/e5-charge").read_text(encoding="utf-8")
        self.assertIn("\toption nx_gate '1'\n", uci)
        self.assertIn("\toption power_on '0'\n", uci)
        self.assertEqual(
            self.stage["stage_charge_boot_gate"](self.root)["changed"], ()
        )

    def test_preserves_existing_explicit_gate_value(self) -> None:
        config = self.root / "etc/config/e5-charge"
        config.write_text(
            config.read_text(encoding="utf-8") + "\toption nx_gate '0'\n",
            encoding="utf-8",
        )
        self.stage["stage_charge_boot_gate"](self.root)
        self.assertIn("\toption nx_gate '0'\n", config.read_text(encoding="utf-8"))

    def test_refuses_foreign_profile_without_writes(self) -> None:
        (self.root / "etc/e5/device-profile").write_text(
            "changxing60\n", encoding="utf-8"
        )
        before = {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        with self.assertRaisesRegex(ValueError, "profile"):
            self.stage["stage_charge_boot_gate"](self.root)
        after = {
            path.relative_to(self.root).as_posix(): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(after, before)


if __name__ == "__main__":
    unittest.main()
