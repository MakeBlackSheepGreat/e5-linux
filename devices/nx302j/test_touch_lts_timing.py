import runpy
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
TOUCH = runpy.run_path(str(HERE / 'touch-lts.py'))


SOURCE = '''\
/* vendor fixture */
#include "omnivision_tcm_zeroflash.h"

case TYPE_ROMBOOT:
    zeroflash_do_romboot_firmware_download();
    break;
case REPORT_HDL_ROMBOOT:
    zeroflash_do_romboot_firmware_download();
    break;
'''


class TestTouchLTSTiming(unittest.TestCase):
    def test_romboot_work_waits_for_userspace_and_is_idempotent(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            path = tree / 'omnivision_tcm_zeroflash.c'
            path.write_text(SOURCE)

            TOUCH['defer_romboot_firmware'](tree)
            once = path.read_text()
            TOUCH['defer_romboot_firmware'](tree)

            self.assertEqual(path.read_text(), once)
            self.assertEqual(once.count('#include <linux/delay.h>'), 1)
            self.assertEqual(once.count('msleep(NX302J_ROMBOOT_FIRMWARE_DELAY_MS - now);'), 1)
            self.assertIn('#define NX302J_ROMBOOT_FIRMWARE_DELAY_MS 20000', once)
            self.assertLess(once.index('msleep(NX302J_ROMBOOT_FIRMWARE_DELAY_MS - now);'),
                            once.index('zeroflash_do_romboot_firmware_download();'))
            self.assertEqual(once.split('case REPORT_HDL_ROMBOOT:')[1], SOURCE.split('case REPORT_HDL_ROMBOOT:')[1])

    def test_changed_vendor_anchor_fails_closed(self):
        with tempfile.TemporaryDirectory() as work:
            tree = Path(work)
            (tree / 'omnivision_tcm_zeroflash.c').write_text(
                '#include "omnivision_tcm_zeroflash.h"\n'
            )
            with self.assertRaisesRegex(ValueError, 'ROMBOOT function anchor'):
                TOUCH['defer_romboot_firmware'](tree)

    def test_install_applies_timing_pass_before_the_tree_is_renamed(self):
        source = (HERE / 'touch-lts.py').read_text()
        install = source[source.index('def install('):]
        self.assertLess(install.index('defer_romboot_firmware(tree)'),
                        install.index('tree.rename(target)'))


if __name__ == '__main__':
    unittest.main()
