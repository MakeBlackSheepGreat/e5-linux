#!/usr/bin/env python3
"""Offline tests for NX302J 6.18 Bluetooth staging; no device access."""
from __future__ import annotations

from contextlib import redirect_stderr, redirect_stdout
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tarfile
import tempfile
import unittest

HERE = Path(__file__).resolve().parent
BT_LTS = runpy.run_path(str(HERE / 'bt-lts.py'))

FACTORY_ADDRESS = '02:01:02:03:04:05'
ANDROID_ADDRESS = '02:aa:bb:cc:dd:ee'
EXPLICIT_ADDRESS = '02:11:22:33:44:55'
DEFAULT_IMAGE = (
    b'sprd/marlin3lite_pskey.bin\x00sprd/marlin3lite_rf.bin\x00'
    b'sprd: marlin3 configured (pskey, rf, core enable)\x00'
    b'Marlin3 kept the default link policy\x00'
)
DEFAULT_MODULE_DATA = {
    'wcn_bsp.ko': b'wcn_bsp-build',
    'sprdbt_tty.ko': b'mtty_core_disable\x00mtty: BT is powered off, dropping %zu bytes\x00',
    'sprd_wlan_combo.ko': b'sprd_wlan_combo-build',
}


def ini(lengths, address=None, value=0):
    blocks = []
    for index, length in enumerate(lengths):
        field = 'device_addr' if index == address else f'field_{index}'
        blocks.append(f'#[0.{index}]__/L={length}\n{field}=' + ','.join([str(value)] * length))
    return '\n'.join(blocks) + '\n'


PSKEY_TEXT = ini([20, 6] + [3] * 41 + [11], address=1)
RF_TEXT = ini([12] * 19 + [24])


def put(root, relative, data):
    path = Path(root) / relative
    path.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, str):
        path.write_text(data, encoding='utf-8')
    else:
        path.write_bytes(data)
    return path


def put_script(root, relative, text):
    text = text.replace('\r\n', '\n').replace('\r', '\n')
    path = put(root, relative, text.encode('utf-8'))
    if os.name != 'nt':
        path.chmod(0o755)
    return path


def snapshot(root):
    state = {}
    for path in sorted(Path(root).rglob('*')):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ('link', os.readlink(path))
        elif path.is_file():
            state[relative] = ('file', path.read_bytes(), path.stat().st_mtime_ns)
    return state


def find_posix_shell():
    found = shutil.which('sh')
    candidates = [Path(found)] if found else []
    candidates.extend((
        Path('C:/Program Files/Git/usr/bin/sh.exe'),
        Path('C:/Program Files/Git/bin/sh.exe'),
        Path('/bin/sh'),
    ))
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def run_staged_transport_gate(entries, *, ignore_soft_write=False):
    shell = find_posix_shell()
    if shell is None:
        raise unittest.SkipTest('POSIX shell unavailable for transport gate test')
    script_text = BT_LTS['_expected_transport_ready']().decode('utf-8')
    loop = 'for entry in /sys/class/rfkill/rfkill*; do'
    if script_text.count(loop) != 1:
        raise AssertionError('Staged transport gate has no single rfkill sysfs loop')
    script_text = script_text.replace(loop, 'for entry in rfkill/rfkill*; do', 1)
    if ignore_soft_write:
        write = 'printf \'0\\n\' > "$entry/soft"'
        if script_text.count(write) != 1:
            raise AssertionError('Staged transport gate has no single soft write')
        script_text = script_text.replace(
            write, 'true', 1
        )

    with tempfile.TemporaryDirectory(prefix='nx302j-bt-gate-') as folder:
        work = Path(folder)
        rfkill_root = work / 'rfkill'
        rfkill_root.mkdir()
        for entry_name, fields in entries.items():
            entry = rfkill_root / entry_name
            entry.mkdir()
            for field, value in fields.items():
                (entry / field).write_text(f'{value}\n', encoding='ascii')
        script = work / 'e5-bt-transport-ready'
        script.write_bytes(script_text.encode('utf-8'))

        env = shell_environment(shell, work / 'stubs')
        completed = subprocess.run(
            [str(shell), script.name],
            cwd=str(work),
            env=env,
            capture_output=True,
            text=True,
            encoding='utf-8',
            errors='replace',
            timeout=15,
        )
        after = {
            entry_name: {
                field: (rfkill_root / entry_name / field).read_text(encoding='ascii').strip()
                for field in fields
            }
            for entry_name, fields in entries.items()
        }
        return completed, after


def make_candidate(path, *, release='6.18.54-nx302j-lts2', profile='nx302j',
                   config=None, modules=None, module_data=None, image=None,
                   write_image=True, write_baseline=True, write_tar=True):
    path = Path(path)
    path.mkdir(parents=True, exist_ok=True)
    put(path, 'kernel.release', release + '\n')
    lines = sorted(BT_LTS['REQUIRED_KERNEL_CONFIG']) if config is None else config
    put(path, 'config', '\n'.join(lines) + '\n')
    if write_image:
        put(path, 'Image.lk', DEFAULT_IMAGE if image is None else image)
    if write_baseline:
        put(path, 'baseline.json', json.dumps({'profile': profile, 'sha256': '0' * 64}))
    if modules is None:
        modules = BT_LTS['REQUIRED_MODULES']
    if write_tar:
        with tarfile.open(path / 'modules.tar', 'w') as archive:
            for name in modules:
                data = (module_data or {}).get(name, DEFAULT_MODULE_DATA.get(name, b'elf-module'))
                info = tarfile.TarInfo(f'lib/modules/{release}/{name}')
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
    return path


def posix_path(value):
    text = Path(value).as_posix() if isinstance(value, Path) else str(value).replace('\\', '/')
    if os.name == 'nt' and len(text) >= 3 and text[0].isalpha() and text[1] == ':':
        return '/' + text[0].lower() + text[2:]
    return text


def shell_environment(shell, stub_dir):
    env = os.environ.copy()
    dirs = [stub_dir, shell.parent]
    git_usr_bin = shell.parent.parent / 'usr' / 'bin'
    if git_usr_bin.is_dir():
        dirs.append(git_usr_bin)
    if env.get('PATH'):
        dirs.extend(part for part in env['PATH'].split(os.pathsep) if part)
    env['PATH'] = ':'.join(posix_path(item) for item in dirs)
    return env


