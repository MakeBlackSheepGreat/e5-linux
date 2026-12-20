#!/usr/bin/env python3
"""Stage NX302J 6.18 Bluetooth startup into an offline OpenWrt root.

The generated Marlin3Lite firmware pair is validated against this board's raw
INI pair and hardware address before anything is written.  Variant selection
uses the base pair for NX302J (Marlin3Lite_AB), requires explicit selection
of the AA variant for other revisions, and never uses
the X-type ``.xpe`` files.  The hardware address comes from an explicit file,
``/mnt/vendor/btmac.txt``, or the local adapter entry in this root's Android
``bt_config.conf`` when the factory file is absent or all zero.

Startup reuses upstream ``e5-bt``, ``e5-bt-autostart``, ``e5-bt-connect``,
``e5-bt-check``, ``e5-bt-transport-ready``, the shared first-boot
``94-e5-bluetooth`` defaults and the upstream LuCI settings page/ACL.  The
duplicate vendor ``admin/services/bluetooth`` menu entry is disabled while its
RPC and view remain installed.  The init script waits a bounded time for the
character device ``/dev/ttyBT0``, refuses to duplicate an existing ``hci0``
owner or attach when ``hci0`` belongs to another tty, runs the vendor
transport gate, and then starts ``btattach``.  The recovery worker requires one
usable non-placeholder controller address with ``Powered: yes`` unless
autostart is disabled.  It requests BlueZ power-on only when the unique listed
controller is ``hci0`` bound to ``ttyBT0``; when ``hci0`` is absent from BlueZ,
it keeps upstream ``hciconfig hci0 up`` to rerun kernel setup.  An on-demand
scan gate verifies the same ``hci0`` tty binding and checks the BlueZ
scan-on/scan-off lifecycle, including failure cleanup and the
stopped-discovery state, without running at boot.  It records ``wlan0``
presence as an observation only and does not claim Wi-Fi coexistence
acceptance.  The transport gate writes and reads back only the vendor
``name=bluetooth``/``type=bluetooth`` rfkill entry, since the OpenWrt root has
no ``rfkill`` executable.

OpenWrt ``unisoc-bt-transport``, legacy ``mu300-bt`` startup entries and old
tty helper binaries are removed so only ``e5-bt`` attaches the tty.  Wi-Fi
files and configuration are never modified; conflicting early Wi-Fi module
ordering is rejected before any writes.  Candidate checks inspect compiled
kernel and module markers, while runtime readiness remains a separate hardware
acceptance item.
"""
from __future__ import annotations

import argparse
import configparser
import fnmatch
import json
import os
from pathlib import Path
import re
import runpy
import stat
import sys
import tarfile
import tempfile

def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError as error:
        if os.name != "nt" or "injected" in str(error):
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
PROJECT_ROOT = HERE.parents[2]
DEFAULT_CANDIDATE = PROJECT_ROOT / 'artifacts/nx-display/native/lts2/candidate11'

PROFILE = 'nx302j'
NX302J_CHIP_ID = 'Marlin3Lite_AB_0x2355B001'
PLACEHOLDER_ADDRESS = bytes.fromhex('279331142211')

FIRMWARE_ROOTS = (Path('usr/lib/firmware'), Path('lib/firmware'))
VARIANTS = {
    'base': ('bt_configure_pskey.ini', 'bt_configure_rf.ini'),
    'aa': ('bt_configure_pskey_aa.ini', 'bt_configure_rf_aa.ini'),
}
FIRMWARE_DIR = Path('lib/firmware/sprd')
PSKEY_BIN = FIRMWARE_DIR / 'marlin3lite_pskey.bin'
RF_BIN = FIRMWARE_DIR / 'marlin3lite_rf.bin'

BTMAC_FACTORY = Path('mnt/vendor/btmac.txt')
BTMAC_ANDROID_CONFIG = Path('mnt/e5-data/misc/bluedroid/bt_config.conf')

BT_INIT = Path('etc/init.d/e5-bt')
BT_AUTOSTART = Path('usr/libexec/e5-bt-autostart')
BT_CONNECT = Path('usr/libexec/e5-bt-connect')
BT_CHECK = Path('usr/libexec/e5-bt-check')
BT_TRANSPORT_READY = Path('opt/e5/e5-bt-transport-ready')
BT_SCAN_GATE = Path('opt/e5/e5-bt-scan-gate')
BT_CONFIG = Path('etc/config/e5-bluetooth')
BT_DEFAULTS = Path('etc/uci-defaults/94-e5-bluetooth')
BT_LUCI_MENU = Path('usr/share/luci/menu.d/luci-app-e5-bluetooth.json')
BT_LUCI_ACL = Path('usr/share/rpcd/acl.d/luci-app-e5-bluetooth.json')
BT_LUCI_VIEW = Path('www/luci-static/resources/view/e5-bluetooth/settings.js')
BT_VENDOR_MENU = Path('usr/share/luci/menu.d/luci-app-unisoc-bluetooth.json')
BT_START_LINK = Path('etc/rc.d/S61e5-bt')
MODULE_FILE = Path('etc/modules.d/00-nx302j-bt')
MODULE_TEXT = (
    '# NX302J 6.18 Bluetooth (managed by bt-lts.py)\n'
    'wcn_bsp\n'
    'sprdbt_tty\n'
)

UPSTREAM_BT_INIT = TOP / 'openwrt/overlay/etc/init.d/e5-bt'
UPSTREAM_BT_AUTOSTART = TOP / 'openwrt/overlay/usr/libexec/e5-bt-autostart'
UPSTREAM_BT_CONNECT = TOP / 'openwrt/overlay/usr/libexec/e5-bt-connect'
UPSTREAM_BT_CHECK = TOP / 'openwrt/overlay/usr/libexec/e5-bt-check'
UPSTREAM_BT_TRANSPORT_READY = TOP / 'rootfs/overlay/opt/e5/e5-bt-transport-ready'
UPSTREAM_BT_CONFIG = TOP / 'openwrt/overlay/etc/config/e5-bluetooth'
UPSTREAM_BT_DEFAULTS = TOP / 'openwrt/overlay/etc/uci-defaults/94-e5-bluetooth'
UPSTREAM_BT_LUCI_MENU = TOP / 'openwrt/overlay/usr/share/luci/menu.d/luci-app-e5-bluetooth.json'
UPSTREAM_BT_LUCI_ACL = TOP / 'openwrt/overlay/usr/share/rpcd/acl.d/luci-app-e5-bluetooth.json'
UPSTREAM_BT_LUCI_VIEW = TOP / 'openwrt/overlay/www/luci-static/resources/view/e5-bluetooth/settings.js'

