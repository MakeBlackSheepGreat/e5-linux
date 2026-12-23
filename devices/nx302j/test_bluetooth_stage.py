import runpy
from pathlib import Path
import tempfile
import unittest

STAGE = runpy.run_path(str(Path(__file__).with_name('bluetooth-stage.py')))


def ini(lengths, address=None):
    blocks = []
    for i,n in enumerate(lengths):
        field = 'device_addr' if i == address else 'field_' + str(i)
        blocks.append(f'#[0.{i}]__/L={n}\n{field}=' + ','.join(['0'] * n))
    return '\n'.join(blocks)


class BoardBluetooth(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = root = Path(tmp.name)
        self.marker = root/'etc/e5/device-profile'
        self.marker.parent.mkdir(parents=True)
        self.marker.write_text('nx302j')
        self.ps = root/'bt_configure_pskey.ini'
        self.rf = root/'bt_configure_rf.ini'
        self.mac = root/'btmac.txt'
        self.mac.write_text('02:01:02:03:04:05')
        self.ps.write_text(ini([20,6]+[3]*41+[11],1))
        self.rf.write_text(ini([12]*19+[24]))
        self.dest = root/'lib/firmware/sprd'

    def stage(self):
        STAGE['stage_bt'](self.root,self.ps,self.rf,self.mac)

    def test_firmware_pair_and_startup(self):
        self.stage()
        self.stage()
        ps = (self.dest/'marlin3lite_pskey.bin').read_bytes()
        self.assertEqual(ps, bytes(20)+bytes.fromhex('050403020102')+bytes(150))
        rf = self.dest/'marlin3lite_rf.bin'
        self.assertEqual(rf.stat().st_size,252)
        rf.write_bytes(bytes(251))
        (self.root/'etc/e5/bluetooth-address-policy').write_text('preserve\n')
        with self.assertRaises(ValueError): STAGE['ADDRESS']['prepare'](self.root)

    def test_bad_addresses_do_not_write(self):
        for addr in ['00:00:00:00:00:00','ff:ff:ff:ff:ff:ff','01:02:03:04:05:06','bad']:
            self.mac.write_text(addr)
            with self.assertRaises(ValueError): self.stage()
            self.assertFalse(self.dest.exists())

    def test_offsets_and_sizes_checked_before_writes(self):
        self.ps.write_text(ini([19,6]+[3]*41+[12],1))
        with self.assertRaises(ValueError): self.stage()
        self.ps.write_text(ini([20,6]+[3]*41+[11],1))
        self.rf.write_text(ini([12]*19+[23]))
        with self.assertRaises(ValueError): self.stage()
        self.assertFalse(self.dest.exists())

    def test_refuse_mixed_variant_and_profile(self):
        self.marker.write_text('m8')
        with self.assertRaises(ValueError): self.stage()
        self.marker.write_text('nx302j')
        old_rf = self.rf
        self.rf = self.root/'bt_configure_rf_aa.ini'
        self.rf.write_bytes(old_rf.read_bytes())
        old_rf.unlink()
        with self.assertRaises(ValueError): self.stage()
        old_ps = self.ps
        self.ps = self.root/'bt_configure_pskey_aa.ini'
        self.ps.write_bytes(old_ps.read_bytes())
        old_ps.unlink()
        self.stage()

