#!/usr/bin/env python3
"""Offline checks for the NX302J 6.18 Panfrost launch adapter."""

import io
import os
from pathlib import Path
import runpy
import stat
import subprocess
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
GPU_PATH = HERE / 'gpu-lts.py'
BASE_SESSION = TOP / 'devices/common/infoscreen/base/session'
PANFROST_LIB = '/opt/nx-panfrost/lib'
PANFROST_DRI_DIR = '/opt/nx-panfrost/lib/dri'


def load_stage_module():
    return runpy.run_path(str(GPU_PATH))


def put(root, name, data, mode=None):
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data.encode('utf-8') if isinstance(data, str) else data)
    if mode is not None:
        path.chmod(mode)
    return path


def snapshot(root):
    state = {}
    for path in sorted(root.rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = (
                'file', path.read_bytes(), stat.S_IMODE(path.stat().st_mode))
    return state


def make_root(tmp):
    root = Path(tmp)
    put(root, 'etc/e5/device-profile', 'nx302j\n', 0o644)
    upstream = BASE_SESSION.read_bytes().replace(b'\r\n', b'\n')
    # Exercise the real NX302J scaled session produced by infoscreen.py.
    infoscreen = runpy.run_path(str(HERE / 'infoscreen.py'))
    upstream = infoscreen['scale_session'](upstream.decode('utf-8')).encode('utf-8')
    put(root, 'usr/libexec/e5-infoscreen/session', upstream, 0o755)
    return root, upstream


def load_launcher(root):
    return runpy.run_path(str(root / 'usr/libexec/e5-infoscreen/session'))


def make_drm_fixture(base, name='renderD128', driver='panfrost',
                     declared='226:128'):
    dev_dir = base / 'dev/dri'
    sys_dir = base / 'sys/class/drm'
    dev_dir.mkdir(parents=True, exist_ok=True)
    node = dev_dir / name
    node.write_bytes(b'node placeholder')
    if driver is not None:
        device = sys_dir / name / 'device'
        device.mkdir(parents=True, exist_ok=True)
        (device / 'driver').write_text(driver + '\n', encoding='utf-8')
    if declared is not None:
        sys_node = sys_dir / name
        sys_node.mkdir(parents=True, exist_ok=True)
        (sys_node / 'dev').write_text(declared + '\n', encoding='ascii')
    return dev_dir, sys_dir, node


class StageInstallation(unittest.TestCase):
    def test_install_preserves_upstream_script_and_is_idempotent(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp:
            root, upstream = make_root(tmp)
            module['stage_gpu'](root)
            first = snapshot(root)

            session = root / module['SESSION_PATH']
            backup = root / module['UPSTREAM_SESSION_PATH']
            text = session.read_text(encoding='utf-8')
            self.assertIn(module['LAUNCHER_MARKER'], text)
            self.assertTrue(text.startswith('#!/usr/bin/python3\n'))
            self.assertNotIn('/usr/bin/cage -d', text)
            self.assertNotIn('/usr/bin/cog -P wl', text)
            self.assertEqual(backup.read_bytes(), upstream)
            self.assertIn('--scale=2.0', backup.read_text(encoding='utf-8'))
            compile(text, str(session), 'exec')
            if os.name != 'nt':
                self.assertEqual(stat.S_IMODE(session.stat().st_mode), 0o755)
                self.assertEqual(stat.S_IMODE(backup.stat().st_mode), 0o755)

            module['stage'](root)
            module['stage_gpu'](root)
            self.assertEqual(snapshot(root), first)

    def test_wrong_missing_or_non_nx302j_profile_is_rejected_before_writes(self):
        module = load_stage_module()
        for marker in (None, 'changxing60\n', ''):
            with self.subTest(marker=marker), tempfile.TemporaryDirectory() as tmp:
                root, _ = make_root(tmp)
                profile = root / 'etc/e5/device-profile'
                if marker is None:
                    profile.unlink()
                else:
                    profile.write_text(marker, encoding='utf-8')
                before = snapshot(root)
                with self.assertRaisesRegex(ValueError, 'profile'):
                    module['stage_gpu'](root)
                self.assertEqual(snapshot(root), before)

    def test_filesystem_root_is_rejected(self):
        module = load_stage_module()
        anchor = Path(Path.cwd().anchor)
        with self.assertRaisesRegex(ValueError, 'filesystem root'):
            module['stage_gpu'](anchor)

    def test_missing_or_foreign_session_is_rejected_without_writes(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'Missing'):
                module['stage_gpu'](root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'usr/libexec/e5-infoscreen/session',
                '#!/bin/sh\nexec /usr/bin/other\n', 0o755)
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'Cage'):
                module['stage_gpu'](root)
            self.assertEqual(snapshot(root), before)

    def test_foreign_backup_is_not_overwritten(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = make_root(tmp)
            backup = put(root, 'usr/libexec/e5-infoscreen/session.upstream',
                         '#!/bin/sh\necho user file\n', 0o755)
            before = snapshot(root)
            with self.assertRaises(ValueError):
                module['stage_gpu'](root)
            self.assertEqual(backup.read_text(encoding='utf-8'),
                             '#!/bin/sh\necho user file\n')
            self.assertEqual(snapshot(root), before)

    def test_validate_and_install_accept_crlf_upstream_session(self):
        module = load_stage_module()
        upstream = BASE_SESSION.read_bytes()
        if b'\r\n' not in upstream:
            upstream = upstream.replace(b'\n', b'\r\n')
        module['validate_upstream_session'](upstream)

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            put(root, 'etc/e5/device-profile', 'nx302j\n')
            put(root, 'usr/libexec/e5-infoscreen/session', upstream, 0o755)
            module['stage_gpu'](root)
            self.assertEqual(
                (root / module['UPSTREAM_SESSION_PATH']).read_bytes(),
                upstream)

    def test_symlinked_session_escape_is_rejected(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp, \
                tempfile.TemporaryDirectory() as outside_tmp:
            root, upstream = make_root(tmp)
            outside = put(Path(outside_tmp), 'session', upstream, 0o755)
            session = root / module['SESSION_PATH']
            session.unlink()
            try:
                session.symlink_to(outside)
            except OSError as exc:
                self.skipTest('symlink creation unavailable: ' + str(exc))
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'symlink'):
                module['stage_gpu'](root)
            self.assertEqual(snapshot(root), before)
            self.assertEqual(outside.read_bytes(), upstream)

    def test_launcher_without_upstream_backup_is_rejected(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp:
            root, _ = make_root(tmp)
            module['stage_gpu'](root)
            (root / module['UPSTREAM_SESSION_PATH']).unlink()
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, 'without its upstream'):
                module['stage_gpu'](root)
            self.assertEqual(snapshot(root), before)

    def test_failed_replacement_keeps_original_session_and_cleans_temp(self):
        module = load_stage_module()
        real_replace = os.replace

        def fail_session_once(src, dst):
            if Path(dst).name == 'session':
                raise OSError('injected replacement failure')
            return real_replace(src, dst)

        with tempfile.TemporaryDirectory() as tmp:
            root, upstream = make_root(tmp)
            session = root / module['SESSION_PATH']
            backup = root / module['UPSTREAM_SESSION_PATH']
            with patch('os.replace', side_effect=fail_session_once):
                with self.assertRaisesRegex(OSError, 'injected'):
                    module['stage_gpu'](root)
            self.assertEqual(session.read_bytes(), upstream)
            self.assertFalse(backup.exists())
            leftovers = [p.name for p in session.parent.iterdir()
                         if p.name.endswith('.tmp')]
            self.assertEqual(leftovers, [])


class RuntimeDetection(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fixture, _ = make_root(self.root / 'offline-root')
        module = load_stage_module()
        module['stage_gpu'](self.fixture)
        self.launcher = load_launcher(self.fixture)

    def tearDown(self):
        self.temp.cleanup()

    def test_regular_file_card_and_mali_are_not_render_nodes(self):
        fixture = self.root / 'drm-fake'
        dev_dir, sys_dir, node = make_drm_fixture(fixture, 'renderD128')
        self.assertIsNone(self.launcher['_render_node_number'](node))
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            readlink=lambda path: '.../drivers/panfrost',
        ))

    def test_render_node_number_accepts_only_non_symlink_character_device(self):
        char = SimpleNamespace(st_mode=stat.S_IFCHR | 0o600, st_rdev=12345)
        link = SimpleNamespace(st_mode=stat.S_IFLNK | 0o777, st_rdev=12345)

        def missing(path):
            raise FileNotFoundError(path)

        with patch.object(os, 'major', create=True, return_value=226), \
                patch.object(os, 'minor', create=True, return_value=128):
            self.assertEqual(
                self.launcher['_render_node_number'](
                    'renderD128', lstat=lambda path: char),
                (226, 128))
            self.assertIsNone(self.launcher['_render_node_number'](
                'renderD128', lstat=lambda path: link))
            self.assertIsNone(self.launcher['_render_node_number'](
                'renderD128', lstat=missing))

        dev_dir, sys_dir, _ = make_drm_fixture(
            self.root / 'drm-card', 'card0', 'panfrost', '226:0')
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 0),
            readlink=lambda path: '.../drivers/panfrost',
        ))
        (dev_dir.parent / 'mali0').write_bytes(b'legacy')
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (10, 60),
            readlink=lambda path: '.../drivers/panfrost',
        ))

    def test_panfrost_render_node_requires_driver_and_device_number(self):
        fixture = self.root / 'drm-ok'
        dev_dir, sys_dir, node = make_drm_fixture(fixture)
        found = self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '../../../bus/platform/drivers/panfrost',
        )
        self.assertEqual(found, node)

        other_root = self.root / 'drm-vgem'
        dev_dir, sys_dir, _ = make_drm_fixture(other_root, driver='vgem')
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '../../../bus/platform/drivers/vgem',
        ))

        mismatch_root = self.root / 'drm-mismatch'
        dev_dir, sys_dir, _ = make_drm_fixture(
            mismatch_root, declared='226:129')
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '../../../bus/platform/drivers/panfrost',
        ))

        bad_dev_root = self.root / 'drm-bad-dev'
        dev_dir, sys_dir, _ = make_drm_fixture(bad_dev_root, declared='bad')
        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '../../../bus/platform/drivers/panfrost',
        ))

    def test_unreadable_driver_is_rejected(self):
        fixture = self.root / 'drm-nodriver'
        dev_dir, sys_dir, _ = make_drm_fixture(fixture, driver=None)

        def missing(path):
            raise FileNotFoundError(path)

        self.assertIsNone(self.launcher['find_panfrost_render_node'](
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            node_number=lambda path: (226, 128),
            readlink=missing,
        ))