EXECUTABLE_FILES = {
    BT_INIT,
    BT_AUTOSTART,
    BT_CONNECT,
    BT_CHECK,
    BT_TRANSPORT_READY,
    BT_SCAN_GATE,
    BT_DEFAULTS,
}

LEGACY_TTY_FILES = (
    'etc/init.d/mu300-bt',
    'etc/systemd/system/mu300-bluetooth.service',
    'opt/mu300/bin/bt-bringup',
    'opt/mu300/bin/bluetooth-start',
    'opt/mu300/bin/mu300-bt-init',
    'opt/mu300/bin/h4-attach',
)
UNISOC_TTY_FILES = (
    'etc/init.d/unisoc-bt-transport',
    'etc/systemd/system/unisoc-bt-transport.service',
)

REQUIRED_KERNEL_CONFIG = {
    'CONFIG_BT=y',
    'CONFIG_BT_BREDR=y',
    'CONFIG_BT_HCIUART=y',
    'CONFIG_BT_HCIUART_H4=y',
    'CONFIG_BT_HCIUART_SPRD=y',
    'CONFIG_RFKILL=y',
    'CONFIG_TTY=y',
    'CONFIG_SERIAL_SPRD=y',
    'CONFIG_UNISOC_WCN_BSP=m',
    'CONFIG_UNISOC_WCN_BSP_USER_VARIANT=y',
    'CONFIG_UNISOC_WLAN_COMBO=m',
    'CONFIG_UNISOC_WCN_BT=m',
}
REQUIRED_MODULES = ('wcn_bsp.ko', 'sprdbt_tty.ko', 'sprd_wlan_combo.ko')
CANDIDATE_KERNEL_MARKERS = (
    b'sprd: marlin3 configured',
    b'Marlin3 kept the default link policy',
)
CANDIDATE_MODULE_MARKERS = {
    'sprdbt_tty.ko': (
        b'mtty: BT is powered off, dropping',
        b'mtty_core_disable',
    ),
}

BLUETOOTH_STAGE = runpy.run_path(str(HERE / 'bluetooth-stage.py'))
ADDRESS = BLUETOOTH_STAGE['ADDRESS']


def _check_root(root):
    root = Path(root).resolve()
    if root == Path(root.anchor):
        raise ValueError('Refusing to stage the host filesystem root; use an offline root directory')
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file():
        raise ValueError('Missing offline NX302J profile: etc/e5/device-profile')
    try:
        value = marker.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read offline NX302J profile: ' + str(exc)) from exc
    if value != PROFILE:
        raise ValueError('Offline root profile is ' + (value or '<empty>') + ', expected ' + PROFILE)
    return root


def _inside(root, relative):
    path = root / relative
    resolved = path.resolve(strict=False)
    if resolved != root and not resolved.is_relative_to(root):
        raise ValueError('Path escapes offline root: ' + str(relative))
    return path


def _source_bytes(path):
    try:
        return Path(path).read_bytes().replace(b'\r\n', b'\n')
    except OSError as exc:
        raise ValueError('Cannot read upstream staging input ' + str(path) + ': ' + str(exc)) from exc


def _validate_candidate(candidate):
    path = Path(candidate).resolve()
    if not path.is_dir():
        raise ValueError('Missing 6.18 candidate directory: ' + str(candidate))
    release_path = path / 'kernel.release'
    config_path = path / 'config'
    modules_path = path / 'modules.tar'
    image_path = path / 'Image.lk'
    for required in (release_path, config_path, modules_path, image_path):
        if not required.is_file():
            raise ValueError('Incomplete 6.18 candidate, missing ' + required.name)
    release = release_path.read_text(encoding='ascii').strip()
    if not re.fullmatch(r'6\.18\.\d+-nx302j-lts\d*', release):
        raise ValueError('Candidate is not an NX302J 6.18 LTS build: ' + (release or '<empty>'))
    config = set(config_path.read_text(encoding='utf-8', errors='replace').splitlines())
    missing = sorted(REQUIRED_KERNEL_CONFIG.difference(config))
    if missing:
        raise ValueError('Candidate lacks Bluetooth/WCN requirements: ' + ', '.join(missing))
    try:
        image = image_path.read_bytes()
    except OSError as exc:
        raise ValueError('Cannot read candidate Image.lk: ' + str(exc)) from exc
    missing_image_markers = [marker.decode('ascii') for marker in CANDIDATE_KERNEL_MARKERS
                             if marker not in image]
    if missing_image_markers:
        raise ValueError('Candidate Image.lk lacks Marlin3 power-on support: '
                         + ', '.join(missing_image_markers))
    baseline = path / 'baseline.json'
    if baseline.is_file():
        try:
            baseline_data = json.loads(baseline.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, json.JSONDecodeError) as exc:
            raise ValueError('Invalid candidate baseline.json: ' + str(exc)) from exc
        if baseline_data.get('profile') != PROFILE:
            raise ValueError('Candidate baseline belongs to another board: ' + str(baseline_data.get('profile')))
    expected = {'lib/modules/' + release + '/' + name for name in REQUIRED_MODULES}
    found = set()
    module_data = {}
    try:
        with tarfile.open(modules_path, 'r:*') as archive:
            for member in archive:
                if member.isfile():
                    name = member.name.removeprefix('./')
                    found.add(name)
                    basename = Path(name).name
                    if name in expected and basename in CANDIDATE_MODULE_MARKERS:
                        stream = archive.extractfile(member)
                        if stream is None:
                            raise ValueError('Cannot extract candidate module: ' + basename)
                        module_data[basename] = stream.read()
    except (OSError, tarfile.TarError) as exc:
        raise ValueError('Cannot inspect candidate modules.tar: ' + str(exc)) from exc
    absent = sorted(expected.difference(found))
    if absent:
        raise ValueError('Candidate modules.tar lacks: ' + ', '.join(Path(name).name for name in absent))
    for basename, markers in CANDIDATE_MODULE_MARKERS.items():
        data = module_data.get(basename, b'')
        missing_markers = [marker.decode('ascii') for marker in markers if marker not in data]
        if missing_markers:
            raise ValueError('Candidate ' + basename + ' lacks shared-Wi-Fi protection: '
                             + ', '.join(missing_markers))
    return {'path': str(path), 'release': release}


