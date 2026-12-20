#!/usr/bin/env python3
"""Offline NX302J infoscreen staging checks; no device or network access."""
import json
import os
from pathlib import Path
import runpy
import tempfile
import unittest
from unittest.mock import patch

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
MODULE_PATH = HERE / 'infoscreen.py'
BASE_SESSION = TOP / 'devices/common/infoscreen/base/session'
BUILD_NATIVE = TOP / 'devices/common/build-screen-native.py'


def load_module():
    return runpy.run_path(str(MODULE_PATH))


def put(root, name, data):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode('utf-8') if isinstance(data, str) else data)
    return path


def snapshot(root):
    state = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes())
    return state


class InfoscreenConstants(unittest.TestCase):
    def test_panel_geometry_matches_device_tree_and_scale(self):
        module = load_module()
        self.assertEqual(module['PROFILE'], 'nx302j')
        self.assertEqual(module['PANEL'], 'td4160')
        self.assertEqual(
            module['PANEL_NODE'],
            '/lcds/lcd_td4160_huaying_huajiacai_6p56_omnivision')
        self.assertEqual(module['NATIVE_PIXELS'], (720, 1612))
        self.assertEqual(module['LOGICAL_PIXELS'], (360, 806))
        self.assertEqual(module['SCREEN_SCALE'], '2.0')
        scale = float(module['SCREEN_SCALE'])
        self.assertEqual(
            tuple(int(value / scale) for value in module['NATIVE_PIXELS']),
            module['LOGICAL_PIXELS'])

    def test_profile_distinguishes_ui_from_release(self):
        profile = json.loads(
            (HERE / 'profile.json').read_text(encoding='utf-8'))
        self.assertFalse(profile['release_ready'])
        self.assertFalse(profile['installation_hardware_verified'])
        for key in ('display_drm', 'touch_input'):
            self.assertTrue(profile['verified_7_2_8'][key])
        self.assertTrue(profile['verified']['display_drm'])
        self.assertTrue(profile['trial']['panel_lock_screen_camera_verified'])
        self.assertTrue(profile['verified']['touch_input'])
        self.assertFalse(profile['trial']['touch_cold_boot_verified'])


class SessionScale(unittest.TestCase):
    def test_scale_session_is_exact_and_idempotent(self):
        module = load_module()
        base = BASE_SESSION.read_text(encoding='utf-8')
        scaled = module['scale_session'](base)
        command = module['COG_COMMAND']
        self.assertEqual(scaled.count(command), 1)
        self.assertEqual(scaled.count('--scale='), 1)
        self.assertEqual(scaled.count('--scale=2.0'), 1)
        self.assertIn(command + ' --scale=2.0 \\', scaled)
        self.assertEqual(module['scale_session'](scaled), scaled)

    def test_scale_session_rejects_foreign_or_duplicate_scale(self):
        module = load_module()
        base = BASE_SESSION.read_text(encoding='utf-8')
        command = module['COG_COMMAND']
        bad_inputs = (
            base.replace(command, command + ' --scale=1.25', 1),
            module['scale_session'](base).replace(
                command + ' --scale=2.0',
                command + ' --scale=2.0 --scale=2.0',
                1),
            base.replace(command, '/usr/bin/other-browser', 1),
            base + '\n' + command + '\n',
        )
        for text in bad_inputs:
            with self.subTest(text=text[:120]):
                with self.assertRaises(ValueError):
                    module['scale_session'](text)


class ProfileBoundary(unittest.TestCase):
    def test_nx302j_reaches_shared_network_setup(self):
        shared = HERE.parent / 't551m'
        module = runpy.run_path(str(shared / 'network-startup.py'))
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            with patch.dict(module['patch_root'].__globals__,
                            patch_vendor_startup=lambda root: (_ for _ in ()).throw(RuntimeError('reached vendor'))):
                with self.assertRaisesRegex(RuntimeError, 'reached vendor'):
                    module['patch_root'](root, profile='m8')
            ui = runpy.run_path(str(shared / 'ui.py'))
            with patch('runpy.run_path', return_value={'patch_root': module['patch_root']}) as loader:
                with patch.dict(module['patch_root'].__globals__,
                                patch_vendor_startup=lambda root: (_ for _ in ()).throw(RuntimeError('reached vendor'))):
                    with self.assertRaisesRegex(RuntimeError, 'reached vendor'):
                        ui['stage'](root, profile='m8')
                self.assertEqual(Path(loader.call_args.args[0]).name,'network-startup.py')

    def test_wrong_or_missing_profile_is_rejected_before_writes(self):
        module = load_module()
        for marker in (None, 'changxing60\n', 'e5\n'):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root = Path(tmp)
                if marker is not None:
                    put(root, 'etc/e5/device-profile', marker)
                put(root, 'etc/config/e5-infoscreen', b'user screen settings\n')
                before = snapshot(root)
                with self.assertRaisesRegex(ValueError, 'profile'):
                    module['stage'](root)
                self.assertEqual(snapshot(root), before)
                with self.assertRaisesRegex(ValueError, 'profile'):
                    module['stage_screen'](root)
                self.assertEqual(snapshot(root), before)

    def test_wrong_profile_argument_is_rejected_before_writes(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'profile'):
                module['stage'](root, profile='changxing60')
            self.assertEqual(snapshot(root), before)


