#!/usr/bin/env python3
"""Offline NX302J OpenWrt identity staging checks; no device access."""
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import stat
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
STAGE_PATH = HERE / 'stage.py'
AURORA_STAGE = HERE / 'luci-aurora' / 'stage.py'
AURORA_FIXTURES = HERE / 'luci-aurora' / 'tests/fixtures/aurora-v1.4.0'
UFI_PACKAGE = TOP / 'rootfs/overlay/usr/lib/ufi-tools/ufitools'
UFI_CONFIG = TOP / 'rootfs/overlay/var/lib/ufi-tools/config.json'
UFI_BRIDGE = Path('usr/libexec/nx302j/ufi-hotspot.uc')
UFI_ADAPTER = Path('usr/lib/ufi-tools/ufitools/api/nx_ufi.py')
UFI_UI_COMPAT = Path('usr/lib/ufi-tools/ufitools/api/ui_compat.py')
UFI_DEVICE_FILES = (
    Path('usr/libexec/nx302j/ufi-device.uc'),
    Path('usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py'),
    Path('usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py'),
    Path('usr/lib/ufi-tools/ufitools/api/nx_ufi_kano_routes.py'),
)
HOTSPOT = Path('usr/libexec/unisoc-modem/hotspot.uc')
HOTSPOT_BOARD = Path('usr/libexec/nx302j/hotspot-uci.uc')
AURORA_BASELINE = (
    ('main.css', 'www/luci-static/aurora/main.css'),
    ('header.ut', 'usr/share/ucode/luci/template/themes/aurora/header.ut'),
    ('footer.ut', 'usr/share/ucode/luci/template/themes/aurora/footer.ut'),
)
BOOT_COMPAT_ROOT = HERE / 'boot-compat' / 'root'
BOOT_COMPAT_UI_FILES = {
    'usr/share/luci/menu.d/luci-app-nxboot.json': 0o644,
    'usr/share/rpcd/acl.d/luci-app-nxboot.json': 0o644,
    'www/luci-static/resources/view/nxboot/switch.js': 0o644,
}
UPSTREAM_BOOT_FILES = {
    'usr/libexec/unisoc-boot-default': (
        '91cf875b5cd7f7cffb9a2e67b839bd6f0e9407fc0cfed8248328f947c63e03e8'
    ),
    'usr/share/ucode/unisoc/boot-default.uc': (
        'f35469b18bd9e60c05c3c66018177fca66b86f4d956903f8932c86b70461b339'
    ),
    'usr/libexec/unisoc-modem/boot-temporary.uc': (
        '2a186dc683a0e164573c2590546062de60b901ac4044ff35166637eb9a16a6b0'
    ),
}
UPSTREAM_UCI_DEFAULTS = {
    'etc/uci-defaults/92-e5-default-boot': (
        'openwrt/overlay/etc/uci-defaults/92-e5-default-boot',
        0o755,
        '8a6d1228a3ebe470957a185eba9cf08d62df50057782bbc5127100343632e125',
    ),
    'etc/uci-defaults/95-disable-ap-uapsd': (
        'openwrt/overlay/etc/uci-defaults/95-disable-ap-uapsd',
        0o755,
        'ef75f65b0482373f64d8d34e7067f6bc9d9ed8c76b5508cce9866860ef775ed4',
    ),
    'etc/uci-defaults/95-e5-sms-forward': (
        'openwrt/overlay/etc/uci-defaults/95-e5-sms-forward',
        0o755,
        '36c77d87d0e492884eb74a4e7f06066da52c90c1986ea9622c0dd97707ebb9ee',
    ),
    'etc/uci-defaults/96-e5-usb-ipv4': (
        'openwrt/overlay/etc/uci-defaults/96-e5-usb-ipv4',
        0o755,
        '2c68b85139552620c3a582f6af651b1c074963d31db6631be4a90189eba22754',
    ),
    'etc/uci-defaults/98-e5-lan-address': (
        'openwrt/overlay/etc/uci-defaults/98-e5-lan-address',
        0o644,
        '603f816bc755f2571570a0c004190e45c8e676624a5cbf18a2aed3b12144bf39',
    ),
}
UNSAFE_UPSTREAM_DEFAULTS = (
    'etc/uci-defaults/90-e5',
    'etc/uci-defaults/91-e5-wireless',
    'etc/uci-defaults/93-e5-luci',
)


def load_stage():
    return runpy.run_path(str(STAGE_PATH))


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_bytes(data.encode('utf-8'))
    else:
        path.write_bytes(data)
    return path


def snapshot(root):
    state = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes(), path.stat().st_mtime_ns)
    return state


def content_snapshot(root):
    state = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes())
    return state


def board_fixture(model='U30-Air'):
    return {
        'model': {'id': 'sprd,ums9620', 'name': model},
        'network': {'lan': {'device': 'eth0', 'protocol': 'static'}},
        'wlan': {'phy0': {'path': 'platform/soc/soc:ap-ahb/20000000.wlan'}},
        'radio0': {'band': '2g', 'channel': 6},
        'custom': {'note': 'keep user data'},
    }


def put_aurora_baseline(root):
    for fixture, relative in AURORA_BASELINE:
        put(root, relative, (AURORA_FIXTURES / fixture).read_bytes())


def put_ufi_tools(root, *, enabled=True, token=None, weak=False):
    shutil.copytree(
        UFI_PACKAGE,
        root / 'usr/lib/ufi-tools/ufitools',
        ignore=shutil.ignore_patterns('__pycache__', '*.pyc'),
    )
    config = json.loads(UFI_CONFIG.read_text(encoding='utf-8'))
    config['login_token_enabled'] = enabled
    config['kano_weak_token'] = weak
    if token is not None:
        config['login_token'] = token
    put(root, 'var/lib/ufi-tools/config.json', json.dumps(config, indent=2) + '\n')
    return config


def strong_ufi_token():
    return hashlib.sha256(b'FixtureOnly-UfiToken9x!').hexdigest()


def prepare_full_stage_root(root, *, aurora=True):
    put(root, 'etc/e5/device-profile', 'nx302j\n')
    put(root, 'etc/board.json', json.dumps(board_fixture()))
    put(root, 'etc/config/system',
        "config system\n\toption hostname 'U30-Air'\n")
    put(root, 'etc/hostname', 'U30-Air\n')
    put(
        root,
        'usr/libexec/e5-infoscreen/session',
        (HERE.parent / 'common/infoscreen/base/session').read_text(encoding='utf-8'),
    )
    put(root, 'usr/share/e5-infoscreen/www/index.html', b'existing ui\n')
    put(
        root,
        'etc/config/e5-infoscreen',
        b"config infoscreen 'main'\n\toption ui_theme 'dark'\n",
    )
    upstream_root = TOP / 'openwrt/luci-app-t551m/root'
    for relative, source_root in (
        ('usr/share/rpcd/ucode/e5status.uc', TOP / 'openwrt/luci-app-t551m/root'),
        ('usr/share/rpcd/acl.d/luci-app-mu300.json', upstream_root),
        ('usr/libexec/rpcd/e5-nv', upstream_root),
        ('usr/share/rpcd/acl.d/e5-nv.json', upstream_root),
        ('usr/share/rpcd/ucode/e5-sms.uc', TOP / 'openwrt/overlay'),
        (
            'usr/share/rpcd/acl.d/luci-app-e5-sms.json',
            TOP / 'openwrt/overlay',
        ),
    ):
        put(root, relative, (source_root / relative).read_bytes())
    put(root, 'etc/init.d/t551m-at', b'fixture AT owner init\n')
    put(root, 'opt/e5/t551m-atd', b'fixture AT owner daemon\n')
    # The shared base provides the upstream units.  Keep the fixture minimal
    # while satisfying the NX stage's explicit upstream service prerequisites.
    for relative in (
        'etc/init.d/e5-vendor',
        'etc/init.d/e5-hw',
        'etc/init.d/e5-modem-log',
        'etc/init.d/e5-cpu',
    ):
        put(root, relative, b'#!/bin/sh /etc/rc.common\n')
    for relative in (
        'usr/libexec/e5-sms',
        'usr/libexec/e5-sms-receive',
        'usr/libexec/e5-sms-send',
        'opt/e5/e5-at',
        'opt/e5/e5-next-boot',
    ):
        put(root, relative, b'#!/bin/sh\n')
    for relative in (
        'usr/lib/e5/sms_pdu.py',
        'usr/share/rpcd/ucode/e5-sms.uc',
        'usr/share/rpcd/acl.d/luci-app-e5-sms.json',
    ):
        put(root, relative, b'fixture\n')
    if aurora:
        put_aurora_baseline(root)