def _reject_xpe(path):
    if '.xpe.' in Path(path).name.lower():
        raise ValueError('NX302J is a T-type chip; .xpe Bluetooth INIs are not allowed: ' + str(path))


def _pair_candidates(root, variant):
    pskey_name, rf_name = VARIANTS[variant]
    found = []
    partial = []
    for base_rel in FIRMWARE_ROOTS:
        base = root / base_rel
        if not base.is_dir():
            continue
        pskey = base / pskey_name
        rf = base / rf_name
        have_pskey, have_rf = pskey.is_file(), rf.is_file()
        if have_pskey and have_rf:
            found.append((pskey, rf))
        elif have_pskey or have_rf:
            partial.append((base_rel / (pskey_name if have_pskey else rf_name)))
    return found, partial


def _same_pair(left, right):
    try:
        return (left[0].read_bytes() == right[0].read_bytes()
                and left[1].read_bytes() == right[1].read_bytes())
    except OSError as exc:
        raise ValueError('Cannot read NX302J Bluetooth INIs: ' + str(exc)) from exc


def _select_pair(root, pskey=None, rf=None, variant='auto'):
    if variant not in ('auto', 'base', 'aa'):
        raise ValueError('Variant must be auto, base, or aa')
    if (pskey is None) != (rf is None):
        raise ValueError('Provide both --pskey and --rf for an explicit pair')
    if pskey is not None:
        pskey, rf = Path(pskey), Path(rf)
        _reject_xpe(pskey)
        _reject_xpe(rf)
        for path in (pskey, rf):
            if not path.is_file():
                raise ValueError('Missing explicit NX302J Bluetooth INI: ' + str(path))
        names = (pskey.name, rf.name)
        if names == VARIANTS['base']:
            selected = 'base'
        elif names == VARIANTS['aa']:
            selected = 'aa'
        else:
            raise ValueError('Explicit PSKEY/RF files must be a matching base or _aa pair')
        if variant != 'auto' and variant != selected:
            raise ValueError('Explicit INI pair is ' + selected + ', not requested variant ' + variant)
        return selected, pskey, rf

    candidates = {}
    partials = {}
    for name in VARIANTS:
        candidates[name], partials[name] = _pair_candidates(root, name)

    if variant == 'auto':
        if partials['aa']:
            raise ValueError('Incomplete _aa Bluetooth INI pair: ' + ', '.join(str(p) for p in partials['aa']))
        elif candidates['base']:
            selected = 'base'
        else:
            detail = ', '.join(str(p) for p in partials['base'])
            raise ValueError('Missing complete NX302J Bluetooth INI pair in usr/lib/firmware or lib/firmware'
                             + (': ' + detail if detail else '; .xpe files are not used'))
    else:
        selected = variant
        if not candidates[selected]:
            detail = ', '.join(str(p) for p in partials[selected])
            raise ValueError('Missing complete ' + selected + ' NX302J Bluetooth INI pair'
                             + (': ' + detail if detail else ''))

    choices = candidates[selected]
    first = choices[0]
    if any(not _same_pair(first, other) for other in choices[1:]):
        raise ValueError('Conflicting ' + selected + ' Bluetooth INI pairs in usr/lib/firmware and lib/firmware')
    return selected, first[0], first[1]


def _parse_address(text, source):
    value = text.strip()
    if not value:
        raise ValueError('Empty Bluetooth hardware address in ' + source)
    try:
        address = ADDRESS['parse_address'](value)
    except ValueError as exc:
        raise ValueError('Invalid Bluetooth hardware address in ' + source + ': ' + str(exc)) from exc
    if address == PLACEHOLDER_ADDRESS:
        raise ValueError('Placeholder Bluetooth hardware address rejected in ' + source)
    return address


def _read_address_file(path, label=None):
    try:
        text = Path(path).read_text(encoding='ascii')
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read Bluetooth hardware address from ' + (label or str(path)) + ': ' + str(exc)) from exc
    return text


def _resolve_address(root, btmac=None):
    if btmac is not None:
        path = Path(btmac)
        if not path.is_file():
            raise ValueError('Missing explicit Bluetooth hardware address file: ' + str(btmac))
        raw = _read_address_file(path)
        return _parse_address(raw, str(btmac)), str(btmac)

    factory = root / BTMAC_FACTORY
    use_android = False
    if factory.is_file():
        raw = _read_address_file(factory, '/' + BTMAC_FACTORY.as_posix())
        stripped = raw.strip()
        if not stripped:
            use_android = True
        elif re.fullmatch(r'(?:00:){5}00', stripped):
            use_android = True
        else:
            return _parse_address(raw, '/' + BTMAC_FACTORY.as_posix()), '/' + BTMAC_FACTORY.as_posix()
    else:
        use_android = True

    if not use_android:
        raise ValueError('Missing Bluetooth hardware address')
    config_path = root / BTMAC_ANDROID_CONFIG
    label = '/' + BTMAC_ANDROID_CONFIG.as_posix()
    if not config_path.is_file():
        raise ValueError('Missing Bluetooth hardware address: provide --btmac, /mnt/vendor/btmac.txt, '
                         'or local Android adapter identity in ' + label)
    parser = configparser.ConfigParser(interpolation=None, strict=False)
    try:
        parser.read_string(config_path.read_text(encoding='utf-8', errors='replace'),
                           source=str(config_path))
    except (OSError, configparser.Error) as exc:
        raise ValueError('Invalid local Android Bluetooth config ' + label + ': ' + str(exc)) from exc
    raw = parser.get('Adapter', 'Address', fallback='')
    return _parse_address(raw, label), label