class StageScreen(unittest.TestCase):
    def test_stage_screen_applies_once_and_refuses_foreign_scale(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            session = put(
                root, module['SESSION_PATH'],
                BASE_SESSION.read_bytes())
            module['stage_screen'](root)
            first = session.read_bytes()
            module['stage_screen'](root)
            self.assertEqual(session.read_bytes(), first)
            text = first.decode('utf-8')
            self.assertEqual(text.count('--scale=2.0'), 1)
            self.assertEqual(text.count('--scale='), 1)

            foreign = BASE_SESSION.read_bytes().replace(
                module['COG_COMMAND'].encode('ascii'),
                (module['COG_COMMAND'] + ' --scale=1.25').encode('ascii'),
                1)
            session.write_bytes(foreign)
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'scale'):
                module['stage_screen'](root)
            self.assertEqual(snapshot(root), before)


class StandaloneStage(unittest.TestCase):
    def test_standalone_stage_uses_shared_ui_and_preserves_user_data(self):
        module = load_module()
        real_run_path = runpy.run_path
        native_calls = []

        def fake_run_path(path, *args, **kwargs):
            if Path(path).resolve() == BUILD_NATIVE.resolve():
                native_calls.append(Path(path).resolve())
                return {
                    'build': lambda: {},
                    'route_manifest': lambda: b'{}\n',
                }
            return real_run_path(path, *args, **kwargs)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'etc/config/e5-infoscreen', b'user screen settings\n')
            put(root, 'etc/e5-infoscreen/wallpapers/desktop.png',
                b'user wallpaper\n')
            put(root, 'etc/e5-infoscreen/plugins/own/main.js',
                b'user plugin\n')
            capability = (
                b'{"profile":"nx302j","status":"bringup",'
                b'"hardware_validation":"pending"}\n')
            put(root, 'etc/e5/feature-port.json', capability)

            with patch('runpy.run_path', side_effect=fake_run_path):
                module['stage'](root)
                first = snapshot(root)
                module['stage'](root)
                second = snapshot(root)

            self.assertEqual(len(native_calls), 2)
            self.assertEqual(second, first)
            self.assertEqual(
                (root / 'etc/config/e5-infoscreen').read_bytes(),
                b'user screen settings\n')
            self.assertEqual(
                (root / 'etc/e5-infoscreen/wallpapers/desktop.png').read_bytes(),
                b'user wallpaper\n')
            self.assertEqual(
                (root / 'etc/e5-infoscreen/plugins/own/main.js').read_bytes(),
                b'user plugin\n')
            self.assertEqual(
                (root / 'etc/e5/feature-port.json').read_bytes(),
                capability)

            for name in (
                'usr/share/e5-infoscreen/www/index.html',
                'usr/share/e5-infoscreen/www/app.js',
                'usr/share/e5-infoscreen/www/mobile.js',
                'usr/share/e5-infoscreen/www/sdk/e5.js',
                'usr/share/e5-infoscreen/LICENSE.t551m',
                'usr/libexec/e5-infoscreen/session',
                'usr/libexec/e5-infoscreen/output-power',
                'etc/init.d/e5-infoscreen',
                *('usr/share/e5-infoscreen/builtin/phone/' + item for item in
                  ('index.html', 'phone.js', 'phone.css', 'manifest.json', 'backend.uc', 'voice.uc')),
            ):
                self.assertTrue((root / name).is_file(), name)
            self.assertTrue((root / 'usr/share/e5-infoscreen/www/plugins/phone').is_symlink())

            session = (
                root / 'usr/libexec/e5-infoscreen/session'
            ).read_text(encoding='utf-8')
            self.assertEqual(session.count(module['COG_COMMAND']), 1)
            self.assertEqual(session.count('--scale=2.0'), 1)
            self.assertEqual(session.count('--scale='), 1)
            self.assertIn(
                '/usr/bin/cog -P wl --bg-color=black --scale=2.0 \\',
                session)


if __name__ == '__main__':
    unittest.main()