class Identity(unittest.TestCase):
    def test_upstream_removed_sms_page_is_not_restaged(self):
        module = load_stage()
        for relative in (
            'usr/share/luci/menu.d/luci-app-e5-sms.json',
            'www/luci-static/resources/view/e5-sms/sms.js',
            'www/luci-static/resources/view/e5-sms/sms.css',
        ):
            with self.subTest(relative=relative):
                self.assertNotIn(relative, module['UPSTREAM_E5_FILES'])

    def test_wrong_or_missing_profile_is_rejected_before_writes(self):
        stage = load_stage()['stage_identity']
        for profile in ('changxing60', None):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if profile is not None:
                    put(root, 'etc/e5/device-profile', profile + '\n')
                put(root, 'etc/board.json', json.dumps(board_fixture()))
                put(root, 'etc/config/system',
                    "config system\n\toption hostname 'U30-Air'\n")
                before = snapshot(root)
                with self.assertRaisesRegex(ValueError, 'profile'):
                    stage(root)
                self.assertEqual(snapshot(root), before)

    def test_legacy_u30air_identity_is_migrated_and_user_data_kept(self):
        stage = load_stage()['stage_identity']
        for legacy in ('OpenWrt', 'U30-Air', 'U30 Air', 'u30air', 'M300', 'nx302j'):
            with self.subTest(legacy=legacy), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                put(root, 'etc/e5/device-profile', 'nx302j\n')
                put(root, 'etc/board.json', json.dumps(board_fixture()))
                config = (
                    '# keep this comment\n'
                    'config system\n'
                    "\toption hostname '" + legacy + "' # factory default\n"
                    "\toption timezone 'CST-8'\n"
                    '\toption custom_flag \'keep\'\n'
                    '\n'
                    "config custom 'keep'\n"
                    "\toption hostname 'not-the-system-section'\n"
                )
                put(root, 'etc/config/system', config)
                put(root, 'etc/hostname', legacy + '\n')
                put(root, 'tmp/sysinfo/model', 'U30-Air\n')

                stage(root)

                self.assertEqual(
                    (root / 'etc/e5/device-model').read_bytes(),
                    '努比亚小牛 NX302J\n'.encode('utf-8'))
                self.assertEqual(
                    (root / 'etc/e5/device-hostname').read_bytes(), b'Xiaoniu\n')
                board = json.loads((root / 'etc/board.json').read_text(encoding='utf-8'))
                expected = board_fixture(model='努比亚小牛 NX302J')
                self.assertEqual(board, expected)
                self.assertEqual(
                    json.loads((root / 'etc/board.json').read_text(encoding='utf-8'))
                    ['model']['id'], 'sprd,ums9620')
                text = (root / 'etc/config/system').read_text(encoding='utf-8')
                self.assertIn("# keep this comment\n", text)
                self.assertIn("\toption hostname 'Xiaoniu' # factory default\n", text)
                self.assertIn("\toption custom_flag 'keep'\n", text)
                self.assertIn("\toption hostname 'not-the-system-section'\n", text)
                self.assertNotIn(legacy, text)
                self.assertEqual((root / 'etc/hostname').read_bytes(), b'Xiaoniu\n')
                self.assertEqual(
                    (root / 'tmp/sysinfo/model').read_bytes(),
                    '努比亚小牛 NX302J\n'.encode('utf-8'))
                self.assertEqual(
                    (root / 'etc/e5/android-slot').read_bytes(), b'b\n')
                self.assertEqual(
                    (root / 'etc/e5/linux-slot').read_bytes(), b'a\n')
                self.assertEqual(
                    (root / 'etc/e5/modem-slot').read_bytes(), b'b\n')

                for target, source in (
                    ('etc/init.d/e5-board-identity',
                     'openwrt/overlay/etc/init.d/e5-board-identity'),
                    ('etc/uci-defaults/90-e5-nx302j-network',
                     'openwrt/overlay/etc/uci-defaults/90-e5-nx302j-network'),
                    ('etc/uci-defaults/97-e5-hostname',
                     'openwrt/overlay/etc/uci-defaults/97-e5-hostname'),
                    ('etc/uci-defaults/98-e5-nx302j-wireless',
                     'openwrt/overlay/etc/uci-defaults/98-e5-nx302j-wireless'),
                ):
                    target_path = root / target
                    self.assertEqual(
                        target_path.read_bytes(),
                        (TOP / source).read_bytes().replace(b'\r\n', b'\n'))
                    if os.name != 'nt':
                        self.assertEqual(
                            stat.S_IMODE(target_path.stat().st_mode), 0o755)
                link = root / 'etc/rc.d/S11e5-board-identity'
                self.assertTrue(link.is_symlink())
                self.assertEqual(os.readlink(link), '../init.d/e5-board-identity')

    def test_custom_hostname_and_board_fields_are_preserved(self):
        stage = load_stage()['stage_identity']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/board.json', json.dumps(board_fixture()))
            config = (
                'config system\n'
                "\toption hostname 'My-NX302J-Lab'\n"
                "\toption note 'personal setting'\n"
            )
            put(root, 'etc/config/system', config)
            put(root, 'etc/hostname', 'My-NX302J-Lab\n')

            stage(root)
            stage(root)

            self.assertEqual((root / 'etc/config/system').read_text(
                encoding='utf-8'), config)
            self.assertEqual(
                (root / 'etc/hostname').read_text(encoding='utf-8'),
                'My-NX302J-Lab\n')
            board = json.loads((root / 'etc/board.json').read_text(encoding='utf-8'))
            expected = board_fixture(model='努比亚小牛 NX302J')
            self.assertEqual(board, expected)
            self.assertEqual(board['custom']['note'], 'keep user data')
            self.assertEqual(board['wlan'], expected['wlan'])
            self.assertEqual(board['radio0'], expected['radio0'])

    def test_repeat_staging_is_idempotent(self):
        stage = load_stage()['stage_identity']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/board.json', json.dumps(board_fixture()))
            put(root, 'etc/config/system',
                "config system\n\toption hostname 'OpenWrt'\n")
            put(root, 'etc/hostname', 'U30-Air\n')
            put(root, 'tmp/sysinfo/model', 'U30-Air\n')

            stage(root)
            first = snapshot(root)
            stage(root)
            self.assertEqual(snapshot(root), first)
            self.assertNotIn(
                'U30-Air',
                (root / 'etc/board.json').read_text(encoding='utf-8'))
            self.assertNotIn(
                'U30-Air',
                (root / 'etc/config/system').read_text(encoding='utf-8'))

    def test_native_boot_metadata_and_default_intent_are_staged_idempotently(self):
        stage = load_stage()['stage_identity']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/e5linux/default-boot', 'android\n')
            put(root, 'etc/e5/part-root', 'e5root /dev/mmcblk0\n')
            put(root, 'etc/e5/part-autoboot', 'stale\n')
            if os.name != 'nt':
                for relative in (
                    'etc/e5linux/default-boot',
                    'etc/e5/part-root',
                    'etc/e5/part-autoboot',
                ):
                    (root / relative).chmod(0o600)

            stage(root)

            expected = {
                'etc/e5linux/default-boot': b'linux\n',
                'etc/e5/part-root': b'mu300root /dev/sda\n',
                'etc/e5/part-autoboot': b'',
            }
            for relative, data in expected.items():
                path = root / relative
                self.assertEqual(path.read_bytes(), data)
                if os.name != 'nt':
                    self.assertEqual(
                        stat.S_IMODE(path.stat().st_mode), 0o644)
            self.assertFalse((root / 'etc/e5/part-trial').exists())

            first = snapshot(root)
            stage(root)
            self.assertEqual(snapshot(root), first)

    def test_missing_optional_files_do_not_break_identity(self):
        stage = load_stage()['stage_identity']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')

            stage(root)
            stage(root)

            self.assertEqual(
                (root / 'etc/e5/device-model').read_text(encoding='utf-8'),
                '努比亚小牛 NX302J\n')
            self.assertEqual(
                (root / 'etc/e5/device-hostname').read_text(encoding='utf-8'),
                'Xiaoniu\n')
            self.assertTrue((root / 'etc/init.d/e5-board-identity').is_file())
            self.assertTrue(
                (root / 'etc/uci-defaults/90-e5-nx302j-network').is_file())
            self.assertTrue((root / 'etc/uci-defaults/97-e5-hostname').is_file())
            self.assertEqual(
                os.readlink(root / 'etc/rc.d/S11e5-board-identity'),
                '../init.d/e5-board-identity')
            self.assertFalse((root / 'etc/board.json').exists())
            self.assertFalse((root / 'etc/config/system').exists())
            self.assertFalse((root / 'etc/hostname').exists())

    def test_invalid_board_json_fails_before_any_write(self):
        stage = load_stage()['stage_identity']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/board.json', '{not valid json')
            put(root, 'etc/config/system',
                "config system\n\toption hostname 'OpenWrt'\n")
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'board.json'):
                stage(root)
            self.assertEqual(snapshot(root), before)

    def test_full_stage_calls_identity_after_shared_base(self):
        real_run_path = runpy.run_path
        loaded = []
        luci_screen = real_run_path(str(HERE / 'luci-screen.py'))
        screen_controls = real_run_path(
            str(HERE / 'screen-controls' / 'generate.py'))
        with tempfile.TemporaryDirectory() as screen_tmp:
            expected_screen = luci_screen['stage_empty'](
                Path(screen_tmp) / 'stage')
            screen_controls['stage'](Path(screen_tmp) / 'stage')
            expected_screen[screen_controls['FORM_PATH']] = (
                Path(screen_tmp) / 'stage' / screen_controls['FORM_PATH']
            ).read_bytes()

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            loaded.append(path)
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_full_stage_root(root)
            for relative in UNSAFE_UPSTREAM_DEFAULTS:
                put(
                    root,
                    relative,
                    (TOP / 'openwrt/overlay' / relative).read_bytes(),
                )
            session = 'usr/libexec/e5-infoscreen/session'
            rc_dir = root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            os.symlink('../init.d/nx-e5', rc_dir / 'S99nx-e5')
            os.symlink(
                '../init.d/nx-e5',
                rc_dir / '.hold-ncm-S99nx-e5',
            )
            unknown_rc = put(root, 'etc/rc.d/S77local-screen', b'keep\n')
            with patch('runpy.run_path', side_effect=fake_run_path):
                module = real_run_path(str(STAGE_PATH))
                report = module['stage'](root)

            self.assertEqual((root / session).read_text().count('--scale=2.0'), 1)

            self.assertEqual(
                (root / 'etc/e5/device-hostname').read_text(encoding='utf-8'),
                'Xiaoniu\n')
            self.assertEqual(
                (root / 'usr/share/e5-infoscreen/VERSION').read_text(
                    encoding='ascii'),
                '1.6.7\n')
            self.assertTrue(
                (root / 'usr/libexec/e5-infoscreen/update-job').is_file())
            self.assertTrue((root / 'etc/e5/release.json').is_file())
            self.assertTrue((root / 'usr/lib/unisoc-ota/engine.py').is_file())
            self.assertTrue((root / 'usr/libexec/rpcd/unisoc-ota').is_file())
            self.assertEqual(
                report['release_align']['profile'],
                'nx302j',
            )
            board = json.loads((root / 'etc/board.json').read_text(encoding='utf-8'))
            self.assertEqual(board['model']['name'], '努比亚小牛 NX302J')
            self.assertIn(
                "option hostname 'Xiaoniu'",
                (root / 'etc/config/system').read_text(encoding='utf-8'))
            self.assertEqual((root / 'etc/hostname').read_text(encoding='utf-8'),
                             'Xiaoniu\n')
            self.assertIn(
                module['MODEM_NODE_PERMS_MARKER'],
                (root / 'opt/e5/node-perms.sh').read_text(encoding='utf-8'),
            )
            self.assertTrue((root / 'etc/rc.d/S11e5-board-identity').is_symlink())
            self.assertEqual(report['profile'], 'nx302j')
            self.assertEqual(report['root'], str(root.resolve()))
            self.assertEqual(report['aurora']['root'], str(root.resolve()))
            self.assertTrue(report['aurora']['changed'])
            self.assertEqual(report['boot_compat']['status'], 'integrated')
            self.assertTrue(report['boot_compat']['enabled'])
            self.assertEqual(
                report['boot_compat']['service_mode'],
                'auto_default')
            self.assertTrue(
                (root / 'usr/libexec/nx-boot-compat/nx-next-boot').is_file())
            self.assertTrue((root / 'usr/libexec/rpcd/nxboot').is_file())
            for relative, mode in BOOT_COMPAT_UI_FILES.items():
                target = root / relative
                self.assertTrue(target.is_file(), relative)
                self.assertEqual(
                    target.read_bytes(),
                    (BOOT_COMPAT_ROOT / relative).read_bytes().replace(
                        b'\r\n', b'\n'),
                )
                self.assertEqual(
                    module['BOOT_COMPAT_FILES'][relative][1], mode)
                if os.name != 'nt':
                    self.assertEqual(
                        stat.S_IMODE(target.stat().st_mode), mode, relative)
            self.assertTrue(
                set(BOOT_COMPAT_UI_FILES).issubset(
                    report['boot_compat']['changed']))
            self.assertTrue(set(luci_screen['MANAGED_FILES']).issubset(report['luci_screen']['files']))
            self.assertTrue(report['luci_screen']['changed'])
            for relative, data in expected_screen.items():
                self.assertEqual((root / relative).read_bytes(), data, relative)
            recovery_link = root / 'etc/rc.d/S99nx-screen-recovery'
            self.assertTrue(recovery_link.is_symlink())
            self.assertEqual(
                Path(os.readlink(recovery_link)).as_posix(),
                '../init.d/nx-screen-recovery',
            )
            upstream_link = root / 'etc/rc.d/S95e5-infoscreen'
            self.assertTrue(upstream_link.is_symlink())
            self.assertEqual(
                Path(os.readlink(upstream_link)).as_posix(),
                '../init.d/e5-infoscreen',
            )
            self.assertTrue(
                (root / 'usr/libexec/nx302j/screen-recovery').is_file())
            self.assertTrue((root / 'etc/init.d/nx-screen-recovery').is_file())
            self.assertFalse(os.path.lexists(rc_dir / 'S99nx-e5'))
            self.assertEqual(
                Path(os.readlink(rc_dir / '.hold-ncm-S99nx-e5')).as_posix(),
                '../init.d/nx-e5',
            )
            self.assertEqual(unknown_rc.read_bytes(), b'keep\n')
            self.assertEqual(
                report['screen_recovery']['autostart'],
                'etc/rc.d/S99nx-screen-recovery',
            )
            self.assertEqual(
                report['screen_recovery']['removed_legacy'],
                ('etc/rc.d/S99nx-e5',),
            )
            self.assertIn(
                'etc/rc.d/S99nx-e5',
                report['screen_recovery']['changed'],
            )
            graphics_autostarts = sorted(
                path.name
                for path in rc_dir.iterdir()
                if path.name.startswith('S')
                and path.name.endswith(
                    ('nx-e5', 'e5-infoscreen', 'nx-session', 'nx-display',
                     'nx-screen-recovery')
                )
            )
            self.assertEqual(
                graphics_autostarts,
                ['S95e5-infoscreen', 'S99nx-screen-recovery'],
            )
            self.assertTrue((root / 'etc/init.d/e5-boot-ok').is_file())
            boot_link = root / 'etc/rc.d/S99e5-boot-ok'
            self.assertTrue(boot_link.is_symlink())
            self.assertEqual(
                Path(os.readlink(boot_link)).as_posix(),
                '../init.d/e5-boot-ok',
            )
            self.assertFalse(os.path.lexists(
                root / 'etc/rc.d/S99nx-boot-default'))
            self.assertFalse(os.path.lexists(
                root / 'etc/init.d/nx-boot-default'))
            self.assertFalse(os.path.lexists(
                root / 'usr/libexec/nx-boot-compat/boot-default.uc'))
            boot_ok = (root / 'etc/init.d/e5-boot-ok').read_text(
                encoding='utf-8')
            self.assertIn(
                '/usr/bin/ucode /usr/libexec/unisoc-boot-default '
                '/opt/e5/e5-next-boot /etc/e5linux/default-boot',
                boot_ok,
            )
            self.assertNotIn('--rearm', boot_ok)
            for relative, digest in UPSTREAM_BOOT_FILES.items():
                data = (root / relative).read_bytes()
                self.assertNotIn(b'\r\n', data, relative)
                self.assertEqual(
                    hashlib.sha256(data).hexdigest(), digest, relative
                )
            self.assertEqual(report['boot_ready']['status'], 'integrated')
            boot_ready = root / 'usr/libexec/nx302j/boot-ready'
            self.assertTrue(boot_ready.is_file())
            ready_text = boot_ready.read_text(encoding='utf-8')
            self.assertIn('/opt/e5/e5-next-boot --rearm', ready_text)
            self.assertNotIn('/usr/libexec/nx-boot-compat/nx-next-boot', ready_text)
            self.assertIn('/run/.trial-guard/health-ok', ready_text)
            self.assertIn(
                'NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot=$boot_id',
                ready_text,
            )
            self.assertNotIn('[ ! -e "$GUARD" ]', ready_text)
            self.assertIn('pidof dropbear', ready_text)
            self.assertIn(
                'ip -4 -o addr show dev br-lan scope global',
                ready_text,
            )
            self.assertIn('/sys/class/net/br-lan/brif/usb0', ready_text)
            self.assertIn('/sys/class/net/usb0/master', ready_text)
            self.assertIn('br-lan|*/br-lan', ready_text)
            self.assertNotIn('reboot', ready_text)
            ready_link = root / 'etc/rc.d/S99nx-boot-ready'
            self.assertTrue(ready_link.is_symlink())
            self.assertEqual(
                Path(os.readlink(ready_link)).as_posix(),
                '../init.d/nx-boot-ready',
            )
            self.assertIn(AURORA_STAGE.resolve(), loaded)
            for service in (
                'e5-vendor', 'e5-hw', 'e5-modem-log', 'e5-cpu',
                'e5-sms-notify',
            ):
                self.assertTrue(
                    (root / 'etc/init.d' / service).is_file(), service
                )
            for relative in (
                'opt/e5/bin/logdw', 'opt/e5/e5-at',
                'usr/libexec/e5-sms-receive', 'usr/libexec/e5-sms-send',
            ):
                self.assertTrue((root / relative).is_file(), relative)
            for relative in UNSAFE_UPSTREAM_DEFAULTS:
                self.assertFalse(os.path.lexists(root / relative), relative)
            module_upstream = module['UPSTREAM_E5_FILES']
            for relative, (source, mode, digest) in (
                UPSTREAM_UCI_DEFAULTS.items()
            ):
                self.assertIn(relative, module_upstream)
                expected = (TOP / source).read_bytes().replace(b'\r\n', b'\n')
                self.assertEqual(
                    hashlib.sha256(expected).hexdigest(), digest, relative
                )
                actual = root / relative
                self.assertEqual(actual.read_bytes(), expected, relative)
                self.assertEqual(module_upstream[relative][1], mode, relative)
                if os.name != 'nt':
                    self.assertEqual(
                        stat.S_IMODE(actual.stat().st_mode), mode, relative
                    )
            hotplug_target = 'etc/hotplug.d/iface/10-e5-usb0'
            hotplug_source = (
                'devices/nx302j/overlay/etc/hotplug.d/iface/10-e5-usb0'
            )
            self.assertEqual(
                module_upstream[hotplug_target][0],
                hotplug_source,
            )
            self.assertEqual(
                module_upstream[hotplug_target][1],
                0o644,
            )
            upstream_hotplug = (
                TOP / 'openwrt/overlay/etc/hotplug.d/iface/10-e5-usb0'
            ).read_bytes().replace(b'\r\n', b'\n')
            anchor = b'/proc/sys/net/ipv6/conf/usb0/disable_ipv6\n'
            expected_hotplug = upstream_hotplug.replace(
                anchor,
                anchor + b'ip link set dev usb0 up\n',
                1,
            )
            actual_hotplug = (root / hotplug_target).read_bytes()
            self.assertEqual(actual_hotplug, expected_hotplug)
            if os.name != 'nt':
                self.assertEqual(
                    stat.S_IMODE((root / hotplug_target).stat().st_mode),
                    0o644,
                )
            hotplug_text = actual_hotplug.decode('utf-8')
            self.assertIn(
                'echo 1 > /proc/sys/net/ipv6/conf/usb0/disable_ipv6\n'
                'ip link set dev usb0 up\n'
                '[ -e /sys/class/net/br-lan/brif/usb0 ] || '
                'ip link set usb0 master br-lan\n',
                hotplug_text,
            )
            code = '\n'.join(
                line for line in hotplug_text.splitlines()
                if not line.lstrip().startswith('#')
            )
            self.assertIsNone(
                re.search(
                    r'\bip\s+link\s+set\s+(?:dev\s+)?usb0\s+down\b',
                    code,
                )
            )
            self.assertEqual(code.count('ip link set dev usb0 up'), 1)
            self.assertLess(
                code.index('ip link set dev usb0 up'),
                code.index('ip link set usb0 master br-lan'),
            )
            self.assertNotIn('etc/uci-defaults/90-e5', module_upstream)
            self.assertNotIn('etc/uci-defaults/93-e5-luci', module_upstream)
            self.assertNotIn(
                'etc/uci-defaults/94-e5-bluetooth', module_upstream
            )
            self.assertTrue((root / 'opt/e5/e5-next-boot').is_symlink())
            self.assertEqual(
                Path(os.readlink(root / 'opt/e5/e5-next-boot')).as_posix(),
                '/usr/libexec/nx-boot-compat/nx-next-boot',
            )
            self.assertEqual(
                Path(os.readlink(root / 'usr/bin/e5-at')).as_posix(),
                '/opt/e5/e5-at',
            )
            self.assertEqual(
                Path(os.readlink(root / 'usr/bin/e5-next-boot')).as_posix(),
                '/opt/e5/e5-next-boot',
            )
            self.assertEqual(
                report['upstream_services']['status'], 'integrated'
            )

    def test_screen_recovery_cleans_exact_legacy_link_and_preserves_unknown(self):
        module = load_stage()
        stage_recovery = module['stage_screen_recovery']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            rc_dir = root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink('../init.d/nx-e5', rc_dir / 'S99nx-e5')
                os.symlink('../init.d/nx-e5', rc_dir / 'K09nx-e5')
                os.symlink(
                    '../init.d/nx-e5',
                    rc_dir / '.hold-ncm-S99nx-e5',
                )
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
            unknown = put(root, 'etc/rc.d/S77local-screen', b'keep\n')

            first = stage_recovery(root)
            self.assertEqual(
                first['autostart'],
                'etc/rc.d/S99nx-screen-recovery',
            )
            self.assertEqual(
                first['removed_legacy'],
                ('etc/rc.d/S99nx-e5',),
            )
            self.assertEqual(
                set(first['changed']),
                {
                    'etc/rc.d/S99nx-e5',
                    'etc/rc.d/S95e5-infoscreen',
                    'etc/rc.d/S99nx-screen-recovery',
                    'etc/init.d/nx-screen-recovery',
                    'usr/libexec/nx302j/screen-recovery',
                },
            )
            self.assertFalse(os.path.lexists(rc_dir / 'S99nx-e5'))
            self.assertEqual(
                Path(os.readlink(rc_dir / 'K09nx-e5')).as_posix(),
                '../init.d/nx-e5',
            )
            self.assertEqual(
                Path(os.readlink(rc_dir / '.hold-ncm-S99nx-e5')).as_posix(),
                '../init.d/nx-e5',
            )
            self.assertEqual(unknown.read_bytes(), b'keep\n')
            recovery = rc_dir / 'S99nx-screen-recovery'
            self.assertEqual(
                Path(os.readlink(recovery)).as_posix(),
                '../init.d/nx-screen-recovery',
            )

            state = content_snapshot(root)
            second = stage_recovery(root)
            self.assertEqual(second['changed'], ())
            self.assertEqual(second['removed_legacy'], ())
            self.assertEqual(content_snapshot(root), state)

    def test_screen_recovery_rejects_wrong_or_occupied_legacy_link(self):
        module = load_stage()
        stage_recovery = module['stage_screen_recovery']
        for case in ('wrong-target', 'regular-file', 'directory'):
            with self.subTest(case=case), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                put(root, 'etc/e5/device-profile', 'nx302j\n')
                rc_dir = root / 'etc/rc.d'
                rc_dir.mkdir(parents=True, exist_ok=True)
                sentinel = put(root, 'etc/rc.d/S77local-screen', b'keep\n')
                legacy = rc_dir / 'S99nx-e5'
                try:
                    if case == 'wrong-target':
                        os.symlink('../init.d/other', legacy)
                    elif case == 'regular-file':
                        legacy.write_bytes(b'unknown\n')
                    else:
                        legacy.mkdir()
                except (OSError, NotImplementedError) as exc:
                    self.skipTest('symlinks unavailable: ' + str(exc))
                before = content_snapshot(root)

                with self.assertRaisesRegex(
                    ValueError,
                    '[Ll]egacy graphics autostart',
                ):
                    stage_recovery(root)

                self.assertEqual(content_snapshot(root), before)
                self.assertEqual(sentinel.read_bytes(), b'keep\n')
                if case == 'wrong-target':
                    self.assertEqual(
                        Path(os.readlink(legacy)).as_posix(),
                        '../init.d/other',
                    )
                elif case == 'regular-file':
                    self.assertEqual(legacy.read_bytes(), b'unknown\n')
                else:
                    self.assertTrue(legacy.is_dir())
                self.assertFalse(
                    (root / 'usr/libexec/nx302j/screen-recovery').exists())
                self.assertFalse(
                    os.path.lexists(rc_dir / 'S99nx-screen-recovery'))

    def test_screen_recovery_unknown_competing_link_is_preserved_on_failure(self):
        module = load_stage()
        stage_recovery = module['stage_screen_recovery']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            rc_dir = root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            try:
                os.symlink('../init.d/nx-e5', rc_dir / 'S99nx-e5')
                os.symlink(
                    '../init.d/e5-infoscreen',
                    rc_dir / 'S50e5-infoscreen',
                )
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
            before = content_snapshot(root)

            with self.assertRaisesRegex(
                ValueError,
                'conflicting graphics autostart link',
            ):
                stage_recovery(root)

            self.assertEqual(content_snapshot(root), before)
            self.assertEqual(
                Path(os.readlink(rc_dir / 'S99nx-e5')).as_posix(),
                '../init.d/nx-e5',
            )
            self.assertEqual(
                Path(os.readlink(rc_dir / 'S50e5-infoscreen')).as_posix(),
                '../init.d/e5-infoscreen',
            )

    def test_boot_compat_staging_is_idempotent(self):
        module = load_stage()
        stage_boot_compat = module['stage_boot_compat']
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')

            first = stage_boot_compat(root)
            first_state = snapshot(root)
            for relative, (_, mode) in module['BOOT_COMPAT_FILES'].items():
                target = root / relative
                source = (
                    BOOT_COMPAT_ROOT.parent / 'android-return' /
                    relative.rsplit('/', 1)[1]
                    if relative.startswith(
                        'usr/share/nx302j/android-return/'
                    )
                    else BOOT_COMPAT_ROOT / relative
                )
                self.assertEqual(
                    target.read_bytes(),
                    source.read_bytes().replace(
                        b'\r\n', b'\n'),
                    relative,
                )
                if os.name != 'nt':
                    self.assertEqual(
                        stat.S_IMODE(target.stat().st_mode), mode, relative)
            self.assertTrue(
                set(BOOT_COMPAT_UI_FILES).issubset(first['changed']))
            self.assertEqual(
                set(first['changed']),
                set(module['BOOT_COMPAT_FILES']) | {
                    'etc/rc.d/S99e5-boot-ok',
                    'etc/rc.d/S20nx-trial-guard',
                    'etc/rc.d/S21nx-handoff-sync',
                    'opt/e5/e5-next-boot',
                    'usr/bin/e5-next-boot',
                },
            )

            second = stage_boot_compat(root)
            self.assertEqual(second['changed'], [])
            self.assertEqual(snapshot(root), first_state)

    def test_boot_compat_bad_source_fails_without_partial_writes(self):
        module = load_stage()
        stage_boot_compat = module['stage_boot_compat']
        for damage, expected in (
            ('missing', 'Missing NX302J boot compatibility source'),
            ('directory', 'Missing NX302J boot compatibility source'),
            ('hash', 'NX302J boot compatibility source hash mismatch'),
        ):
            with (
                self.subTest(damage=damage),
                tempfile.TemporaryDirectory() as tmp,
            ):
                tmp_path = Path(tmp)
                root = tmp_path / 'root'
                root.mkdir()
                put(root, 'etc/e5/device-profile', 'nx302j\n')
                put(
                    root,
                    'usr/libexec/nx-boot-compat/nx-next-boot',
                    b'preserve-existing-target\n',
                )
                source_root = tmp_path / 'source'
                shutil.copytree(module['BOOT_COMPAT_ROOT'], source_root)
                damaged = source_root / (
                    'www/luci-static/resources/view/nxboot/switch.js')
                if damage == 'missing':
                    damaged.unlink()
                elif damage == 'directory':
                    damaged.unlink()
                    damaged.mkdir()
                else:
                    damaged.write_bytes(damaged.read_bytes() + b'\n')
                before = snapshot(root)
                with patch.dict(
                    stage_boot_compat.__globals__,
                    {'BOOT_COMPAT_ROOT': source_root},
                ):
                    with self.assertRaisesRegex(ValueError, expected):
                        stage_boot_compat(root)
                self.assertEqual(snapshot(root), before)

    def test_boot_compat_symlink_source_fails_without_partial_writes(self):
        module = load_stage()
        stage_boot_compat = module['stage_boot_compat']
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            root = tmp_path / 'root'
            root.mkdir()
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            source_root = tmp_path / 'source'
            shutil.copytree(module['BOOT_COMPAT_ROOT'], source_root)
            relative = 'www/luci-static/resources/view/nxboot/switch.js'
            damaged = source_root / relative
            outside = tmp_path / 'outside-switch.js'
            if os.name == 'nt':
                shutil.copy2(damaged, outside)
                damaged.unlink()
            else:
                damaged.rename(outside)
            try:
                os.symlink(outside, damaged)
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
            before = snapshot(root)
            with patch.dict(
                stage_boot_compat.__globals__,
                {'BOOT_COMPAT_ROOT': source_root},
            ):
                with self.assertRaisesRegex(
                    ValueError,
                    'Missing NX302J boot compatibility source',
                ):
                    stage_boot_compat(root)
            self.assertEqual(snapshot(root), before)

    def test_full_stage_aurora_overlay_is_idempotent_and_reports_candidate(self):
        real_run_path = runpy.run_path

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        luci_aurora = real_run_path(str(AURORA_STAGE))
        expected_root = None
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            expected_root = str(root.resolve())
            prepare_full_stage_root(root)
            with patch('runpy.run_path', side_effect=fake_run_path):
                module = real_run_path(str(STAGE_PATH))
                first = module['stage'](root)
                first_state = content_snapshot(root)
                second = module['stage'](root)
                second_state = content_snapshot(root)

            for relative, (payload, mode) in luci_aurora['files']().items():
                target = root / relative
                self.assertEqual(target.read_bytes(), payload, relative)
                if os.name != 'nt':
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode, relative)
            self.assertEqual(first_state, second_state)

        self.assertEqual(first['root'], expected_root)
        self.assertEqual(first['aurora']['root'], expected_root)
        self.assertTrue(first['aurora']['changed'])
        self.assertEqual(
            first['aurora']['missing_overlay_supplied'],
            [
                'www/luci-static/resources/menu-aurora.js',
                'www/luci-static/resources/router-aurora.js',
            ],
        )
        self.assertEqual(
            set(first['aurora']['validated']),
            {
                'www/luci-static/aurora/main.css',
                'usr/share/ucode/luci/template/themes/aurora/header.ut',
                'usr/share/ucode/luci/template/themes/aurora/footer.ut',
            },
        )
        self.assertEqual(set(first['aurora']['targets']), set(luci_aurora['OVERLAY_FILES']))
        self.assertTrue(all(
            item['changed'] for item in first['aurora']['targets'].values()
        ))

        self.assertEqual(second['root'], expected_root)
        self.assertFalse(second['aurora']['changed'])
        self.assertEqual(second['aurora']['missing_overlay_supplied'], [])
        self.assertTrue(all(
            not item['changed'] for item in second['aurora']['targets'].values()
        ))

    def test_stage_aurora_preserves_fix_across_firstboot_aurora_install(self):
        module = load_stage()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            payload = b'pinned-upstream-argon-fixture\n'
            for relative in module['ARGON_BASELINE']:
                put(root, relative, payload)
            put(root, 'opt/e5/ui-packages/'
                'luci-theme-aurora-1.4.0-r20260920.apk', b'aurora-apk\n')
            hashes = {
                relative: hashlib.sha256(payload).hexdigest()
                for relative in module['ARGON_BASELINE']
            }
            with patch.dict(
                module['stage_aurora'].__globals__,
                {'ARGON_BASELINE': hashes},
            ):
                first = module['stage_aurora'](root)
                second = module['stage_aurora'](root)
            self.assertEqual(first['theme'], 'argon-firstboot-aurora')
            self.assertTrue(first['changed'])
            self.assertFalse(second['changed'])
            self.assertEqual(first['validated'], hashes)
            for relative in hashes:
                self.assertEqual((root / relative).read_bytes(), payload)
            admin_css = root / 'www/luci-static/aurora/patches/admin.css'
            self.assertTrue(admin_css.is_file())
            self.assertIn(b'.mud-toasts', admin_css.read_bytes())
            self.assertFalse(
                (root / 'www/luci-static/resources/menu-aurora.js').exists())
            self.assertFalse(
                (root / 'www/luci-static/resources/router-aurora.js').exists())
            (root / next(iter(hashes))).write_bytes(b'tampered\n')
            with patch.dict(
                module['stage_aurora'].__globals__,
                {'ARGON_BASELINE': hashes},
            ):
                with self.assertRaisesRegex(ValueError, 'Argon baseline mismatch'):
                    module['stage_aurora'](root)

    def test_full_stage_rejects_wrong_or_missing_aurora_baseline(self):
        real_run_path = runpy.run_path
        luci_aurora = real_run_path(str(AURORA_STAGE))

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        for damage, expected in (
            ('wrong-hash', 'Aurora baseline mismatch'),
            ('missing-input', 'Missing Aurora input'),
        ):
            with self.subTest(damage=damage), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                prepare_full_stage_root(root)
                header = root / AURORA_BASELINE[1][1]
                if damage == 'wrong-hash':
                    header.write_bytes(header.read_bytes() + b'\n')
                    header_state = header.read_bytes()
                else:
                    header.unlink()
                    header_state = None

                with patch('runpy.run_path', side_effect=fake_run_path):
                    module = real_run_path(str(STAGE_PATH))
                    with self.assertRaisesRegex(ValueError, expected):
                        module['stage'](root)

                if header_state is None:
                    self.assertFalse(header.exists())
                else:
                    self.assertEqual(header.read_bytes(), header_state)
                for target in luci_aurora['OVERLAY_FILES']:
                    self.assertFalse((root / target).exists(), target)

    def test_non_nx302j_profiles_do_not_call_stage_dependencies(self):
        module = load_stage()
        for profile in ('changxing60', 'm8', 'e5', 'unknown'):
            with self.subTest(profile=profile), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                put(root, 'etc/e5/device-profile', profile + '\n')
                before = content_snapshot(root)
                with patch('runpy.run_path') as loader:
                    with self.assertRaisesRegex(ValueError, 'Expected nx302j profile'):
                        module['stage'](root, profile=profile)
                loader.assert_not_called()
                self.assertEqual(content_snapshot(root), before)

    def test_full_stage_integrates_ufi_overlay_once_when_package_exists(self):
        real_run_path = runpy.run_path
        loaded = []

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            loaded.append(path)
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_full_stage_root(root)
            config = put_ufi_tools(root, token=strong_ufi_token())
            config_before = (root / 'var/lib/ufi-tools/config.json').read_bytes()
            with patch('runpy.run_path', side_effect=fake_run_path):
                module = real_run_path(str(STAGE_PATH))
                report = module['stage'](root)

            ufi_stage = (HERE / 'hotspot-compat/stage_ufi.py').resolve()
            hotspot_stage = (HERE / 'hotspot-compat/stage.py').resolve()
            self.assertEqual(loaded.count(ufi_stage), 1)
            self.assertEqual(loaded.count(hotspot_stage), 1)
            self.assertEqual(report['ufi_overlay']['status'], 'integrated')
            self.assertEqual(
                set(report['ufi_overlay']['changed']),
                {
                    UFI_BRIDGE.as_posix(),
                    UFI_ADAPTER.as_posix(),
                    UFI_UI_COMPAT.as_posix(),
                    *(path.as_posix() for path in UFI_DEVICE_FILES),
                },
            )
            self.assertTrue((root / UFI_BRIDGE).is_file())
            self.assertTrue((root / UFI_ADAPTER).is_file())
            self.assertTrue((root / UFI_UI_COMPAT).is_file())
            self.assertTrue((root / HOTSPOT_BOARD).is_file())
            self.assertEqual(
                (root / HOTSPOT).read_bytes(),
                (
                    TOP
                    / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
                ).read_bytes().replace(b'\r\n', b'\n'),
            )
            api = (root / 'usr/share/e5-infoscreen/api.uc').read_bytes()
            self.assertNotIn(b'NX302J_STANDARD_UCI_HOTSPOT_V1', api)
            self.assertNotIn(b'hotspot.runtime()', api)
            for relative in UFI_DEVICE_FILES:
                self.assertTrue((root / relative).is_file(), relative)
            self.assertEqual(
                (root / 'var/lib/ufi-tools/config.json').read_bytes(), config_before)
            self.assertEqual(config['login_token_enabled'], True)

    def test_clean_root_tmp_var_symlink_has_no_legacy_ufi_config(self):
        if os.name == 'nt':
            self.skipTest('symlinks unavailable')
        module = load_stage()
        runtime = module['_load_ufi_runtime_stage']()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            (root / 'tmp').mkdir()
            os.symlink('/tmp', root / 'var')
            with patch.dict(os.environ, {}, clear=False):
                os.environ.pop(runtime['TOKEN_ENV'], None)
                self.assertEqual(
                    module['_ufi_runtime_authentication'](root, runtime),
                    (None, None),
                )

    def test_full_stage_without_ufi_installs_hotspot_runtime_compat_only(self):
        real_run_path = runpy.run_path
        loaded = []

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            loaded.append(path)
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_full_stage_root(root)
            with patch('runpy.run_path', side_effect=fake_run_path):
                module = real_run_path(str(STAGE_PATH))
                report = module['stage'](root)

            self.assertEqual(report['ufi_overlay']['status'], 'hotspot_only')
            self.assertEqual(
                report['ufi_overlay']['reason'], 'UFI-TOOLS package not present')
            self.assertNotIn(
                (HERE / 'hotspot-compat/stage_ufi.py').resolve(), loaded)
            self.assertIn('usr/libexec/unisoc-modem/hotspot.uc',
                          report['ufi_overlay']['hotspot']['files'])
            self.assertTrue((root / HOTSPOT).is_file())
            self.assertTrue((root / HOTSPOT_BOARD).is_file())
            self.assertEqual(
                (root / HOTSPOT).read_bytes(),
                (
                    TOP
                    / 'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc'
                ).read_bytes().replace(b'\r\n', b'\n'),
            )
            self.assertFalse((root / UFI_BRIDGE).exists())
            self.assertFalse((root / UFI_ADAPTER).exists())

    def test_ufi_package_detection_rejects_empty_directory_and_dangling_link(self):
        module = load_stage()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            package = root / 'usr/lib/ufi-tools/ufitools'
            package.mkdir(parents=True)
            self.assertFalse(module['_ufi_tools_present'](root))

            package.rmdir()
            if not hasattr(os, 'symlink'):
                self.skipTest('symlinks unavailable')
            try:
                os.symlink(root / 'missing-ufi-package', package,
                           target_is_directory=True)
            except (OSError, NotImplementedError) as exc:
                self.skipTest('symlinks unavailable: ' + str(exc))
            self.assertFalse(module['_ufi_tools_present'](root))

    def test_full_stage_rejects_noncompliant_ufi_auth_before_overlay(self):
        real_run_path = runpy.run_path
        cases = (
            ('disabled', dict(enabled=False, token=strong_ufi_token()), 'must be true'),
            (
                'weak',
                dict(
                    enabled=True,
                    token=(
                        '8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6'
                        'f2ab448a918'
                    ),
                ),
                'weak login_token',
            ),
        )

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        for label, options, expected in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                prepare_full_stage_root(root)
                put_ufi_tools(root, **options)
                config_before = (root / 'var/lib/ufi-tools/config.json').read_bytes()
                with patch('runpy.run_path', side_effect=fake_run_path):
                    module = real_run_path(str(STAGE_PATH))
                    with self.assertRaisesRegex(ValueError, expected):
                        module['stage'](root)

                self.assertFalse((root / UFI_BRIDGE).exists())
                self.assertFalse((root / UFI_ADAPTER).exists())
                self.assertEqual(
                    (root / 'var/lib/ufi-tools/config.json').read_bytes(),
                    config_before,
                )

    def test_full_stage_rejects_unknown_ufi_auth_baseline_without_partial_overlay(self):
        real_run_path = runpy.run_path

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            prepare_full_stage_root(root)
            put_ufi_tools(root, token=strong_ufi_token())
            auth = root / 'usr/lib/ufi-tools/ufitools/auth.py'
            auth.write_bytes(auth.read_bytes() + b'\n# modified baseline\n')
            ui_compat = root / 'usr/lib/ufi-tools/ufitools/api/ui_compat.py'
            ui_compat_before = ui_compat.read_bytes()
            with patch('runpy.run_path', side_effect=fake_run_path):
                module = real_run_path(str(STAGE_PATH))
                with self.assertRaisesRegex(
                    ValueError, 'auth.py source sha256'
                ):
                    module['stage'](root)

            self.assertFalse((root / UFI_BRIDGE).exists())
            self.assertFalse((root / UFI_ADAPTER).exists())
            self.assertEqual(ui_compat.read_bytes(), ui_compat_before)

    def test_changxing60_stage_keeps_its_own_outputs_without_nx_aurora_overlay(self):
        real_run_path = runpy.run_path
        changxing = real_run_path(str(HERE.parent / 'changxing60/stage.py'))
        loaded = []

        def fake_run_path(path, *args, **kwargs):
            path = Path(path).resolve()
            loaded.append(path)
            if path == (HERE.parent / 'm8/stage.py').resolve():
                return {'stage': lambda target, *, profile='m8': None}
            if path == (HERE.parent / 'common/stage-ufs.py').resolve():
                return {'stage': lambda target: None}
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'changxing60\n')
            (root / 'etc/init.d').mkdir(parents=True, exist_ok=True)
            (root / 'etc/rc.d').mkdir(parents=True, exist_ok=True)
            put(
                root,
                'usr/libexec/e5-infoscreen/session',
                (HERE.parent / 'common/infoscreen/base/session').read_text(encoding='utf-8'),
            )
            put_ufi_tools(root, token=strong_ufi_token())
            sentinel = put(
                root,
                'www/luci-static/aurora/patches/admin.css',
                b'keep-changxing60-output\n',
            )
            with patch('runpy.run_path', side_effect=fake_run_path):
                changxing['stage'](root)

            self.assertNotIn(AURORA_STAGE.resolve(), loaded)
            self.assertNotIn(
                (HERE / 'hotspot-compat/stage_ufi.py').resolve(), loaded)
            self.assertEqual(sentinel.read_bytes(), b'keep-changxing60-output\n')
            self.assertFalse(
                (root / 'www/luci-static/resources/menu-aurora.js').exists()
            )
            self.assertFalse(
                (root / 'www/luci-static/resources/router-aurora.js').exists()
            )
            self.assertFalse((root / UFI_BRIDGE).exists())
            self.assertFalse((root / UFI_ADAPTER).exists())
            self.assertEqual(
                (root / 'etc/modules.d/42-changxing60-touch').read_text(),
                'spi-sprd\naxs15205\n',
            )

    def test_shared_nv_runtime_is_deterministic_and_repairs_retired_mu300_links(self):
        module = load_stage()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/profile.d/mu300.sh', 'export PATH=$PATH:/opt/mu300/bin\n')
            put(
                root,
                'etc/profile.d/mu300-update.sh',
                '[ -s /etc/mu300/user-packages/note ] && cat /etc/mu300/user-packages/note\n',
            )
            put(root, 'etc/init.d/nx302j-identity', 'legacy identity\n')
            put(root, 'etc/rc.d/S11nx302j-identity', 'legacy link\n')
            put(root, 'etc/init.d/nx-debug-window', 'legacy debug window\n')
            put(root, 'etc/rc.d/S99nx-debug-window', 'legacy link\n')
            symlink_ready = True
            try:
                link = root / 'usr/bin/od'
                link.parent.mkdir(parents=True, exist_ok=True)
                os.symlink('/opt/mu300/bin/busybox', link)
            except (OSError, NotImplementedError):
                symlink_ready = False

            removed = module['cleanup_legacy_mu300_runtime'](root)
            self.assertEqual(
                set(removed),
                {
                    'etc/profile.d/mu300.sh',
                    'etc/profile.d/mu300-update.sh',
                    'etc/init.d/nx302j-identity',
                    'etc/rc.d/S11nx302j-identity',
                    'etc/init.d/nx-debug-window',
                    'etc/rc.d/S99nx-debug-window',
                },
            )
            changed = module['stage_busybox_applets'](root)
            self.assertIn('usr/bin/od', changed)
            self.assertTrue(os.path.lexists(root / 'usr/bin/od'))
            if symlink_ready:
                self.assertTrue((root / 'usr/bin/od').is_symlink())
                self.assertEqual(
                    os.readlink(root / 'usr/bin/od').replace('\\', '/'),
                    '/opt/e5/bin/busybox',
                )

            first = module['stage_shared_nv_runtime'](root)
            self.assertIn('opt/e5/vendor-start.sh', first)
            vendor = (root / 'opt/e5/vendor-start.sh').read_bytes()
            self.assertNotIn(b'\r', vendor)
            self.assertEqual(len(vendor), 6549)
            self.assertEqual(
                hashlib.sha256(vendor).hexdigest(),
                '8975dc52c0c180d130f40089d98624ec269b0df3e26469fccff4290f614a39f2',
            )
            self.assertIn(b'nr_fixnv*|nr_runtimenv*', vendor)
            self.assertIn(b'for p in nr_modem nr_phy;', vendor)
            self.assertIn(
                b'mount --bind /run/e5-bootconfig.android "$A/proc/bootconfig"',
                vendor,
            )
            self.assertIn(b'touch /run/e5-vendor-prepared', vendor)
            service = (root / 'etc/init.d/e5-vendor').read_text(encoding='utf-8')
            self.assertIn('/opt/e5/t551m-nv-prepare || return 1', service)
            self.assertIn('/run/e5-vendor-prepared', service)
            self.assertIn('/opt/e5/t551m-nv-stop quiesce', service)
            self.assertIn('/opt/e5/t551m-nv-stop detach', service)

            state = content_snapshot(root)
            second = module['stage_shared_nv_runtime'](root)
            self.assertEqual(second, ())
            self.assertEqual(content_snapshot(root), state)

    def test_native_modem_defaults_migrate_legacy_owner_and_protocol(self):
        module = load_stage()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(
                root,
                'etc/config/unisoc_modem',
                "config core 'main'\n"
                "\toption at_backend 'auto'\n"
                "\toption at_port '/dev/stty_nr1'\n"
                "\toption at_command '/usr/libexec/unisoc-modem/nx-mm-at'\n"
                "\toption replay_timeout '0'\n",
            )
            put(
                root,
                'www/luci-static/resources/protocol/modemmanager.js',
                b"o.value('custom','custom');\n",
            )
            changed = []
            module['_stage_native_modem_defaults'](root, changed)
            modem = (root / 'etc/config/unisoc_modem').read_text(encoding='utf-8')
            self.assertIn("\toption at_backend 'custom'\n", modem)
            self.assertIn("\toption at_port '/dev/stty_nr2'\n", modem)
            self.assertIn(
                "\toption at_command '/usr/libexec/unisoc-modem/t551m-at'\n",
                modem,
            )
            self.assertIn("\toption replay_timeout '90'\n", modem)
            protocol = (
                root / 'www/luci-static/resources/protocol/modemmanager.js'
            ).read_text(encoding='utf-8')
            self.assertIn("o.value('keep'", protocol)
            self.assertTrue((root / 'etc/config/e5-sim').is_file())
            adapter = (
                root / 'usr/libexec/unisoc-battery/adapter.uc'
            ).read_text(encoding='utf-8')
            self.assertIn('/etc/e5/device-profile', adapter)
            self.assertIn("snapshot(root, ['sc27xx-fgu', 'battery'])", adapter)
            notify = (root / 'etc/config/e5-notify').read_text(encoding='utf-8')
            self.assertIn("option sound '0'", notify)
            self.assertIn("config forward 'forward'", notify)
            self.assertEqual(
                {
                    'etc/config/unisoc_modem',
                    'www/luci-static/resources/protocol/modemmanager.js',
                    'etc/config/e5-sim',
                    'etc/config/e5-notify',
                    'usr/libexec/unisoc-battery/adapter.uc',
                },
                set(changed),
            )
            before = content_snapshot(root)
            second = []
            module['_stage_native_modem_defaults'](root, second)
            self.assertEqual(second, [])
            self.assertEqual(content_snapshot(root), before)

    def test_infoscreen_rc_links_replaces_package_cage_kiosk(self):
        if os.name == 'nt':
            self.skipTest('symlinks unavailable')
        module = runpy.run_path(
            str(TOP / 'devices/common/infoscreen/stage.py'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            rc = root / 'etc/rc.d'
            rc.mkdir(parents=True)
            (rc / 'S99cage').symlink_to('../init.d/cage')
            (rc / 'K01cage').symlink_to('../init.d/cage')

            module['stage_rc_links'](root)

            self.assertFalse((rc / 'S99cage').exists())
            self.assertFalse((rc / 'K01cage').exists())
            link = rc / 'S95e5-infoscreen'
            self.assertTrue(link.is_symlink())
            self.assertEqual(link.readlink(), Path('../init.d/e5-infoscreen'))

            module['stage_rc_links'](root)
            self.assertTrue(link.is_symlink())

    def test_screen_power_paths_use_nx_driver_names_without_touching_upstream(self):
        module = load_stage()
        common = runpy.run_path(
            str(TOP / 'devices/common/infoscreen/stage.py'))
        sources = common['sources']()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'usr/share/e5-infoscreen/api.uc', sources['api.uc'])
            put(root, 'usr/share/e5-infoscreen/settings.uc',
                sources['settings.uc'])
            report = module['stage_screen_power_paths'](root)
            self.assertEqual(
                set(report['changed']),
                {
                    'usr/share/e5-infoscreen/api.uc',
                    'usr/share/e5-infoscreen/settings.uc',
                    'usr/libexec/nx302j/modem-cell-cache',
                },
            )
            api = (root / 'usr/share/e5-infoscreen/api.uc').read_text(
                encoding='utf-8')
            settings = (
                root / 'usr/share/e5-infoscreen/settings.uc'
            ).read_text(encoding='utf-8')
            self.assertIn(module['SCREEN_POWER_MARKER'], api)
            self.assertIn('/sys/class/power_supply/sc27xx-fgu/', api)
            self.assertIn('/sys/class/power_supply/bq256xx-charger/online', api)
            self.assertNotIn('/sys/class/power_supply/battery/', api)
            self.assertIn('/run/e5-charge.json', api)
            self.assertNotIn('/tmp/run/e5-charge/stopped', api)
            self.assertIn('capacity != null && capacity > 100 ? 100 : capacity',
                          api)
            self.assertIn('function lan_ipv4()', api)
            self.assertIn("cursor().get('network', 'lan', 'ipaddr')", api)
            self.assertIn('lan_ip: lan_ipv4()', api)
            self.assertNotIn("lan_ip: '192.168.9.1'", api)
            self.assertIn(module['SCREEN_API_PERF_MARKER'], api)
            self.assertIn('const MODEM_CELL_TTL = 30;', api)
            self.assertIn('function cached_sim_signal()', api)
            self.assertIn('function cached_modem_cells()', api)
            self.assertIn('cached_sim_signal() ??', api)
            self.assertIn('let cells = cached_modem_cells();', api)
            self.assertNotIn(
                "let cells = sh_json('mmcli -J -m any --timeout=5 "
                "--get-cell-info 2>/dev/null')",
                api,
            )
            helper = root / 'usr/libexec/nx302j/modem-cell-cache'
            self.assertTrue(helper.is_file())
            if os.name != 'nt':
                self.assertTrue(helper.stat().st_mode & 0o111)
            helper_text = helper.read_text(encoding='utf-8')
            self.assertIn('mmcli -J -m any --timeout=5 --get-cell-info',
                          helper_text)
            self.assertIn('modem-cell-raw.json', helper_text)
            self.assertIn('/sys/class/power_supply/sc27xx-fgu/current_now',
                          settings)
            self.assertNotIn('/sys/class/power_supply/battery/current_now',
                             settings)
            self.assertEqual(
                module['stage_screen_power_paths'](root)['changed'], ())
        with tempfile.TemporaryDirectory() as tmp:
            report = module['stage_screen_power_paths'](Path(tmp))
            self.assertEqual(report['status'], 'skipped')


if __name__ == '__main__':
    unittest.main()
