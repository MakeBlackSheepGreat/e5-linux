"""Offline tests for the pinned NX302J BQ256xx/FGU recovery adapter."""
from contextlib import redirect_stderr, redirect_stdout
import hashlib
import io
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch as mock_patch


HERE = Path(__file__).resolve().parent
MODULE = runpy.run_path(str(HERE / 'charge-recovery-lts.py'))

BQ_FIXTURE = '''\
static const struct of_device_id bq256xx_of_match[] = {
\t{ .compatible = "ti,bq25601", .data = &bq256xx_chip_info_tbl[BQ25601] },
\t{ }
};

static const struct i2c_device_id bq256xx_i2c_ids[] = {
\t{ "bq25601", (kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },
\t{ }
};
'''

EFUSE_FIXTURE = '''\
static const struct of_device_id sc27xx_efuse_of_match[] = {
\t{ .compatible = "sprd,sc2731-efuse" },
\t{ }
};
'''

ADC_FIXTURE = '''\
static const struct of_device_id sc27xx_adc_of_match[] = {
\t{ .compatible = "sprd,sc2731-adc" },
\t{ }
};
'''

FGU_FIXTURE = '''\
static const char *const sc27xx_charger_supply_name[] = {
\t"sc2731_charger",
\t"sc2720_charger",
};

static const struct of_device_id sc27xx_fgu_of_match[] = {
\t{ .compatible = "sprd,sc2731-fgu" },
\t{ }
};
'''

HEALTH_FIXTURE = MODULE['_NX_HEALTH_OLD']


def fake_kernel(root):
    files = {
        MODULE['BQ']: BQ_FIXTURE,
        MODULE['EFUSE']: EFUSE_FIXTURE,
        MODULE['ADC']: ADC_FIXTURE,
        MODULE['FGU']: FGU_FIXTURE,
    }
    for relative, text in files.items():
        path = root / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding='utf-8')
    return files


def fake_git_apply(root, data):
    def update(relative, addition, replace=None):
        path = root / relative
        text = path.read_text(encoding='utf-8')
        if replace:
            text = text.replace(*replace)
        path.write_text(text + addition, encoding='utf-8', newline='')

    if b'nvmem: sc27xx-efuse' in data:
        update(
            MODULE['EFUSE'],
            'ump9620_edata\n'
            '{ .compatible = "sprd,ump9620-efuse" },\n',
        )
    elif b'iio: adc: sc27xx' in data:
        update(
            MODULE['ADC'],
            'vote_regmap\n'
            '{ .compatible = "sprd,ump9620-adc" },\n',
        )
    elif b'sc27xx_fuel_gauge: UMP9620' in data:
        update(
            MODULE['FGU'],
            'ump9620_info\n'
            '{ .compatible = "sprd,ump9620-fgu" },\n',
        )
    elif b'the vendor "ti,bq2560x_chg" node' in data:
        update(
            MODULE['BQ'],
            'bool bq2560x_chg;\n'
            'static void bq2560x_chg_detect(void) {}\n',
        )
    elif b'the status from the U30 Air' in data:
        update(
            MODULE['FGU'],
            '\t"bq256xx-charger",\t'
            "/* MU300: the U30 Air's SGM41511 (patch 0009) */\n",
        )
    elif b'notify after a successful charge switch' in data:
        update(
            MODULE['BQ'],
            '\t\tWRITE_ONCE(bq->chg_off, val->intval == '
            'POWER_SUPPLY_CHARGE_TYPE_NONE);\n'
            '\t\tpower_supply_changed(psy);\n',
        )
    else:
        raise AssertionError('unexpected patch order')


def fake_subprocess(command, **kwargs):
    fake_git_apply(Path(kwargs['cwd']), kwargs['input'])
    return subprocess.CompletedProcess(command, 0, b'', b'')