def run_staged_init(*, tty_after=None, tty_ready=False, enabled='1',
                    autostart='1', gate_rc=0, entry_rc=0, hci0=False,
                    tty_target='../../ttyBT0', action='start'):
    shell = find_posix_shell()
    if shell is None:
        raise unittest.SkipTest('POSIX shell unavailable for init test')
    text = BT_LTS['_expected_bt_init']().decode('utf-8')
    for old, new in (
        ('/usr/libexec/e5-bt-autostart', 'usr/libexec/e5-bt-autostart'),
        ('/sys/class/bluetooth/hci0', 'sys/class/bluetooth/hci0'),
        ('/dev/ttyBT0', 'dev/ttyBT0'),
        ('/opt/e5/e5-bt-transport-ready', 'opt/e5/e5-bt-transport-ready'),
        ('/usr/bin/btattach', 'usr/bin/btattach'),
        ('/usr/libexec/e5-bt-check', 'usr/libexec/e5-bt-check'),
    ):
        if old not in text:
            raise AssertionError('Staged init is missing ' + old)
        text = text.replace(old, new)
    with tempfile.TemporaryDirectory(prefix='nx302j-bt-init-') as folder:
        work = Path(folder)
        put_script(work, 'etc/init.d/e5-bt', text)
        put_script(work, 'usr/libexec/e5-bt-autostart',
                   f"#!/bin/sh\nprintf 'entry\\n' >> trace.txt\nexit {entry_rc}\n")
        put_script(work, 'opt/e5/e5-bt-transport-ready',
                   f"#!/bin/sh\nprintf 'gate\\n' >> trace.txt\nexit {gate_rc}\n")
        put_script(work, 'usr/libexec/e5-bt-check',
                   "#!/bin/sh\nprintf 'check\\n' >> trace.txt\nexit 0\n")
        put_script(work, 'usr/bin/btattach', "#!/bin/sh\nprintf 'attach\\n' >> trace.txt\n")
        put_script(work, 'stubs/readlink',
                   '#!/bin/sh\nprintf \'%s\\n\' "$READLINK_TARGET"\n')
        put_script(work, 'stubs/timeout', '#!/bin/sh\nshift\nexec "$@"\n')
        put_script(work, 'stubs/bluetoothctl',
                   "#!/bin/sh\nprintf 'bluetoothctl %s\\n' \"$*\" >> trace.txt\n")
        put_script(work, 'stubs/sleep', '''#!/bin/sh
n=0
[ -f sleeps ] && n=$(cat sleeps)
n=$((n + 1))
echo "$n" > sleeps
if [ -n "${DEV_AFTER:-}" ] && [ "$n" -ge "$DEV_AFTER" ]; then
    ln -sf /dev/null dev/ttyBT0
fi
exit 0
''')
        (work / 'dev').mkdir()
        if tty_ready:
            (work / 'dev/ttyBT0').symlink_to('/dev/null')
        if hci0:
            (work / 'sys/class/bluetooth/hci0').mkdir(parents=True)
        put_script(work, 'harness', '''#!/bin/sh
uci() {
    case "$*" in
        *e5-bluetooth.main.enabled*) echo "$UCI_ENABLED" ;;
        *e5-bluetooth.main.autostart*) echo "$UCI_AUTOSTART" ;;
    esac
}
logger() { printf 'logger %s\\n' "$*" >> trace.txt; }
procd_open_instance() { printf 'procd_open\\n' >> trace.txt; }
procd_set_param() { printf 'param %s\\n' "$*" >> trace.txt; }
procd_close_instance() { printf 'procd_close\\n' >> trace.txt; }
. ./etc/init.d/e5-bt
if [ "${INIT_ACTION:-start}" = stop ]; then
    stop_service
else
    start_service
fi
rc=$?
wait
exit "$rc"
''')
        env = shell_environment(shell, work / 'stubs')
        env.update(UCI_ENABLED=enabled, UCI_AUTOSTART=autostart,
                   READLINK_TARGET=tty_target, INIT_ACTION=action)
        if tty_after is not None:
            env['DEV_AFTER'] = str(tty_after)
        completed = subprocess.run(
            [str(shell), 'harness'], cwd=str(work), env=env,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20,
        )
        trace = ((work / 'trace.txt').read_text(encoding='utf-8').splitlines()
                 if (work / 'trace.txt').is_file() else [])
        sleeps_file = work / 'sleeps'
        sleeps = int(sleeps_file.read_text()) if sleeps_file.is_file() else 0
        return completed, trace, sleeps


def run_staged_check(*, list_after=0, initial_powered='yes', power_delay=0,
                     address=FACTORY_ADDRESS.upper(), hci0=False,
                     restart_ready=False, autostart='1', multiple=False,
                     tty_char=True, tty_target='../../ttyBT0',
                     hci_up_powered=False):
    shell = find_posix_shell()
    if shell is None:
        raise unittest.SkipTest('POSIX shell unavailable for controller check test')
    text = BT_LTS['_expected_bt_check']().decode('utf-8')
    for old, new in (
        ('/sys/class/bluetooth/hci0', 'sys/class/bluetooth/hci0'),
        ('/dev/ttyBT0', 'dev/ttyBT0'),
        ('/etc/init.d/e5-bt', 'etc/init.d/e5-bt'),
    ):
        if old not in text:
            raise AssertionError('Staged e5-bt-check is missing ' + old)
        text = text.replace(old, new)
    with tempfile.TemporaryDirectory(prefix='nx302j-bt-check-') as folder:
        work = Path(folder)
        put_script(work, 'e5-bt-check', text)
        put_script(work, 'etc/init.d/e5-bt', '''#!/bin/sh
printf 'restart %s\\n' "$*" >> trace.txt
[ "${RESTART_READY:-0}" = 1 ] && touch ready_override
exit 0
''')
        if hci0:
            (work / 'sys/class/bluetooth/hci0').mkdir(parents=True)
        (work / 'dev').mkdir()
        if tty_char:
            (work / 'dev/ttyBT0').symlink_to('/dev/null')
        put_script(work, 'stubs/timeout', '#!/bin/sh\nshift\nexec "$@"\n')
        put_script(work, 'stubs/readlink',
                   '#!/bin/sh\nprintf \'%s\\n\' "$READLINK_TARGET"\n')
        put_script(work, 'stubs/sleep', '''#!/bin/sh
tick=$(cat tick 2>/dev/null || echo 0)
echo $((tick + 1)) > tick
exit 0
''')
        put_script(work, 'stubs/logger',
                   "#!/bin/sh\nprintf 'logger %s\\n' \"$*\" >> trace.txt\n")
        put_script(work, 'stubs/hciconfig',
                   "#!/bin/sh\nprintf 'hciconfig %s\\n' \"$*\" >> trace.txt\n"
                   ": > hci_up_done\nexit 0\n")
        put_script(work, 'stubs/uci', '''#!/bin/sh
case "$*" in
    *main.autostart*) echo "$UCI_AUTOSTART" ;;
    *) echo 1 ;;
esac
''')
        put_script(work, 'stubs/bluetoothctl', '''#!/bin/sh
tick=$(cat tick 2>/dev/null || echo 0)
printf 'bluetoothctl %s\\n' "$*" >> trace.txt
case "$1" in
    list)
        if [ "$tick" -ge "$LIST_AFTER" ] || [ -f ready_override ] || [ -f hci_up_done ]; then
            [ "$MULTI" = 1 ] && printf 'Controller 02:AA:BB:CC:DD:EE Other\\n'
            printf 'Controller %s NX302J\\n' "$CTRL_ADDR"
        fi
        ;;
    show)
        powered=$INITIAL_POWERED
        [ "$HCI_UP_POWERED" = 1 ] && [ -f hci_up_done ] && powered=yes
        if [ -f power_at ] && [ "$tick" -ge "$(cat power_at)" ]; then powered=yes; fi
        printf 'Controller %s NX302J\\n\\tPowered: %s\\n' "$CTRL_ADDR" "$powered"
        ;;
    power)
        if [ "$2" = on ]; then echo $((tick + POWER_DELAY)) > power_at; fi
        ;;
esac
exit 0
''')
        env = shell_environment(shell, work / 'stubs')
        env.update(
            UCI_AUTOSTART=autostart, LIST_AFTER=str(list_after),
            INITIAL_POWERED=initial_powered, POWER_DELAY=str(power_delay),
            CTRL_ADDR=address, RESTART_READY='1' if restart_ready else '0',
            MULTI='1' if multiple else '0', READLINK_TARGET=tty_target,
            HCI_UP_POWERED='1' if hci_up_powered else '0',
        )
        completed = subprocess.run(
            [str(shell), 'e5-bt-check'], cwd=str(work), env=env,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=60,
        )
        trace = ((work / 'trace.txt').read_text(encoding='utf-8').splitlines()
                 if (work / 'trace.txt').is_file() else [])
        return completed, trace