def _build_pair(pskey, rf, address):
    text = ':'.join(f'{value:02x}' for value in address) + '\n'
    with tempfile.TemporaryDirectory(prefix='nx302j-btmac-') as folder:
        mac = Path(folder) / 'btmac.txt'
        mac.write_text(text, encoding='ascii')
        try:
            pair = BLUETOOTH_STAGE['payloads'](pskey, rf, mac)
        except ValueError:
            raise
        except Exception as exc:
            raise ValueError('Cannot build NX302J Marlin3Lite firmware pair: ' + str(exc)) from exc
    return pair


def _expected_bt_init():
    raw = _source_bytes(UPSTREAM_BT_INIT).decode('utf-8')
    helper_anchor = '\nstart_service() {\n'
    if raw.count(helper_anchor) != 1:
        raise ValueError('Unexpected upstream e5-bt start_service definition')
    raw = raw.replace(
        helper_anchor,
        '''
hci0_on_ttybt0() {
\t[ -e /sys/class/bluetooth/hci0 ] || return 1
\thci0_device=$(readlink /sys/class/bluetooth/hci0/device 2>/dev/null) || hci0_device=
\tcase "$hci0_device" in
\t\tttyBT0|*/ttyBT0) return 0 ;;
\t\t*) return 1 ;;
\tesac
}

start_service() {
''',
        1,
    )
    gate = '/opt/e5/e5-bt-transport-ready'
    anchor = '\t[ "$(uci -q get e5-bluetooth.main.enabled)" = 0 ] && return 0\n'
    if raw.count(anchor) != (0 if gate in raw else 1):
        raise ValueError('Unexpected upstream e5-bt startup hook')
    if gate not in raw:
        raw = raw.replace(anchor, anchor + '\t' + gate + ' || return 1\n', 1)
    tty_check = '[ -e /dev/ttyBT0 ] || return 0'
    attach = '/usr/bin/btattach -B /dev/ttyBT0 -S 3000000'
    positions = (raw.find(gate), raw.find(tty_check), raw.find(attach))
    if raw.count(gate) != 1 or not (0 <= positions[0] < positions[1] < positions[2]):
        raise ValueError('Upstream e5-bt does not run the transport gate before opening ttyBT0')
    # ttyBT0 can appear after rc.common starts. A premature success skips
    # both procd and the upstream controller recovery worker permanently.
    anchor = '\t' + gate + ' || return 1\n\t' + tty_check
    if raw.count(anchor) != 1:
        raise ValueError('Unexpected Bluetooth transport readiness sequence')
    raw = raw.replace(anchor, '''\tlocal tries=0
\twhile [ ! -c /dev/ttyBT0 ] && [ "$tries" -lt 5 ]; do
\t\tsleep 1
\t\ttries=$((tries + 1))
\tdone
\t[ -c /dev/ttyBT0 ] || { logger -t e5-bt "ttyBT0 unavailable after 5s"; return 1; }
\tif [ -e /sys/class/bluetooth/hci0 ]; then
\t\tif hci0_on_ttybt0; then
\t\t\tlogger -t e5-bt "hci0 is already bound to ttyBT0; keeping the existing owner"
\t\t\treturn 0
\t\tfi
\t\tlogger -t e5-bt "hci0 is not bound to ttyBT0; refusing duplicate tty ownership"
\t\treturn 1
\tfi
\t/opt/e5/e5-bt-transport-ready || return 1''')
    power_off = '\tbluetoothctl power off >/dev/null 2>&1\n'
    if raw.count(power_off) != 1:
        raise ValueError('Unexpected upstream e5-bt stop power-off hook')
    raw = raw.replace(
        power_off,
        '\tif hci0_on_ttybt0; then\n'
        '\t\ttimeout 5 bluetoothctl power off >/dev/null 2>&1\n'
        '\tfi\n',
        1,
    )
    return raw.encode('utf-8')