class ChargeRecoveryTests(unittest.TestCase):
    def setUp(self):
        self.temporary = tempfile.TemporaryDirectory(
            prefix='nx302j-charge-test-'
        )
        self.root = Path(self.temporary.name) / 'kernel'
        self.root.mkdir()
        self.files = fake_kernel(self.root)

    def tearDown(self):
        self.temporary.cleanup()

    def snapshot(self):
        return {
            relative: (self.root / relative).read_bytes()
            for relative in self.files
        }

    def test_manifest_is_exact_and_ordered(self):
        self.assertEqual(
            [spec.name[:4] for spec in MODULE['PATCHES']],
            ['0004', '0005', '0006', '0009', '0010', '0029'],
        )
        patch_dir = MODULE['DEFAULT_PATCH_DIR']
        for spec in MODULE['PATCHES']:
            data = (patch_dir / spec.name).read_bytes()
            self.assertEqual(
                hashlib.sha256(data).hexdigest(), spec.sha256
            )
        self.assertEqual(
            MODULE['_affected_files'](
                MODULE['_patch_bundle'](patch_dir)
            ),
            tuple(sorted(MODULE['EXPECTED_FILES'])),
        )

    def test_check_stages_every_patch_without_touching_tree(self):
        before = self.snapshot()
        with mock_patch.object(
            MODULE['subprocess'], 'run', side_effect=fake_subprocess
        ) as runner:
            result = MODULE['apply'](self.root, check_only=True)
        self.assertEqual(runner.call_count, 6)
        self.assertEqual(result['status'], 'checked')
        self.assertFalse(result['changed'])
        self.assertTrue(result['would_change'])
        self.assertEqual(self.snapshot(), before)

    def test_apply_is_complete_and_idempotent(self):
        with mock_patch.object(
            MODULE['subprocess'], 'run', side_effect=fake_subprocess
        ) as runner:
            first = MODULE['apply'](self.root)
            second = MODULE['apply'](self.root)
        self.assertEqual(runner.call_count, 6)
        self.assertEqual(first['status'], 'applied')
        self.assertEqual(second['status'], 'already-applied')
        bq = (self.root / MODULE['BQ']).read_text(encoding='utf-8')
        fgu = (self.root / MODULE['FGU']).read_text(encoding='utf-8')
        self.assertIn('"ti,bq2560x_chg"', bq)
        self.assertIn('"bq2560x_chg"', bq)
        self.assertIn('bq2560x_chg_detect', bq)
        self.assertIn('power_supply_changed(psy)', bq)
        self.assertIn('"sprd,ump9620-fgu"', fgu)
        self.assertIn('"bq256xx-charger"', fgu)

    def test_nx_limits_use_factory_cell_maxima_without_input_cap(self):
        module = MODULE
        patch = (Path(MODULE['DEFAULT_PATCH_DIR']) /
                 '0009-power-bq256xx-drive-the-U30-Air-charger.patch').read_text(encoding='utf-8')
        for value in ('1980000', '4208000'):
            self.assertIn(value, patch)
        source = (
            '#define BQ2560X_CHG_ICHG_MAX_uA\t\t1980000\n'
            '#define BQ2560X_CHG_VBATREG_MAX_uV\t4208000\n'
            '\tret = bq->chip_info->bq256xx_set_iindpm(bq, iindpm);\n'
            '\tiindpm = clamp(iindpm, BQ256XX_IINDPM_MIN_uA, BQ256XX_IINDPM_MAX_uA);\n'
            '\t\tdev_info(dev, "part %u, rev %u' + chr(92) + 'n", (part >> 3) & 0xf, part & 0x3);\n'
            '\t\tinfo->has_usb_detect = true;\n\t\tbq->chip_info = info;\n'
        )
        patched = module['_nx_limits'](source)
        self.assertIn('3000000', patched)
        self.assertIn('4400000', patched)
        self.assertNotIn('min(iindpm, 500000)', patched)
        self.assertNotIn('iindpm < 500000', patched)
        self.assertIn('iindpm = clamp(iindpm, BQ256XX_IINDPM_MIN_uA, BQ256XX_IINDPM_MAX_uA);', patched)
        self.assertIn('unexpected NX302J charger ID', patched)
        self.assertIn('info->bq256xx_def_ichg = 3000000;', patched)
        self.assertIn('info->bq256xx_def_vbatreg = 4400000;', patched)

    def test_nx_health_reads_charge_fault_register_and_is_idempotent(self):
        patched = MODULE['_nx_health'](HEALTH_FIXTURE)
        self.assertEqual(MODULE['_nx_health'](patched), patched)
        self.assertIn('} else if (state.chrg_fault) {', patched)
        self.assertNotIn('switch (state.chrg_stat)', patched)
        self.assertIn('switch (state.chrg_fault)', patched)
        self.assertIn('case BQ256XX_CHRG_FAULT_INPUT:', patched)
        self.assertIn('case BQ256XX_CHRG_FAULT_THERM:', patched)
        self.assertIn('case BQ256XX_CHRG_FAULT_CST_EXPIRE:', patched)
        # The NTC table stays in its own else branch so its default cannot
        # erase a charging safety fault.
        self.assertIn('} else {\n\t\t\tswitch (state.ntc_fault)', patched)
        self.assertEqual(patched.count('POWER_SUPPLY_HEALTH_GOOD'), 1)
        self.assertEqual(patched.count('POWER_SUPPLY_HEALTH_UNSPEC_FAILURE'), 1)
        # The watchdog and battery over-voltage checks stay first.
        self.assertLess(patched.index('state.wdt_fault'),
                        patched.index('state.chrg_fault'))
        self.assertLess(patched.index('state.bat_fault'),
                        patched.index('state.chrg_fault'))

    def test_nx_health_rejects_missing_or_duplicated_block(self):
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'unexpected NX302J charger health block'
        ):
            MODULE['_nx_health']('static int unrelated;\n')
        doubled = HEALTH_FIXTURE + HEALTH_FIXTURE
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'unexpected NX302J charger health block'
        ):
            MODULE['_nx_health'](doubled)
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'both old and new forms'
        ):
            MODULE['_nx_health'](MODULE['_NX_HEALTH_NEW'] + HEALTH_FIXTURE)

    def test_nx_policy_applies_health_fix_after_limits(self):
        source = (
            HEALTH_FIXTURE
            + '#define BQ2560X_CHG_ICHG_MAX_uA\t\t1980000\n'
            + '#define BQ2560X_CHG_VBATREG_MAX_uV\t4208000\n'
            + '\tret = bq->chip_info->bq256xx_set_iindpm(bq, iindpm);\n'
            + '\tiindpm = clamp(iindpm, BQ256XX_IINDPM_MIN_uA, BQ256XX_IINDPM_MAX_uA);\n'
            + '\t\tdev_info(dev, "part %u, rev %u' + chr(92) + 'n", (part >> 3) & 0xf, part & 0x3);\n'
            + '\t\tinfo->has_usb_detect = true;\n\t\tbq->chip_info = info;\n'
        )
        patched = MODULE['_nx_policy'](source)
        self.assertEqual(MODULE['_nx_policy'](patched), patched)
        self.assertIn('3000000', patched)
        self.assertIn('4400000', patched)
        self.assertIn('} else if (state.chrg_fault) {', patched)

    def test_real_git_apply_runs_offline_on_a_staged_file(self):
        if shutil.which('git') is None:
            self.skipTest('git is unavailable')
        staging = Path(self.temporary.name) / 'staging'
        staging.mkdir()
        target = staging / 'sample.txt'
        target.write_text('old\n', encoding='utf-8', newline='')
        patch = (
            b'--- a/sample.txt\n'
            b'+++ b/sample.txt\n'
            b'@@ -1 +1 @@\n'
            b'-old\n'
            b'+new\n'
        )
        MODULE['_git_apply'](staging, patch)
        self.assertEqual(target.read_text(encoding='utf-8'), 'new\n')

    def test_named_i2c_table_style_is_supported(self):
        source = BQ_FIXTURE.replace(
            '\t{ "bq25601", '
            '(kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n',
            '\t{ .name = "bq25601", '
            '.driver_data = (kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n',
        )
        matched, added = MODULE['match_charger_tables'](source)
        self.assertTrue(added)
        self.assertIn(MODULE['I2C_NAMED_ENTRY'], matched)

    def test_patch_failure_leaves_tree_unchanged(self):
        before = self.snapshot()
        calls = 0

        def fail_fifth(command, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 5:
                raise MODULE['RecoveryError']('injected patch failure')
            return fake_subprocess(command, **kwargs)

        with mock_patch.object(
            MODULE['subprocess'], 'run', side_effect=fail_fifth
        ):
            with self.assertRaisesRegex(
                MODULE['RecoveryError'], 'injected patch failure'
            ):
                MODULE['apply'](self.root)
        self.assertEqual(self.snapshot(), before)

    def test_commit_failure_restores_every_source(self):
        root = self.root.resolve()
        affected = tuple(sorted(self.files))
        snapshot = self.snapshot()
        staged = {
            relative: data + b'changed\n'
            for relative, data in snapshot.items()
        }
        original = Path.write_bytes
        failed = False

        def fail_second(path, data):
            nonlocal failed
            if path == root / MODULE['ADC'] and not failed:
                failed = True
                raise OSError('injected commit failure')
            return original(path, data)

        with mock_patch.object(Path, 'write_bytes', new=fail_second):
            with self.assertRaisesRegex(OSError, 'injected commit failure'):
                MODULE['_commit'](root, affected, snapshot, staged)
        self.assertEqual(self.snapshot(), snapshot)

    def test_mixed_partial_tree_is_rejected(self):
        path = self.root / MODULE['FGU']
        path.write_text(
            path.read_text(encoding='utf-8')
            + 'ump9620_info\n"sprd,ump9620-fgu"\n',
            encoding='utf-8',
        )
        before = self.snapshot()
        with mock_patch.object(MODULE['subprocess'], 'run') as runner:
            with self.assertRaisesRegex(
                MODULE['RecoveryError'], 'mixed partial recovery'
            ):
                MODULE['apply'](self.root)
        runner.assert_not_called()
        self.assertEqual(self.snapshot(), before)

    def test_completed_patches_without_matching_are_not_reported_ready(self):
        for spec in MODULE['PATCHES']:
            relative = {
                '0004': MODULE['EFUSE'],
                '0005': MODULE['ADC'],
                '0006': MODULE['FGU'],
                '0009': MODULE['BQ'],
                '0010': MODULE['FGU'],
                '0029': MODULE['BQ'],
            }[spec.name[:4]]
            path = self.root / relative
            path.write_text(
                path.read_text(encoding='utf-8')
                + '\n'.join(spec.markers)
                + '\n',
                encoding='utf-8',
                newline='',
            )
        before = self.snapshot()
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'matching is incomplete'
        ):
            MODULE['apply'](self.root)
        self.assertEqual(self.snapshot(), before)

    def test_matching_is_atomic(self):
        source = BQ_FIXTURE.replace(
            '\t{ .compatible = "ti,bq25601", '
            '.data = &bq256xx_chip_info_tbl[BQ25601] },',
            '\t{ .compatible = "ti,bq25601", '
            '.data = &bq256xx_chip_info_tbl[BQ25601] },\n'
            '\t{ .compatible = "ti,bq2560x_chg", '
            '.data = &bq256xx_chip_info_tbl[BQ25601] },',
        )
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'only partially present'
        ):
            MODULE['match_charger_tables'](source)

    def test_duplicate_matching_anchor_is_rejected(self):
        source = BQ_FIXTURE.replace(
            '\t{ }\n};',
            '\t{ .compatible = "ti,bq25601", '
            '.data = &bq256xx_chip_info_tbl[BQ25601] },\n\t{ }\n};',
            1,
        )
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'missing or ambiguous'
        ):
            MODULE['match_charger_tables'](source)

    def test_patch_hash_mismatch_is_rejected(self):
        patch_dir = Path(self.temporary.name) / 'patches'
        patch_dir.mkdir()
        for spec in MODULE['PATCHES']:
            (patch_dir / spec.name).write_bytes(
                (MODULE['DEFAULT_PATCH_DIR'] / spec.name).read_bytes()
            )
        target = patch_dir / MODULE['PATCHES'][0].name
        target.write_bytes(target.read_bytes() + b'\n')
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'integrity mismatch'
        ):
            MODULE['apply'](
                self.root, patch_dir=patch_dir, check_only=True
            )

    def test_repository_and_invalid_boolean_are_rejected(self):
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'source repository'
        ):
            MODULE['apply'](MODULE['REPOSITORY'], check_only=True)
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'must be a boolean'
        ):
            MODULE['apply'](self.root, check_only='yes')

    def test_symlinked_source_is_rejected(self):
        target = self.root / MODULE['BQ']
        outside = Path(self.temporary.name) / 'outside.c'
        outside.write_bytes(target.read_bytes())
        target.unlink()
        try:
            target.symlink_to(outside)
        except OSError as error:
            self.skipTest(f'symlinks unavailable: {error}')
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'escapes the kernel tree'
        ):
            MODULE['apply'](self.root, check_only=True)

    def test_overlapping_patch_directory_is_rejected(self):
        with self.assertRaisesRegex(
            MODULE['RecoveryError'], 'outside the patch directory'
        ):
            MODULE['apply'](
                self.root,
                patch_dir=self.root.parent,
                check_only=True,
            )

    def test_cli_requires_explicit_mode_and_rejects_unsafe_options(self):
        for argv in (
            [str(self.root)],
            [str(self.root), '--check', '--apply'],
            [str(self.root), '--check', '--device'],
            [str(self.root), '--apply', '--force'],
        ):
            output = io.StringIO()
            with redirect_stdout(output), redirect_stderr(output), \
                    self.assertRaises(SystemExit):
                MODULE['main'](argv)


if __name__ == '__main__':
    unittest.main()