def run_staged_scan_gate(*, hci0=True, address=FACTORY_ADDRESS.upper(),
                         powered='yes', device=True, wlan=True,
                         wlan_disappears=False, scan_off_ok=True,
                         scan_rc=0, discovery=True, clean_after=True,
                         already_scanning=False, multiple=False,
                         interrupt=False, signal_name=None, scan_hangs=False,
                         tty_char=True,
                         tty_target='../../ttyBT0'):
    shell = find_posix_shell()
    if shell is None:
        raise unittest.SkipTest('POSIX shell unavailable for scan gate test')
    signal_to_send = signal_name or ('TERM' if interrupt else '')
    interrupt = bool(signal_to_send)
    text = BT_LTS['_expected_scan_gate']().decode('utf-8')
    for old, new in (
        ('/sys/class/bluetooth/hci0', 'sys/class/bluetooth/hci0'),
        ('/dev/ttyBT0', 'dev/ttyBT0'),
        ('/sys/class/net/wlan0', 'sys/class/net/wlan0'),
    ):
        if old not in text:
            raise AssertionError('Staged scan gate is missing ' + old)
        text = text.replace(old, new)
    with tempfile.TemporaryDirectory(prefix='nx302j-bt-scan-') as folder:
        work = Path(folder)
        put_script(work, 'e5-bt-scan-gate', text)
        put_script(work, 'stubs/timeout', '''#!/bin/sh
seconds=$1
shift
case "$*" in
    "bluetoothctl --timeout 10 scan on")
        if [ "$SCAN_HANGS" = 1 ]; then
            "$@"
            exit 124
        fi
        ;;
esac
exec "$@"
''')
        put_script(work, 'stubs/readlink',
                   '#!/bin/sh\nprintf \'%s\\n\' "$READLINK_TARGET"\n')
        put_script(work, 'stubs/bluetoothctl', '''#!/bin/sh
printf 'bluetoothctl %s\\n' "$*" >> trace.txt
case "$*" in
    list)
        [ "$MULTI" = 1 ] && printf 'Controller 02:AA:BB:CC:DD:EE Other\\n'
        printf 'Controller %s NX302J\\n' "$CTRL_ADDR"
        ;;
    show*)
        printf 'Controller %s NX302J\\n\\tPowered: %s\\n' "$CTRL_ADDR" "$SHOW_POWERED"
        if [ -f discovering ]; then
            printf '\\tDiscovering: %s\\n' "$(cat discovering)"
        else
            printf '\\tDiscovering: no\\n'
        fi
        ;;
    "scan on"|*" scan on")
        echo yes > discovering
        [ "$DISCOVERY_STARTED" = 1 ] && echo "Discovery started"
        [ "$SCAN_DEVICE" = 1 ] && echo "[NEW] Device 80:04:5F:76:78:0C Test"
        [ "$WLAN_DISAPPEARS" = 1 ] && rmdir sys/class/net/wlan0 2>/dev/null
        if [ "$INTERRUPT" = 1 ]; then
            : > scan-active
            sleep 1
        fi
        exit "$SCAN_RC"
        ;;
    "scan off"|*" scan off")
        [ "$SCAN_OFF_OK" = 1 ] || exit 1
        if [ "$CLEAN_AFTER" = 1 ]; then
            echo no > discovering
        else
            echo yes > discovering
        fi
        ;;
esac
exit 0
''')
        if hci0:
            (work / 'sys/class/bluetooth/hci0').mkdir(parents=True)
        (work / 'dev').mkdir()
        if tty_char:
            (work / 'dev/ttyBT0').symlink_to('/dev/null')
        if wlan:
            (work / 'sys/class/net/wlan0').mkdir(parents=True)
        if already_scanning:
            (work / 'discovering').write_text('yes\n', encoding='ascii')
        env = shell_environment(shell, work / 'stubs')
        env.update(
            CTRL_ADDR=address, SHOW_POWERED=powered,
            SCAN_DEVICE='1' if device else '0',
            WLAN_DISAPPEARS='1' if wlan_disappears else '0',
            SCAN_OFF_OK='1' if scan_off_ok else '0',
            SCAN_RC=str(scan_rc),
            SCAN_HANGS='1' if scan_hangs else '0',
            DISCOVERY_STARTED='1' if discovery else '0',
            CLEAN_AFTER='1' if clean_after else '0',
            MULTI='1' if multiple else '0',
            INTERRUPT='1' if interrupt else '0',
            SIGNAL_NAME=signal_to_send or 'TERM',
            READLINK_TARGET=tty_target,
        )
        command = [str(shell), 'e5-bt-scan-gate']
        if interrupt:
            put_script(work, 'harness', '''#!/bin/sh
target_pid=$$
(
    i=0
    while [ ! -f scan-active ] && [ "$i" -lt 100 ]; do
        sleep 0.05
        i=$((i + 1))
    done
    [ -f scan-active ] || exit 97
    kill -"$SIGNAL_NAME" "$target_pid"
) &
exec ./e5-bt-scan-gate
''')
            command = [str(shell), 'harness']
        completed = subprocess.run(
            command, cwd=str(work), env=env,
            capture_output=True, text=True, encoding='utf-8', errors='replace', timeout=20,
        )
        trace = ((work / 'trace.txt').read_text(encoding='utf-8').splitlines()
                 if (work / 'trace.txt').is_file() else [])
        return completed, trace


def run_staged_address_validator(script_key, addresses):
    shell = find_posix_shell()
    if shell is None:
        raise unittest.SkipTest('POSIX shell unavailable for address validator test')
    text = BT_LTS[script_key]().decode('utf-8')
    start = text.index('valid_address() {')
    end = text.index('\n}', start) + 2
    with tempfile.TemporaryDirectory(prefix='nx302j-bt-address-') as folder:
        work = Path(folder)
        put_script(
            work,
            'valid-address',
            '#!/bin/sh\n' + text[start:end] + '''
for value in "$@"; do
    if valid_address "$value"; then
        echo "accept=$value"
    else
        echo "reject=$value"
    fi
done
''',
        )
        completed = subprocess.run(
            [str(shell), 'valid-address', *addresses],
            cwd=str(work), env=shell_environment(shell, work / 'stubs'),
            capture_output=True, text=True, encoding='utf-8',
            errors='replace', timeout=10,
        )
        return completed


