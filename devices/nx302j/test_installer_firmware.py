import runpy
import tempfile
import unittest
from pathlib import Path


ROOT = Path(__file__).resolve().parents[2]
FLASH = ROOT / 'openwrt/bundle/flash.py'
MAGISK = ROOT / 'openwrt/bundle/magisk-tf-install.sh'
TWO_STAGE = ROOT / 'openwrt/bundle/part-two-stage.py'
CANONICAL = 'ovt_6_56_default_firmware_huaying.img'
ALIAS = 'ovt_tcm_fw_huaying.img'


class InstallerFirmwareTests(unittest.TestCase):
    def setUp(self):
        self.flash = runpy.run_path(str(FLASH))

    def test_alias_is_copied_to_canonical_name(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory)
            (raw / ALIAS).write_bytes(b'NX302J touch firmware')

            self.assertTrue(self.flash['normalize_nx_touch_firmware'](str(raw)))
            self.assertEqual((raw / CANONICAL).read_bytes(), b'NX302J touch firmware')

    def test_canonical_file_is_preserved(self):
        with tempfile.TemporaryDirectory() as directory:
            raw = Path(directory)
            (raw / CANONICAL).write_bytes(b'canonical')
            (raw / ALIAS).write_bytes(b'alias')

            self.assertTrue(self.flash['normalize_nx_touch_firmware'](str(raw)))
            self.assertEqual((raw / CANONICAL).read_bytes(), b'canonical')

    def test_missing_firmware_returns_false(self):
        with tempfile.TemporaryDirectory() as directory:
            self.assertFalse(self.flash['normalize_nx_touch_firmware'](directory))

    def test_magisk_collector_accepts_both_android_names(self):
        script = MAGISK.read_text(encoding='utf-8')
        self.assertIn(f'/vendor/firmware/{CANONICAL}', script)
        self.assertIn(f'/vendor/firmware/{ALIAS}', script)
        self.assertIn(f'"$raw/{CANONICAL}"', script)

    def test_installer_scripts_accept_both_nx302j_dsp_images(self):
        for relative in (
            'openwrt/bundle/collect-device-files.sh',
            'openwrt/device-stage-part-update.sh',
            'openwrt/device-install-part.sh',
            'openwrt/device-install-image.sh',
        ):
            script = (ROOT / relative).read_text(encoding='utf-8')
            self.assertIn('l_agdsp_a.img', script, relative)
            self.assertIn('l_agdsp_b.img', script, relative)

    def test_installer_rewrite_accepts_nx302j_legacy_root_partition_name(self):
        two_stage = runpy.run_path(str(TWO_STAGE))
        identity = '0123456789abcdef0123456789abcdef'
        rows = two_stage['probe']({
            'package_profile': lambda: {'profile': 'nx302j'},
            'storage_script': lambda: '',
            'su_checked': lambda *args, **kwargs: (
                f'sda76 {identity} 1 2 PARTNAME=userdata\n'
                f'sda77 {identity} 3 4 PARTNAME=mu300root'
            ),
        })
        self.assertEqual(rows['e5root']['node'], 'sda77')
        writer = (ROOT / 'openwrt/bundle/part-write.sh').read_text(encoding='utf-8')
        self.assertIn('E5_PROFILE=nx302j', TWO_STAGE.read_text(encoding='utf-8'))
        self.assertIn('PARTNAME=mu300root', writer)


if __name__ == '__main__':
    unittest.main()
