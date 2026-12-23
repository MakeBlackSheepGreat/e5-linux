"""Offline tests for NX302J native-ui incremental runtime staging.

These tests use only temporary directories and the local workspace artifact.
They do not contact a device, network, remote host, partition, or private data.
"""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / 'stage-runtime.py'
ARTIFACT_ROOT = HERE.parents[2]
DEFAULT_ARCHIVE = ARTIFACT_ROOT / 'artifacts/nx-display/native/native-ui.tgz'
EXPECTED_MANIFEST_SHA256 = (
    '76ab8dde50978115180571dd550a2ebc3174a247d8de9656fb2a0992a492e770'
)

ROOT_LIBRARIES = (
    'libgio-2.0.so.0',
    'libglib-2.0.so.0',
    'libgobject-2.0.so.0',
    'libjson-c.so.5',
    'libc.so',
    'libubox.so.20260213',
    'libjson_script.so.20260213',
    'libblobmsg_json.so.20260213',
    'libgcc_s.so.1',
    'libucode.so.20230711',
)

USER_CONFIG = (
    b"config e5-infoscreen 'main'\n"
    b"\toption ui_theme 'dark'\n"
    b"\toption custom_keep '1'\n"
)
USER_WALLPAPER = b'user-wallpaper-bytes\n'
USER_PLUGIN_MANIFEST = b'{"id":"own","api_version":2,"name":"Own"}\n'