class EnvironmentAndExec(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fixture, _ = make_root(self.root / 'offline-root')
        module = load_stage_module()
        module['stage_gpu'](self.fixture)
        self.launcher = load_launcher(self.fixture)

    def tearDown(self):
        self.temp.cleanup()

    def test_environment_drops_legacy_forced_values_and_selects_panfrost_mesa(self):
        original = {
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'LIBGL_ALWAYS_INDIRECT': 'true',
            'GALLIUM_DRIVER': 'virpipe',
            'MESA_LOADER_DRIVER_OVERRIDE': 'softpipe',
            'VTEST_SOCKET_NAME': '/usr/lib/nxv/sock',
            'WEBKIT_WEBGL_DISABLE_GBM': '1',
            'WLR_RENDERER': 'pixman',
            'WLR_RENDERER_ALLOW_SOFTWARE': '1',
            'WEBKIT_DISABLE_COMPOSITING_MODE': '1',
            'WEBKIT_SKIA_ENABLE_CPU_RENDERING': '1',
            'WEBKIT_SKIA_GPU_PAINTING_THREADS': '4',
            'NX_WLR_WORKER': '1',
            'NX_WEBKIT_GPU': '1',
            'NX_CAGE_GPU': '1',
            'LD_PRELOAD': (
                '/opt/nx-e5/nx-wlr.so:libudev.so.1:'
                '/opt/nx-e5/nx-blit.so:nx-touch-class.so'),
            'LD_LIBRARY_PATH': (
                '/opt/nx-e5/virgl/usr/lib:/usr/local/lib:'
                '/opt/nx-panfrost/lib:/opt/nx-panfrost/lib/dri'),
            'LIBGL_DRIVERS_PATH': '/usr/lib/dri',
            'XDG_RUNTIME_DIR': '/tmp/run/e5-infoscreen',
            'WAYLAND_DISPLAY': 'wayland-1',
            'LIBSEAT_BACKEND': 'seatd',
            'WLR_BACKENDS': 'drm,libinput',
            'XKB_DEFAULT_LAYOUT': 'us',
            'TZ': 'Asia/Shanghai',
            'HOME': '/tmp/run/e5-infoscreen',
        }
        before = dict(original)
        env = self.launcher['panfrost_environment'](original)
        self.assertEqual(original, before)

        for name in (
                'LIBGL_ALWAYS_SOFTWARE', 'LIBGL_ALWAYS_INDIRECT',
                'GALLIUM_DRIVER', 'MESA_LOADER_DRIVER_OVERRIDE',
                'VTEST_SOCKET_NAME', 'WEBKIT_WEBGL_DISABLE_GBM',
                'WLR_RENDERER_ALLOW_SOFTWARE',
                'WEBKIT_DISABLE_COMPOSITING_MODE',
                'WEBKIT_SKIA_ENABLE_CPU_RENDERING',
                'NX_WLR_WORKER', 'NX_WEBKIT_GPU', 'NX_CAGE_GPU'):
            self.assertNotIn(name, env)
        self.assertEqual(env['WLR_RENDERER'], 'gles2')
        self.assertEqual(env['WEBKIT_SKIA_GPU_PAINTING_THREADS'], '1')
        self.assertEqual(self.launcher['PANFROST_LIB'], PANFROST_LIB)
        self.assertEqual(self.launcher['PANFROST_DRI_DIR'], PANFROST_DRI_DIR)
        self.assertEqual(
            self.launcher['PANFROST_DRI_FILE'],
            PANFROST_DRI_DIR + '/panfrost_dri.so')
        self.assertEqual(env['LIBGL_DRIVERS_PATH'], PANFROST_DRI_DIR)
        self.assertEqual(
            env['LD_LIBRARY_PATH'],
            PANFROST_LIB + ':/usr/local/lib')
        self.assertNotIn('virgl', env['LD_LIBRARY_PATH'])
        self.assertEqual(
            env['LD_PRELOAD'],
            'libudev.so.1:nx-touch-class.so')
        for name in (
                'XDG_RUNTIME_DIR', 'WAYLAND_DISPLAY', 'LIBSEAT_BACKEND',
                'WLR_BACKENDS', 'XKB_DEFAULT_LAYOUT', 'TZ', 'HOME'):
            self.assertEqual(env[name], original[name])

    def test_preload_only_legacy_entries_is_removed(self):
        env = self.launcher['panfrost_environment']({
            'LD_PRELOAD': '/opt/nx-e5/nx-wlr.so:/opt/nx-e5/nx-blit.so',
        })
        self.assertNotIn('LD_PRELOAD', env)
        self.assertEqual(env['LD_LIBRARY_PATH'], PANFROST_LIB)

    def test_system_mesa_environment_uses_upstream_panfrost_without_private_libs(self):
        env = self.launcher['system_panfrost_environment']({
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'MESA_LOADER_DRIVER_OVERRIDE': 'softpipe',
            'WLR_RENDERER': 'pixman',
            'LIBGL_DRIVERS_PATH': PANFROST_DRI_DIR,
            'LD_LIBRARY_PATH': PANFROST_LIB + ':/usr/local/lib',
            'LD_PRELOAD': '/opt/nx-e5/nx-wlr.so:libudev.so.1',
        })
        self.assertNotIn('LIBGL_ALWAYS_SOFTWARE', env)
        self.assertNotIn('LIBGL_DRIVERS_PATH', env)
        self.assertEqual(env['LD_LIBRARY_PATH'], '/usr/local/lib')
        self.assertEqual(env['LD_PRELOAD'], 'libudev.so.1')
        self.assertEqual(env['MESA_LOADER_DRIVER_OVERRIDE'], 'panfrost')
        self.assertEqual(env['WLR_RENDERER'], 'gles2')

    def test_system_mesa_execs_upstream_when_private_payload_is_absent(self):
        dev_dir, sys_dir, _ = make_drm_fixture(self.root / 'drm-system')
        system_lib = self.root / 'system-lib'
        put(system_lib, 'libEGL.so.1', b'elf')
        put(system_lib, 'libgallium-25.2.4.so', b'elf')
        base = {
            'WLR_RENDERER': 'pixman',
            'MESA_LOADER_DRIVER_OVERRIDE': 'softpipe',
            'LIBGL_DRIVERS_PATH': PANFROST_DRI_DIR,
            'LD_LIBRARY_PATH': PANFROST_LIB + ':/usr/local/lib',
        }
        calls = []
        self.launcher['main'](
            [],
            base,
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            dri_file=self.root / 'missing/panfrost_dri.so',
            system_lib_dir=system_lib,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '.../drivers/panfrost',
            execve=lambda path, argv, env: calls.append((path, argv, dict(env))),
        )
        self.assertEqual(len(calls), 1)
        path, argv, env = calls[0]
        self.assertEqual(path, '/usr/libexec/e5-infoscreen/session.upstream')
        self.assertEqual(argv, [path])
        self.assertEqual(env['WLR_RENDERER'], 'gles2')
        self.assertEqual(env['WLR_RENDER_DRM_DEVICE'], str(dev_dir / 'renderD128'))
        self.assertEqual(env['MESA_LOADER_DRIVER_OVERRIDE'], 'panfrost')
        self.assertNotIn('LIBGL_DRIVERS_PATH', env)
        self.assertEqual(env['LD_LIBRARY_PATH'], '/usr/local/lib')

    def test_successful_probe_execs_upstream_with_clean_environment(self):
        dev_dir, sys_dir, _ = make_drm_fixture(self.root / 'drm-ok')
        dri = put(self.root, 'panfrost/lib/dri/panfrost_dri.so', b'elf')
        calls = []

        def fake_exec(path, argv, env):
            calls.append((path, argv, dict(env)))

        base = {
            'WLR_RENDERER': 'pixman',
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'LD_PRELOAD': '/opt/nx-e5/nx-wlr.so:libudev.so.1',
            'XDG_RUNTIME_DIR': '/tmp/run/e5-infoscreen',
        }
        self.launcher['main'](
            [], base,
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            dri_file=dri,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '.../drivers/panfrost',
            execve=fake_exec,
        )
        self.assertEqual(len(calls), 1)
        path, argv, env = calls[0]
        self.assertEqual(path, '/usr/libexec/e5-infoscreen/session.upstream')
        self.assertEqual(argv, [path])
        self.assertEqual(env['WLR_RENDERER'], 'gles2')
        self.assertEqual(env['LD_LIBRARY_PATH'], PANFROST_LIB)
        self.assertEqual(env['LIBGL_DRIVERS_PATH'], PANFROST_DRI_DIR)
        self.assertEqual(
            env['LD_PRELOAD'],
            '/usr/lib/libnx-touch-class.so:libudev.so.1')
        self.assertNotIn('LIBGL_ALWAYS_SOFTWARE', env)
        self.assertEqual(env['XDG_RUNTIME_DIR'], '/tmp/run/e5-infoscreen')

    def test_missing_node_or_mesa_keeps_original_environment_and_path(self):
        dev_dir, sys_dir, _ = make_drm_fixture(self.root / 'drm-ok')
        missing_dri = self.root / 'missing/panfrost_dri.so'
        dri = put(self.root, 'panfrost/lib/dri/panfrost_dri.so', b'elf')
        base = {
            'WLR_RENDERER': 'pixman',
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'LD_PRELOAD': '/opt/nx-e5/nx-wlr.so:libudev.so.1',
        }
        scenarios = (
            dict(dev_dir=self.root / 'no-dri-node',
                 sys_dir=self.root / 'no-dri-sys',
                 dri_file=dri,
                 node_number=lambda path: (226, 128),
                 readlink=lambda path: '.../drivers/panfrost'),
            dict(dev_dir=dev_dir, sys_dir=sys_dir, dri_file=missing_dri,
                 node_number=lambda path: (226, 128),
                 readlink=lambda path: '.../drivers/panfrost'),
            dict(dev_dir=dev_dir, sys_dir=sys_dir, dri_file=dri,
                 node_number=lambda path: (226, 128),
                 readlink=lambda path: '.../drivers/vgem'),
        )
        for scenario in scenarios:
            with self.subTest(scenario=scenario):
                calls = []
                self.launcher['main'](
                    [], base,
                    execve=lambda path, argv, env: calls.append((path, argv, env)),
                    system_mesa=False,
                    **scenario,
                )
                self.assertEqual(len(calls), 1)
                path, argv, env = calls[0]
                self.assertEqual(path, '/usr/libexec/e5-infoscreen/session.upstream')
                self.assertEqual(argv, [path])
                self.assertEqual(
                    env,
                    self.launcher['with_touch_class_preload'](base))

    def test_probe_exception_keeps_original_environment_and_path(self):
        dev_dir, sys_dir, _ = make_drm_fixture(self.root / 'drm-ok')
        dri = put(self.root, 'panfrost/lib/dri/panfrost_dri.so', b'elf')
        base = {'WLR_RENDERER': 'pixman', 'LIBGL_ALWAYS_SOFTWARE': '1'}

        def broken_number(path):
            raise RuntimeError('probe failed')

        calls = []
        self.launcher['main'](
            [], base,
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            dri_file=dri,
            node_number=broken_number,
            readlink=lambda path: '.../drivers/panfrost',
            execve=lambda path, argv, env: calls.append((path, argv, env)),
        )
        self.assertEqual(calls, [(
            '/usr/libexec/e5-infoscreen/session.upstream',
            ['/usr/libexec/e5-infoscreen/session.upstream'],
            self.launcher['with_touch_class_preload'](base),
        )])

    def test_failed_panfrost_exec_falls_back_to_original_environment(self):
        dev_dir, sys_dir, _ = make_drm_fixture(self.root / 'drm-ok')
        dri = put(self.root, 'panfrost/lib/dri/panfrost_dri.so', b'elf')
        base = {'WLR_RENDERER': 'pixman', 'LIBGL_ALWAYS_SOFTWARE': '1'}
        calls = []

        def fail_first_exec(path, argv, env):
            calls.append((path, argv, dict(env)))
            if len(calls) == 1:
                raise OSError('injected exec failure')

        self.launcher['main'](
            [], base,
            dev_dir=dev_dir,
            sys_dir=sys_dir,
            dri_file=dri,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '.../drivers/panfrost',
            execve=fail_first_exec,
        )
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0][0], '/usr/libexec/e5-infoscreen/session.upstream')
        self.assertEqual(calls[0][2]['WLR_RENDERER'], 'gles2')
        self.assertEqual(Path(calls[0][2]['WLR_RENDER_DRM_DEVICE']).name, 'renderD128')
        self.assertEqual(calls[1], (
            '/usr/libexec/e5-infoscreen/session.upstream',
            ['/usr/libexec/e5-infoscreen/session.upstream'],
            self.launcher['with_touch_class_preload'](base),
        ))

    def test_client_uses_projected_mesa_and_drops_only_cage_shim(self):
        for check_mode, preload in (
                (None, ''), ('1', ':other.so')):
            with self.subTest(check_mode=check_mode, preload=preload):
                calls = []
                base = {
                    'LIBGL_DRIVERS_PATH': PANFROST_DRI_DIR,
                    'LD_LIBRARY_PATH': (
                        PANFROST_LIB + ':/usr/local/lib:/opt/nx-e5/usr/lib'),
                    'LD_PRELOAD': (
                        '/opt/nx-e5/nx-touch-class.so:libudev.so.1' + preload),
                }
                if check_mode is not None:
                    base['NX_PANFROST_CHECK'] = check_mode
                original = dict(base)
                with patch.object(Path, 'is_file', return_value=True):
                    self.launcher['main'](
                        ['--client'], base,
                        execve=lambda path, argv, env: calls.append(env))
                self.assertEqual(base, original)
                self.assertEqual(
                    calls[0]['LIBGL_DRIVERS_PATH'], '/usr/lib/dri')
                self.assertEqual(
                    calls[0]['LD_LIBRARY_PATH'],
                    '/usr/lib:/usr/local/lib:/opt/nx-e5/usr/lib')
                self.assertEqual(
                    calls[0].get('LD_PRELOAD', ''), preload.lstrip(':'))

    def test_client_keeps_panfrost_env_without_projected_dri(self):
        calls = []
        base = {
            'LIBGL_DRIVERS_PATH': PANFROST_DRI_DIR,
            'LD_LIBRARY_PATH': PANFROST_LIB + ':/usr/local/lib',
            'LD_PRELOAD': '/opt/nx-e5/nx-touch-class.so:libudev.so.1',
        }
        original = dict(base)
        with patch.object(Path, 'is_file', return_value=False):
            self.launcher['main'](
                ['--client'], base,
                execve=lambda path, argv, env: calls.append(dict(env)))
        self.assertEqual(base, original)
        self.assertEqual(calls[0]['LIBGL_DRIVERS_PATH'], PANFROST_DRI_DIR)
        self.assertEqual(
            calls[0]['LD_LIBRARY_PATH'],
            PANFROST_LIB + ':/usr/local/lib')
        self.assertNotIn('LD_PRELOAD', calls[0])

    def test_client_drops_current_touch_shim_and_keeps_system_preload(self):
        calls = []
        base = {
            'LD_PRELOAD': (
                '/usr/lib/libnx-touch-class.so:libudev.so.1:'
                '/lib/libsetlbf.so'),
        }
        original = dict(base)
        with patch.object(Path, 'is_file', return_value=False):
            self.launcher['main'](
                ['--client'], base,
                execve=lambda path, argv, env: calls.append(dict(env)))
        self.assertEqual(base, original)
        self.assertEqual(calls[0], {'LD_PRELOAD': '/lib/libsetlbf.so'})

    def test_client_recursion_is_forwarded_without_reprobing(self):
        calls = []
        base = {'WLR_RENDERER': 'gles2', 'WAYLAND_DISPLAY': 'wayland-9'}

        def fail_probe(*args, **kwargs):
            raise AssertionError('probe must not run for --client')

        self.launcher['main'](
            ['--client'], base,
            node_number=fail_probe,
            readlink=fail_probe,
            execve=lambda path, argv, env: calls.append((path, argv, env)),
        )
        self.assertEqual(calls, [(
            '/usr/libexec/e5-infoscreen/session.upstream',
            ['/usr/libexec/e5-infoscreen/session.upstream', '--client'],
            base,
        )])


