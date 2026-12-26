#!/usr/bin/env python3
"""Offline checks for the NX302J inherited-PWM0 screen gate."""

from pathlib import Path
import os
import runpy
import tempfile
import unittest


HERE = Path(__file__).resolve().parent


class PwmGateStage(unittest.TestCase):
    def test_wraps_preserved_upstream_without_modifying_common_policy(self):
        stage = runpy.run_path(str(HERE / 'stage.py'))
        common = (
            HERE.parents[1] / 'devices/common/infoscreen/output-power.uc'
        ).read_bytes()
        self.assertNotIn(b'nx302j', common.lower())
        with tempfile.TemporaryDirectory(prefix='nx302j-pwm-stage-') as temporary:
            root = Path(temporary)
            (root / 'etc/e5').mkdir(parents=True)
            (root / 'etc/e5/device-profile').write_text('nx302j\n')
            target = root / 'usr/libexec/e5-infoscreen/output-power'
            target.parent.mkdir(parents=True)
            target.write_bytes(common)

            report = stage['stage_pwm_gate'](root)
            first = target.read_bytes()
            upstream = target.with_name('output-power.upstream')

            self.assertEqual(report['module'], '/lib/modules/<release>/nx302j_bl.ko')
            self.assertEqual(upstream.read_bytes(), common)
            self.assertIn(stage['OUTPUT_POWER_MARKER'], first)
            self.assertLess(first.index(b'"$gate" off'), first.index(b'exec "$upstream"'))
            self.assertLess(first.index(b'"$upstream" "$@"'), first.index(b'"$gate" on'))
            link = root / 'etc/rc.d/S93nx-pwm-gate'
            self.assertTrue(link.is_symlink())
            self.assertEqual(os.readlink(link), '../init.d/nx-pwm-gate')

            stage['stage_pwm_gate'](root)
            self.assertEqual(target.read_bytes(), first)
            self.assertEqual(upstream.read_bytes(), common)

            # A subsequent shared-screen staging pass may restore the common
            # output policy before this board wrapper runs again.
            target.write_bytes(common)
            stage['stage_pwm_gate'](root)
            self.assertEqual(target.read_bytes(), first)
            self.assertEqual(upstream.read_bytes(), common)

    def test_rejects_foreign_output_policy(self):
        stage = runpy.run_path(str(HERE / 'stage.py'))
        with tempfile.TemporaryDirectory(prefix='nx302j-pwm-foreign-') as temporary:
            root = Path(temporary)
            target = root / 'usr/libexec/e5-infoscreen/output-power'
            target.parent.mkdir(parents=True)
            target.write_text('#!/bin/sh\n')
            target.with_name('output-power.upstream').write_text('foreign\n')
            with self.assertRaisesRegex(ValueError, 'Unexpected existing PWM'):
                stage['stage_pwm_gate'](root)

    def test_service_guards_driver_vermagic_and_module_path(self):
        service = (HERE / 'overlay/etc/init.d/nx-pwm-gate').read_text()
        helper = (HERE / 'overlay/usr/libexec/nx302j/pwm-gate').read_text()
        self.assertIn('/lib/modules/"$(uname -r)"/nx302j_bl.ko', service)
        self.assertIn('pwm-sprd/64030000.pwm', service)
        self.assertIn('vermagic', service)
        self.assertIn('vermagic=${vermagic%% *}', service)
        self.assertIn('nx302j-bl', service)
        self.assertIn('"$(cat "$enabled" 2>/dev/null)" = enabled', helper)

    def test_kernel_builder_compiles_the_matching_board_module(self):
        source = (HERE / 'build-kernel.py').read_text()
        self.assertIn("BOARD_MODULE = 'nx302j_bl.ko'", source)
        self.assertIn("module_source = build / 'nx302j-bl-source'", source)
        self.assertIn("f'M={module_source}'", source)
        self.assertIn('board module vermagic differs from kernel', source)
        self.assertIn("names.add(BOARD_MODULE)", source)


if __name__ == '__main__':
    unittest.main()
