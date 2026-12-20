from __future__ import annotations

import contextlib
import hashlib
import io
import json
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import verify_upstream_contract as verifier


FIXTURES = {
    source: f"fixture:{index}:{source}\n".encode("utf-8")
    for index, (source, _target) in enumerate(verifier.CONTRACT)
}


class VerifyUpstreamContractTests(unittest.TestCase):
    def make_root(self) -> Path:
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        return Path(temporary.name)

    def populate(self, root: Path) -> None:
        for source, target in verifier.CONTRACT:
            path = root / target
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(FIXTURES[source])

    def run_main(self, root: Path) -> tuple[int, dict[str, object]]:
        output = io.StringIO()
        with mock.patch.object(
            verifier, "load_upstream_files", return_value=FIXTURES
        ), contextlib.redirect_stdout(output):
            code = verifier.main(
                ["--root", str(root), "--source-repo", "fixture-repository"]
            )
        return code, json.loads(output.getvalue())

    def test_contract_has_nineteen_unique_files(self) -> None:
        self.assertEqual(len(verifier.CONTRACT), 19)
        self.assertEqual(len({source for source, _ in verifier.CONTRACT}), 19)
        self.assertEqual(len({target for _, target in verifier.CONTRACT}), 19)

    def test_correct_root_passes_without_modifying_it(self) -> None:
        root = self.make_root()
        self.populate(root)
        before = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }

        code, report = self.run_main(root)

        self.assertEqual(code, 0)
        self.assertTrue(report["ok"])
        self.assertEqual(report["summary"]["matched"], 19)
        self.assertTrue(all(item["status"] == "match" for item in report["files"]))
        after = {
            path.relative_to(root).as_posix(): path.read_bytes()
            for path in root.rglob("*")
            if path.is_file()
        }
        self.assertEqual(after, before)

    def test_missing_file_fails_and_reports_missing(self) -> None:
        root = self.make_root()
        self.populate(root)
        missing_target = verifier.CONTRACT[-1][1]
        (root / missing_target).unlink()

        code, report = self.run_main(root)

        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertEqual(report["summary"]["missing"], 1)
        item = next(
            item for item in report["files"] if item["target"] == missing_target
        )
        self.assertEqual(item["status"], "missing")
        self.assertIsNone(item["actual_sha256"])

    def test_changed_file_fails_and_reports_hashes(self) -> None:
        root = self.make_root()
        self.populate(root)
        changed_source, changed_target = verifier.CONTRACT[0]
        changed = FIXTURES[changed_source] + b"changed\n"
        (root / changed_target).write_bytes(changed)

        code, report = self.run_main(root)

        self.assertEqual(code, 1)
        self.assertFalse(report["ok"])
        self.assertEqual(report["summary"]["mismatch"], 1)
        item = next(
            item for item in report["files"] if item["target"] == changed_target
        )
        self.assertEqual(item["status"], "mismatch")
        self.assertEqual(
            item["expected_sha256"],
            hashlib.sha256(FIXTURES[changed_source]).hexdigest(),
        )
        self.assertEqual(item["actual_sha256"], hashlib.sha256(changed).hexdigest())

    def test_non_regular_target_fails(self) -> None:
        root = self.make_root()
        self.populate(root)
        target = verifier.CONTRACT[0][1]
        (root / target).unlink()
        (root / target).mkdir()

        code, report = self.run_main(root)

        self.assertEqual(code, 1)
        self.assertEqual(report["summary"]["not_regular"], 1)


if __name__ == "__main__":
    unittest.main(verbosity=2)
