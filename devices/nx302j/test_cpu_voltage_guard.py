"""Offline checks for the NX302J CPU voltage fail-closed board guard."""

from __future__ import annotations

from pathlib import Path
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
STAGE = runpy.run_path(str(HERE / 'stage.py'))
UPSTREAM = (
    HERE.parents[1]
    / 'openwrt'
    / 'luci-app-t551m'
    / 'root'
    / 'usr'
    / 'libexec'
    / 'unisoc-modem'
    / 'cpu-control'
)
RELATIVE = 'usr/libexec/unisoc-modem/cpu-control'


def write(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)


class CpuVoltageGuardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        write(self.root / 'etc/e5/device-profile', b'nx302j\n')
        self.target = self.root.joinpath(*RELATIVE.split('/'))
        write(self.target, UPSTREAM.read_bytes().replace(b'\r\n', b'\n'))

    def test_guard_is_inserted_before_capability_probe_and_is_idempotent(self) -> None:
        original = self.target.read_bytes()
        self.assertEqual(
            STAGE['stage_cpu_voltage_guard'](self.root),
            (RELATIVE,),
        )
        patched = self.target.read_bytes()
        self.assertNotEqual(patched, original)
        self.assertEqual(patched.count(STAGE['CPU_VOLTAGE_GUARD_MARKER']), 1)
        self.assertLess(
            patched.index(STAGE['CPU_VOLTAGE_GUARD_MARKER']),
            patched.index(STAGE['CPU_VOLTAGE_GUARD_ANCHOR']),
        )
        self.assertIn(b"read(self.root / 'etc/e5/device-profile') == 'nx302j'", patched)
        self.assertIn(b'10e247da35258d8378ce3690ebcc9517e5d185965e93fb170a67b9275e125166', patched)
        self.assertIn(b"slots != {'sml_a': verified, 'sml_b': verified}", patched)
        self.assertNotIn(b'NX302J CPU voltage offsets are disabled', patched)
        compile(patched, RELATIVE, 'exec')
        self.assertEqual(STAGE['stage_cpu_voltage_guard'](self.root), ())
        self.assertEqual(self.target.read_bytes(), patched)

    def test_legacy_fail_closed_guard_is_migrated(self) -> None:
        upstream = UPSTREAM.read_bytes().replace(b'\r\n', b'\n')
        legacy = upstream.replace(
            STAGE['CPU_VOLTAGE_GUARD_ANCHOR'],
            STAGE['CPU_VOLTAGE_GUARD_LEGACY'] + STAGE['CPU_VOLTAGE_GUARD_ANCHOR'],
            1,
        )
        write(self.target, legacy)
        self.assertEqual(
            STAGE['stage_cpu_voltage_guard'](self.root),
            (RELATIVE,),
        )
        patched = self.target.read_bytes()
        self.assertNotIn(STAGE['CPU_VOLTAGE_GUARD_LEGACY'], patched)
        self.assertEqual(patched.count(STAGE['CPU_VOLTAGE_GUARD_MARKER']), 1)
        compile(patched, RELATIVE, 'exec')

    def test_partial_legacy_guard_is_rejected(self) -> None:
        data = UPSTREAM.read_bytes().replace(b'\r\n', b'\n')
        data = data.replace(
            STAGE['CPU_VOLTAGE_GUARD_ANCHOR'],
            b"        # NX302J CPU voltage offsets are disabled\n"
            + STAGE['CPU_VOLTAGE_GUARD_ANCHOR'],
            1,
        )
        write(self.target, data)
        with self.assertRaisesRegex(ValueError, 'Partial legacy'):
            STAGE['stage_cpu_voltage_guard'](self.root)

    def test_unexpected_upstream_layout_is_rejected(self) -> None:
        write(self.target, b'def voltage_supported(self):\n    return True\n')
        with self.assertRaisesRegex(
            ValueError, 'Unexpected upstream CPU voltage capability anchor'
        ):
            STAGE['stage_cpu_voltage_guard'](self.root)

    def test_missing_backend_is_rejected(self) -> None:
        self.target.unlink()
        with self.assertRaisesRegex(
            ValueError, 'Missing upstream CPU control backend'
        ):
            STAGE['stage_cpu_voltage_guard'](self.root)


if __name__ == '__main__':
    unittest.main()