class RuntimeGlesGate(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.fixture, _ = make_root(self.root / 'offline-root')
        module = load_stage_module()
        module['stage_gpu'](self.fixture)
        self.launcher = load_launcher(self.fixture)
        self.dev_dir, self.sys_dir, self.node = make_drm_fixture(
            self.root / 'drm-ok')
        self.dri = put(
            self.root, 'panfrost/lib/dri/panfrost_dri.so', b'elf')

    def tearDown(self):
        self.temp.cleanup()

    def probe_kwargs(self, *, run, timeout=5):
        return dict(
            dev_dir=self.dev_dir,
            sys_dir=self.sys_dir,
            dri_file=self.dri,
            node_number=lambda path: (226, 128),
            readlink=lambda path: '../../../bus/platform/drivers/panfrost',
            command=self.launcher['PANFROST_SMOKE'],
            timeout=timeout,
            run=run,
        )

    @staticmethod
    def legacy_env(**overrides):
        base = {
            'WLR_RENDERER': 'pixman',
            'LIBGL_ALWAYS_SOFTWARE': '1',
            'LIBGL_ALWAYS_INDIRECT': '1',
            'GALLIUM_DRIVER': 'virpipe',
            'MESA_LOADER_DRIVER_OVERRIDE': 'softpipe',
            'VTEST_SOCKET_NAME': '/usr/lib/nxv/sock',
            'WEBKIT_WEBGL_DISABLE_GBM': '1',
            'WLR_RENDERER_ALLOW_SOFTWARE': '1',
            'WEBKIT_DISABLE_COMPOSITING_MODE': '1',
            'WEBKIT_SKIA_ENABLE_CPU_RENDERING': '1',
            'WEBKIT_SKIA_GPU_PAINTING_THREADS': '4',
            'NX_WLR_WORKER': '1',
            'NX_WEBKIT_GPU': '1',
            'NX_CAGE_GPU': '1',
            'LD_PRELOAD': '/opt/nx-e5/nx-wlr.so:libudev.so.1',
            'LD_LIBRARY_PATH': (
                '/opt/nx-e5/virgl/usr/lib:/usr/local/lib:'
                '/opt/nx-panfrost/lib'),
            'XDG_RUNTIME_DIR': '/tmp/run/e5-infoscreen',
        }
        base.update(overrides)
        return base

    def test_runtime_gate_stays_off_without_explicit_opt_in(self):
        base = self.legacy_env()

        def fail_run(*args, **kwargs):
            raise AssertionError('mesa_smoke must remain opt-in')

        calls = []
        self.launcher['main'](
            [], base,
            execve=lambda path, argv, env: calls.append((path, argv, env)),
            **self.probe_kwargs(run=fail_run),
        )
        self.assertEqual(len(calls), 1)
        self.assertEqual(calls[0][0], self.launcher['UPSTREAM'])
        self.assertEqual(calls[0][2]['WLR_RENDERER'], 'gles2')

    def test_runtime_gate_cleans_environment_and_requires_mali_gles_pass(self):
        base = self.legacy_env(NX_PANFROST_CHECK='1')
        before = dict(base)
        probe_calls = []
        exec_calls = []

        def fake_run(cmd, **kwargs):
            probe_calls.append((cmd, dict(kwargs['env']), kwargs))
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                    'GLES_VERSION=OpenGL ES 3.2\n'
                    'GLES_READBACK=255,0,0,255\n'
                    'MESA_SMOKE=PASS\n'),
                stderr='',
            )

        self.launcher['main'](
            [], base,
            execve=lambda path, argv, env: exec_calls.append(
                (path, argv, dict(env))),
            **self.probe_kwargs(run=fake_run, timeout=7),
        )

        self.assertEqual(base, before)
        self.assertEqual(len(probe_calls), 1)
        cmd, probe_env, run_kwargs = probe_calls[0]
        self.assertEqual(cmd, [
            self.launcher['PANFROST_SMOKE'], str(self.dri)])
        self.assertTrue(run_kwargs['capture_output'])
        self.assertTrue(run_kwargs['text'])
        self.assertEqual(run_kwargs['timeout'], 7)
        self.assertFalse(run_kwargs['check'])
        self.assertEqual(probe_env['NX_EXPECT_GPU'], '1')
        self.assertEqual(
            probe_env['LIBGL_DRIVERS_PATH'],
            self.launcher['PANFROST_DRI_DIR'])
        self.assertEqual(probe_env['WLR_RENDER_DRM_DEVICE'], str(self.node))
        self.assertEqual(probe_env['WLR_RENDERER'], 'gles2')
        self.assertEqual(
            probe_env['LD_LIBRARY_PATH'], PANFROST_LIB + ':/usr/local/lib')
        self.assertEqual(probe_env['LD_PRELOAD'], 'libudev.so.1')
        for name in (
                'LIBGL_ALWAYS_SOFTWARE', 'LIBGL_ALWAYS_INDIRECT',
                'GALLIUM_DRIVER', 'MESA_LOADER_DRIVER_OVERRIDE',
                'VTEST_SOCKET_NAME', 'WEBKIT_WEBGL_DISABLE_GBM',
                'WLR_RENDERER_ALLOW_SOFTWARE',
                'WEBKIT_DISABLE_COMPOSITING_MODE',
                'WEBKIT_SKIA_ENABLE_CPU_RENDERING',
                'NX_WLR_WORKER', 'NX_WEBKIT_GPU', 'NX_CAGE_GPU'):
            self.assertNotIn(name, probe_env)

        self.assertEqual(len(exec_calls), 1)
        path, argv, env = exec_calls[0]
        self.assertEqual(path, self.launcher['UPSTREAM'])
        self.assertEqual(argv, [self.launcher['UPSTREAM']])
        self.assertEqual(env['WLR_RENDERER'], 'gles2')
        self.assertEqual(env['LIBGL_DRIVERS_PATH'], PANFROST_DRI_DIR)
        self.assertEqual(env['WLR_RENDER_DRM_DEVICE'], str(self.node))
        self.assertEqual(env['WEBKIT_SKIA_GPU_PAINTING_THREADS'], '1')
        self.assertEqual(
            env['LD_PRELOAD'],
            '/usr/lib/libnx-touch-class.so:libudev.so.1')
        self.assertNotIn('LIBGL_ALWAYS_SOFTWARE', env)
        self.assertNotIn('GALLIUM_DRIVER', env)
        self.assertNotIn('NX_EXPECT_GPU', env)

    def test_runtime_gate_failures_keep_original_environment_and_path(self):
        scenarios = (
            ('software-renderer',
             SimpleNamespace(returncode=0,
                             stdout='EGL_RENDERER=softpipe\nMESA_SMOKE=PASS\n',
                             stderr='')),
            ('software-with-mali-string',
             SimpleNamespace(
                 returncode=0,
                 stdout='EGL_RENDERER=Mali-G57 (llvmpipe)\nMESA_SMOKE=PASS\n',
                 stderr='')),
            ('legacy-virgl',
             SimpleNamespace(
                 returncode=0,
                 stdout='EGL_RENDERER=virgl (Mali-G57)\nMESA_SMOKE=PASS\n',
                 stderr='')),
            ('wrong-renderer',
             SimpleNamespace(returncode=0,
                             stdout='EGL_RENDERER=Adreno\nMESA_SMOKE=PASS\n',
                             stderr='')),
            ('missing-pass',
             SimpleNamespace(returncode=0,
                             stdout='EGL_RENDERER=Mali-G57 (Panfrost)\n',
                             stderr='')),
            ('missing-readback',
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('wrong-readback-color',
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'GLES_READBACK=255,16,0,255\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('nonzero-exit',
             SimpleNamespace(returncode=12, stdout='', stderr='expected GPU\n')),
            ('timeout',
             subprocess.TimeoutExpired(
                 [self.launcher['PANFROST_SMOKE']], 5)),
            ('runner-error', RuntimeError('injected runner failure')),
        )
        for name, outcome in scenarios:
            with self.subTest(name=name):
                base = self.legacy_env(NX_PANFROST_CHECK='1')
                before = dict(base)
                calls = []

                def fake_run(cmd, **kwargs):
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                with patch('sys.stderr', io.StringIO()) as stderr:
                    self.launcher['main'](
                        [], base,
                        execve=lambda path, argv, env:
                            calls.append((path, argv, dict(env))),
                        **self.probe_kwargs(run=fake_run, timeout=5),
                    )
                self.assertEqual(base, before)
                self.assertEqual(calls, [(
                    self.launcher['UPSTREAM'],
                    [self.launcher['UPSTREAM']],
                    self.launcher['with_touch_class_preload'](base),
                )])
                self.assertIn('GLES check failed', stderr.getvalue())

    def test_check_panfrost_subcommand_reports_evidence_without_exec(self):
        base = self.legacy_env()
        before = dict(base)
        probe_calls = []
        exec_calls = []

        def fake_run(cmd, **kwargs):
            probe_calls.append((cmd, dict(kwargs['env']), kwargs))
            return SimpleNamespace(
                returncode=0,
                stdout=(
                    'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                    'GLES_VERSION=OpenGL ES 3.2\n'
                    'GLES_READBACK=255,0,0,255\n'
                    'MESA_SMOKE=PASS\n'),
                stderr='',
            )

        with patch('sys.stdout', io.StringIO()) as stdout, \
                patch('sys.stderr', io.StringIO()) as stderr:
            code = self.launcher['main'](
                ['--check-panfrost'], base,
                execve=lambda *args: exec_calls.append(args),
                **self.probe_kwargs(run=fake_run, timeout=7),
            )

        self.assertEqual(code, 0)
        self.assertEqual(base, before)
        self.assertEqual(exec_calls, [])
        self.assertEqual(stderr.getvalue(), '')
        output = stdout.getvalue()
        self.assertIn('EGL_RENDERER=Mali-G57 (Panfrost)', output)
        self.assertIn('GLES_READBACK=255,0,0,255', output)
        self.assertIn('MESA_SMOKE=PASS', output)
        self.assertIn('gpu_evidence_source=present', output)
        self.assertIn('gpu_evidence_compile=not_proven', output)
        self.assertIn(
            'gpu_evidence_deploy=current_environment_only', output)
        self.assertIn('gpu_evidence_hardware=gles_probe_only', output)
        self.assertIn('gpu_hardware_enabled=not_proven', output)
        self.assertNotIn('hardware_verified', output)
        self.assertEqual(len(probe_calls), 1)
        cmd, probe_env, run_kwargs = probe_calls[0]
        self.assertEqual(cmd, [
            self.launcher['PANFROST_SMOKE'], str(self.dri)])
        self.assertEqual(run_kwargs['timeout'], 7)
        self.assertEqual(probe_env['NX_EXPECT_GPU'], '1')
        self.assertEqual(probe_env['LIBGL_DRIVERS_PATH'], PANFROST_DRI_DIR)
        self.assertEqual(probe_env['LD_LIBRARY_PATH'],
                         PANFROST_LIB + ':/usr/local/lib')
        self.assertNotIn('LIBGL_ALWAYS_SOFTWARE', probe_env)
        self.assertNotIn('GALLIUM_DRIVER', probe_env)

    def test_check_panfrost_subcommand_returns_nonzero_on_failures(self):
        missing_dri = self.root / 'missing/panfrost_dri.so'
        scenarios = (
            ('missing-dri',
             dict(dri_file=missing_dri),
             None),
            ('missing-node',
             dict(dev_dir=self.root / 'no-drm'),
             None),
            ('software-renderer',
             {},
             SimpleNamespace(
                 returncode=0,
                 stdout='EGL_RENDERER=softpipe\nMESA_SMOKE=PASS\n',
                 stderr='')),
            ('missing-readback',
             {},
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('malformed-readback',
             {},
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'GLES_READBACK=255,0,0\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('out-of-range-readback',
             {},
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'GLES_READBACK=256,0,0,255\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('wrong-readback-color',
             {},
             SimpleNamespace(
                 returncode=0,
                 stdout=(
                     'EGL_RENDERER=Mali-G57 (Panfrost)\n'
                     'GLES_READBACK=255,16,0,255\n'
                     'MESA_SMOKE=PASS\n'),
                 stderr='')),
            ('timeout',
             {},
             subprocess.TimeoutExpired(
                 [self.launcher['PANFROST_SMOKE']], 5)),
        )
        for name, overrides, outcome in scenarios:
            with self.subTest(name=name):
                base = self.legacy_env()
                before = dict(base)
                exec_calls = []
                run_calls = []

                def fake_run(cmd, **kwargs):
                    run_calls.append((cmd, kwargs))
                    if isinstance(outcome, Exception):
                        raise outcome
                    return outcome

                kwargs = self.probe_kwargs(run=fake_run, timeout=5)
                kwargs.update(overrides)
                with patch('sys.stdout', io.StringIO()) as stdout, \
                        patch('sys.stderr', io.StringIO()) as stderr:
                    code = self.launcher['main'](
                        ['--check-panfrost'], base,
                        execve=lambda *args: exec_calls.append(args),
                        **kwargs,
                    )
                self.assertNotEqual(code, 0)
                self.assertEqual(base, before)
                self.assertEqual(exec_calls, [])
                self.assertEqual(stdout.getvalue(), '')
                self.assertTrue(stderr.getvalue().strip())
                if 'dri_file' in overrides or 'dev_dir' in overrides:
                    self.assertEqual(run_calls, [])


class CommandLine(unittest.TestCase):
    def test_cli_installs_into_offline_root(self):
        module = load_stage_module()
        with tempfile.TemporaryDirectory() as tmp:
            root, upstream = make_root(tmp)
            self.assertEqual(module['main'](['--root', str(root)]), 0)
            self.assertEqual(
                (root / module['UPSTREAM_SESSION_PATH']).read_bytes(),
                upstream)
            self.assertIn(
                module['LAUNCHER_MARKER'],
                (root / module['SESSION_PATH']).read_text(encoding='utf-8'))


if __name__ == '__main__':
    unittest.main()
