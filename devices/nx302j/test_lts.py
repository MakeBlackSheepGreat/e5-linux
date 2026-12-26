import json
import runpy
import unittest
from pathlib import Path
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
LTS = runpy.run_path(str(HERE/'prepare-lts.py'))


class TestLTS(unittest.TestCase):
    def test_verified_trial_is_separate_from_release(self):
        board = json.loads((HERE/'profile.json').read_text('utf-8'))
        self.assertEqual(board['kernel_source_commit'], LTS['REV'])
        self.assertEqual(board['verified_kernel_release'], board['kernel_release'])
        self.assertTrue(board['target_kernel_boot_verified'])
        self.assertRegex(board['trial']['boot_head48_sha256'], r'^[0-9a-f]{64}$')
        self.assertTrue(board['trial']['timed_reboot_verified'])
        self.assertFalse(board['release_ready'])
        self.assertIn('CONFIG_LOCALVERSION="' + board['kernel_release'].removeprefix('6.18.54') + '"',
                      (HERE/'kernel.config').read_text(encoding='utf-8').splitlines())

    def test_touch_inputs_and_order(self):
        sources = dict(runpy.run_path(str(HERE/'touch-lts.py'))['sources']())
        self.assertIn('firmware_config/rose/omnivision_config.h', sources.values())
        self.assertIn('omnivision_tcm_spi.c', sources.values())
        self.assertNotIn('omnivision_tcm_i2c.c', sources.values())
        order = (HERE/'module-order-lts.txt').read_text().split()
        self.assertLess(order.index('spi-sprd.ko'), order.index('nx302j_ovt.ko'))
        with patch('subprocess.check_output', side_effect=[LTS['REV'], '']), self.assertRaisesRegex(ValueError, 'vendor-kernel'):
            LTS['prepare'](HERE)

    def test_baseline_and_overrides(self):
        with self.assertRaises(ValueError):
            LTS['platform_config']('CONFIG_SPRD_UMS9620_CLK=y')
        base = (HERE/'kernel.config').read_text(encoding='utf-8')
        config = runpy.run_path(str(HERE.parent/'yuanhang41s/build-kernel.py'))['config']
        merged = config(LTS['platform_config'](base), HERE).splitlines()
        for key in ['CONFIG_DRM_PANFROST=m', 'CONFIG_UNISOC_WCN_BT=m',
                    'CONFIG_UNISOC_WLAN_COMBO=m', 'CONFIG_UNISOC_SIPC_SETH=m',
                    'CONFIG_SND_SOC_UNISOC_CARD=m', 'CONFIG_INPUT_SC27XX_VIBRA=m',
                    'CONFIG_BT_HIDP=y', 'CONFIG_UHID=y', 'CONFIG_INPUT_UINPUT=y',
                    'CONFIG_SUSPEND=y', 'CONFIG_CHARGER_BQ256XX=y',
                    'CONFIG_FUEL_GAUGE_UMP96XX=y',
                    'CONFIG_MFD_SC27XX_PMIC=y', 'CONFIG_REGULATOR=y',
                    'CONFIG_REGULATOR_UMP9620=y',
                    'CONFIG_UMP9620_PMIC_WATCHDOG=y', 'CONFIG_TRUSTY=y',
                    'CONFIG_BOOT_CONFIG=y', 'CONFIG_BOOT_CONFIG_FORCE=y',
                    'CONFIG_PM_WAKELOCKS=y', 'CONFIG_PM_WAKELOCKS_LIMIT=0']:
            self.assertEqual(merged.count(key), 1)
        self.assertFalse(any(line.startswith('CONFIG_CMDLINE=') for line in merged))
        self.assertNotIn('CONFIG_REGULATOR_UMP9621=y',
                      LTS['platform_config'](base).splitlines())
        self.assertIn('# CONFIG_REGULATOR_UMP9621 is not set',
                      LTS['platform_config'](base).splitlines())
        self.assertIn('# CONFIG_FUEL_GAUGE_SC27XX is not set',
                      LTS['platform_config'](base).splitlines())

    def test_clean_tree_required(self):
        for result in [['wrong'], [LTS['REV'], ' M Makefile']]:
            with patch('subprocess.check_output', side_effect=result), self.assertRaises(ValueError):
                LTS['prepare'](HERE)

    def test_missing_cmdline_or_board_stops_build(self):
        with self.assertRaisesRegex(ValueError, 'fw_devlink=permissive'):
            LTS['validate']('')
        with self.assertRaisesRegex(ValueError, 'CONFIG_SCSI_UFS_SPRD_QOGIRN6PRO'):
            LTS['validate']('CONFIG_SCSI_UFS_SPRD_QOGIRN6PRO=m')
        base = (HERE / 'kernel.config').read_text(encoding='utf-8')
        with self.assertRaisesRegex(ValueError, 'CONFIG_REGULATOR_UMP9621'):
            LTS['validate'](LTS['platform_config'](base).replace(
                '# CONFIG_REGULATOR_UMP9621 is not set', 'CONFIG_REGULATOR_UMP9621=y'))