def _expected_bt_check():
    raw = _source_bytes(UPSTREAM_BT_CHECK).decode('utf-8')
    start = raw.index('listed() {')
    end = raw.index('done_ok() {', start)
    if end < 0 or raw.count('listed() {') != 1:
        raise ValueError('Unexpected upstream Bluetooth recovery worker')
    hciconfig_hook = '\t\thciconfig hci0 up >/dev/null 2>&1\n'
    if raw.count(hciconfig_hook) != 1:
        raise ValueError('Unexpected upstream Bluetooth hci0 recovery hook')
    replacement = '''valid_address() {
\tcase "$1" in
\t\t27:93:31:14:22:11|00:00:00:00:00:00) return 1 ;;
\t\t?[02468ACEace]:*) return 0 ;;
\t\t*) return 1 ;;
\tesac
}
hci0_on_ttybt0() {
\t[ -e /sys/class/bluetooth/hci0 ] || return 1
\t[ -c /dev/ttyBT0 ] || return 1
\ttty_target=$(readlink /sys/class/bluetooth/hci0/device 2>/dev/null) || tty_target=
\tcase "$tty_target" in
\t\tttyBT0|*/ttyBT0) return 0 ;;
\t\t*) return 1 ;;
\tesac
}
listed() {
\ti=0
\ttty_known=0
\tpower_requested=0
\twhile [ "$i" -lt "$1" ]; do
\t\tcontrollers=$(timeout 5 bluetoothctl list 2>/dev/null) || controllers=
\t\tlines=$(printf '%s\\n' "$controllers" | grep -E '^Controller ([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}([[:space:]]|$)' || true)
\t\tcount=$(printf '%s\\n' "$lines" | grep -c '^Controller ' || true)
\t\tif [ "$count" -gt 1 ]; then
\t\t\tlogger -t e5-bt "multiple controllers listed by BlueZ; refusing automatic power action"
\t\t\tguard_failed=1
\t\t\treturn 1
\t\tfi
\t\tif [ "$count" -eq 1 ]; then
\t\t\tline=$(printf '%s\\n' "$lines" | head -n 1)
\t\t\taddress=${line#Controller }
\t\t\taddress=${address%%[[:space:]]*}
\t\t\tif ! valid_address "$address"; then
\t\t\t\tlogger -t e5-bt "controller address is zero, multicast or placeholder: $address"
\t\t\t\tsleep 2; i=$((i + 2))
\t\t\t\tcontinue
\t\t\tfi
\t\t\tif ! hci0_on_ttybt0; then
\t\t\t\tlogger -t e5-bt "BlueZ controller $address is not hci0 on ttyBT0; refusing automatic power action"
\t\t\t\tguard_failed=1
\t\t\t\treturn 1
\t\t\tfi
\t\t\ttty_known=1
\t\t\tif [ "$(uci -q get e5-bluetooth.main.autostart)" = 0 ]; then return 0; fi
\t\t\tstate=$(timeout 5 bluetoothctl show "$address" 2>/dev/null) || state=
\t\t\tif printf '%s\\n' "$state" | grep -q "^Controller $address" &&
\t\t\t   printf '%s\\n' "$state" | grep -q '^[[:space:]]*Powered: yes'; then
\t\t\t\treturn 0
\t\t\tfi
\t\t\tif ! printf '%s\\n' "$state" | grep -q "^Controller $address" ||
\t\t\t   ! printf '%s\\n' "$state" | grep -q '^[[:space:]]*Powered:' ||
\t\t\t   ! printf '%s\\n' "$state" | grep -q '^[[:space:]]*Powered: no'; then
\t\t\t\tlogger -t e5-bt "controller $address returned an invalid Powered state; refusing automatic power action"
\t\t\t\tguard_failed=1
\t\t\t\treturn 1
\t\t\tfi
\t\t\tif [ "$power_requested" -eq 0 ]; then
\t\t\t\tpower_requested=1
\t\t\t\tlogger -t e5-bt "controller $address listed but powered off; requesting power on"
\t\t\t\ttimeout 8 bluetoothctl power on >/dev/null 2>&1 ||
\t\t\t\t\tlogger -t e5-bt "power-on request failed"
\t\t\tfi
\t\tfi
\t\tsleep 2; i=$((i + 2))
\tdone
\treturn 1
}
'''
    raw = raw[:start] + replacement + raw[end:]
    anchors = (
        'listed 30 && exit 0',
        '\t\tlisted 10 && done_ok\n',
        '\tlisted 30 && done_ok\n',
    )
    for anchor in anchors:
        if raw.count(anchor) != 1:
            raise ValueError('Unexpected upstream Bluetooth recovery loop: ' + anchor.strip())
    raw = raw.replace(anchors[0], 'guard_failed=0\nif listed 30; then done_ok; fi\n'
                       '[ "$guard_failed" -eq 0 ] || exit 1', 1)
    hci_up_anchor = '\tif [ -e /sys/class/bluetooth/hci0 ]; then\n'
    if raw.count(hci_up_anchor) != 1:
        raise ValueError('Unexpected upstream Bluetooth hci0 retry entry')
    raw = raw.replace(
        hci_up_anchor,
        '\tif [ -e /sys/class/bluetooth/hci0 ] && [ "$tty_known" -eq 0 ]; then\n'
        '\t\tif ! hci0_on_ttybt0; then\n'
        '\t\t\tlogger -t e5-bt "hci0 is not bound to ttyBT0; refusing hci0 up ($try)"\n'
        '\t\t\texit 1\n'
        '\t\tfi\n',
        1,
    )
    raw = raw.replace(
        anchors[1], '\t\tif listed 10; then done_ok; fi\n'
                       '\t\t[ "$guard_failed" -eq 0 ] || exit 1\n', 1)
    raw = raw.replace(anchors[2], '\tif listed 30; then done_ok; fi\n'
                       '\t[ "$guard_failed" -eq 0 ] || exit 1\n', 1)
    return raw.encode('utf-8')


def _expected_transport_ready():
    raw = _source_bytes(UPSTREAM_BT_TRANSPORT_READY).decode('utf-8')
    rfkill_command = '        /usr/sbin/rfkill unblock "${entry##*rfkill}"\n'
    if raw.count(rfkill_command) != 1:
        raise ValueError('Unexpected upstream e5-bt transport rfkill hook')
    raw = raw.replace(
        rfkill_command,
        '        if ! printf \'0\\n\' > "$entry/soft"; then\n'
        '            echo "E5 Bluetooth: cannot release the vendor transport block: $entry" >&2\n'
        '            exit 1\n'
        '        fi\n',
        1,
    )
    comment = '# Restore rfkill first, then allow this transport to power/configure the core.\n'
    if raw.count(comment) != 1:
        raise ValueError('Unexpected upstream e5-bt transport guard comment')
    raw = raw.replace(
        comment,
        comment + '# OpenWrt has no rfkill executable: write and verify the vendor sysfs switch.\n',
        1,
    )
    checks = (
        '[ "$(cat "$entry/name")" = bluetooth ] || continue',
        '[ "$(cat "$entry/type")" = bluetooth ] || continue',
        '[ "$(cat "$entry/hard")" != 0 ]',
        'printf \'0\\n\' > "$entry/soft"',
        '[ "$(cat "$entry/soft")" = 0 ]',
    )
    positions = []
    for check in checks:
        if raw.count(check) != 1:
            raise ValueError('Unexpected upstream e5-bt transport vendor rfkill guard')
        positions.append(raw.index(check))
    if any(left >= right for left, right in zip(positions, positions[1:])):
        raise ValueError('Upstream e5-bt transport guard order changed')
    if '/usr/sbin/rfkill' in raw or 'rfkill unblock' in raw:
        raise ValueError('Staged e5-bt transport still depends on rfkill(8)')
    return raw.encode('utf-8')