def _load_module():
    module_name = 'nx302j_stage_runtime_for_tests'
    spec = importlib.util.spec_from_file_location(module_name, MODULE_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError('Cannot load ' + str(MODULE_PATH))
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


stage_runtime = _load_module()


def make_elf(interp=None, needed=(), *, machine=183):
    """Build a minimal little-endian ELF64 with optional AArch64 dependencies."""
    pt_load = 1
    pt_dynamic = 2
    pt_interp = 3
    ph_count = 1 + (1 if interp else 0) + (1 if needed else 0)
    phoff = 64
    cursor = phoff + ph_count * 56

    interp_raw = b''
    interp_offset = 0
    if interp is not None:
        interp_raw = interp.encode('ascii') + b'\x00'
        interp_offset = cursor
        cursor += len(interp_raw)
        cursor += (-cursor) % 8

    dynamic_offset = cursor if needed else 0
    dynamic_size = (len(needed) + 3) * 16 if needed else 0
    cursor += dynamic_size

    strtab = b''
    needed_offsets = []
    strtab_offset = cursor if needed else 0
    if needed:
        strtab = b'\x00'
        for name in needed:
            needed_offsets.append(len(strtab))
            strtab += name.encode('ascii') + b'\x00'
        cursor += len(strtab)

    total_size = cursor
    image_base = 0x400000
    program_headers = [
        (pt_load, 5, 0, image_base, image_base,
         total_size, total_size, 0x1000),
    ]
    if needed:
        program_headers.append(
            (pt_dynamic, 6, dynamic_offset, image_base + dynamic_offset,
             image_base + dynamic_offset, dynamic_size, dynamic_size, 8))
    if interp is not None:
        program_headers.append(
            (pt_interp, 4, interp_offset, image_base + interp_offset,
             image_base + interp_offset, len(interp_raw), len(interp_raw), 1))

    ident = b'\x7fELF' + bytes((2, 1, 1)) + b'\x00' * 9
    header = ident + struct.pack(
        '<HHIQQQIHHHHHH',
        3,              # ET_DYN
        machine,
        1,              # EV_CURRENT
        0,              # e_entry
        phoff,
        0,              # e_shoff
        0,              # e_flags
        64,             # e_ehsize
        56,             # e_phentsize
        ph_count,
        64,             # e_shentsize
        0,              # e_shnum
        0,              # e_shstrndx
    )
    image = bytearray(total_size)
    image[:64] = header
    for index, header_values in enumerate(program_headers):
        start = phoff + index * 56
        image[start:start + 56] = struct.pack(
            '<IIQQQQQQ', *header_values)
    if interp is not None:
        image[interp_offset:interp_offset + len(interp_raw)] = interp_raw
    if needed:
        dynamic = bytearray()
        for offset in needed_offsets:
            dynamic += struct.pack('<qQ', 1, offset)  # DT_NEEDED
        dynamic += struct.pack('<qQ', 5, image_base + strtab_offset)
        dynamic += struct.pack('<qQ', 10, len(strtab))
        dynamic += struct.pack('<qQ', 0, 0)
        assert len(dynamic) == dynamic_size
        image[dynamic_offset:dynamic_offset + dynamic_size] = dynamic
        image[strtab_offset:strtab_offset + len(strtab)] = strtab
    return bytes(image)


def tar_member(name, kind, *, mode=0o644, linkname='', size=0):
    info = tarfile.TarInfo(name)
    info.type = kind
    info.mode = mode
    info.linkname = linkname
    info.size = size
    info.mtime = 0
    info.uid = 0
    info.gid = 0
    return info


def write_archive(path, files=(), *, manifest='auto', manifest_mode=0o644,
                  extra_members=()):
    """Write a deterministic native-ui-style gzip tar for one test case."""
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    normalized = []
    for spec in files:
        if len(spec) == 2:
            name, data = spec
            mode = 0o644
        else:
            name, data, mode = spec
        if isinstance(data, str):
            data = data.encode('utf-8')
        normalized.append((name, data, mode))

    if manifest == 'auto':
        manifest_raw = ''.join(
            hashlib.sha256(data).hexdigest() + '  ' + name + '\n'
            for name, data, _mode in normalized
        ).encode('ascii')
    elif manifest is None:
        manifest_raw = None
    elif isinstance(manifest, str):
        manifest_raw = manifest.encode('ascii')
    else:
        manifest_raw = bytes(manifest)

    with tarfile.open(path, 'w:gz', format=tarfile.PAX_FORMAT) as archive:
        for name, data, mode in normalized:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            info.mode = mode
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            archive.addfile(info, io.BytesIO(data))
        for info, data in extra_members:
            stream = None if data is None else io.BytesIO(data)
            archive.addfile(info, stream)
        if manifest_raw is not None:
            info = tarfile.TarInfo(stage_runtime.MANIFEST_NAME)
            info.size = len(manifest_raw)
            info.mode = manifest_mode
            info.mtime = 0
            info.uid = 0
            info.gid = 0
            archive.addfile(info, io.BytesIO(manifest_raw))
    return path


def put(root, rel, data, mode=0o644):
    path = Path(root).joinpath(*rel.split('/'))
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        data = data.encode('utf-8')
    path.write_bytes(data)
    if os.name != 'nt':
        path.chmod(mode)
    return path


def make_nx302j_root(root, *, profile='nx302j\n', legacy_share=False):
    root = Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if profile is not None:
        put(root, 'etc/e5/device-profile', profile, 0o644)
    for rel in stage_runtime.REQUIRED_EXECUTABLES:
        put(root, rel, b'#!/bin/sh\nexit 0\n', 0o755)
    for rel in stage_runtime.REQUIRED_FILES:
        put(root, rel, b'# fixture\n', 0o644)
    if SYMLINKS_SUPPORTED:
        link = root / 'usr/bin/e5-sms-notify'
        link.parent.mkdir(parents=True, exist_ok=True)
        if os.path.lexists(link):
            link.unlink()
        os.symlink(stage_runtime.SMS_NOTIFY_TARGET, link)
    put(root, 'lib/ld-musl-aarch64.so.1', make_elf(), 0o755)
    for library in ROOT_LIBRARIES:
        put(root, 'usr/lib/' + library, make_elf(), 0o644)
    put(root, 'etc/config/e5-infoscreen', USER_CONFIG, 0o644)
    put(root, 'etc/e5-infoscreen/wallpapers/desktop.png',
        USER_WALLPAPER, 0o644)
    put(root, 'etc/e5-infoscreen/plugins/own/manifest.json',
        USER_PLUGIN_MANIFEST, 0o644)
    put(root, 'opt/nx-e5/custom.bak', b'preserve-existing-runtime-file\n', 0o644)
    if legacy_share:
        put(root, 'usr/share/e5-infoscreen/www/legacy.html',
            b'<html>legacy local screen</html>\n', 0o644)
        put(root, 'usr/share/e5-infoscreen/ADAPTATION',
            b'legacy-adaptation\n', 0o644)
    return root


def snapshot_tree(root):
    """Capture names, types, bytes, modes, and symlink targets without following links."""
    root = Path(root)
    snapshot = {}

    def walk(directory, prefix):
        with os.scandir(directory) as entries:
            ordered = sorted(entries, key=lambda entry: entry.name)
        for entry in ordered:
            rel = entry.name if not prefix else prefix + '/' + entry.name
            current = entry.stat(follow_symlinks=False)
            mode = current.st_mode
            if stat.S_ISLNK(mode):
                snapshot[rel] = ('link', os.readlink(entry.path))
            elif stat.S_ISDIR(mode):
                snapshot[rel] = ('dir',)
                walk(Path(entry.path), rel)
            elif stat.S_ISREG(mode):
                file_mode = None if os.name == 'nt' else stat.S_IMODE(mode)
                snapshot[rel] = (
                    'file', Path(entry.path).read_bytes(), file_mode)
            else:
                snapshot[rel] = ('other', stat.S_IFMT(mode))

    walk(root, '')
    return snapshot


def symlinks_supported():
    try:
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / 'target'
            target.write_bytes(b'x')
            link = Path(directory) / 'link'
            os.symlink(str(target), str(link))
            return os.path.islink(link)
    except (OSError, NotImplementedError):
        return False


SYMLINKS_SUPPORTED = symlinks_supported()


class ArchiveValidationTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.temp_path = Path(self.temp.name)
        self.counter = 0

    def archive_path(self, label='case'):
        self.counter += 1
        return self.temp_path / f'{self.counter:03d}-{label}.tgz'

    @unittest.skipUnless(DEFAULT_ARCHIVE.is_file(), 'workspace artifact absent')
    def test_repository_artifact_is_valid_and_pinned(self):
        self.assertTrue(DEFAULT_ARCHIVE.is_file(), str(DEFAULT_ARCHIVE))
        package = stage_runtime.validate_archive(DEFAULT_ARCHIVE)
        self.assertEqual(len(package.files), 76)
        self.assertEqual(package.manifest_sha256, EXPECTED_MANIFEST_SHA256)
        self.assertEqual(package.archive, DEFAULT_ARCHIVE.resolve())
        self.assertEqual(
            package.retired,
            ('etc/init.d/nx-voltage', 'opt/nx-e5/nx-voltage.uc'),
        )
        self.assertEqual(
            {item.mode for item in package.files}, {0o644, 0o755})
        expected_paths = {
            'etc/e5-infoscreen/plugins/esim/manifest.json',
            'etc/init.d/nx-charge',
            'etc/init.d/nx-e5',
            'etc/init.d/nx-keys',
            'opt/nx-e5/e5-voice-native',
            'opt/nx-e5/http/usr/lib/uhttpd_ucode.so',
            'opt/nx-e5/http/usr/sbin/uhttpd',
            'opt/nx-e5/nx-keys',
            'opt/nx-e5/sml-voltage-check',
            'opt/nx-e5/upstream/builtin/phone/manifest.json',
            'opt/nx-e5/upstream/VERSION',
            'opt/nx-e5/upstream/www/app.js',
            'usr/libexec/e5-infoscreen/plugin',
            'usr/libexec/e5-infoscreen/update',
            'usr/libexec/e5-infoscreen/update-job',
        }
        self.assertTrue(
            expected_paths.issubset({item.path for item in package.files}))
        paths = {item.path for item in package.files}
        self.assertNotIn('etc/init.d/nx-voltage', paths)
        self.assertNotIn('opt/nx-e5/nx-voltage.uc', paths)
        self.assertEqual(
            hashlib.sha256(package.manifest).hexdigest(),
            EXPECTED_MANIFEST_SHA256,
        )
        self.assertEqual(
            stage_runtime._parse_manifest(package.manifest),
            {item.path: item.sha256 for item in package.files},
        )

    def test_synthetic_archive_canonicalizes_modes_and_digests(self):
        source = write_archive(
            self.archive_path('canonical'),
            [
                ('opt/nx-e5/upstream/a.txt', b'hello', 0o600),
                ('etc/init.d/nx-test', b'#!/bin/sh\n', 0o755),
                ('opt/nx-e5/upstream/sub/b.bin', b'\x00\x01', 0o644),
            ],
        )
        package = stage_runtime.validate_archive(source)
        self.assertEqual(
            [item.path for item in package.files],
            [
                'etc/init.d/nx-test',
                'opt/nx-e5/upstream/a.txt',
                'opt/nx-e5/upstream/sub/b.bin',
            ],
        )
        by_path = {item.path: item for item in package.files}
        self.assertEqual(by_path['etc/init.d/nx-test'].mode, 0o755)
        self.assertEqual(by_path['opt/nx-e5/upstream/a.txt'].mode, 0o644)
        self.assertEqual(by_path['opt/nx-e5/upstream/sub/b.bin'].mode, 0o644)
        for item in package.files:
            self.assertEqual(item.sha256, hashlib.sha256(item.data).hexdigest())
        self.assertEqual(
            package.manifest_sha256,
            hashlib.sha256(package.manifest).hexdigest(),
        )

    def test_rejects_non_regular_members(self):
        cases = (
            ('directory', tarfile.DIRTYPE, 0o755, '', 0),
            ('symlink', tarfile.SYMTYPE, 0o644, '/etc/passwd', 0),
            ('hardlink', tarfile.LNKTYPE, 0o644,
             'opt/nx-e5/upstream/ok.txt', 0),
            ('fifo', tarfile.FIFOTYPE, 0o644, '', 0),
            ('char', tarfile.CHRTYPE, 0o644, '', 0),
            ('block', tarfile.BLKTYPE, 0o644, '', 0),
        )
        for label, kind, mode, linkname, size in cases:
            with self.subTest(kind=label):
                bad = tar_member(
                    'opt/nx-e5/upstream/special',
                    kind,
                    mode=mode,
                    linkname=linkname,
                    size=size,
                )
                source = write_archive(
                    self.archive_path(label),
                    [('opt/nx-e5/upstream/ok.txt', b'ok', 0o644)],
                    extra_members=[(bad, None)],
                )
                with self.assertRaisesRegex(ValueError, 'non-regular'):
                    stage_runtime.validate_archive(source)

    def test_rejects_sparse_member(self):
        source = self.temp_path / 'sparse.tgz'
        source.write_bytes(b'x')
        member = tar_member(
            'opt/nx-e5/upstream/sparse', tarfile.REGTYPE, size=0)
        member.sparse = [(0, 0)]

        class FakeTar:
            def __enter__(self):
                return self

            def __exit__(self, exc_type, exc, tb):
                return False

            def __iter__(self):
                return iter((member,))

        with mock.patch.object(stage_runtime.tarfile, 'open',
                               return_value=FakeTar()):
            with self.assertRaisesRegex(ValueError, 'Sparse'):
                stage_runtime.validate_archive(source)

    def test_rejects_unsafe_archive_member_paths(self):
        names = (
            '/absolute',
            '../escape',
            'opt/nx-e5/../escape',
            'opt\\nx-e5\\escape',
            'C:/opt/nx-e5/file',
            'opt/nx-e5/.hidden',
            'opt/nx-e5/upstream/a//b',
            'opt/nx-e5/upstream/name\n',
            'opt/nx-e5/upstream/CON',
            'opt/nx-e5/upstream/CON.txt',
            'opt/nx-e5/upstream/NUL.uc',
            'opt/nx-e5/upstream/trailing.',
            'opt/nx-e5/upstream/' + 'a' * 1010,
            'opt/nx-e5/upstream/' + '/'.join(['x'] * 33),
        )
        for name in names:
            with self.subTest(name=name[:60]):
                source = write_archive(
                    self.archive_path('unsafe'),
                    [(name, b'x', 0o644)],
                    manifest=None,
                )
                with self.assertRaises(ValueError):
                    stage_runtime.validate_archive(source)

    def test_rejects_control_and_reserved_path_edges(self):
        stage_runtime._validate_member_path(
            'opt/nx-e5/upstream/a-b_c@1.2~3')
        for name in (
            '',
            '/x',
            'a/../b',
            'a/./b',
            'a//b',
            'a\\b',
            'a\x00b',
            'a\nb',
            'a/.hidden',
            'a/trailing.',
            'opt/COM1.log',
            'opt/LPT9',
            'C:relative',
            'a' * 1025,
            '/'.join(['x'] * 33),
        ):
            with self.subTest(name=repr(name[:40])):
                with self.assertRaises(ValueError):
                    stage_runtime._validate_member_path(name)

    def test_rejects_duplicate_and_conflicting_paths(self):
        duplicate = write_archive(
            self.archive_path('duplicate'),
            [
                ('opt/nx-e5/upstream/a.uc', b'one'),
                ('opt/nx-e5/upstream/a.uc', b'two'),
            ],
            manifest=None,
        )
        with self.assertRaisesRegex(ValueError, 'Duplicate'):
            stage_runtime.validate_archive(duplicate)

        conflict = write_archive(
            self.archive_path('conflict'),
            [
                ('opt/nx-e5/upstream/a', b'parent-file'),
                ('opt/nx-e5/upstream/a/child', b'child-file'),
            ],
        )
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            stage_runtime.validate_archive(conflict)

        case_duplicate = write_archive(
            self.archive_path('case-duplicate'),
            [
                ('opt/nx-e5/upstream/App.js', b'one'),
                ('opt/nx-e5/upstream/app.js', b'two'),
            ],
        )
        with self.assertRaisesRegex(ValueError, 'case-insensitive duplicate'):
            stage_runtime.validate_archive(case_duplicate)

        case_conflict = write_archive(
            self.archive_path('case-conflict'),
            [
                ('opt/nx-e5/upstream/App', b'parent-file'),
                ('opt/nx-e5/upstream/app/child', b'child-file'),
            ],
        )
        with self.assertRaisesRegex(ValueError, 'conflicting'):
            stage_runtime.validate_archive(case_conflict)

    def test_rejects_unsafe_modes_and_executable_manifest(self):
        for mode in (0o4755, 0o2755, 0o1755, 0o666, 0o744, 0o100, 0o4644):
            with self.subTest(mode=oct(mode)):
                source = write_archive(
                    self.archive_path('mode'),
                    [('opt/nx-e5/upstream/a.txt', b'a', mode)],
                )
                with self.assertRaises(ValueError):
                    stage_runtime.validate_archive(source)

        manifest_exec = write_archive(
            self.archive_path('manifest-exec'),
            [('opt/nx-e5/upstream/a.txt', b'a', 0o644)],
            manifest_mode=0o755,
        )
        with self.assertRaisesRegex(ValueError, 'not be executable'):
            stage_runtime.validate_archive(manifest_exec)

    def test_rejects_archive_resource_limit_violations(self):
        source = write_archive(
            self.archive_path('limits'),
            [('opt/nx-e5/upstream/a.txt', b'123456', 0o644)],
        )
        empty = self.temp_path / 'empty.tgz'
        empty.write_bytes(b'')
        with self.assertRaises(ValueError):
            stage_runtime.validate_archive(empty)
        with mock.patch.object(stage_runtime, 'MAX_ARCHIVE_BYTES', 20):
            with self.assertRaisesRegex(ValueError, 'compressed size'):
                stage_runtime.validate_archive(source)
        with mock.patch.object(stage_runtime, 'MAX_MEMBERS', 1):
            with self.assertRaisesRegex(ValueError, 'too many members'):
                stage_runtime.validate_archive(source)
        with mock.patch.object(stage_runtime, 'MAX_MEMBER_BYTES', 5):
            with self.assertRaisesRegex(ValueError, 'size is outside'):
                stage_runtime.validate_archive(source)
        with mock.patch.object(stage_runtime, 'MAX_PAYLOAD_BYTES', 50):
            with self.assertRaisesRegex(ValueError, 'unpacked payload'):
                stage_runtime.validate_archive(source)

    def test_rejects_bad_manifest_variants(self):
        name = 'opt/nx-e5/upstream/a.txt'
        payload = b'abc'
        digest = hashlib.sha256(payload).hexdigest()
        other = 'opt/nx-e5/upstream/b.txt'
        zero = '0' * 64
        cases = (
            ('missing', None, 'lacks top-level'),
            ('empty', b'', 'empty'),
            ('no-newline', f'{digest}  {name}'.encode('ascii'),
             'not newline'),
            ('crlf', f'{digest}  {name}\r\n'.encode('ascii'), 'NUL or CR'),
            ('nul', f'{digest}  {name}\x00\n'.encode('ascii'), 'NUL or CR'),
            ('non-ascii',
             f'{digest}  opt/nx-e5/upstream/\u00e9.txt\n'.encode('utf-8'),
             'ASCII'),
            ('one-space', f'{digest} {name}\n'.encode('ascii'), 'Malformed'),
            ('short-digest', f'abc  {name}\n'.encode('ascii'), 'Malformed'),
            ('uppercase', f'{digest.upper()}  {name}\n'.encode('ascii'),
             'Invalid SHA-256'),
            ('mismatch', f'{zero}  {name}\n'.encode('ascii'),
             'SHA-256 mismatch'),
            ('absent', f'{digest}  {name}\n{zero}  {other}\n'.encode('ascii'),
             'lists absent payload'),
            ('omitted',
             f'{zero}  {other}\n'.encode('ascii'),
             'omits archive payload'),
            ('self-entry',
             f'{digest}  native.sha256\n{digest}  {name}\n'.encode('ascii'),
             'must not list itself'),
            ('duplicate',
             f'{digest}  {name}\n{digest}  {name}\n'.encode('ascii'),
             'Duplicate native.sha256'),
        )
        for label, manifest_raw, pattern in cases:
            with self.subTest(case=label):
                kwargs = {'manifest': manifest_raw}
                source = write_archive(
                    self.archive_path(label),
                    [(name, payload, 0o644)],
                    **kwargs,
                )
                with self.assertRaisesRegex(ValueError, pattern):
                    stage_runtime.validate_archive(source)

    def test_rejects_disallowed_payload_destinations(self):
        disallowed = (
            'etc/config/e5-infoscreen',
            'etc/e5-infoscreen/wallpapers/desktop.png',
            'etc/e5-infoscreen/plugins/own/evil.js',
            'opt/nx-e5/upstream/www/plugins',
            'opt/nx-e5/upstream/www/plugins/evil/index.html',
            'opt/nx-e5/upstream/native.sha256',
            'opt/nx-e5/native.sha256',
            'opt/nx-e5/upstream-http.enabled',
            'opt/nx-e5/foo/bar.txt',
            'opt/nx-e5/random.txt',
            'etc/rc.d/S99nx-e5',
            'etc/init.d/e5-other',
            'etc/init.d/nx-other/child',
            'usr/share/e5-infoscreen/index.html',
            'usr/bin/ucode',
            'opt/e5/bin/busybox',
        )
        for rel in disallowed:
            with self.subTest(rel=rel):
                source = write_archive(
                    self.archive_path('disallowed'),
                    [(rel, b'x', 0o644)],
                )
                with self.assertRaises(ValueError):
                    stage_runtime.validate_archive(source)

    def test_owned_path_allowlist_accepts_known_runtime_targets(self):
        allowed = (
            stage_runtime.MANIFEST_NAME,
            'opt/nx-e5/upstream/www/app.js',
            'opt/nx-e5/upstream/builtin/phone/manifest.json',
            'opt/nx-e5/http/usr/sbin/uhttpd',
            'opt/nx-e5/nx-charge.uc',
            'opt/nx-e5/nx-keys',
            'opt/nx-e5/sml-voltage-check',
            'opt/nx-e5/e5-voice-native',
            'etc/e5-infoscreen/plugins/esim/manifest.json',
            'etc/rc.button/power',
            'usr/libexec/t551m-screen-power',
            'usr/libexec/e5-screen-output',
            'usr/libexec/e5-infoscreen/output-power',
            'usr/libexec/e5-infoscreen/plugin',
            'usr/libexec/e5-infoscreen/update',
            'usr/libexec/e5-infoscreen/update-job',
            'usr/libexec/unisoc-modem/cpu-control',
        )
        for rel in allowed:
            with self.subTest(rel=rel):
                stage_runtime._validate_owned_path(rel)

        for rel in stage_runtime.RETIRED_CPU_VOLTAGE_PATHS:
            with self.subTest(retired=rel):
                with self.assertRaisesRegex(ValueError, 'Retired NX CPU'):
                    stage_runtime._validate_owned_path(rel)

    def test_rejects_invalid_gzip_and_bad_archive_elf(self):
        bad_gzip = self.temp_path / 'not-gzip.tgz'
        bad_gzip.write_bytes(b'this is not a gzip stream')
        with self.assertRaisesRegex(ValueError, 'Invalid compressed tar'):
            stage_runtime.validate_archive(bad_gzip)

        wrong_arch = write_archive(
            self.archive_path('wrong-elf'),
            [('opt/nx-e5/e5-voice-native',
              make_elf(machine=62), 0o755)],
        )
        with self.assertRaisesRegex(ValueError, 'AArch64'):
            stage_runtime.validate_archive(wrong_arch)

        bad_interp = write_archive(
            self.archive_path('relative-interp'),
            [('opt/nx-e5/e5-voice-native',
              make_elf(interp='lib/ld-musl-aarch64.so.1'), 0o755)],
        )
        with self.assertRaisesRegex(ValueError, 'interpreter'):
            stage_runtime.validate_archive(bad_interp)

    def test_parse_elf_reads_dependencies_and_rejects_malformed_headers(self):
        valid = make_elf(
            interp='/lib/ld-musl-aarch64.so.1',
            needed=('libc.so', 'libm.so.6'),
        )
        info = stage_runtime._parse_elf(valid, 'fixture')
        self.assertEqual(info['machine'], 183)
        self.assertEqual(info['interp'], '/lib/ld-musl-aarch64.so.1')
        self.assertEqual(info['needed'], ('libc.so', 'libm.so.6'))
        self.assertIsNone(stage_runtime._parse_elf(b'plain text', 'fixture'))

        with self.assertRaisesRegex(ValueError, 'AArch64'):
            stage_runtime._parse_elf(make_elf(machine=62), 'fixture')
        with self.assertRaisesRegex(ValueError, 'interpreter'):
            stage_runtime._parse_elf(
                make_elf(interp='relative/ld.so'), 'fixture')
        for interpreter in ('//lib/ld-musl-aarch64.so.1',
                            '/lib/../ld-musl-aarch64.so.1',
                            '/lib\\ld-musl-aarch64.so.1'):
            with self.subTest(interpreter=interpreter):
                with self.assertRaisesRegex(ValueError, 'Unsafe ELF interpreter'):
                    stage_runtime._parse_elf(
                        make_elf(interp=interpreter), 'fixture')
        with self.assertRaisesRegex(ValueError, 'segment exceeds'):
            stage_runtime._parse_elf(valid[:-1], 'fixture')

        broken_dynamic = bytearray(make_elf(needed=('libc.so',)))
        dynamic_offset = struct.unpack_from('<Q', broken_dynamic, 120 + 8)[0]
        # Second dynamic entry is DT_STRTAB; make its vaddr unresolvable.
        struct.pack_into('<Q', broken_dynamic, dynamic_offset + 16 + 8,
                         0xdead0000)
        with self.assertRaisesRegex(ValueError, 'dynamic string table'):
            stage_runtime._parse_elf(bytes(broken_dynamic), 'fixture')


class StagingTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.temp_path = Path(self.temp.name)
        self.counter = 0

    def test_boot_compat_increment_is_verified_only_when_complete(self):
        root = self.root_path('boot-compat')
        ui_files = {
            'usr/share/luci/menu.d/luci-app-nxboot.json',
            'usr/share/rpcd/acl.d/luci-app-nxboot.json',
            'www/luci-static/resources/view/nxboot/switch.js',
        }
        self.assertTrue(ui_files.issubset(stage_runtime.BOOT_COMPAT_FILES))
        self.assertIn('etc/init.d/e5-boot-ok', stage_runtime.BOOT_COMPAT_FILES)
        for retired in (
            'etc/init.d/nx-boot-default',
            'usr/libexec/nx-boot-compat/boot-default.uc',
        ):
            self.assertNotIn(retired, stage_runtime.BOOT_COMPAT_FILES)
        for relative, mode in stage_runtime.BOOT_COMPAT_FILES.items():
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture\n')
            if os.name != 'nt':
                path.chmod(mode)
        result = stage_runtime._verify_boot_compat_increment(root)
        self.assertEqual(result['status'], 'verified')
        self.assertFalse(result['enabled'])
        self.assertEqual(result['service_mode'], 'auto_default')

        if SYMLINKS_SUPPORTED:
            rc_dir = root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            service_link = rc_dir / 'S99e5-boot-ok'
            os.symlink('../init.d/e5-boot-ok', service_link)
            linked = stage_runtime._verify_boot_compat_increment(root)
            self.assertTrue(linked['enabled'])

            duplicate = rc_dir / 'S98e5-boot-ok'
            os.symlink('../init.d/e5-boot-ok', duplicate)
            with self.assertRaisesRegex(ValueError, 'Duplicate'):
                stage_runtime._verify_boot_compat_increment(root)
            duplicate.unlink()

            service_link.unlink()
            os.symlink('../init.d/other', service_link)
            with self.assertRaisesRegex(ValueError, 'service link target'):
                stage_runtime._verify_boot_compat_increment(root)
            service_link.unlink()
            os.symlink('../init.d/e5-boot-ok', service_link)

        legacy = root / 'etc/init.d/nx-boot-default'
        legacy.write_bytes(b'legacy\n')
        with self.assertRaisesRegex(ValueError, 'Legacy NX302J boot'):
            stage_runtime._verify_boot_compat_increment(root)
        legacy.unlink()

        (root / 'usr/libexec/rpcd/nxboot').unlink()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            stage_runtime._verify_boot_compat_increment(root)

        missing_ui = 'www/luci-static/resources/view/nxboot/switch.js'
        for relative in ui_files:
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b'fixture\n')
            if os.name != 'nt':
                path.chmod(stage_runtime.BOOT_COMPAT_FILES[relative])
        (root / missing_ui).unlink()
        with self.assertRaisesRegex(ValueError, 'Incomplete'):
            stage_runtime._verify_boot_compat_increment(root)

    def archive_path(self, label='stage'):
        self.counter += 1
        return self.temp_path / f'{self.counter:03d}-{label}.tgz'

    def root_path(self, label='root'):
        self.counter += 1
        return self.temp_path / f'{self.counter:03d}-{label}'

    def assert_rejected_without_changes(self, root, archive, pattern):
        before = snapshot_tree(root)
        with self.assertRaisesRegex(ValueError, pattern):
            stage_runtime.stage(root, archive)
        self.assertEqual(snapshot_tree(root), before)

    @unittest.skipUnless(DEFAULT_ARCHIVE.is_file(), 'workspace artifact absent')
    def test_real_archive_is_incremental_preserving_and_idempotent(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('real'))
        package = stage_runtime.validate_archive(DEFAULT_ARCHIVE)
        first = stage_runtime.stage(root, DEFAULT_ARCHIVE)

        self.assertEqual(first['payload_count'], 76)
        self.assertEqual(first['manifest_sha256'], EXPECTED_MANIFEST_SHA256)
        self.assertEqual(len(first['written']), first['payload_count'] + 2)
        self.assertEqual(first['unchanged'], [])
        self.assertIsNone(first['legacy_share_backup'])
        self.assertEqual(first['legacy_cpu_voltage_removed'], [])
        self.assertEqual(
            first['retired_archive_paths'],
            ['etc/init.d/nx-voltage', 'opt/nx-e5/nx-voltage.uc'],
        )
        expected_links = sorted([
            'etc/rc.d/S08nx-charge-mode',
            'etc/rc.d/K09nx-e5',
            'etc/rc.d/K10nx-charge',
            'etc/rc.d/K10nx-keys',
            'etc/rc.d/S98nx-charge',
            'etc/rc.d/S98nx-keys',
            'opt/nx-e5/upstream/www/plugins/esim',
            'opt/nx-e5/upstream/www/plugins/own',
            'opt/nx-e5/upstream/www/plugins/phone',
        ])
        self.assertEqual(first['links_created'], expected_links)
        self.assertEqual(first['verified']['files'], 76)
        self.assertEqual(
            first['boot_compat'],
            {'status': 'not_integrated', 'enabled': False},
        )

        self.assertEqual(
            (root / 'etc/config/e5-infoscreen').read_bytes(), USER_CONFIG)
        self.assertEqual(
            (root / 'etc/e5-infoscreen/wallpapers/desktop.png').read_bytes(),
            USER_WALLPAPER,
        )
        self.assertEqual(
            (root / 'etc/e5-infoscreen/plugins/own/manifest.json').read_bytes(),
            USER_PLUGIN_MANIFEST,
        )
        self.assertEqual(
            (root / 'opt/nx-e5/custom.bak').read_bytes(),
            b'preserve-existing-runtime-file\n',
        )
        self.assertEqual(
            (root / 'opt/nx-e5/native.sha256').read_bytes(),
            package.manifest,
        )
        self.assertTrue((root / 'opt/nx-e5/upstream-http.enabled').is_file())
        self.assertEqual(
            os.readlink(root / 'usr/share/e5-infoscreen'),
            '/opt/nx-e5/upstream',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/phone'),
            '../../builtin/phone',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/esim'),
            '/etc/e5-infoscreen/plugins/esim',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/own'),
            '/etc/e5-infoscreen/plugins/own',
        )
        for link_name, target in (
            ('K09nx-e5', '../init.d/nx-e5'),
            ('S98nx-charge', '../init.d/nx-charge'),
            ('K10nx-charge', '../init.d/nx-charge'),
            ('S98nx-keys', '../init.d/nx-keys'),
            ('K10nx-keys', '../init.d/nx-keys'),
        ):
            self.assertEqual(
                os.readlink(root / 'etc/rc.d' / link_name), target)
        self.assertFalse((root / 'etc/init.d/nx-voltage').exists())
        self.assertFalse((root / 'opt/nx-e5/nx-voltage.uc').exists())
        self.assertFalse((root / 'etc/rc.d/S99nx-voltage').exists())
        self.assertFalse((root / 'etc/rc.d/K89nx-voltage').exists())

        verified = stage_runtime.verify(root, DEFAULT_ARCHIVE)
        self.assertEqual(verified['files'], 76)
        self.assertEqual(verified['manifest_sha256'], EXPECTED_MANIFEST_SHA256)
        self.assertEqual(
            stage_runtime.verify(root)['manifest_sha256'],
            EXPECTED_MANIFEST_SHA256,
        )

        staged_stats = {}
        for rel in first['written']:
            current = os.lstat(root.joinpath(*rel.split('/')))
            staged_stats[rel] = (current.st_ino, current.st_mtime_ns)

        second = stage_runtime.stage(root, DEFAULT_ARCHIVE)
        self.assertEqual(second['written'], [])
        self.assertEqual(len(second['unchanged']), second['payload_count'] + 2)
        self.assertEqual(second['links_created'], [])
        self.assertEqual(len(second['links_kept']), 9)
        self.assertIsNone(second['legacy_share_backup'])
        for rel, before in staged_stats.items():
            current = os.lstat(root.joinpath(*rel.split('/')))
            self.assertEqual(
                (current.st_ino, current.st_mtime_ns), before, rel)

    def test_stage_removes_legacy_cpu_voltage_and_preserves_upstream_services(self):
        root = make_nx302j_root(self.root_path('cpu-voltage-cleanup'))
        legacy_files = (
            'etc/init.d/nx-voltage',
            'opt/nx-e5/nx-voltage.uc',
            'etc/init.d/unisoc-cpu',
        )
        for rel in legacy_files:
            put(
                root,
                rel,
                b'legacy\n',
                0o755 if rel.startswith('etc/init.d/') else 0o644,
            )
        for rel in (
            'etc/init.d/unisoc-cpu-cores',
            'etc/init.d/unisoc-cpu-idle',
        ):
            put(root, rel, b'upstream\n', 0o755)
        legacy_links = (
            ('K89nx-voltage', '../init.d/nx-voltage'),
            ('S99nx-voltage', '../init.d/nx-voltage'),
            ('K89unisoc-cpu', '../init.d/unisoc-cpu'),
            ('S99unisoc-cpu', '../init.d/unisoc-cpu'),
        )
        if SYMLINKS_SUPPORTED:
            rc_dir = root / 'etc/rc.d'
            rc_dir.mkdir(parents=True, exist_ok=True)
            for name, target in legacy_links:
                os.symlink(target, rc_dir / name)
            os.symlink(
                '../init.d/e5-cpu', rc_dir / 'S13e5-cpu'
            )
            os.symlink(
                '../init.d/unisoc-cpu-cores',
                rc_dir / 'S99unisoc-cpu-cores',
            )
            os.symlink(
                '../init.d/unisoc-cpu-idle',
                rc_dir / 'S99unisoc-cpu-idle',
            )
        archive = write_archive(
            self.archive_path('cpu-voltage-cleanup'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        result = stage_runtime.stage(root, archive)
        expected_removed = sorted(
            list(legacy_files)
            + ['etc/rc.d/' + name for name, _target in legacy_links]
        )
        self.assertEqual(
            result['legacy_cpu_voltage_removed'], expected_removed
        )
        for rel in expected_removed:
            self.assertFalse(
                os.path.lexists(root.joinpath(*rel.split('/'))), rel
            )
        for rel in (
            'etc/init.d/e5-cpu',
            'etc/init.d/unisoc-cpu-cores',
            'etc/init.d/unisoc-cpu-idle',
        ):
            self.assertTrue(
                root.joinpath(*rel.split('/')).is_file(), rel
            )
        if SYMLINKS_SUPPORTED:
            self.assertEqual(
                os.readlink(root / 'etc/rc.d/S13e5-cpu'),
                '../init.d/e5-cpu',
            )
            self.assertEqual(
                os.readlink(root / 'etc/rc.d/S99unisoc-cpu-cores'),
                '../init.d/unisoc-cpu-cores',
            )
            self.assertEqual(
                os.readlink(root / 'etc/rc.d/S99unisoc-cpu-idle'),
                '../init.d/unisoc-cpu-idle',
            )
        stage_runtime.verify(root, archive)
        second = stage_runtime.stage(root, archive)
        self.assertEqual(second['legacy_cpu_voltage_removed'], [])

    @unittest.skipUnless(SYMLINKS_SUPPORTED, 'requires symlink support')
    def test_stage_rejects_wrong_legacy_cpu_voltage_link_target(self):
        root = make_nx302j_root(self.root_path('cpu-voltage-bad-link'))
        rc_dir = root / 'etc/rc.d'
        rc_dir.mkdir(parents=True, exist_ok=True)
        os.symlink('../init.d/other', rc_dir / 'S99nx-voltage')
        archive = write_archive(
            self.archive_path('cpu-voltage-bad-link'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        self.assert_rejected_without_changes(
            root, archive, 'Unexpected legacy NX CPU service link target'
        )

    @unittest.skipUnless(DEFAULT_ARCHIVE.is_file(), 'workspace artifact absent')
    def test_two_roots_staged_from_same_artifact_are_identical(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        first_root = make_nx302j_root(self.root_path('repro-a'))
        second_root = make_nx302j_root(self.root_path('repro-b'))
        stage_runtime.stage(first_root, DEFAULT_ARCHIVE)
        stage_runtime.stage(second_root, DEFAULT_ARCHIVE)
        self.assertEqual(
            snapshot_tree(first_root), snapshot_tree(second_root))
        self.assertEqual(
            stage_runtime.verify(first_root)['manifest_sha256'],
            stage_runtime.verify(second_root)['manifest_sha256'],
        )

    def test_stage_migrates_legacy_share_directory_and_keeps_backup(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(
            self.root_path('legacy-share'), legacy_share=True)
        archive = write_archive(
            self.archive_path('legacy-share'),
            [('opt/nx-e5/upstream/index.html',
              b'<html>new upstream screen</html>\n', 0o644)],
        )
        result = stage_runtime.stage(root, archive)
        backup = root / 'opt/nx-e5/legacy/usr-share-e5-infoscreen'
        self.assertEqual(
            result['legacy_share_backup'],
            'opt/nx-e5/legacy/usr-share-e5-infoscreen',
        )
        self.assertEqual(
            (backup / 'www/legacy.html').read_bytes(),
            b'<html>legacy local screen</html>\n',
        )
        self.assertEqual(
            (backup / 'ADAPTATION').read_bytes(), b'legacy-adaptation\n')
        self.assertEqual(
            os.readlink(root / 'usr/share/e5-infoscreen'),
            '/opt/nx-e5/upstream',
        )
        stage_runtime.verify(root, archive)

        second = stage_runtime.stage(root, archive)
        self.assertIsNone(second['legacy_share_backup'])
        self.assertEqual(second['written'], [])
        self.assertEqual(
            (backup / 'ADAPTATION').read_bytes(), b'legacy-adaptation\n')

    @unittest.skipIf(os.name == 'nt', 'requires POSIX inode/rename semantics')
    def test_stage_writes_only_changed_files(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('incremental'))
        same_path = put(
            root, 'opt/nx-e5/upstream/same.txt', b'same-bytes\n', 0o644)
        changed_path = put(
            root, 'opt/nx-e5/upstream/changed.txt', b'old-bytes\n', 0o644)
        same_before = os.lstat(same_path)
        changed_before = os.lstat(changed_path)
        archive = write_archive(
            self.archive_path('incremental'),
            [
                ('opt/nx-e5/upstream/same.txt', b'same-bytes\n', 0o644),
                ('opt/nx-e5/upstream/changed.txt',
                 b'new-bytes\n', 0o644),
            ],
        )
        result = stage_runtime.stage(root, archive)
        self.assertEqual(result['unchanged'], ['opt/nx-e5/upstream/same.txt'])
        self.assertEqual(
            result['written'],
            sorted([
                'opt/nx-e5/native.sha256',
                'opt/nx-e5/upstream-http.enabled',
                'opt/nx-e5/upstream/changed.txt',
            ]),
        )
        same_after = os.lstat(same_path)
        self.assertEqual(
            (same_after.st_ino, same_after.st_mtime_ns),
            (same_before.st_ino, same_before.st_mtime_ns),
        )
        changed_after = os.lstat(changed_path)
        self.assertEqual(changed_path.read_bytes(), b'new-bytes\n')
        self.assertNotEqual(changed_after.st_ino, changed_before.st_ino)

        if os.name != 'nt':
            same_path.chmod(0o600)
            second = stage_runtime.stage(root, archive)
            self.assertEqual(
                second['written'], ['opt/nx-e5/upstream/same.txt'])
            self.assertEqual(stat.S_IMODE(os.lstat(same_path).st_mode), 0o644)

    def test_stage_preserves_existing_http_flag_and_rejects_bad_type(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('flag'))
        flag = put(
            root, 'opt/nx-e5/upstream-http.enabled', b'operator-note\n', 0o600)
        archive = write_archive(
            self.archive_path('flag'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        result = stage_runtime.stage(root, archive)
        self.assertEqual(flag.read_bytes(), b'operator-note\n')
        self.assertIn('opt/nx-e5/upstream-http.enabled', result['unchanged'])
        stage_runtime.verify(root, archive)

        bad_root = make_nx302j_root(self.root_path('flag-bad'))
        bad_flag = bad_root / 'opt/nx-e5/upstream-http.enabled'
        bad_flag.parent.mkdir(parents=True, exist_ok=True)
        os.symlink(str(self.temp_path / 'outside-flag'), str(bad_flag))
        self.assert_rejected_without_changes(
            bad_root, archive, 'destination symlink')

    def test_stage_requires_nx302j_profile_and_root_dependencies(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        archive = write_archive(
            self.archive_path('deps'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        missing_profile = make_nx302j_root(
            self.root_path('no-profile'), profile=None)
        self.assert_rejected_without_changes(
            missing_profile, archive, 'Missing NX302J device profile')
        wrong_profile = make_nx302j_root(
            self.root_path('wrong-profile'), profile='changxing60\n')
        self.assert_rejected_without_changes(
            wrong_profile, archive, 'non-NX302J')

        root = make_nx302j_root(self.root_path('deps-root'))
        required = (
            tuple(stage_runtime.REQUIRED_EXECUTABLES)
            + tuple(stage_runtime.REQUIRED_FILES)
        )
        for rel in required:
            with self.subTest(missing=rel):
                target = root.joinpath(*rel.split('/'))
                saved_data = target.read_bytes()
                saved_mode = stat.S_IMODE(os.lstat(target).st_mode)
                target.unlink()
                self.assert_rejected_without_changes(
                    root, archive, 'Missing NX302J runtime dependency')
                put(root, rel, saved_data, saved_mode)

        if os.name != 'nt':
            cage = root / 'usr/bin/cage'
            cage.chmod(0o644)
            self.assert_rejected_without_changes(
                root, archive, 'not executable')
            cage.chmod(0o755)

    def test_stage_migrates_legacy_sms_notify_wrapper(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        archive = write_archive(
            self.archive_path('sms-notify'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        legacy = (
            b'#!/bin/sh\n'
            b'[ "$#" = 1 ] && [ "$1" = test ] || exit 2\n'
            b'cfg() { uci -q get "e5-notify.sms.$1" || echo "$2"; }\n'
            b'\n'
            b'set -f\n'
            b'ran=0\n'
            b'if [ "$(cfg sound 1)" = 1 ]; then\n'
            b'    /usr/libexec/e5-notification-sound sms || exit $?\n'
            b'    ran=1\n'
            b'fi\n'
            b'if [ "$(cfg vibrate 1)" = 1 ]; then\n'
            b'    e5-vibrate $(cfg pattern "250 150 250") || exit $?\n'
            b'    ran=1\n'
            b'fi\n'
            b'[ "$ran" = 1 ]\n'
        )
        self.assertEqual(
            hashlib.sha256(legacy).hexdigest(),
            stage_runtime.LEGACY_SMS_NOTIFY_SHA256,
        )
        root = make_nx302j_root(self.root_path('sms-notify-legacy'))
        link = root / 'usr/bin/e5-sms-notify'
        link.unlink()
        put(root, 'usr/bin/e5-sms-notify', legacy, 0o755)
        stage_runtime.stage(root, archive)
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), stage_runtime.SMS_NOTIFY_TARGET)
        stage_runtime.verify(root, archive)
        stage_runtime.stage(root, archive)
        self.assertEqual(os.readlink(link), stage_runtime.SMS_NOTIFY_TARGET)

    def test_stage_rejects_unknown_sms_notify_file(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        archive = write_archive(
            self.archive_path('sms-notify-unknown'),
            [('opt/nx-e5/upstream/a.txt', b'a')],
        )
        root = make_nx302j_root(self.root_path('sms-notify-unknown'))
        link = root / 'usr/bin/e5-sms-notify'
        link.unlink()
        put(root, 'usr/bin/e5-sms-notify', b'#!/bin/sh\nexit 9\n', 0o755)
        self.assert_rejected_without_changes(
            root, archive, 'Unknown /usr/bin/e5-sms-notify')

    def test_stage_checks_elf_interpreter_and_transitive_libraries(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        needed = ('libgio-2.0.so.0', 'libc.so')
        archive = write_archive(
            self.archive_path('elf-deps'),
            [('opt/nx-e5/e5-voice-native',
              make_elf(interp='/lib/ld-musl-aarch64.so.1', needed=needed),
              0o755)],
        )
        good_root = make_nx302j_root(self.root_path('elf-good'))
        stage_runtime.stage(good_root, archive)
        stage_runtime.verify(good_root, archive)
        (good_root / 'bin/sh').unlink()
        with self.assertRaisesRegex(
                ValueError, 'Missing NX302J runtime dependency'):
            stage_runtime.verify(good_root, archive)
        with self.assertRaisesRegex(
                ValueError, 'Missing NX302J runtime dependency'):
            stage_runtime.verify(good_root)
        put(good_root, 'bin/sh', b'#!/bin/sh\nexit 0\n', 0o755)
        (good_root / 'usr/lib/libgio-2.0.so.0').unlink()
        with self.assertRaisesRegex(
                ValueError, 'Missing shared library libgio-2.0.so.0'):
            stage_runtime.verify(good_root, archive)
        with self.assertRaisesRegex(
                ValueError, 'Missing shared library libgio-2.0.so.0'):
            stage_runtime.verify(good_root)

        no_loader = make_nx302j_root(self.root_path('elf-no-loader'))
        (no_loader / 'lib/ld-musl-aarch64.so.1').unlink()
        self.assert_rejected_without_changes(
            no_loader, archive, 'Missing ELF interpreter')

        no_library = make_nx302j_root(self.root_path('elf-no-lib'))
        (no_library / 'usr/lib/libgio-2.0.so.0').unlink()
        self.assert_rejected_without_changes(
            no_library, archive,
            'Missing shared library libgio-2.0.so.0')

        text_loader = make_nx302j_root(self.root_path('elf-text-loader'))
        put(text_loader, 'lib/ld-musl-aarch64.so.1',
            b'not-an-elf-loader\n', 0o755)
        self.assert_rejected_without_changes(
            text_loader, archive, 'interpreter is not an ELF')

        text_library = make_nx302j_root(self.root_path('elf-text-library'))
        put(text_library, 'usr/lib/libgio-2.0.so.0',
            b'not-an-elf-library\n', 0o644)
        self.assert_rejected_without_changes(
            text_library, archive, 'library is not an ELF')

        transitive = make_nx302j_root(self.root_path('elf-transitive'))
        put(
            transitive,
            'usr/lib/libc.so',
            make_elf(needed=('libmissing.so.42',)),
            0o644,
        )
        self.assert_rejected_without_changes(
            transitive, archive,
            'Missing shared library libmissing.so.42')

        archive_lib = write_archive(
            self.archive_path('elf-archive-lib'),
            [
                ('opt/nx-e5/e5-voice-native',
                 make_elf(interp='/lib/ld-musl-aarch64.so.1',
                          needed=('libcustom.so.1',)),
                 0o755),
                ('opt/nx-e5/http/usr/lib/libcustom.so.1',
                 make_elf(), 0o644),
            ],
        )
        custom_root = make_nx302j_root(self.root_path('elf-custom'))
        stage_runtime.stage(custom_root, archive_lib)
        stage_runtime.verify(custom_root, archive_lib)

        for index, (needed_name, pattern) in enumerate((
            ('/lib/../libevil.so', 'Unsafe DT_NEEDED path'),
            ('../libevil.so', 'Unsupported relative DT_NEEDED path'),
            ('lib\\evil.so', 'Unsupported relative DT_NEEDED path'),
            ('..', 'Unsafe DT_NEEDED name'),
        )):
            with self.subTest(needed=needed_name):
                bad_archive = write_archive(
                    self.archive_path(f'elf-bad-needed-{index}'),
                    [('opt/nx-e5/e5-voice-native',
                      make_elf(needed=(needed_name,)), 0o755)],
                )
                bad_root = make_nx302j_root(
                    self.root_path(f'elf-bad-needed-{index}'))
                self.assert_rejected_without_changes(
                    bad_root, bad_archive, pattern)

    @unittest.skipIf(os.name == 'nt', 'requires POSIX inode/rename semantics')
    def test_verify_rejects_symlinked_directory_chains(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        phone_root = make_nx302j_root(self.root_path('verify-builtin-link'))
        phone_archive = write_archive(
            self.archive_path('verify-builtin-link'),
            [('opt/nx-e5/upstream/builtin/phone/manifest.json',
              b'{"id":"phone"}\n', 0o644)],
        )
        stage_runtime.stage(phone_root, phone_archive)
        builtin = phone_root / 'opt/nx-e5/upstream/builtin'
        moved_builtin = self.temp_path / 'moved-builtin'
        external_builtin = self.temp_path / 'external-builtin'
        external_builtin.mkdir()
        (external_builtin / 'phone').mkdir()
        os.rename(builtin, moved_builtin)
        os.symlink(str(external_builtin), str(builtin),
                   target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'Unsafe symlink'):
            stage_runtime.verify(phone_root, phone_archive)

        upstream_root = make_nx302j_root(self.root_path('verify-upstream-link'))
        upstream_archive = write_archive(
            self.archive_path('verify-upstream-link'),
            [('etc/init.d/nx-test', b'#!/bin/sh\n', 0o755)],
        )
        stage_runtime.stage(upstream_root, upstream_archive)
        upstream = upstream_root / 'opt/nx-e5/upstream'
        external_upstream = self.temp_path / 'external-upstream'
        external_upstream.mkdir()
        os.rename(upstream, self.temp_path / 'moved-upstream')
        os.symlink(str(external_upstream), str(upstream),
                   target_is_directory=True)
        with self.assertRaisesRegex(
                ValueError, 'Unsafe symlink in existing directory chain'):
            stage_runtime.verify(upstream_root, upstream_archive)

    def test_stage_builtin_phone_links_and_verify_detects_tampering(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('phone'))
        old_phone_manifest = b'{"id":"phone","version":"retained-old"}\n'
        put(root, 'etc/e5-infoscreen/plugins/phone/manifest.json',
            old_phone_manifest, 0o644)
        put(root, 'etc/e5-infoscreen/plugins/phone/legacy.js',
            b'// retained user copy\n', 0o644)

        builtin_manifest = json.dumps({
            'id': 'phone',
            'api_version': 2,
            'version': '1.6',
            'device_integration': 'e5-phone-audio-v1',
        }, separators=(',', ':')).encode('utf-8') + b'\n'
        archive = write_archive(
            self.archive_path('phone'),
            [
                ('etc/init.d/nx-e5',
                 b'#!/bin/sh /etc/rc.common\nSTART=99\nSTOP=09\n', 0o755),
                ('etc/e5-infoscreen/plugins/esim/manifest.json',
                 b'{"id":"esim","api_version":2}\n', 0o644),
                ('opt/nx-e5/upstream/builtin/phone/manifest.json',
                 builtin_manifest, 0o644),
            ],
        )
        result = stage_runtime.stage(root, archive)
        self.assertEqual(
            (root / 'etc/e5-infoscreen/plugins/phone/manifest.json').read_bytes(),
            old_phone_manifest,
        )
        self.assertEqual(
            (root / 'etc/e5-infoscreen/plugins/phone/legacy.js').read_bytes(),
            b'// retained user copy\n',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/phone'),
            '../../builtin/phone',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/esim'),
            '/etc/e5-infoscreen/plugins/esim',
        )
        self.assertEqual(
            os.readlink(root / 'opt/nx-e5/upstream/www/plugins/own'),
            '/etc/e5-infoscreen/plugins/own',
        )
        self.assertIn('etc/rc.d/K09nx-e5', result['links_created'])
        self.assertNotIn('etc/rc.d/S98nx-charge', result['links_created'])
        stage_runtime.verify(root, archive)

        phone_link = root / 'opt/nx-e5/upstream/www/plugins/phone'
        phone_link.unlink()
        os.symlink('/etc/e5-infoscreen/plugins/phone', str(phone_link),
                   target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'runtime link target'):
            stage_runtime.verify(root, archive)
        phone_link.unlink()
        os.symlink('../../builtin/phone', str(phone_link),
                   target_is_directory=True)
        stage_runtime.verify(root, archive)

        share_link = root / 'usr/share/e5-infoscreen'
        share_link.unlink()
        os.symlink('/opt/nx-e5/wrong', str(share_link),
                   target_is_directory=True)
        with self.assertRaisesRegex(ValueError, 'runtime link target'):
            stage_runtime.verify(root, archive)
        share_link.unlink()
        os.symlink('/opt/nx-e5/upstream', str(share_link),
                   target_is_directory=True)
        stage_runtime.verify(root, archive)

        builtin_path = root / 'opt/nx-e5/upstream/builtin/phone/manifest.json'
        builtin_bytes = builtin_path.read_bytes()
        builtin_path.write_bytes(b'{}\n')
        with self.assertRaisesRegex(ValueError, 'hash mismatch'):
            stage_runtime.verify(root, archive)
        builtin_path.write_bytes(builtin_bytes)
        stage_runtime.verify(root, archive)

    def test_stage_keeps_valid_links_and_rejects_wrong_or_occupied_links(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('existing-links'))
        (root / 'usr/share').mkdir(parents=True, exist_ok=True)
        os.symlink('/opt/nx-e5/upstream',
                   str(root / 'usr/share/e5-infoscreen'),
                   target_is_directory=True)
        put(root, 'etc/rc.d/S99nx-e5', b'placeholder', 0o644)
        (root / 'etc/rc.d/S99nx-e5').unlink()
        (root / 'etc/rc.d/S99nx-e5').parent.mkdir(parents=True, exist_ok=True)
        os.symlink('../init.d/nx-e5', str(root / 'etc/rc.d/S99nx-e5'))
        plugin_dir = root / 'opt/nx-e5/upstream/www/plugins'
        plugin_dir.mkdir(parents=True, exist_ok=True)
        os.symlink('/etc/e5-infoscreen/plugins/own',
                   str(plugin_dir / 'own'),
                   target_is_directory=True)

        archive = write_archive(
            self.archive_path('existing-links'),
            [
                ('etc/init.d/nx-e5',
                 b'#!/bin/sh /etc/rc.common\nSTART=99\nSTOP=09\n', 0o755),
                ('opt/nx-e5/upstream/a.txt', b'a'),
            ],
        )
        result = stage_runtime.stage(root, archive)
        self.assertEqual(result['links_created'], ['etc/rc.d/K09nx-e5'])
        self.assertEqual(result['links_removed'], ['etc/rc.d/S99nx-e5'])
        self.assertIn(
            'opt/nx-e5/upstream/www/plugins/own', result['links_kept'])
        self.assertIsNone(result['legacy_share_backup'])
        stage_runtime.verify(root, archive)

        wrong_share = make_nx302j_root(self.root_path('wrong-share'))
        (wrong_share / 'usr/share').mkdir(parents=True, exist_ok=True)
        os.symlink('/opt/nx-e5/other',
                   str(wrong_share / 'usr/share/e5-infoscreen'),
                   target_is_directory=True)
        self.assert_rejected_without_changes(
            wrong_share, archive, 'Unexpected /usr/share/e5-infoscreen link')

        wrong_rc = make_nx302j_root(self.root_path('wrong-rc'))
        (wrong_rc / 'etc/rc.d').mkdir(parents=True, exist_ok=True)
        os.symlink('../init.d/other',
                   str(wrong_rc / 'etc/rc.d/S99nx-e5'))
        self.assert_rejected_without_changes(
            wrong_rc, archive, 'Unexpected legacy graphics link target')

        wrong_plugin = make_nx302j_root(self.root_path('wrong-plugin'))
        wrong_plugins = wrong_plugin / 'opt/nx-e5/upstream/www/plugins'
        wrong_plugins.mkdir(parents=True, exist_ok=True)
        os.symlink('/etc/e5-infoscreen/plugins/other',
                   str(wrong_plugins / 'own'),
                   target_is_directory=True)
        self.assert_rejected_without_changes(
            wrong_plugin, archive, 'Unexpected symlink target')

        occupied = make_nx302j_root(self.root_path('occupied-link'))
        (occupied / 'etc/rc.d/S99nx-e5').mkdir(parents=True, exist_ok=True)
        self.assert_rejected_without_changes(
            occupied, archive, 'Legacy graphics autostart is occupied')

        share_file = make_nx302j_root(self.root_path('share-file'))
        put(share_file, 'usr/share/e5-infoscreen', b'not-a-directory')
        self.assert_rejected_without_changes(
            share_file, archive, 'exists and is not a directory')

    def test_stage_rejects_symlinks_and_non_directory_parents(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        archive = write_archive(
            self.archive_path('dest-safety'),
            [('opt/nx-e5/upstream/a.txt', b'archive-content')],
        )

        root = make_nx302j_root(self.root_path('parent-symlink'))
        external = self.temp_path / 'external-dir'
        external.mkdir()
        put(external, 'sentinel.txt', b'do-not-touch\n')
        upstream = root / 'opt/nx-e5/upstream'
        os.symlink(str(external), str(upstream), target_is_directory=True)
        self.assert_rejected_without_changes(
            root, archive, 'Unsafe symlink in target directory chain')
        self.assertEqual(
            (external / 'sentinel.txt').read_bytes(), b'do-not-touch\n')
        self.assertFalse((external / 'a.txt').exists())

        target_root = make_nx302j_root(self.root_path('target-symlink'))
        external_file = self.temp_path / 'external-file.txt'
        external_file.write_bytes(b'external-target\n')
        (target_root / 'opt/nx-e5/upstream').mkdir(parents=True)
        os.symlink(str(external_file),
                   str(target_root / 'opt/nx-e5/upstream/a.txt'))
        self.assert_rejected_without_changes(
            target_root, archive, 'destination symlink')
        self.assertEqual(external_file.read_bytes(), b'external-target\n')

        regular_parent = make_nx302j_root(self.root_path('parent-file'))
        put(regular_parent, 'opt/nx-e5/upstream', b'i-am-a-file')
        self.assert_rejected_without_changes(
            regular_parent, archive, 'Target parent is not a directory')

    def test_transaction_rolls_back_all_changes_on_verification_failure(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(
            self.root_path('rollback'), legacy_share=True)
        put(root, 'opt/nx-e5/nx-test.uc', b'old-script\n', 0o644)
        archive = write_archive(
            self.archive_path('rollback'),
            [
                ('opt/nx-e5/nx-test.uc', b'new-script\n', 0o644),
                ('opt/nx-e5/upstream/new/page.html',
                 b'<html>new</html>\n', 0o644),
                ('etc/e5-infoscreen/plugins/esim/manifest.json',
                 b'{"id":"esim"}\n', 0o644),
            ],
        )
        before = snapshot_tree(root)
        with mock.patch.object(
                stage_runtime, '_verify_root',
                side_effect=ValueError('injected verification failure')):
            with self.assertRaisesRegex(
                    ValueError, 'injected verification failure'):
                stage_runtime.stage(root, archive)
        self.assertEqual(snapshot_tree(root), before)
        self.assertFalse(
            any('.stage-runtime.tmp' in rel for rel in snapshot_tree(root)))

    def test_cli_stage_check_and_error_status(self):
        self.assertTrue(SYMLINKS_SUPPORTED)
        root = make_nx302j_root(self.root_path('cli'))
        archive = write_archive(
            self.archive_path('cli'),
            [('opt/nx-e5/upstream/hello.txt', b'hello\n')],
        )
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = stage_runtime.main(
                ['--root', str(root), '--archive', str(archive)])
        self.assertEqual(code, 0)
        self.assertEqual(stderr.getvalue(), '')
        self.assertIn('staged 1 payload files', stdout.getvalue())
        self.assertIn('3 updated', stdout.getvalue())

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = stage_runtime.main(
                ['--root', str(root), '--archive', str(archive), '--check'])
        self.assertEqual(code, 0)
        self.assertIn('verified 1 files', stdout.getvalue())

        before = snapshot_tree(root)
        missing = self.temp_path / 'missing-native-ui.tgz'
        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = stage_runtime.main(
                ['--root', str(root), '--archive', str(missing)])
        self.assertEqual(code, 2)
        self.assertIn('stage-runtime:', stderr.getvalue())
        self.assertEqual(snapshot_tree(root), before)

        stdout = io.StringIO()
        stderr = io.StringIO()
        with contextlib.redirect_stdout(stdout), \
                contextlib.redirect_stderr(stderr):
            code = stage_runtime.main(
                ['--root', str(self.temp_path / 'no-such-root'), '--check'])
        self.assertEqual(code, 2)
        self.assertIn('stage-runtime:', stderr.getvalue())

    def test_transaction_remove_file_and_directory_rollback(self):
        root = self.root_path('transaction-remove')
        nested = root / 'var/lib/nx-keep'
        nested.mkdir(parents=True)
        if os.name != 'nt':
            nested.chmod(0o750)
        removed = put(nested, 'state.bin', b'preserve-me\n', 0o600)
        directory_snapshot = snapshot_tree(root)

        transaction = stage_runtime._Transaction()
        transaction.remove_file(removed)
        self.assertFalse(os.path.lexists(removed))
        transaction.remove_dir(nested)
        self.assertFalse(os.path.lexists(nested))
        transaction.rollback()

        self.assertEqual(snapshot_tree(root), directory_snapshot)
        self.assertEqual(removed.read_bytes(), b'preserve-me\n')
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE(removed.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(nested.stat().st_mode), 0o750)
        self.assertEqual(transaction.undo, [])

        transaction.remove_file(removed)
        transaction.remove_dir(nested)
        transaction.ensure_dir(root / 'var/lib/nx-new')
        transaction.write_file(
            root / 'var/lib/nx-new/value',
            b'new-value\n',
            0o644,
        )
        transaction.rollback()
        self.assertEqual(snapshot_tree(root), directory_snapshot)

    @unittest.skipUnless(SYMLINKS_SUPPORTED, 'requires symlink support')
    def test_transaction_remove_symlink_rollback(self):
        root = self.root_path('transaction-symlink')
        target_dir = root / 'usr/share/nx-target'
        target_dir.mkdir(parents=True)
        put(target_dir, 'file.txt', b'target\n', 0o644)
        live_link = root / 'usr/share/nx-live-link'
        os.symlink(
            str(target_dir),
            str(live_link),
            target_is_directory=True,
        )
        dangling_link = root / 'usr/share/nx-dangling-link'
        os.symlink('missing-target', str(dangling_link))
        live_target = os.readlink(live_link)
        dangling_target = os.readlink(dangling_link)
        before = snapshot_tree(root)

        transaction = stage_runtime._Transaction()
        transaction.remove_file(live_link)
        transaction.remove_file(dangling_link)
        self.assertFalse(os.path.lexists(live_link))
        self.assertFalse(os.path.lexists(dangling_link))
        transaction.rollback()

        self.assertEqual(snapshot_tree(root), before)
        self.assertTrue(os.path.islink(live_link))
        self.assertEqual(os.readlink(live_link), live_target)
        self.assertTrue(os.path.islink(dangling_link))
        self.assertEqual(os.readlink(dangling_link), dangling_target)
        self.assertEqual(transaction.undo, [])


if __name__ == '__main__':
    unittest.main()
