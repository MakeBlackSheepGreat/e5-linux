#!/usr/bin/env python3
"""Save verified NX302J boot recovery images; no partition writes or reboots."""
import argparse
import json
from pathlib import Path
import gzip
import hashlib
import json
import os
import re
import runpy
import struct
import sys
import time
import zlib

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
sys.path.insert(0, str(TOP / 'installer'))
from backend.binary_io import pull_binary
from backend.state import DeviceLock, app_directory, atomic_json, sha
from backend.transport import Adb

PARTITIONS = tuple(name + '_' + slot for name in (
    'boot', 'vendor_boot', 'init_boot', 'dtb', 'dtbo', 'vbmeta',
    'sml', 'teecfg', 'trustos', 'uboot') for slot in ('a', 'b'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--serial', required=True)
    parser.add_argument('--out', type=Path, required=True)
    args = parser.parse_args()
    profile = json.loads((HERE / 'profile.json').read_text(encoding='utf-8'))
    adb = Adb(TOP, args.serial)
    if not adb.serial:
        raise ValueError('Select one explicit ADB device')
    if adb.root_status() != 'ready':
        raise ValueError('Allow shell root access before collecting')
    properties = {}
    for name in ('ro.product.model', 'ro.product.device', 'ro.product.board',
                 'ro.boot.slot_suffix', 'ro.boot.verifiedbootstate',
                 'ro.build.display.id', 'ro.build.fingerprint'):
        properties[name] = adb.shell('getprop ' + name).strip()
    if (properties['ro.product.model'] not in profile['android_models'] or
            properties['ro.product.device'] != profile['android_device'] or
            properties['ro.product.board'] != profile['android_board']):
        raise ValueError('Device model/board differs from the requested profile')
    slot = properties['ro.boot.slot_suffix']
    if slot not in ('_a', '_b'):
        raise ValueError('Current Android slot is unavailable')
    disk = adb.shell('readlink -f /dev/block/by-name/boot_' + slot[1:], root=True).strip()
    match = re.fullmatch(r'/dev/block/(sd[a-z]+)\d*', disk)
    if not match:
        raise ValueError('Cannot establish physical UFS identity')
    node = match[1]
    fields = ('string_descriptors/manufacturer_name',
              'string_descriptors/product_name',
              'string_descriptors/serial_number')
    def identity():
        parts = []
        for field in fields:
            parts.append(adb.shell(
                'cat /sys/class/block/' + node + '/device/' + field +
                ' 2>/dev/null || cat /sys/bus/platform/devices/*.ufs/' + field +
                ' 2>/dev/null', root=True).strip())
        value = '|'.join(parts)
        if not value.strip('|'):
            raise ValueError('Invalid UFS identity')
        return value
    token = identity()
    destination = Path(args.out).resolve()
    with __import__('contextlib').ExitStack() as locks:
        for lock_id in sorted({adb.serial, token}):
            locks.enter_context(DeviceLock(app_directory(), lock_id))
        destination.mkdir(parents=True, exist_ok=False, mode=0o700)
        manifest = {'version': 1, 'profile': profile['profile'], 'android_slot': slot[1:],
                    'linux_slot': 'b' if slot == '_a' else 'a', 'complete': False,
                    'disk': node, 'storage': 'ufs',
                    'device_tag': hashlib.sha256(token.encode()).hexdigest()[:12], 'files': {}}
        def record(name):
            path = destination / name
            manifest['files'][name] = {'bytes': path.stat().st_size, 'sha256': sha(path)}
            atomic_json(destination / 'manifest.json', manifest)
        def save(name, data):
            (destination / name).write_bytes(data)
            record(name)
        save('properties.txt', ''.join('[' + name + ']: [' + value + ']\n'
                                      for name, value in properties.items()).encode())
        save('cid.txt', (token + '\n').encode())
        for name, command in (('live.dtb', 'cat /sys/firmware/fdt'),
                              ('config.gz', 'cat /proc/config.gz'),
                              ('misc-head.bin', 'dd if=/dev/block/by-name/misc bs=4096 count=1 2>/dev/null')):
            data = adb.read(command)
            if name == 'live.dtb' and (len(data) < 40 or data[:4] != b'\xd0\x0d\xfe\xed' or
                                       struct.unpack_from('>I', data, 4)[0] != len(data)):
                raise ValueError('Invalid live device tree')
            if name == 'config.gz':
                gzip.decompress(data)
            if name == 'misc-head.bin' and len(data) != 4096:
                raise ValueError('Incomplete misc recovery header')
            save(name, data)
        for part in PARTITIONS:
            source = '/dev/block/by-name/' + part
            exists = adb.shell('test -b ' + source + '; echo $?', root=True).strip() == '0'
            if not exists:
                if part.startswith('boot_'):
                    raise ValueError('Required boot partition missing: ' + part)
                continue
            size = int(adb.shell('blockdev --getsize64 ' + source, root=True).strip())
            if not 0 < size <= 256 << 20:
                raise ValueError('Unexpected boot recovery partition size: ' + part)
            pull_binary(adb.call, adb.shell, 'dd if=' + source + ' bs=4M 2>/dev/null',
                        destination / (part + '.img'), expected_size=size)
            record(part + '.img')
        if adb.shell('getprop ro.boot.slot_suffix').strip() != slot or identity() != token:
            raise ValueError('Device identity/slot changed during backup')
        manifest['complete'] = True
        atomic_json(destination / 'manifest.json', manifest)
        print(json.dumps(manifest, ensure_ascii=False))


if __name__ == '__main__':
    main()