def _expected_scan_gate():
    return b'''#!/bin/sh
# On-demand NX302J Bluetooth scan lifecycle gate. Never started by e5-bt at boot.
# A successful result proves only this BlueZ scan/cleanup path; wlan0 presence
# is recorded as an observation and is not Wi-Fi coexistence acceptance.
set -u
valid_address() {
    case "$1" in
        27:93:31:14:22:11|00:00:00:00:00:00) return 1 ;;
        ?[02468ACEace]:*) return 0 ;;
        *) return 1 ;;
    esac
}
command -v bluetoothctl >/dev/null 2>&1 || { echo "e5-bt-scan-gate: bluetoothctl missing" >&2; exit 1; }
command -v timeout >/dev/null 2>&1 || { echo "e5-bt-scan-gate: timeout missing" >&2; exit 1; }
command -v readlink >/dev/null 2>&1 || { echo "e5-bt-scan-gate: readlink missing" >&2; exit 1; }
[ -d /sys/class/bluetooth/hci0 ] || { echo "e5-bt-scan-gate: hci0 not enumerated" >&2; exit 1; }
[ -c /dev/ttyBT0 ] || { echo "e5-bt-scan-gate: ttyBT0 missing" >&2; exit 1; }
hci0_device=$(readlink /sys/class/bluetooth/hci0/device 2>/dev/null) || hci0_device=
case "$hci0_device" in
    ttyBT0|*/ttyBT0) ;;
    *) echo "e5-bt-scan-gate: hci0 is not bound to ttyBT0; refusing RF scan" >&2; exit 1 ;;
esac
controllers=$(timeout 5 bluetoothctl list 2>/dev/null) || controllers=
lines=$(printf '%s\\n' "$controllers" | grep -E '^Controller ([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}([[:space:]]|$)')
count=$(printf '%s\\n' "$lines" | grep -c '^Controller ' || true)
[ "$count" -eq 1 ] || { echo "e5-bt-scan-gate: expected one controller, found $count" >&2; exit 1; }
address=$(printf '%s\\n' "$lines" | head -n 1)
address=${address#Controller }
address=${address%%[[:space:]]*}
valid_address "$address" || { echo "e5-bt-scan-gate: unusable controller address $address" >&2; exit 1; }
state=$(timeout 5 bluetoothctl show "$address" 2>/dev/null) || state=
printf '%s\\n' "$state" | grep -q "^Controller $address" ||
    { echo "e5-bt-scan-gate: BlueZ show address does not match $address" >&2; exit 1; }
printf '%s\\n' "$state" | grep -q '^[[:space:]]*Powered: yes' ||
    { echo "e5-bt-scan-gate: controller $address is not Powered: yes" >&2; exit 1; }
printf '%s\\n' "$state" | grep -q '^[[:space:]]*Discovering: no' ||
    { echo "e5-bt-scan-gate: controller is already discovering; refusing to interfere with another scan" >&2; exit 1; }
wlan_before=absent
[ -e /sys/class/net/wlan0 ] && wlan_before=present
scan_active=0
cleanup_attempted=0
cleanup_scan() {
    [ "$scan_active" -eq 1 ] || return 0
    [ "$cleanup_attempted" -eq 1 ] && return 0
    cleanup_attempted=1
    cleanup_rc=0
    timeout 5 bluetoothctl scan off >/dev/null 2>&1 || cleanup_rc=$?
    if [ "$cleanup_rc" -ne 0 ]; then
        echo "e5-bt-scan-gate: scan off cleanup failed (rc=$cleanup_rc)" >&2
        return 1
    fi
    state_after=$(timeout 5 bluetoothctl show "$address" 2>/dev/null) || state_after=
    if ! printf '%s\\n' "$state_after" | grep -q '^[[:space:]]*Discovering: no'; then
        echo "e5-bt-scan-gate: controller is still discovering after scan off" >&2
        return 1
    fi
    scan_active=0
    return 0
}
on_exit() {
    scan_status=$?
    trap - 0
    cleanup_scan
    cleanup_status=$?
    if [ "$scan_status" -eq 0 ] && [ "$cleanup_status" -ne 0 ]; then
        scan_status=1
    fi
    exit "$scan_status"
}
trap on_exit 0
trap 'exit 129' HUP
trap 'exit 130' INT
trap 'exit 143' TERM
scan_active=1
scan_rc=0
scan_output=$(timeout 15 bluetoothctl --timeout 10 scan on </dev/null 2>&1) || scan_rc=$?
cleanup_scan || exit 1
[ "$scan_rc" -eq 0 ] ||
    { echo "e5-bt-scan-gate: scan on did not exit cleanly (rc=$scan_rc)" >&2; exit 1; }
printf '%s\\n' "$scan_output" | grep -qE 'Discovery started|Discovering: yes' ||
    { echo "e5-bt-scan-gate: BlueZ did not report discovery start" >&2; exit 1; }
printf '%s\\n' "$scan_output" | grep -qE '\\[(NEW|CHG)\\] Device ([[:xdigit:]]{2}:){5}[[:xdigit:]]{2}' ||
    { echo "e5-bt-scan-gate: no discovered device observed" >&2; exit 1; }
wlan_after=absent
[ -e /sys/class/net/wlan0 ] && wlan_after=present
echo "e5-bt-scan-gate: scan=passed controller=$address powered=yes discovery=started devices=observed cleanup=ok"
echo "e5-bt-scan-gate: wlan0=$wlan_before->$wlan_after observation=presence-only not-coexistence-acceptance"
'''


def _expected_deployment():
    return {
        BT_INIT: _expected_bt_init(),
        BT_AUTOSTART: _source_bytes(UPSTREAM_BT_AUTOSTART),
        BT_CONNECT: _source_bytes(UPSTREAM_BT_CONNECT),
        BT_CHECK: _expected_bt_check(),
        BT_TRANSPORT_READY: _expected_transport_ready(),
        BT_SCAN_GATE: _expected_scan_gate(),
        BT_DEFAULTS: _source_bytes(UPSTREAM_BT_DEFAULTS),
        BT_LUCI_MENU: _source_bytes(UPSTREAM_BT_LUCI_MENU),
        BT_LUCI_ACL: _source_bytes(UPSTREAM_BT_LUCI_ACL),
        BT_LUCI_VIEW: _source_bytes(UPSTREAM_BT_LUCI_VIEW),
        BT_VENDOR_MENU: b'{}\n',
        MODULE_FILE: MODULE_TEXT.encode('utf-8'),
    }


def _deployment_mode(relative):
    return 0o755 if relative in EXECUTABLE_FILES else 0o644


