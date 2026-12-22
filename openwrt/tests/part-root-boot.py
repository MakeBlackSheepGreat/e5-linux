#!/usr/bin/env python3
"""part_root() of boot/init: the internal partition system's discovery.

The function is extracted from boot/init and run against a fake sysfs and a
mount stub, so the selection logic (GPT name match, disk scope, markers) is
checked without a device.  The same extraction trick as
openwrt/tests/screen-session-startup.py.
"""
from pathlib import Path
import os
import shutil
import subprocess
import tempfile
import unittest

TOP = Path(__file__).resolve().parents[2]
SOURCE = (TOP / 'boot/init').read_text()


def block():
    start = SOURCE.index('part_root() {')
    end = SOURCE.index('\n}\n', start) + 3
    helpers = SOURCE[
        SOURCE.index('e5_root_partition_names() {'):
        SOURCE.index('early_device_firmware() {')
    ]
    text = ((TOP/'boot/storage.sh').read_text() + '\n' + helpers
            + '\n' + SOURCE[start:end])
    # relative paths so the harness runs the globs in a temp directory
    return (text.replace('/sys/class/block', 'sys/class/block')
            .replace('/tmp/', 'tmp/')
            .replace('/dev/', 'dev/')
            .replace('/sdtry', 'sdtry'))


HARNESS_SETUP = '''
mounted=
uname() { printf '%s\n' "${TEST_KERNEL_RELEASE:-6.18.54-e5-lts3}"; }
mount() {
    dev=; for a in "$@"; do case "$a" in /dev/*|dev/*) dev=$a;; esac; done
    echo "mount ${dev##*/}" >> activity
    d=fx/${dev##*/}
    [ -d "$d" ] || return 1
    rm -rf sdtry; mkdir -p sdtry; cp -a "$d/." sdtry/
    mounted=1
}
umount() { echo "umount $1" >> activity; rm -rf sdtry; mounted=; }
'''
HARNESS = HARNESS_SETUP + block() + '''
misc=/dev/mmcblk0p3
PARTROOT= PARTTRIAL=
if part_root; then
    found=$PARTROOT
    case "$found" in dev/*) found=/dev/${found#dev/} ;; esac
    echo "FOUND $found TRIAL=${PARTTRIAL:-none}"
else
    echo NOTFOUND
fi
[ -z "$mounted" ] || echo LEAKED-MOUNT
'''


def ext4_super(label=b'e5-openwrt', magic=b'\x53\xef', size=4096):
    data = bytearray(size)
    if size >= 1082:
        data[1080:1082] = magic
    if size >= 1144 + len(label):
        data[1144:1144 + len(label)] = label
    return bytes(data)


