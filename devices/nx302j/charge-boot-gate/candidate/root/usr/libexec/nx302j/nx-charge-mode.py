#!/usr/bin/python3
"""Hold early rcS on an LK charger boot; a long power press resumes boot.

No vendor, radio, network or screen session runs while this gate is waiting.
Charging and thermal protection remain under the kernel's charger manager.
"""
import fcntl
import json
import os
from pathlib import Path
import re
import runpy
import select
import struct
import subprocess
import time
import sys

SYS = Path('/sys')
STATE = Path('/run/charge-mode.json')
EVENT = struct.Struct('@llHHi')
KEY_POWER = 116
HOLD = 1.5
UNPLUG_DEBOUNCE = .5


def charger_boot(commandline):
    return bool(re.search(r'(?:^|\s)(?:sprdboot|androidboot)\.mode=charger(?:\s|$)',
                          commandline.replace('\0', ' ')))


def bitmap_has(text, bit):
    words = text.split()[::-1]
    word, offset = divmod(bit, struct.calcsize('@L') * 8)
    return word < len(words) and bool(int(words[word], 16) & (1 << offset))


def cable_online(root=None):
    root = SYS if root is None else root
    values = []
    for supply in (root / 'class/power_supply').glob('*'):
        try:
            kind = (supply / 'type').read_text().strip()
            if kind == 'Battery':
                continue
            if (kind in ('Mains', 'Wireless') or kind.startswith('USB')
                    or supply.name in ('ac', 'usb', 'wireless')):
                value = (supply / 'online').read_text().strip()
                if value in ('0', '1'):
                    values.append(value == '1')
        except OSError:
            continue
    return any(values) if values else None


def input_devices(root=None):
    root = SYS if root is None else root
    keys, touches = [], []
    for device in (root / 'class/input').glob('event*'):
        try:
            caps = device / 'device/capabilities'
            key = (caps / 'key').read_text()
            if bitmap_has(key, KEY_POWER):
                keys.append(Path('/dev/input') / device.name)
            if bitmap_has(key, 330) or bitmap_has((caps / 'abs').read_text(), 53):
                touches.append(device / 'device/inhibited')
        except OSError:
            continue
    return keys, touches


class PowerHold:
    def __init__(self):
        self.pressed = {}

    def event(self, source, kind, code, value, now):
        if kind == 0 and code == 3:  # SYN_DROPPED: never trust a lost release
            self.pressed.pop(source, None)
        elif kind == 1 and code == KEY_POWER:
            if value == 1:
                self.pressed.setdefault(source, now)
            elif value == 0:
                self.pressed.pop(source, None)

    def ready(self, now):
        return any(now - start >= HOLD for start in self.pressed.values())


def report(state, reason):
    STATE.write_text(json.dumps({'state': state, 'reason': reason,
                                 'uptime': time.monotonic()}) + '\n')
    print('charge-mode: ' + state + ': ' + reason, flush=True)


def power_is_down(fd):
    keys = bytearray(96)
    fcntl.ioctl(fd, 0x80000000 | (len(keys) << 16) | (ord('E') << 8) | 0x18, keys)
    return bool(keys[KEY_POWER // 8] & (1 << (KEY_POWER % 8)))


def wait_for_power(keys, display=None):
    held = PowerHold()
    descriptors = {}
    disconnected = None
    try:
        for key in keys:
            fd = os.open(key, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC)
            descriptors[fd] = b''
            if power_is_down(fd):
                held.event(fd, 1, KEY_POWER, 1, time.monotonic())
        while True:
            for fd in select.select(list(descriptors), [], [], .1)[0]:
                chunk = os.read(fd, EVENT.size * 64)
                if not chunk:
                    raise RuntimeError('power input disconnected')
                data = descriptors[fd] + chunk
                count = len(data) // EVENT.size * EVENT.size
                for _, _, kind, code, value in EVENT.iter_unpack(data[:count]):
                    held.event(fd, kind, code, value, time.monotonic())
                    if display and kind == 1 and code == KEY_POWER and value == 1:
                        display.show(time.monotonic())
                descriptors[fd] = data[count:]
            now = time.monotonic()
            if display:
                try:
                    display.tick(now)
                except (OSError, ValueError, RuntimeError) as error:
                    print('charge-mode: display stopped: ' + str(error), flush=True)
                    display.close()
                    display = None
            if held.ready(now):
                # Verify against the kernel state, not just a potentially lost
                # key-up event. Repeats must not restart the hold timer.
                if any(power_is_down(fd) for fd, start in held.pressed.items()
                       if now - start >= HOLD):
                    return 'power-key'
                held.pressed.clear()
            online = cable_online()
            if online is False:
                if disconnected is None:
                    disconnected = now
                if now - disconnected >= UNPLUG_DEBOUNCE:
                    return 'cable-removed'
            else:
                disconnected = None
    finally:
        for fd in descriptors:
            os.close(fd)


"""NX302J early charger boot. The E5 power-key helpers are included at build time."""

def gate(args, online, keys, wait):
    if not charger_boot(args):
        return 'normal'
    if online() is not True:
        return 'no-supply'
    inputs, _ = keys()
    if not inputs:
        return 'no-key'
    return wait(inputs)


def main():
    # A bounded trial may never wait forever or re-arm a boot slot here.
    import signal
    def timeout(*_):
        # The upstream supply and input readers catch OSError (including
        # TimeoutError). Use a separate exception so the deadline survives.
        raise RuntimeError('trial charging window expired')
    signal.signal(signal.SIGALRM, timeout)
    signal.alarm(25)
    try:
        args = Path('/proc/cmdline').read_text() + ' ' + (SYS/'firmware/devicetree/base/chosen/bootargs').read_text()
        report('normal', gate(args, cable_online, input_devices, wait_for_power))
    except (OSError, RuntimeError, ValueError) as exc:
        print('NX charging window ended', exc, flush=True)
    finally:
        signal.alarm(0)


if __name__ == '__main__':
    main()