def _write_if_changed(path, data, mode=None):
    if isinstance(data, str):
        data = data.encode('utf-8')
    if path.is_symlink():
        raise ValueError('Refusing to replace symlink at ' + str(path))
    if path.exists():
        if not path.is_file():
            raise ValueError('Refusing to replace non-file at ' + str(path))
        if path.read_bytes() == data:
            if mode is not None and os.name != 'nt' and stat.S_IMODE(path.stat().st_mode) != mode:
                path.chmod(mode)
            return False
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(prefix='.' + path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        if mode is not None:
            os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _ensure_link(path, target):
    if path.is_symlink():
        if os.readlink(path) != target:
            raise ValueError('Unexpected service link target: ' + str(path))
        return False
    if path.exists():
        raise ValueError('Service link path is occupied by a file: ' + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.symlink_to(target)
    return True


def _module_names(path):
    try:
        text = path.read_text(encoding='utf-8', errors='replace')
    except OSError:
        return set()
    names = set()
    for raw in text.splitlines():
        line = raw.split('#', 1)[0].strip()
        if not line:
            continue
        for token in line.split():
            names.add(token.removesuffix('.ko'))
    return names


def _check_module_order(root, allow_missing=False):
    path = _inside(root, MODULE_FILE)
    if path.is_symlink() or (path.exists() and not path.is_file()):
        raise ValueError('NX302J module order path is not a regular file')
    if not path.exists():
        if not allow_missing:
            raise ValueError('Missing NX302J Bluetooth module order file: ' + str(MODULE_FILE))
    elif path.read_bytes() != MODULE_TEXT.encode('utf-8'):
        raise ValueError('Unexpected content in managed module file: ' + str(MODULE_FILE))
    module_dir = root / 'etc/modules.d'
    if module_dir.is_dir():
        for entry in sorted(module_dir.iterdir(), key=lambda item: item.name):
            if entry.name == MODULE_FILE.name or not entry.is_file():
                continue
            if entry.name < MODULE_FILE.name and 'sprd_wlan_combo' in _module_names(entry):
                raise ValueError('Earlier module file loads sprd_wlan_combo before NX302J sprdbt_tty: ' + entry.name)
    boot_dir = root / 'etc/modules-boot.d'
    if boot_dir.is_dir():
        for entry in sorted(boot_dir.iterdir(), key=lambda item: item.name):
            if entry.is_file() and 'sprd_wlan_combo' in _module_names(entry):
                raise ValueError('Boot module file loads sprd_wlan_combo before NX302J sprdbt_tty: ' + entry.name)


def _legacy_paths(root):
    paths = []
    for relative in (*LEGACY_TTY_FILES, *UNISOC_TTY_FILES):
        path = _inside(root, relative)
        if path.is_symlink() or path.exists():
            if path.is_dir() and not path.is_symlink():
                raise ValueError('Conflicting Bluetooth tty owner path is unexpectedly a directory: ' + relative)
            paths.append(path)
    globs = (
        ('etc/rc.d', '*unisoc-bt-transport*'),
        ('etc/rc.d', '*mu300-bt*'),
        ('etc/rc.d', '*mu300-bluetooth*'),
        ('etc/systemd/system', '*unisoc-bt-transport*.service'),
        ('etc/systemd/system', '*mu300-bt*.service'),
        ('etc/systemd/system/multi-user.target.wants', '*unisoc-bt-transport*'),
        ('etc/systemd/system/graphical.target.wants', '*unisoc-bt-transport*'),
        ('etc/systemd/system/sysinit.target.wants', '*unisoc-bt-transport*'),
        ('etc/systemd/system/multi-user.target.wants', '*mu300-bt*'),
        ('etc/systemd/system/graphical.target.wants', '*mu300-bt*'),
        ('etc/systemd/system/sysinit.target.wants', '*mu300-bt*'),
        ('etc/systemd/system/multi-user.target.wants', 'mu300-bluetooth.service'),
        ('etc/systemd/system/graphical.target.wants', 'mu300-bluetooth.service'),
        ('etc/systemd/system/sysinit.target.wants', 'mu300-bluetooth.service'),
    )
    for folder, pattern in globs:
        directory = _inside(root, folder)
        if not directory.is_dir():
            continue
        for entry in directory.iterdir():
            if not fnmatch.fnmatchcase(entry.name, pattern):
                continue
            if entry.is_dir() and not entry.is_symlink():
                raise ValueError('Conflicting Bluetooth tty owner path is unexpectedly a directory: ' + str(entry))
            if entry not in paths:
                paths.append(entry)
    rc_dir = _inside(root, 'etc/rc.d')
    if rc_dir.is_dir():
        for entry in sorted(rc_dir.iterdir()):
            if not fnmatch.fnmatchcase(entry.name, 'S*e5-bt'):
                continue
            if entry.name == BT_START_LINK.name:
                continue
            if entry.is_symlink() and os.readlink(entry) == '../init.d/e5-bt':
                if entry not in paths:
                    paths.append(entry)
            else:
                raise ValueError('Conflicting e5-bt startup entry: ' + str(entry))
    return sorted(set(paths), key=lambda item: item.as_posix())


def _verify_deployment(root):
    expected = _expected_deployment()
    for relative, data in expected.items():
        path = _inside(root, relative)
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing staged Bluetooth file: ' + str(relative))
        if path.read_bytes() != data:
            raise ValueError('Staged Bluetooth file differs from expected copy: ' + str(relative))
    config = _inside(root, BT_CONFIG)
    if config.is_symlink() or not config.is_file():
        raise ValueError('Missing staged Bluetooth configuration: ' + str(BT_CONFIG))
    link = root / BT_START_LINK
    if not link.is_symlink() or os.readlink(link) != '../init.d/e5-bt':
        raise ValueError('Missing or wrong e5-bt start link: ' + str(BT_START_LINK))
    _check_module_order(root)
    legacy = _legacy_paths(root)
    if legacy:
        raise ValueError('Legacy or conflicting Bluetooth tty owner remains: ' + str(legacy[0].relative_to(root)))


def verify_pair(root, *, pskey=None, rf=None, btmac=None, variant='auto'):
    """Verify the generated firmware pair byte-for-byte against its own inputs."""
    root = _check_root(root)
    selected, pskey_path, rf_path = _select_pair(root, pskey, rf, variant)
    address, address_source = _resolve_address(root, btmac)
    expected = _build_pair(pskey_path, rf_path, address)
    actual = {}
    for relative, length in ((PSKEY_BIN, 176), (RF_BIN, 252)):
        path = _inside(root, relative)
        if path.is_symlink() or not path.is_file():
            raise ValueError('Missing generated NX302J firmware: ' + str(relative))
        data = path.read_bytes()
        if len(data) != length:
            raise ValueError('Generated NX302J firmware has wrong size: ' + str(relative))
        if data != expected[path.name]:
            raise ValueError('Generated NX302J firmware pair does not match its INI/address inputs: ' + str(relative))
        actual[relative] = length
    ADDRESS['prepare'](root)
    return {
        'variant': selected,
        'address_source': address_source,
        'pskey_bytes': actual[PSKEY_BIN],
        'rf_bytes': actual[RF_BIN],
    }


def check(root, *, candidate=DEFAULT_CANDIDATE, pskey=None, rf=None, btmac=None, variant='auto'):
    """Read-only verification of candidate metadata, firmware pair and deployment."""
    root = _check_root(root)
    candidate_info = _validate_candidate(candidate)
    pair_info = verify_pair(root, pskey=pskey, rf=rf, btmac=btmac, variant=variant)
    _verify_deployment(root)
    return {**pair_info, 'kernel_release': candidate_info['release']}


def stage(root, *, candidate=DEFAULT_CANDIDATE, pskey=None, rf=None, btmac=None, variant='auto'):
    """Stage NX302J 6.18 Bluetooth startup into an offline root atomically per file."""
    root = _check_root(root)
    candidate_info = _validate_candidate(candidate)
    selected, pskey_path, rf_path = _select_pair(root, pskey, rf, variant)
    address, address_source = _resolve_address(root, btmac)
    expected_pair = _build_pair(pskey_path, rf_path, address)
    expected_files = _expected_deployment()
    legacy = _legacy_paths(root)
    _check_module_order(root, allow_missing=True)

    # Validate destination paths and preserve an existing user setting before writes.
    targets = {}
    for relative in (*expected_files, BT_CONFIG, PSKEY_BIN, RF_BIN):
        targets[relative] = _inside(root, relative)
    for relative in (*expected_files, BT_CONFIG):
        target = targets[relative]
        if target.is_symlink():
            raise ValueError('Refusing symlink destination: ' + str(relative))
        if target.exists() and not target.is_file():
            raise ValueError('Destination is not a file: ' + str(relative))
    link = root / BT_START_LINK
    if link.exists() and not link.is_symlink():
        raise ValueError('e5-bt start link path is occupied by a file: ' + str(BT_START_LINK))
    if link.is_symlink() and os.readlink(link) != '../init.d/e5-bt':
        raise ValueError('Unexpected e5-bt start link target: ' + str(link))
    config_path = targets[BT_CONFIG]
    if config_path.exists():
        config_bytes = config_path.read_bytes()
    else:
        config_bytes = _source_bytes(UPSTREAM_BT_CONFIG)

    need_firmware = any(
        not targets[relative].is_file() or targets[relative].read_bytes() != expected_pair[relative.name]
        for relative in (PSKEY_BIN, RF_BIN)
    )
    if need_firmware:
        with tempfile.TemporaryDirectory(prefix='nx302j-btmac-') as folder:
            mac = Path(folder) / 'btmac.txt'
            mac.write_text(':'.join(f'{value:02x}' for value in address) + '\n', encoding='ascii')
            BLUETOOTH_STAGE['stage_bt'](root, pskey_path, rf_path, mac)
    else:
        ADDRESS['prepare'](root)

    for relative, data in expected_files.items():
        _write_if_changed(targets[relative], data, _deployment_mode(relative))
    if not config_path.exists():
        _write_if_changed(config_path, config_bytes, 0o644)
    _ensure_link(link, '../init.d/e5-bt')
    for path in legacy:
        if path.is_symlink() or path.exists():
            path.unlink()

    verified = verify_pair(root, pskey=pskey_path, rf=rf_path, btmac=btmac, variant=selected)
    _verify_deployment(root)
    return {
        **verified,
        'kernel_release': candidate_info['release'],
        'removed_legacy': [path.relative_to(root).as_posix() for path in legacy],
    }


def main(argv=None):
    import warnings
    warnings.filterwarnings('ignore', category=ResourceWarning)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path, help='offline NX302J root directory')
    parser.add_argument('--candidate', type=Path, default=DEFAULT_CANDIDATE,
                        help='6.18 NX302J offline candidate directory (default: candidate11)')
    parser.add_argument('--variant', choices=('auto', 'base', 'aa'), default='auto',
                        help='INI pair variant; auto selects the base pair and never uses .xpe')
    parser.add_argument('--pskey', type=Path, help='explicit bt_configure_pskey[_aa].ini')
    parser.add_argument('--rf', type=Path, help='explicit matching bt_configure_rf[_aa].ini')
    parser.add_argument('--btmac', type=Path, help='explicit local hardware address file')
    parser.add_argument('--check', action='store_true', help='verify only; do not modify the root')
    args = parser.parse_args(argv)
    try:
        if args.check:
            report = check(args.root, candidate=args.candidate, pskey=args.pskey, rf=args.rf,
                           btmac=args.btmac, variant=args.variant)
            action = 'check passed'
        else:
            report = stage(args.root, candidate=args.candidate, pskey=args.pskey, rf=args.rf,
                           btmac=args.btmac, variant=args.variant)
            action = 'staged'
    except (ValueError, OSError) as exc:
        print('error: ' + str(exc), file=sys.stderr)
        return 2
    print(f'NX302J Bluetooth {action}: variant={report["variant"]} '
          f'kernel={report["kernel_release"]} '
          f'pskey={report["pskey_bytes"]} rf={report["rf_bytes"]} '
          f'address_source={report["address_source"]}')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