def write_lf(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(text.encode('utf-8'))


class PartRoot(unittest.TestCase):
    def run_case(self, fixtures, contents=None, selection=None, ufs=False,
                 labels=None, superblocks=None,
                 kernel_release='6.18.54-e5-lts3'):
        with tempfile.TemporaryDirectory(prefix='part-root-') as tmp:
            root = Path(tmp)
            for name, files in fixtures.items():
                for file in files:
                    target = root / 'fx' / name / file
                    target.parent.mkdir(parents=True, exist_ok=True)
                    write_lf(target, '#!/bin/sh\n' if file.endswith('init') else 'x\n')
                    if file.endswith('init'):
                        target.chmod(0o755)
            for file, content in (contents or {}).items():
                write_lf(root / 'fx' / 'mmcblk0p20' / file, content)
            (root / 'tmp').mkdir()
            (root / 'dev').mkdir()
            for name, data in (superblocks or {}).items():
                (root / 'dev' / name).write_bytes(data)
            for disk in ('mmcblk0','mmcblk1'):
                (root/('sys/class/block/'+disk+'/device')).mkdir(parents=True)
                (root/('sys/class/block/'+disk+'/device/type')).write_text('MMC' if disk=='mmcblk0' else 'SD')
            defaults = {
                'mmcblk0p3': 'misc',
                'mmcblk0p20': 'e5root',
                'mmcblk0p21': 'userdata',
                'mmcblk1p1': 'e5root',
            }
            defaults.update(labels or {})
            for name in sorted(set(defaults) | set(fixtures)):
                label = defaults.get(name, 'extra')
                disk, number = name.split('p')
                actual = root/('sys/class/block/'+disk+'/'+name)
                actual.mkdir(parents=True, exist_ok=True)
                write_lf(actual/'partition', number + '\n')
                write_lf(actual/'uevent',
                         '' if label is None else 'PARTNAME='+label+'\n')
                link = root/('sys/class/block/'+name)
                if link.is_symlink() or link.exists():
                    link.unlink()
                link.symlink_to(actual.relative_to(link.parent))
            harness = HARNESS
            if selection is not None:
                start = SOURCE.index('part_autoboot() {')
                end = SOURCE.index('\n}\n', start) + 3
                choose = SOURCE[start:end]
                harness = HARNESS_SETUP + block() + choose + '''
misc=/dev/mmcblk0p3
e5_trial=$1 SDMETA=$2 want=$3
if part_autoboot; then echo AUTO-PART; else echo NO-AUTO; fi
[ -z "$mounted" ] || echo LEAKED-MOUNT
'''
            if ufs:
                replacements = {'mmcblk0p':'sdb','mmcblk1p':'sdc','mmcblk0':'sdb','mmcblk1':'sdc'}
                # Rename fixture directories/symlinks while preserving actual parent topology.
                for old,new in replacements.items():
                    harness = harness.replace(old,new)
                for base in (root/'fx', root/'dev', root/'sys/class/block'):
                    for path in sorted(base.rglob('*'),key=lambda p:len(p.parts),reverse=True):
                        target_name=path.name
                        for old,new in replacements.items(): target_name=target_name.replace(old,new)
                        if path.is_symlink():
                            target=str(path.readlink())
                            for old,new in replacements.items(): target=target.replace(old,new)
                            path.unlink();path.symlink_to(target)
                        if target_name != path.name:
                            shutil.move(str(path), str(path.with_name(target_name)))
            result = subprocess.run(['sh', '-c', harness, 'test', *(selection or [])], cwd=root,
                                    text=True, capture_output=True,
                                    env={**os.environ,
                                         'TEST_KERNEL_RELEASE': kernel_release})
            assert result.returncode == 0, result.stderr
            activity = (root / 'activity').read_text() if (root / 'activity').exists() else ''
            return result.stdout, activity

    def test_marked_partition_on_the_system_disk_is_found(self):
        out, activity = self.run_case({
            'mmcblk0p20': ['sbin/init', 'etc/e5/part-root'],
            'mmcblk0p21': [],
            'mmcblk1p1': ['sbin/init', 'etc/e5/part-root'],   # the card's copy is out of scope
        })
        self.assertIn('FOUND /dev/mmcblk0p20', out)
        self.assertNotIn('LEAKED-MOUNT', out)
        self.assertEqual(activity.count('mount mmcblk0p20'), 1)
        self.assertEqual(activity.count('umount sdtry'), 1)

    def test_ufs_partition_uses_its_actual_parent_without_mmc_suffix(self):
        out,activity=self.run_case({'mmcblk0p20':['sbin/init','etc/e5/part-root'],
                                  'mmcblk1p1':['sbin/init','etc/e5/part-root']},ufs=True)
        self.assertIn('FOUND /dev/sdb20',out)
        self.assertNotIn('mount sdc1',activity)
        self.assertNotIn('LEAKED-MOUNT',out)

    def test_nx302j_falls_back_to_unique_mu300root(self):
        out, activity = self.run_case(
            {'mmcblk0p77': [
                'sbin/init', 'etc/e5/part-root', 'etc/e5/part-autoboot',
            ]},
            labels={
                'mmcblk0p20': None,
                'mmcblk0p77': 'mu300root',
            },
            superblocks={'mmcblk0p77': ext4_super()},
            kernel_release='6.18.54-nx302j-lts3',
        )
        self.assertIn('FOUND /dev/mmcblk0p77', out)
        self.assertNotIn('LEAKED-MOUNT', out)
        self.assertEqual(activity.count('mount mmcblk0p77'), 1)
        self.assertEqual(activity.count('umount sdtry'), 1)

    def test_e5root_takes_priority_over_mu300root(self):
        out, activity = self.run_case(
            {
                'mmcblk0p20': ['sbin/init', 'etc/e5/part-root'],
                'mmcblk0p77': ['sbin/init', 'etc/e5/part-root'],
            },
            labels={'mmcblk0p77': 'mu300root'},
            superblocks={'mmcblk0p77': ext4_super()},
            kernel_release='6.18.54-nx302j-lts3',
        )
        self.assertIn('FOUND /dev/mmcblk0p20', out)
        self.assertEqual(activity.count('mount mmcblk0p20'), 1)
        self.assertNotIn('mount mmcblk0p77', activity)

    def test_non_nx302j_kernel_does_not_use_mu300root_fallback(self):
        out, activity = self.run_case(
            {'mmcblk0p77': ['sbin/init', 'etc/e5/part-root']},
            labels={
                'mmcblk0p20': None,
                'mmcblk0p77': 'mu300root',
            },
            superblocks={'mmcblk0p77': ext4_super()},
            kernel_release='6.18.54-e5-lts3',
        )
        self.assertIn('NOTFOUND', out)
        self.assertEqual(activity, '')

    def test_duplicate_mu300root_partitions_are_rejected(self):
        out, activity = self.run_case(
            {
                'mmcblk0p77': ['sbin/init', 'etc/e5/part-root'],
                'mmcblk0p78': ['sbin/init', 'etc/e5/part-root'],
            },
            labels={
                'mmcblk0p20': None,
                'mmcblk0p77': 'mu300root',
                'mmcblk0p78': 'mu300root',
            },
            superblocks={
                'mmcblk0p77': ext4_super(),
                'mmcblk0p78': ext4_super(),
            },
            kernel_release='6.18.54-nx302j-lts3',
        )
        self.assertIn('NOTFOUND', out)
        self.assertEqual(activity, '')

    def test_nx302j_root_requires_upstream_ext4_magic_and_label(self):
        cases = {
            'short-read': ext4_super(size=2048),
            'bad-magic': ext4_super(magic=b'\x00\x00'),
            'wrong-label': ext4_super(label=b'otherroot'),
            'legacy-label': ext4_super(label=b'mu300root'),
        }
        for name, superblock in cases.items():
            with self.subTest(name=name):
                out, activity = self.run_case(
                    {'mmcblk0p77': [
                        'sbin/init', 'etc/e5/part-root',
                    ]},
                    labels={
                        'mmcblk0p20': None,
                        'mmcblk0p77': 'mu300root',
                    },
                    superblocks={'mmcblk0p77': superblock},
                    kernel_release='6.18.54-nx302j-lts3',
                )
                self.assertIn('NOTFOUND', out)
                self.assertEqual(activity, '')

    def test_mu300root_requires_init_and_part_root_marker(self):
        for files in (
            ['sbin/init'],
            ['etc/e5/part-root'],
        ):
            with self.subTest(files=files):
                out, activity = self.run_case(
                    {'mmcblk0p77': files},
                    labels={
                        'mmcblk0p20': None,
                        'mmcblk0p77': 'mu300root',
                    },
                    superblocks={'mmcblk0p77': ext4_super()},
                    kernel_release='6.18.54-nx302j-lts3',
                )
                self.assertIn('NOTFOUND', out)
                self.assertNotIn('LEAKED-MOUNT', out)
                self.assertIn('mount mmcblk0p77', activity)
                self.assertIn('umount sdtry', activity)

    def test_nx302j_mu300root_autoboot_marker_is_accepted(self):
        out, activity = self.run_case(
            {'mmcblk0p77': [
                'sbin/init', 'etc/e5/part-root', 'etc/e5/part-autoboot',
            ]},
            selection=['', '', ''],
            labels={
                'mmcblk0p20': None,
                'mmcblk0p77': 'mu300root',
            },
            superblocks={'mmcblk0p77': ext4_super()},
            kernel_release='6.18.54-nx302j-lts3',
        )
        self.assertIn('AUTO-PART', out)
        self.assertNotIn('LEAKED-MOUNT', out)
        self.assertEqual(activity.count('mount mmcblk0p77'), 1)

    def test_name_match_without_marker_is_skipped(self):
        out, activity = self.run_case({
            'mmcblk0p20': [],                                  # named e5root, no marker
            'mmcblk0p21': [],
            'mmcblk1p1': ['sbin/init', 'etc/e5/part-root'],    # only the card one is valid
        })
        self.assertIn('NOTFOUND', out)
        self.assertNotIn('LEAKED-MOUNT', out)
        self.assertIn('mount mmcblk0p20', activity)

    def test_marker_without_init_is_not_a_system(self):
        out, _ = self.run_case({
            'mmcblk0p20': ['etc/e5/part-root'],
            'mmcblk0p21': [],
            'mmcblk1p1': [],
        })
        self.assertIn('NOTFOUND', out)

    def test_trial_marker_is_reported(self):
        out, _ = self.run_case({
            'mmcblk0p20': ['sbin/init', 'etc/e5/part-root', 'etc/e5/part-trial'],
            'mmcblk0p21': [],
            'mmcblk1p1': [],
        }, contents={'etc/e5/part-trial': '1'})
        self.assertIn('TRIAL=1', out)
        out, _ = self.run_case({
            'mmcblk0p20': ['sbin/init', 'etc/e5/part-root', 'etc/e5/part-trial'],
            'mmcblk0p21': [],
            'mmcblk1p1': [],
        }, contents={'etc/e5/part-trial': '0'})
        self.assertIn('TRIAL=0', out)

    def test_autoboot_without_early_wifi_or_firmware_probe(self):
        fixtures = {'mmcblk0p20': ['sbin/init','etc/e5/part-root','etc/e5/part-autoboot']}
        out, activity = self.run_case(fixtures, selection=['','',''])
        self.assertIn('AUTO-PART', out)
        self.assertNotIn('LEAKED-MOUNT', out)
        self.assertEqual(activity.count('mount mmcblk0p20'),1)
        # Root probing never needs the WCN loader, /run/part-default, a firmware
        # payload, or a userdata root image.
        self.assertNotIn('wcn_bsp', block())

    def test_autoboot_keeps_explicit_choices_and_does_not_probe_them(self):
        fixtures = {'mmcblk0p20': ['sbin/init','etc/e5/part-root','etc/e5/part-autoboot']}
        for selection in (['image','',''],['','registered-sd',''],['','','sd'],['','','openwrt']):
            with self.subTest(selection=selection):
                out, activity = self.run_case(fixtures, selection=selection)
                self.assertIn('NO-AUTO',out)
                self.assertEqual(activity,'')

    def test_unmarked_partition_does_not_become_default(self):
        out, _ = self.run_case({'mmcblk0p20':['sbin/init','etc/e5/part-root']},selection=['','',''])
        self.assertIn('NO-AUTO',out)

    def test_probe_mount_does_not_replay_journal(self):
        self.assertIn('ro,noload,noatime',block())

    def test_selection_arm_and_capability_are_wired(self):
        # the branch runs before the image path and only for boot-os=part; the
        # installers gate on the advertised token
        self.assertLess(SOURCE.index('stage=openwrt-part'),
                        SOURCE.index('elif [ -z "$rootdir" ] && [ -z "$SDMETA" ]'))
        self.assertIn('[ "$want" = part ] && part_root', SOURCE)
        self.assertIn('[ "$PARTTRIAL" != 0 ]', SOURCE)
        self.assertIn('stage=openwrt-part-trial', SOURCE)
        self.assertIn('[ -z "$rootdir" ] && [ -z "$e5_trial" ] && sd_wait 8', SOURCE)
        self.assertIn('openwrt-image userdata-boot-os sd-gen part-root', SOURCE)
        self.assertIn('part-root-dev', SOURCE)
        boot_ok = (TOP / 'openwrt/overlay/etc/init.d/e5-boot-ok').read_text()
        self.assertIn('rm -f /etc/e5/part-trial', boot_ok)
        # on-screen progress: a shared heartbeat names the step; the
        # framebuffer console font has no CJK, so console lines stay ASCII,
        # and the backlight is not touched
        install = (TOP / 'boot/install-part.sh').read_text()
        self.assertIn('part_progress_start', install)
        # the install boot consumes one of slot b's two tries and LK treats a
        # single remaining try as failure: the trial must be refilled before
        # the restart into the new system (found on the M8, 2026-10-13)
        self.assertLess(install.index('part-install-rearm'), install.index('reboot -f'))
        for line in install.splitlines():
            if '/dev/kmsg' in line:
                self.assertTrue(all(ord(c) < 128 for c in line), line)
        self.assertNotIn('/sys/class/backlight', install)


if __name__ == '__main__':
    unittest.main()