class BtLtsOffline(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.base_tmp = Path(tmp.name)
        self.root = self.new_root('root')
        self.candidate = make_candidate(self.base_tmp / 'candidate')
        put(self.root, 'mnt/vendor/btmac.txt', FACTORY_ADDRESS + '\n')

    def test_connect_and_scan_use_external_timeout(self):
        top = HERE.parents[1]
        connect = (top / 'openwrt/overlay/usr/libexec/e5-bt-connect').read_text(
            encoding='utf-8')
        self.assertFalse(any(
            line.lstrip().startswith('bluetoothctl --timeout')
            for line in connect.splitlines()))
        self.assertIn('timeout 40 bluetoothctl scan on', connect)
        self.assertIn('timeout 20 bluetoothctl --agent NoInputNoOutput pair', connect)
        self.assertIn('timeout 25 bluetoothctl connect', connect)
        self.assertIn('bluez_audio()', connect)
        self.assertIn('audio_sink()', connect)
        self.assertIn('link connected without A2DP', connect)
        api = (top / 'devices/common/infoscreen/base/api.uc').read_text(
            encoding='utf-8')
        self.assertNotIn('bluetoothctl --timeout', api)
        self.assertIn('timeout 20 bluetoothctl scan on', api)
        pulse = (top / 'openwrt/overlay/etc/init.d/e5-pulseaudio').read_text(
            encoding='utf-8')
        self.assertIn('refresh_bt_audio()', pulse)
        self.assertIn('UUID: Audio Sink', pulse)

    def new_root(self, name='root', variants=('base',), address=True):
        root = self.base_tmp / name
        put(root, 'etc/e5/device-profile', 'nx302j\n')
        for variant in variants:
            pskey_name, rf_name = BT_LTS['VARIANTS'][variant]
            pskey_text = PSKEY_TEXT if variant == 'base' else ini([20, 6] + [3] * 41 + [11], 1, 1)
            rf_text = RF_TEXT if variant == 'base' else ini([12] * 19 + [24], value=1)
            put(root, 'usr/lib/firmware/' + pskey_name, pskey_text)
            put(root, 'usr/lib/firmware/' + rf_name, rf_text)
        if address:
            put(root, 'mnt/vendor/btmac.txt', FACTORY_ADDRESS + '\n')
        return root

    def firmware(self, root=None, name='marlin3lite_pskey.bin'):
        return (root or self.root) / 'lib/firmware/sprd' / name

    def test_stage_builds_pair_deploys_startup_and_keeps_wifi(self):
        put(self.root, 'etc/config/wireless', "config wifi-device 'radio0'\n\toption disabled '1'\n")
        put(self.root, 'lib/firmware/sprd/sprd_wlan_combo.bin', b'wifi-sentinel')
        wifi_before = {
            rel: (self.root / rel).read_bytes()
            for rel in ('etc/config/wireless', 'lib/firmware/sprd/sprd_wlan_combo.bin')
        }

        report = BT_LTS['stage'](self.root, candidate=self.candidate)

        self.assertEqual(report['variant'], 'base')
        self.assertEqual(report['kernel_release'], '6.18.54-nx302j-lts2')
        self.assertEqual(report['pskey_bytes'], 176)
        self.assertEqual(report['rf_bytes'], 252)
        self.assertEqual(report['address_source'], '/mnt/vendor/btmac.txt')
        pskey = self.firmware().read_bytes()
        self.assertEqual(pskey, bytes(20) + bytes.fromhex('050403020102') + bytes(150))
        self.assertEqual(self.firmware(name='marlin3lite_rf.bin').read_bytes(), bytes(252))

        for relative, expected in BT_LTS['_expected_deployment']().items():
            self.assertEqual((self.root / relative).read_bytes(), expected)
        init_text = (self.root / 'etc/init.d/e5-bt').read_text(encoding='utf-8')
        gate = init_text.index('/opt/e5/e5-bt-transport-ready')
        tty = init_text.index('[ -c /dev/ttyBT0 ] ||')
        attach = init_text.index('/usr/bin/btattach -B /dev/ttyBT0 -S 3000000')
        self.assertLess(tty, gate)
        self.assertLess(gate, attach)
        self.assertIn('refusing duplicate tty ownership', init_text)
        self.assertIn('timeout 5 bluetoothctl power off', init_text)
        check_text = (self.root / 'usr/libexec/e5-bt-check').read_text(encoding='utf-8')
        self.assertIn('multiple controllers listed by BlueZ', check_text)
        self.assertIn('hciconfig hci0 up >/dev/null 2>&1', check_text)
        self.assertIn('refusing automatic power action', check_text)
        scan_text = (self.root / 'opt/e5/e5-bt-scan-gate').read_text(encoding='utf-8')
        self.assertIn('refusing RF scan', scan_text)
        self.assertIn('command -v readlink', scan_text)
        gate_text = (self.root / 'opt/e5/e5-bt-transport-ready').read_text(encoding='utf-8')
        self.assertNotIn('/usr/sbin/rfkill', gate_text)
        self.assertNotIn('rfkill unblock', gate_text)
        self.assertIn('[ -r "$entry/name" ] || continue', gate_text)
        self.assertIn('[ "$(cat "$entry/name")" = bluetooth ] || continue', gate_text)
        self.assertIn('[ "$(cat "$entry/type")" = bluetooth ] || continue', gate_text)
        self.assertIn('[ "$(cat "$entry/hard")" != 0 ]', gate_text)
        soft_write = gate_text.index('printf \'0\\n\' > "$entry/soft"')
        soft_readback = gate_text.rindex('[ "$(cat "$entry/soft")" = 0 ]')
        self.assertLess(soft_write, soft_readback)
        module_text = (self.root / 'etc/modules.d/00-nx302j-bt').read_text(encoding='utf-8')
        self.assertLess(module_text.index('wcn_bsp'), module_text.index('sprdbt_tty'))
        self.assertNotIn('sprd_wlan_combo', module_text)
        link = self.root / 'etc/rc.d/S61e5-bt'
        self.assertTrue(link.is_symlink())
        self.assertEqual(os.readlink(link), '../init.d/e5-bt')
        self.assertTrue((self.root / 'etc/config/e5-bluetooth').is_file())
        self.assertTrue((self.root / 'usr/libexec/e5-bt-connect').is_file())
        self.assertTrue((self.root / 'etc/uci-defaults/94-e5-bluetooth').is_file())
        self.assertTrue((self.root / 'usr/share/luci/menu.d/luci-app-e5-bluetooth.json').is_file())
        self.assertTrue((self.root / 'usr/share/rpcd/acl.d/luci-app-e5-bluetooth.json').is_file())
        self.assertTrue((self.root / 'www/luci-static/resources/view/e5-bluetooth/settings.js').is_file())
        self.assertEqual(
            (self.root / 'usr/share/luci/menu.d/luci-app-unisoc-bluetooth.json').read_text(encoding='utf-8'),
            '{}\n',
        )

        for relative, before in wifi_before.items():
            self.assertEqual((self.root / relative).read_bytes(), before)

    def test_stage_is_idempotent_and_preserves_existing_config(self):
        config_text = "config bluetooth 'main'\n\toption enabled '0'\n\toption custom 'keep'\n"
        put(self.root, 'etc/config/e5-bluetooth', config_text)

        first = BT_LTS['stage'](self.root, candidate=self.candidate)
        after_first = snapshot(self.root)
        second = BT_LTS['stage'](self.root, candidate=self.candidate)

        self.assertEqual(first['variant'], 'base')
        self.assertEqual(second['removed_legacy'], [])
        self.assertEqual(snapshot(self.root), after_first)
        self.assertEqual((self.root / 'etc/config/e5-bluetooth').read_text(encoding='utf-8'), config_text)

    def test_transport_gate_only_unblocks_vendor_bluetooth_sysfs_entry(self):
        entries = {
            'rfkill0': {'name': 'wlan', 'type': 'wlan', 'hard': 0, 'soft': 1},
            'rfkill1': {'name': 'bluetooth', 'type': 'wlan', 'hard': 0, 'soft': 1},
            'rfkill2': {'name': 'hci0', 'type': 'bluetooth', 'hard': 0, 'soft': 1},
            'rfkill3': {'name': 'bluetooth', 'type': 'bluetooth', 'hard': 0, 'soft': 1},
        }
        completed, after = run_staged_transport_gate(entries)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('releasing the vendor transport block', completed.stdout)
        self.assertEqual(after['rfkill0']['soft'], '1')
        self.assertEqual(after['rfkill1']['soft'], '1')
        self.assertEqual(after['rfkill2']['soft'], '1')
        self.assertEqual(after['rfkill3']['soft'], '0')
        self.assertEqual(after['rfkill3']['hard'], '0')

        completed, after = run_staged_transport_gate({})
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(after, {})

        already_clear = {
            'rfkill0': {'name': 'bluetooth', 'type': 'bluetooth', 'hard': 0, 'soft': 0},
        }
        completed, after = run_staged_transport_gate(already_clear)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertNotIn('releasing the vendor transport block', completed.stdout)
        self.assertEqual(after['rfkill0']['hard'], '0')
        self.assertEqual(after['rfkill0']['soft'], '0')

    def test_transport_gate_rejects_hard_block_and_failed_soft_readback(self):
        blocked = {
            'rfkill0': {'name': 'bluetooth', 'type': 'bluetooth', 'hard': 1, 'soft': 1},
        }
        completed, after = run_staged_transport_gate(blocked)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn('hardware blocked', completed.stderr)
        self.assertEqual(after['rfkill0']['soft'], '1')

        stuck = {
            'rfkill0': {'name': 'bluetooth', 'type': 'bluetooth', 'hard': 0, 'soft': 1},
        }
        completed, after = run_staged_transport_gate(stuck, ignore_soft_write=True)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn('remains blocked', completed.stderr)
        self.assertEqual(after['rfkill0']['soft'], '1')

    def test_auto_prefers_ab_base_and_explicit_variants_work(self):
        both = self.new_root('both', variants=('base', 'aa'))
        report = BT_LTS['stage'](both, candidate=self.candidate)
        self.assertEqual(report['variant'], 'base')
        self.assertEqual(self.firmware(both, 'marlin3lite_rf.bin').read_bytes(), bytes(252))

        base_only = self.new_root('base_only', variants=('base',))
        self.assertEqual(BT_LTS['stage'](base_only, candidate=self.candidate)['variant'], 'base')

        explicit_base = self.new_root('explicit_base', variants=('base', 'aa'))
        report = BT_LTS['stage'](explicit_base, candidate=self.candidate, variant='base')
        self.assertEqual(report['variant'], 'base')
        self.assertEqual(self.firmware(explicit_base, 'marlin3lite_rf.bin').read_bytes(), bytes(252))

        explicit_aa = self.new_root('explicit_aa', variants=('aa',))
        report = BT_LTS['stage'](explicit_aa, candidate=self.candidate, variant='aa')
        self.assertEqual(report['variant'], 'aa')

    def test_incomplete_or_conflicting_ini_pairs_are_rejected_before_writes(self):
        partial = self.new_root('partial', variants=('base',))
        put(partial, 'usr/lib/firmware/bt_configure_pskey_aa.ini', PSKEY_TEXT)
        before = snapshot(partial)
        with self.assertRaisesRegex(ValueError, 'Incomplete _aa'):
            BT_LTS['stage'](partial, candidate=self.candidate)
        self.assertEqual(snapshot(partial), before)

        conflict = self.new_root('conflict', variants=('base',))
        put(conflict, 'lib/firmware/bt_configure_pskey.ini', PSKEY_TEXT)
        put(conflict, 'lib/firmware/bt_configure_rf.ini',
            ini([12] * 19 + [24], value=2))
        before = snapshot(conflict)
        with self.assertRaisesRegex(ValueError, 'Conflicting base'):
            BT_LTS['stage'](conflict, candidate=self.candidate)
        self.assertEqual(snapshot(conflict), before)

        same_copy = self.new_root('same_copy', variants=('base',))
        put(same_copy, 'lib/firmware/bt_configure_pskey.ini', PSKEY_TEXT)
        put(same_copy, 'lib/firmware/bt_configure_rf.ini', RF_TEXT)
        self.assertEqual(BT_LTS['stage'](same_copy, candidate=self.candidate)['variant'], 'base')

    def test_xpe_and_explicit_pair_mismatches_are_rejected(self):
        xpe = self.new_root('xpe', variants=())
        put(xpe, 'usr/lib/firmware/bt_configure_pskey.xpe.ini', PSKEY_TEXT)
        put(xpe, 'usr/lib/firmware/bt_configure_rf.xpe.ini', RF_TEXT)
        before = snapshot(xpe)
        with self.assertRaisesRegex(ValueError, 'Missing complete'):
            BT_LTS['stage'](xpe, candidate=self.candidate)
        self.assertEqual(snapshot(xpe), before)
        with self.assertRaisesRegex(ValueError, r'\.xpe'):
            BT_LTS['stage'](
                xpe,
                candidate=self.candidate,
                pskey=xpe / 'usr/lib/firmware/bt_configure_pskey.xpe.ini',
                rf=xpe / 'usr/lib/firmware/bt_configure_rf.xpe.ini',
            )

        explicit_dir = self.base_tmp / 'explicit'
        pskey = put(explicit_dir, 'bt_configure_pskey_aa.ini', PSKEY_TEXT)
        rf = put(explicit_dir, 'bt_configure_rf_aa.ini', RF_TEXT)
        rf_base = put(explicit_dir, 'bt_configure_rf.ini', RF_TEXT)
        with self.assertRaisesRegex(ValueError, 'Provide both'):
            BT_LTS['stage'](xpe, candidate=self.candidate, pskey=pskey)
        with self.assertRaisesRegex(ValueError, 'matching base or _aa'):
            BT_LTS['stage'](xpe, candidate=self.candidate, pskey=pskey, rf=rf_base)
        with self.assertRaisesRegex(ValueError, 'requested variant'):
            BT_LTS['stage'](xpe, candidate=self.candidate, pskey=pskey, rf=rf, variant='base')
        report = BT_LTS['stage'](xpe, candidate=self.candidate, pskey=pskey, rf=rf)
        self.assertEqual(report['variant'], 'aa')

    def test_address_fallback_and_explicit_override(self):
        android_root = self.new_root('android', address=False)
        put(android_root, 'mnt/e5-data/misc/bluedroid/bt_config.conf',
            '[Adapter]\nAddress = ' + ANDROID_ADDRESS.upper() + '\n')
        report = BT_LTS['stage'](android_root, candidate=self.candidate)
        self.assertEqual(report['address_source'], '/mnt/e5-data/misc/bluedroid/bt_config.conf')
        self.assertEqual(
            self.firmware(android_root).read_bytes()[20:26],
            bytes.fromhex(ANDROID_ADDRESS.replace(':', ''))[::-1],
        )

        for index, factory in enumerate(('\n', '00:00:00:00:00:00\n')):
            root = self.new_root(f'zero_factory_{index}', address=False)
            put(root, 'mnt/vendor/btmac.txt', factory)
            put(root, 'mnt/e5-data/misc/bluedroid/bt_config.conf',
                '[Adapter]\nAddress = ' + ANDROID_ADDRESS + '\n')
            report = BT_LTS['stage'](root, candidate=self.candidate)
            self.assertEqual(report['address_source'], '/mnt/e5-data/misc/bluedroid/bt_config.conf')
            self.assertEqual(
                self.firmware(root).read_bytes()[20:26],
                bytes.fromhex(ANDROID_ADDRESS.replace(':', ''))[::-1],
            )

        factory_root = self.new_root('factory_wins')
        put(factory_root, 'mnt/e5-data/misc/bluedroid/bt_config.conf',
            '[Adapter]\nAddress = ' + ANDROID_ADDRESS + '\n')
        report = BT_LTS['stage'](factory_root, candidate=self.candidate)
        self.assertEqual(report['address_source'], '/mnt/vendor/btmac.txt')
        self.assertEqual(
            self.firmware(factory_root).read_bytes()[20:26],
            bytes.fromhex(FACTORY_ADDRESS.replace(':', ''))[::-1],
        )

        explicit_root = self.new_root('explicit_address', address=False)
        explicit = put(self.base_tmp, 'chosen-btmac.txt', EXPLICIT_ADDRESS + '\n')
        report = BT_LTS['stage'](explicit_root, candidate=self.candidate, btmac=explicit)
        self.assertEqual(report['address_source'], str(explicit))
        self.assertEqual(
            self.firmware(explicit_root).read_bytes()[20:26],
            bytes.fromhex(EXPLICIT_ADDRESS.replace(':', ''))[::-1],
        )

        lower_root = self.new_root('lowercase_address', address=False)
        lower = put(self.base_tmp, 'lower-btmac.txt', ANDROID_ADDRESS + '\n')
        report = BT_LTS['stage'](lower_root, candidate=self.candidate, btmac=lower)
        self.assertEqual(report['address_source'], str(lower))
        self.assertEqual(
            self.firmware(lower_root).read_bytes()[20:26],
            bytes.fromhex(ANDROID_ADDRESS.replace(':', ''))[::-1],
        )

    def test_invalid_or_missing_addresses_write_nothing(self):
        bad_values = (
            '00:00:00:00:00:00',
            'ff:ff:ff:ff:ff:ff',
            '03:01:02:03:04:05',
            '01:00:5e:00:00:01',
            '27:93:31:14:22:11',
            'not-a-mac',
            '',
        )
        for index, value in enumerate(bad_values):
            root = self.new_root(f'bad_addr_{index}', address=False)
            if value:
                put(root, 'mnt/vendor/btmac.txt', value + '\n')
            before = snapshot(root)
            with self.subTest(address=value), self.assertRaises(ValueError):
                BT_LTS['stage'](root, candidate=self.candidate)
            self.assertEqual(snapshot(root), before)

        android_root = self.new_root('bad_android', address=False)
        put(android_root, 'mnt/e5-data/misc/bluedroid/bt_config.conf',
            '[Adapter]\nAddress = 00:00:00:00:00:00\n')
        before = snapshot(android_root)
        with self.assertRaises(ValueError):
            BT_LTS['stage'](android_root, candidate=self.candidate)
        self.assertEqual(snapshot(android_root), before)

        bad_explicit = put(self.base_tmp, 'bad-btmac.txt', 'ff:ff:ff:ff:ff:ff\n')
        before = snapshot(self.root)
        with self.assertRaises(ValueError):
            BT_LTS['stage'](self.root, candidate=self.candidate, btmac=bad_explicit)
        self.assertEqual(snapshot(self.root), before)

    def test_shell_address_validators_handle_edge_cases(self):
        cases = (
            ('03:01:02:03:04:05', 'reject'),
            ('00:00:00:00:00:00', 'reject'),
            ('27:93:31:14:22:11', 'reject'),
            ('02:aa:bb:cc:dd:ee', 'accept'),
            ('02:AA:BB:CC:DD:EE', 'accept'),
        )
        addresses = [address for address, _ in cases]
        expected = [f'{verdict}={address}' for address, verdict in cases]
        for script_key in ('_expected_bt_check', '_expected_scan_gate'):
            with self.subTest(script=script_key):
                completed = run_staged_address_validator(script_key, addresses)
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(completed.stdout.splitlines(), expected)

    def test_candidate_and_root_profile_validation(self):
        cases = []
        cases.append(('wrong_profile',
                      make_candidate(self.base_tmp / 'wrong_profile', profile='changxing60'),
                      'another board'))
        cases.append(('wrong_release',
                      make_candidate(self.base_tmp / 'wrong_release', release='6.12.1-nx302j-lts2'),
                      'NX302J 6.18'))
        missing_config = sorted(BT_LTS['REQUIRED_KERNEL_CONFIG'] - {'CONFIG_BT_HCIUART_SPRD=y'})
        cases.append(('missing_config',
                      make_candidate(self.base_tmp / 'missing_config', config=missing_config),
                      'CONFIG_BT_HCIUART_SPRD'))
        missing_variant = sorted(
            BT_LTS['REQUIRED_KERNEL_CONFIG'] - {'CONFIG_UNISOC_WCN_BSP_USER_VARIANT=y'}
        )
        cases.append(('missing_wcn_variant',
                      make_candidate(self.base_tmp / 'missing_wcn_variant', config=missing_variant),
                      'CONFIG_UNISOC_WCN_BSP_USER_VARIANT'))
        cases.append(('missing_image',
                      make_candidate(self.base_tmp / 'missing_image', write_image=False),
                      'Image.lk'))
        cases.append(('missing_power_marker',
                      make_candidate(
                          self.base_tmp / 'missing_power_marker',
                          image=DEFAULT_IMAGE.replace(b'sprd: marlin3 configured', b'disabled'),
                      ),
                      'Marlin3 power-on'))
        cases.append(('missing_policy_marker',
                      make_candidate(
                          self.base_tmp / 'missing_policy_marker',
                          image=DEFAULT_IMAGE.replace(b'Marlin3 kept the default link policy', b'disabled'),
                      ),
                      'Marlin3 power-on'))
        missing_tty_markers = dict(DEFAULT_MODULE_DATA)
        missing_tty_markers['sprdbt_tty.ko'] = b'mtty_core_disable\x00'
        cases.append(('missing_bt_off_drop_marker',
                      make_candidate(
                          self.base_tmp / 'missing_bt_off_drop_marker',
                          module_data=missing_tty_markers,
                      ),
                      'shared-Wi-Fi protection'))
        missing_disable_markers = dict(DEFAULT_MODULE_DATA)
        missing_disable_markers['sprdbt_tty.ko'] = b'mtty: BT is powered off, dropping %zu bytes\x00'
        cases.append(('missing_core_disable_marker',
                      make_candidate(
                          self.base_tmp / 'missing_core_disable_marker',
                          module_data=missing_disable_markers,
                      ),
                      'shared-Wi-Fi protection'))
        missing_module = tuple(name for name in BT_LTS['REQUIRED_MODULES'] if name != 'sprdbt_tty.ko')
        cases.append(('missing_module',
                      make_candidate(self.base_tmp / 'missing_module', modules=missing_module),
                      'sprdbt_tty.ko'))
        missing_tar = make_candidate(self.base_tmp / 'missing_tar', write_tar=False)
        cases.append(('missing_tar', missing_tar, 'modules.tar'))
        cases.append(('missing_dir', self.base_tmp / 'does-not-exist', 'candidate'))
        for name, candidate, message in cases:
            with self.subTest(case=name):
                before = snapshot(self.root)
                with self.assertRaisesRegex(ValueError, message):
                    BT_LTS['stage'](self.root, candidate=candidate)
                self.assertEqual(snapshot(self.root), before)

        bad_root = self.base_tmp / 'bad_root'
        put(bad_root, 'etc/e5/device-profile', 'm8\n')
        with self.assertRaisesRegex(ValueError, 'expected nx302j'):
            BT_LTS['stage'](bad_root, candidate=self.candidate)
        with self.assertRaisesRegex(ValueError, 'device-profile'):
            BT_LTS['stage'](self.base_tmp / 'empty-root', candidate=self.candidate)

    def test_check_is_read_only_and_verify_pair_detects_tampering(self):
        BT_LTS['stage'](self.root, candidate=self.candidate)
        before = snapshot(self.root)
        report = BT_LTS['check'](self.root, candidate=self.candidate)
        self.assertEqual(report['kernel_release'], '6.18.54-nx302j-lts2')
        self.assertEqual(report['pskey_bytes'], 176)
        self.assertEqual(snapshot(self.root), before)

        pskey_path = self.firmware()
        data = bytearray(pskey_path.read_bytes())
        data[20] ^= 0x01
        pskey_path.write_bytes(data)
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            BT_LTS['verify_pair'](self.root)
        with self.assertRaisesRegex(ValueError, 'does not match'):
            BT_LTS['check'](self.root, candidate=self.candidate)
        self.assertEqual(snapshot(self.root), before)

        truncated = self.new_root('truncated')
        BT_LTS['stage'](truncated, candidate=self.candidate)
        rf_path = self.firmware(truncated, 'marlin3lite_rf.bin')
        rf_path.write_bytes(rf_path.read_bytes()[:-1])
        with self.assertRaisesRegex(ValueError, 'wrong size|Unexpected'):
            BT_LTS['verify_pair'](truncated)

    def test_verify_pair_uses_staged_variant_and_explicit_address(self):
        explicit_root = self.new_root('verify_explicit', variants=('aa',), address=False)
        explicit = put(self.base_tmp, 'verify-btmac.txt', EXPLICIT_ADDRESS + '\n')
        BT_LTS['stage'](explicit_root, candidate=self.candidate, btmac=explicit, variant='aa')
        report = BT_LTS['verify_pair'](explicit_root, variant='aa', btmac=explicit)
        self.assertEqual(report['variant'], 'aa')
        self.assertEqual(report['address_source'], str(explicit))
        self.assertEqual(
            self.firmware(explicit_root).read_bytes()[20:26],
            bytes.fromhex(EXPLICIT_ADDRESS.replace(':', ''))[::-1],
        )

    def test_conflicting_vendor_and_unisoc_tty_owners_are_removed(self):
        legacy_files = (
            'etc/init.d/legacy-bt',
            'etc/init.d/unisoc-bt-transport',
            'etc/systemd/system/legacy-bluetooth.service',
            'etc/systemd/system/unisoc-bt-transport.service',
            'opt/vendor/bin/bt-bringup',
            'opt/vendor/bin/bluetooth-start',
            'opt/vendor/bin/vendor-bt-init',
            'opt/vendor/bin/h4-attach',
        )
        for relative in legacy_files:
            put(self.root, relative, 'legacy\n')
        rc_dir = self.root / 'etc/rc.d'
        rc_dir.mkdir(parents=True, exist_ok=True)
        rc_conflicts = []
        for name, target in (
            ('S99legacy-bt', '../init.d/legacy-bt'),
            ('S64unisoc-bt-transport', '../init.d/unisoc-bt-transport'),
            ('S70e5-bt', '../init.d/e5-bt'),
        ):
            link = rc_dir / name
            link.symlink_to(target)
            rc_conflicts.append(link)
        rc_unrelated = rc_dir / 'S50network'
        rc_unrelated.symlink_to('../init.d/network')

        wants_links = []
        for directory, name in (
            ('multi-user.target.wants', 'unisoc-bt-transport.service'),
            ('graphical.target.wants', 'legacy-bt.service'),
            ('sysinit.target.wants', 'legacy-bluetooth.service'),
        ):
            wants = self.root / 'etc/systemd/system' / directory
            wants.mkdir(parents=True, exist_ok=True)
            link = wants / name
            link.symlink_to('/etc/systemd/system/' + name)
            wants_links.append(link)
        unrelated_wants = (
            self.root / 'etc/systemd/system/multi-user.target.wants/wpad.service'
        )
        unrelated_wants.symlink_to('/etc/systemd/system/wpad.service')

        report = BT_LTS['stage'](self.root, candidate=self.candidate)

        removed = [Path(entry).as_posix() for entry in report['removed_legacy']]
        self.assertIn('etc/rc.d/S70e5-bt', removed)
        self.assertIn('etc/rc.d/S64unisoc-bt-transport', removed)
        for path in (self.root / relative for relative in legacy_files):
            self.assertFalse(path.exists() or path.is_symlink(), path)
        for path in (*rc_conflicts, *wants_links):
            self.assertFalse(path.exists() or path.is_symlink(), path)
        self.assertEqual(os.readlink(rc_unrelated), '../init.d/network')
        self.assertEqual(os.readlink(unrelated_wants), '/etc/systemd/system/wpad.service')
        self.assertTrue((self.root / 'etc/rc.d/S61e5-bt').is_symlink())

        after_first = snapshot(self.root)
        second = BT_LTS['stage'](self.root, candidate=self.candidate)
        self.assertEqual(second['removed_legacy'], [])
        self.assertEqual(snapshot(self.root), after_first)

    def test_wifi_files_are_isolated_during_stage_and_legacy_cleanup(self):
        wifi_files = {
            'etc/config/wireless': "config wifi-device 'radio0'\n\toption disabled '0'\n",
            'etc/config/e5-wifi': "config wifi-iface 'sentinel'\n\toption keep '1'\n",
            'etc/modules.d/50-wifi': '# loaded after 00-nx302j-bt\nsprd_wlan_combo\n',
            'etc/modules-boot.d/10-display': 'panfrost\n',
            'lib/firmware/sprd/sprd_wlan_combo.bin': b'wifi-firmware-sentinel',
            'usr/lib/firmware/sprd/sprd_wlan_combo.bin': b'wifi-firmware-sentinel-2',
            'lib/firmware/sprd/wcnmodem.bin': b'wifi-nvram-sentinel',
        }
        for relative, data in wifi_files.items():
            put(self.root, relative, data)
        put(self.root, 'etc/init.d/legacy-bt', 'legacy\n')
        put(self.root, 'etc/init.d/unisoc-bt-transport', 'legacy\n')

        def wifi_state():
            return {
                relative: (
                    (self.root / relative).read_bytes(),
                    (self.root / relative).stat().st_mtime_ns,
                )
                for relative in wifi_files
            }

        before = wifi_state()
        first = BT_LTS['stage'](self.root, candidate=self.candidate)
        self.assertIn('etc/init.d/legacy-bt', first['removed_legacy'])
        self.assertIn('etc/init.d/unisoc-bt-transport', first['removed_legacy'])
        self.assertEqual(wifi_state(), before)

        second = BT_LTS['stage'](self.root, candidate=self.candidate)
        self.assertEqual(second['removed_legacy'], [])
        self.assertEqual(wifi_state(), before)

    def test_earlier_wifi_module_order_is_rejected(self):
        conflict = put(self.root, 'etc/modules.d/00-early-wifi', 'sprd_wlan_combo\n')
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, 'sprd_wlan_combo'):
            BT_LTS['stage'](self.root, candidate=self.candidate)
        self.assertEqual(snapshot(self.root), before)

        conflict.unlink()
        put(self.root, 'etc/modules-boot.d/10-wifi', 'sprd_wlan_combo\n')
        before = snapshot(self.root)
        with self.assertRaisesRegex(ValueError, 'sprd_wlan_combo'):
            BT_LTS['stage'](self.root, candidate=self.candidate)
        self.assertEqual(snapshot(self.root), before)

    def test_default_candidate_is_candidate11(self):
        candidate = Path(BT_LTS['DEFAULT_CANDIDATE'])
        self.assertEqual(candidate.name, 'candidate11')
        if candidate.is_dir():
            info = BT_LTS['_validate_candidate'](candidate)
            self.assertEqual(info['path'], str(candidate.resolve()))

    def test_staged_init_waits_for_delayed_tty_and_blocks_attach_on_failure(self):
        completed, trace, sleeps = run_staged_init(tty_ready=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 0)
        self.assertEqual(trace[0], 'entry')
        self.assertEqual(trace[1], 'gate')
        attach = next(index for index, line in enumerate(trace)
                      if line.startswith('param command usr/bin/btattach'))
        self.assertGreater(attach, trace.index('gate'))
        self.assertIn('check', trace)

        completed, trace, sleeps = run_staged_init(tty_after=3)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 3)
        self.assertIn('gate', trace)
        self.assertTrue(any(line.startswith('param command usr/bin/btattach') for line in trace))

        completed, trace, sleeps = run_staged_init(tty_after=5)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 5)
        self.assertIn('gate', trace)
        self.assertTrue(any(line.startswith('param command usr/bin/btattach') for line in trace))

        completed, trace, sleeps = run_staged_init(tty_after=6)
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(sleeps, 5)
        self.assertTrue(any('ttyBT0 unavailable after 5s' in line for line in trace))
        self.assertNotIn('gate', trace)
        self.assertNotIn('procd_open', trace)
        self.assertFalse(any(line.startswith('param command') for line in trace))

        completed, trace, sleeps = run_staged_init()
        self.assertNotEqual(completed.returncode, 0)
        self.assertEqual(sleeps, 5)
        self.assertIn('entry', trace)
        self.assertTrue(any('ttyBT0 unavailable after 5s' in line for line in trace))
        self.assertNotIn('gate', trace)
        self.assertNotIn('procd_open', trace)
        self.assertFalse(any(line.startswith('param command') for line in trace))

        completed, trace, sleeps = run_staged_init(enabled='0')
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 0)
        self.assertEqual(trace, ['entry'])

        completed, trace, sleeps = run_staged_init(tty_ready=True, gate_rc=1)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(sleeps, 0)
        self.assertEqual(trace, ['entry', 'gate'])

    def test_staged_init_keeps_existing_owner_and_refuses_foreign_or_unknown_hci0(self):
        completed, trace, sleeps = run_staged_init(tty_ready=True, hci0=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 0)
        self.assertEqual(trace[0], 'entry')
        self.assertTrue(any('already bound to ttyBT0' in line for line in trace))
        self.assertNotIn('gate', trace)
        self.assertNotIn('procd_open', trace)
        self.assertFalse(any(line.startswith('param command') for line in trace))

        for tty_target in ('../../ttyS0', ''):
            with self.subTest(tty_target=tty_target):
                completed, trace, sleeps = run_staged_init(
                    tty_ready=True, hci0=True, tty_target=tty_target,
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertEqual(sleeps, 0)
                self.assertEqual(trace[0], 'entry')
                self.assertTrue(any('refusing duplicate tty ownership' in line for line in trace))
                self.assertNotIn('gate', trace)
                self.assertNotIn('procd_open', trace)

    def test_staged_stop_powers_off_only_bound_hci0(self):
        completed, trace, sleeps = run_staged_init(
            action='stop', tty_ready=True, hci0=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(sleeps, 1)
        self.assertEqual(trace, ['bluetoothctl power off'])

        for kwargs in (
            {'hci0': False},
            {'hci0': True, 'tty_target': '../../ttyS0'},
            {'hci0': True, 'tty_target': ''},
        ):
            with self.subTest(kwargs=kwargs):
                completed, trace, sleeps = run_staged_init(
                    action='stop', tty_ready=True, **kwargs,
                )
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertEqual(sleeps, 1)
                self.assertFalse(any(line.startswith('bluetoothctl ')
                                     for line in trace))

    def test_staged_check_handles_delayed_hci_and_powered_transition(self):
        completed, trace = run_staged_check(list_after=4, hci0=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(trace.count('bluetoothctl list'), 5)
        self.assertIn('bluetoothctl show ' + FACTORY_ADDRESS.upper(), trace)
        self.assertNotIn('bluetoothctl power on', trace)

        completed, trace = run_staged_check(initial_powered='no', power_delay=0, hci0=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(trace.count('bluetoothctl power on'), 1)
        power = trace.index('bluetoothctl power on')
        self.assertIn('bluetoothctl show ' + FACTORY_ADDRESS.upper(), trace[:power])
        self.assertIn('bluetoothctl show ' + FACTORY_ADDRESS.upper(), trace[power + 1:])
        self.assertNotIn('hciconfig hci0 up', trace)

        completed, trace = run_staged_check(autostart='0', initial_powered='no', hci0=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('bluetoothctl list', trace)
        self.assertIn('bluetoothctl power off', trace)
        self.assertNotIn('bluetoothctl power on', trace)

    def test_staged_check_rejects_placeholder_controller(self):
        completed, trace = run_staged_check(address='27:93:31:14:22:11')
        self.assertNotEqual(completed.returncode, 0)
        self.assertTrue(any('placeholder' in line for line in trace))
        self.assertNotIn('bluetoothctl power on', trace)

    def test_staged_check_rejects_invalid_powered_value(self):
        completed, trace = run_staged_check(initial_powered='invalid', hci0=True)
        self.assertNotEqual(completed.returncode, 0, '\n'.join(trace))
        self.assertNotIn('bluetoothctl power on', trace)

    def test_staged_controllers_accept_lowercase_address(self):
        lowercase = ANDROID_ADDRESS
        completed, trace = run_staged_check(
            address=lowercase, initial_powered='yes', hci0=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('bluetoothctl show ' + lowercase, trace)
        self.assertNotIn('bluetoothctl power on', trace)

        completed, trace = run_staged_scan_gate(address=lowercase)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('controller=' + lowercase, completed.stdout)
        self.assertIn('bluetoothctl show ' + lowercase, trace)

    def test_staged_check_refuses_ambiguous_foreign_or_unbound_power_actions(self):
        completed, trace = run_staged_check(hci0=True, multiple=True, initial_powered='no')
        self.assertNotEqual(completed.returncode, 0)
        self.assertTrue(any('multiple controllers' in line for line in trace))
        self.assertEqual(trace.count('bluetoothctl list'), 1)
        self.assertNotIn('bluetoothctl power on', trace)
        self.assertNotIn('hciconfig hci0 up', trace)
        self.assertFalse(any(line.startswith('restart ') for line in trace))

        for kwargs, message in (
            ({'tty_target': '../../ttyS0'}, 'is not hci0 on ttyBT0'),
            ({'tty_char': False}, 'is not hci0 on ttyBT0'),
        ):
            with self.subTest(kwargs=kwargs):
                completed, trace = run_staged_check(
                    hci0=True, initial_powered='no', **kwargs,
                )
                self.assertNotEqual(completed.returncode, 0)
                self.assertTrue(any(message in line for line in trace))
                self.assertEqual(trace.count('bluetoothctl list'), 1)
                self.assertNotIn('bluetoothctl power on', trace)
                self.assertNotIn('hciconfig hci0 up', trace)
                self.assertFalse(any(line.startswith('restart ') for line in trace))

        completed, trace = run_staged_check(
            hci0=True, list_after=9999, tty_target='../../ttyS0',
        )
        self.assertNotEqual(completed.returncode, 0)
        self.assertTrue(any('refusing hci0 up' in line for line in trace))
        self.assertNotIn('hciconfig hci0 up', trace)
        self.assertNotIn('bluetoothctl power on', trace)
        self.assertFalse(any(line.startswith('restart ') for line in trace))

    def test_staged_check_keeps_upstream_hci_up_when_bluez_lacks_tty_hci0(self):
        completed, trace = run_staged_check(
            hci0=True, list_after=9999, hci_up_powered=True,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        up = trace.index('hciconfig hci0 up')
        self.assertGreater(up, 0)
        self.assertNotIn('bluetoothctl power on', trace)
        self.assertFalse(any(line.startswith('restart ') for line in trace))
        self.assertIn('bluetoothctl list', trace[:up])
        self.assertIn('bluetoothctl show ' + FACTORY_ADDRESS.upper(), trace[up + 1:])

    def test_staged_check_exits_after_attach_retry_exhaustion(self):
        completed, trace = run_staged_check(list_after=9999)
        self.assertEqual(completed.returncode, 1)
        self.assertEqual(sum(line.startswith('restart ') for line in trace), 3)
        self.assertTrue(any('after three tries' in line for line in trace))
        self.assertNotIn('bluetoothctl power on', trace)

    def test_staged_scan_gate_lifecycle_and_failure_cleanup(self):
        completed, trace = run_staged_scan_gate()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        address = FACTORY_ADDRESS.upper()
        self.assertEqual(trace, [
            'bluetoothctl list',
            'bluetoothctl show ' + address,
            'bluetoothctl --timeout 10 scan on',
            'bluetoothctl scan off',
            'bluetoothctl show ' + address,
        ])
        self.assertIn('scan=passed', completed.stdout)
        self.assertIn('cleanup=ok', completed.stdout)
        self.assertIn('wlan0=present->present observation=presence-only not-coexistence-acceptance',
                      completed.stdout)
        self.assertNotIn('coexistence=passed', completed.stdout)

        completed, trace = run_staged_scan_gate(already_scanning=True)
        self.assertNotEqual(completed.returncode, 0)
        self.assertIn('already discovering', completed.stderr)
        self.assertEqual(trace, ['bluetoothctl list', 'bluetoothctl show ' + FACTORY_ADDRESS.upper()])

        for kwargs, message in (
            ({'scan_rc': 1}, 'did not exit cleanly'),
            ({'device': False}, 'no discovered device observed'),
            ({'discovery': False}, 'did not report discovery start'),
            ({'scan_hangs': True}, 'did not exit cleanly (rc=124)'),
            ({'scan_off_ok': False}, 'scan off cleanup failed'),
            ({'clean_after': False}, 'still discovering after scan off'),
        ):
            with self.subTest(kwargs=kwargs):
                completed, trace = run_staged_scan_gate(**kwargs)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(message, completed.stderr)
                self.assertIn('bluetoothctl --timeout 10 scan on', trace)
                self.assertIn('bluetoothctl scan off', trace)
                self.assertNotIn('scan=passed', completed.stdout)

        completed, trace = run_staged_scan_gate(wlan_disappears=True)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn('wlan0=present->absent observation=presence-only not-coexistence-acceptance',
                      completed.stdout)
        self.assertIn('bluetoothctl scan off', trace)
        self.assertNotIn('coexistence=passed', completed.stdout)

        for signal_name, expected_rc in (('HUP', 129), ('INT', 130), ('TERM', 143)):
            with self.subTest(signal=signal_name):
                completed, trace = run_staged_scan_gate(signal_name=signal_name)
                self.assertEqual(completed.returncode, expected_rc, completed.stderr)
                self.assertNotIn('scan=passed', completed.stdout)
                self.assertIn('bluetoothctl --timeout 10 scan on', trace)
                self.assertIn('bluetoothctl scan off', trace)
                scan_off = trace.index('bluetoothctl scan off')
                self.assertIn('bluetoothctl show ' + FACTORY_ADDRESS.upper(), trace[scan_off + 1:])

    def test_staged_scan_gate_requires_single_powered_idle_controller(self):
        for kwargs, message, expected_trace in (
            ({'hci0': False}, 'hci0 not enumerated', []),
            ({'tty_char': False}, 'ttyBT0 missing', []),
            ({'tty_target': '../../ttyS0'}, 'not bound to ttyBT0', []),
            ({'tty_target': ''}, 'not bound to ttyBT0', []),
            ({'powered': 'no'}, 'not Powered: yes', None),
            ({'powered': 'invalid'}, 'not Powered: yes', None),
            ({'address': '03:01:02:03:04:05'}, 'unusable controller address', None),
            ({'address': '00:00:00:00:00:00'}, 'unusable controller address', None),
            ({'address': '27:93:31:14:22:11'}, 'unusable controller address', None),
            ({'multiple': True}, 'expected one controller', None),
        ):
            with self.subTest(kwargs=kwargs):
                completed, trace = run_staged_scan_gate(**kwargs)
                self.assertNotEqual(completed.returncode, 0)
                self.assertIn(message, completed.stderr)
                if expected_trace is not None:
                    self.assertEqual(trace, expected_trace)
                self.assertNotIn('bluetoothctl --timeout 10 scan on', trace)
                self.assertNotIn('bluetoothctl scan off', trace)
                self.assertNotIn('scan=passed', completed.stdout)

    def test_cli_stage_check_and_error_exit_code(self):
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = BT_LTS['main'](['--root', str(self.root), '--candidate', str(self.candidate)])
        self.assertEqual(result, 0)
        self.assertIn('NX302J Bluetooth staged', out.getvalue())
        self.assertEqual(err.getvalue(), '')

        before = snapshot(self.root)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = BT_LTS['main']([
                '--root', str(self.root), '--candidate', str(self.candidate), '--check'
            ])
        self.assertEqual(result, 0)
        self.assertIn('check passed', out.getvalue())
        self.assertEqual(err.getvalue(), '')
        self.assertEqual(snapshot(self.root), before)

        bad_root = self.new_root('cli_bad', variants=('base',), address=False)
        before = snapshot(bad_root)
        out, err = io.StringIO(), io.StringIO()
        with redirect_stdout(out), redirect_stderr(err):
            result = BT_LTS['main']([
                '--root', str(bad_root), '--candidate', str(self.candidate)
            ])
        self.assertEqual(result, 2)
        self.assertTrue(err.getvalue().startswith('error: '))
        self.assertEqual(snapshot(bad_root), before)


if __name__ == '__main__':
    unittest.main()
