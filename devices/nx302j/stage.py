#!/usr/bin/env python3
"""NX302J (P720S15) handheld staging on top of the shared UMS9620 base.

The shared base is devices/m8/stage.py, which is also what changxing60 builds on
(changxing60/stage.py calls m8/stage.py with its own profile, then adds only the
board-level pieces).  This file follows the same shape: m8 first, then the
per-board hooks that are actually measurable on this hardware.

Board facts used here are all read back from the device, never copied from
another board (AGENTS principle 5):
  * panel "td4160", 1612 x 720      -> /proc/device-tree, DSI-1 portrait mode 720x1612
  * touch OmniVision TCM on spi1.0
  * charger bq256xx, fuel gauge sc27xx-fgu                  (NOT changxing60's 0x6b/0x14)
  * battery charge_full_design 5000 mAh                     (NOT 3000 / 3082 mAh)

The running kernel exposes loopback only. Real codec, AMP and DSP routing
require board-specific validation before enabling audio staging.
"""

import json
import hashlib
import importlib.util
import os
from pathlib import Path
import posixpath
import re
import runpy
import shutil
import stat
import sys
import tempfile

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]
UFS_STAGE = HERE.parent / 'common' / 'stage-ufs.py'
AURORA_STAGE = HERE / 'luci-aurora' / 'stage.py'
ARGON_BASELINE = {
    'www/luci-static/argon/css/cascade.css':
        '023670934d6911edfba083bb4cf2ce9d05cd29f71a0a09ead9ada462002a5101',
    'www/luci-static/resources/menu-argon.js':
        'd3ca973a28182829c68bd03cfe4ed701c532d7e9a1160dd6ea4306087a5f413e',
    'usr/share/ucode/luci/template/themes/argon/header.ut':
        '2d2ac0395c6fb926336c7bdb5c135481b72183415d863af2c025a557109f0b76',
    'usr/share/ucode/luci/template/themes/argon/footer.ut':
        'c05b81f9250a453bb0f01ea287f94cfc410a8c060ac2924b17bf29b7bbdad10b',
}
LUCI_SCREEN_STAGE = HERE / 'luci-screen.py'
HOTSPOT_STAGE = HERE / 'hotspot-compat' / 'stage.py'
HOTSPOT_UFI_STAGE = HERE / 'hotspot-compat' / 'stage_ufi.py'
UFI_RUNTIME_STAGE = HERE / 'ufi-compat' / 'runtime-stage.py'
BOOT_COMPAT_ROOT = HERE / 'boot-compat' / 'root'
BOOT_ANDROID_RETURN_ROOT = HERE / 'boot-compat' / 'android-return'
SCREEN_CONTROLS_STAGE = HERE / 'screen-controls' / 'generate.py'
SCREEN_RECOVERY_STAGE = HERE / 'screen-recovery' / 'generate.py'
CHARGE_RPC_STAGE = HERE / 'charge-rpc' / 'stage.py'
CHARGE_BOOT_GATE_BUILDER = HERE / 'charge-boot-gate' / 'build_candidate.py'
CHARGE_BOOT_GATE_LIBRARY = HERE / 'charge-boot-gate' / 'candidate_lib.py'
NV_COMPAT_STAGE = HERE / 'nv-compat' / 'stage.py'
STAGE_RUNTIME_PATH = HERE / 'stage-runtime.py'
CHARGE_POLICY_BUILDER = HERE / 'charge-rpc' / 'native.py'
UFI_TOOLS_PACKAGE = Path('usr/lib/ufi-tools/ufitools')
UFI_LEGACY_CONFIG = Path('var/lib/ufi-tools/config.json')
DEVICE_OVERLAY_TREES = ('lib/firmware', 'opt/e5/android')
DEVICE_OVERLAY_REQUIRED = (
    'lib/firmware/bt_configure_pskey.ini',
    'lib/firmware/bt_configure_rf.ini',
    'lib/firmware/sprd/marlin3lite_pskey.bin',
    'lib/firmware/sprd/marlin3lite_rf.bin',
    'opt/e5/android/vendor/bin/modem_control',
)
DEVICE_OVERLAY_ABSOLUTE_SYMLINKS = {
    'opt/e5/android/system/bin/linker64': '/apex/com.android.runtime/bin/linker64',
}
RUNTIME_MODULE_ORDER = HERE / 'module-order.txt'
RUNTIME_MODULE_FILE = 'etc/modules.d/10-nx302j-runtime'
OUTPUT_POWER_MARKER = b'NX302J_PWM0_OUTPUT_GATE_V1'
RUNTIME_MODULE_EXCLUDED = frozenset({
    'wcn_bsp.ko',
    'sprdbt_tty.ko',
    'sprd_wlan_combo.ko',
})
RUNTIME_MODULE_REQUIRED = frozenset({
    'sprd_time_sync.ko',
    'sprd_shm.ko',
    'unisoc-mailbox.ko',
    'sprd-sipc-virt-bus.ko',
    'sprd_power_manager.ko',
    'sipc-core.ko',
    'spipe.ko',
    'sprd_modem_loader.ko',
    'sipa-core.ko',
    'sipa-dele.ko',
    'sipa_eth.ko',
    'sipa_usb.ko',
})

# OpenWrt's base BusyBox omits these applets.  The full static BusyBox staged
# by the shared E5 rootfs provides them, so keep the same applet links as
# openwrt/build-rootfs.sh and repair links left over from retired MU300 paths.
BUSYBOX_APPLETS = (
    'mountpoint', 'timeout', 'setsid', 'flock', 'seq', 'stat', 'chroot',
    'od', 'losetup', 'telnetd', 'cut', 'tr', 'basename', 'dirname', 'find',
    'xargs', 'head', 'tail', 'wc', 'sort', 'uniq', 'awk', 'readlink',
    'unzip',
)
LEGACY_MU300_PROFILE_FILES = (
    'etc/profile.d/mu300.sh',
    'etc/profile.d/mu300-update.sh',
    'etc/init.d/nx302j-identity',
    'etc/rc.d/S11nx302j-identity',
    'etc/init.d/nx-debug-window',
    'etc/rc.d/S99nx-debug-window',
    'usr/libexec/unisoc-modem/wifi-ciphers',
    'usr/share/rpcd/acl.d/mu300-wifi-ciphers.json',
    'usr/share/rpcd/acl.d/luci-app-nx-charge.json',
    'usr/share/rpcd/acl.d/luci-app-nx-wifi-sleep.json',
)
LEGACY_CPU_VOLTAGE_FILES = (
    'etc/init.d/nx-voltage',
    'opt/nx-e5/nx-voltage.uc',
    'etc/init.d/unisoc-cpu',
)
LEGACY_CPU_VOLTAGE_LINKS = re.compile(
    r'[SK][0-9]+(nx-voltage|unisoc-cpu)', re.ASCII
)
CPU_VOLTAGE_GUARD_MARKER = b'# NX302J_CPU_VOLTAGE_GUARD_V2'
CPU_VOLTAGE_GUARD_ANCHOR = (
    b"        compatibles = read(self.root/'sys/firmware/devicetree/base/compatible').split('\\0')\n"
)
CPU_VOLTAGE_GUARD_CODE = (
    b"        if read(self.root / 'etc/e5/device-profile') == 'nx302j':\n"
    b"            # NX302J_CPU_VOLTAGE_GUARD_V2\n"
    b"            from hashlib import sha256 as nx_sha256\n"
    b"            verified = '10e247da35258d8378ce3690ebcc9517e5d185965e93fb170a67b9275e125166'\n"
    b"            slots = {}\n"
    b"            for entry in (self.root / 'sys/class/block').glob('*/uevent'):\n"
    b"                fields = dict(line.split('=', 1) for line in read(entry).splitlines() if '=' in line)\n"
    b"                name = fields.get('PARTNAME')\n"
    b"                if name not in ('sml_a', 'sml_b'):\n"
    b"                    continue\n"
    b"                try:\n"
    b"                    with (self.root / 'dev' / entry.parent.name).open('rb') as stream:\n"
    b"                        data = stream.read(1024 * 1024)\n"
    b"                except OSError:\n"
    b"                    slots[name] = None\n"
    b"                    continue\n"
    b"                slots[name] = nx_sha256(data).hexdigest()\n"
    b"            if slots != {'sml_a': verified, 'sml_b': verified}:\n"
    b"                self.voltage_unavailable_reason = (\n"
    b"                    'NX302J CPU voltage offsets require verified dual-slot SML '\n"
    b"                    '10e247; current slots do not match'\n"
    b"                )\n"
    b"                return False\n"
)
CPU_VOLTAGE_GUARD_LEGACY = (
    b"        if read(self.root / 'etc/e5/device-profile') == 'nx302j':\n"
    b"            self.voltage_unavailable_reason = (\n"
    b"                'NX302J CPU voltage offsets are disabled: nonzero offsets '\n"
    b"                'reproducibly hard-lock the display and PHY path'\n"
    b"            )\n"
    b"            return False\n"
)

# Source paths are relative to e5-linux/.  The third item is an optional
# marker that protects an already staged M8/NV-safe variant from replacement.
UPSTREAM_E5_FILES = {
    'etc/init.d/e5-vendor': (
        'openwrt/overlay/etc/init.d/e5-vendor', 0o755, b't551m-nv-prepare'),
    'etc/init.d/e5-hw': (
        'openwrt/overlay/etc/init.d/e5-hw', 0o755, None),
    'etc/init.d/e5-modem-log': (
        'openwrt/overlay/etc/init.d/e5-modem-log', 0o755, None),
    'etc/init.d/e5-cpu': (
        'openwrt/luci-app-t551m/root/etc/init.d/e5-cpu', 0o755, None),
    'etc/init.d/e5-sms-notify': (
        'openwrt/overlay/etc/init.d/e5-sms-notify', 0o755, None),
    'usr/libexec/e5-sms': (
        'openwrt/overlay/usr/libexec/e5-sms', 0o755, None),
    'usr/libexec/e5-sms-send': (
        'openwrt/overlay/usr/libexec/e5-sms-send', 0o755, None),
    'usr/libexec/e5-sms-receive': (
        'openwrt/overlay/usr/libexec/e5-sms-receive', 0o755, None),
    'usr/libexec/e5-sms-notify': (
        'openwrt/overlay/usr/libexec/e5-sms-notify', 0o755, None),
    'usr/lib/e5/sms_pdu.py': (
        'openwrt/overlay/usr/lib/e5/sms_pdu.py', 0o644, None),
    'usr/share/rpcd/ucode/e5-sms.uc': (
        'openwrt/overlay/usr/share/rpcd/ucode/e5-sms.uc', 0o644, None),
    'usr/share/rpcd/acl.d/luci-app-e5-sms.json': (
        'openwrt/overlay/usr/share/rpcd/acl.d/luci-app-e5-sms.json', 0o644, None),
    'usr/libexec/unisoc-modem/traffic-alert.uc': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/traffic-alert.uc',
        0o644, None),
    'usr/share/rpcd/acl.d/unisoc-traffic-alert.json': (
        'openwrt/luci-app-t551m/root/usr/share/rpcd/acl.d/unisoc-traffic-alert.json',
        0o644, None),
    'www/luci-static/resources/mu300/traffic-alert.js': (
        'openwrt/luci-app-t551m/htdocs/luci-static/resources/mu300/traffic-alert.js',
        0o644, None),
    'www/luci-static/resources/preload/unisoc-traffic-alert.js': (
        'openwrt/luci-app-t551m/htdocs/luci-static/resources/preload/unisoc-traffic-alert.js',
        0o644, None),
    'usr/libexec/rpcd/e5-cpu': (
        'openwrt/luci-app-t551m/root/usr/libexec/rpcd/e5-cpu', 0o755, None),
    'usr/libexec/unisoc-modem/cpu-control': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/cpu-control',
        0o755, None),
    'usr/share/rpcd/acl.d/e5-cpu.json': (
        'openwrt/luci-app-t551m/root/usr/share/rpcd/acl.d/e5-cpu.json',
        0o644, None),
    'usr/share/luci/menu.d/e5-cpu.json': (
        'openwrt/luci-app-t551m/root/usr/share/luci/menu.d/e5-cpu.json',
        0o644, None),
    'www/luci-static/resources/view/mu300/cpu.js': (
        'openwrt/luci-app-t551m/htdocs/luci-static/resources/view/mu300/cpu.js',
        0o644, None),
    'opt/e5/e5-at': (
        'rootfs/overlay/opt/e5/e5-at', 0o755, None),
    'opt/e5/logdw.py': (
        'rootfs/overlay/opt/e5/logdw.py', 0o755, None),
    'opt/e5/vendor-start.sh': (
        'rootfs/overlay/opt/e5/vendor-start.sh', 0o755, b'nr_fixnv'),
    'opt/e5/android-run': (
        'rootfs/overlay/opt/e5/android-run', 0o755, None),
    'opt/e5/android-import-perms.sh': (
        'rootfs/overlay/opt/e5/android-import-perms.sh', 0o755, None),
    'opt/e5/e5-modem-coldboot': (
        'rootfs/overlay/opt/e5/e5-modem-coldboot', 0o755, None),
    'opt/e5/node-perms.sh': (
        'rootfs/overlay/opt/e5/node-perms.sh', 0o755, None),
    'opt/e5/regdb-load.sh': (
        'rootfs/overlay/opt/e5/regdb-load.sh', 0o755, None),
    'opt/e5/gadget-guard.sh': (
        'rootfs/overlay/opt/e5/gadget-guard.sh', 0o755, None),
    'etc/init.d/t551m-at': (
        'devices/t551m/at-service', 0o755, None),
    'etc/init.d/e5-luci': (
        'openwrt/overlay/etc/init.d/e5-luci', 0o755, None),
    'etc/init.d/e5-usb-watch': (
        'openwrt/overlay/etc/init.d/e5-usb-watch', 0o755, None),
    'etc/init.d/e5-telnetd': (
        'openwrt/overlay/etc/init.d/e5-telnetd', 0o755, None),
    'etc/sysctl.d/10-e5-printk.conf': (
        'openwrt/overlay/etc/sysctl.d/10-e5-printk.conf', 0o644, None),
    'usr/share/e5/mgmt.nft': (
        'openwrt/overlay/usr/share/e5/mgmt.nft', 0o644, None),
    'etc/init.d/unisoc-battery': (
        'openwrt/overlay/etc/init.d/unisoc-battery', 0o755, None),
    'etc/init.d/unisoc-sms-forward': (
        'openwrt/luci-app-t551m/root/etc/init.d/unisoc-sms-forward',
        0o755, None),
    'etc/hotplug.d/power_supply/80-unisoc-battery': (
        'openwrt/overlay/etc/hotplug.d/power_supply/80-unisoc-battery',
        0o755, None),
    'etc/hotplug.d/usb/80-e5-usb-watch': (
        'openwrt/overlay/etc/hotplug.d/usb/80-e5-usb-watch', 0o755, None),
    'etc/hotplug.d/udc/80-e5-usb-watch': (
        'openwrt/overlay/etc/hotplug.d/udc/80-e5-usb-watch', 0o755, None),
    'etc/hotplug.d/extcon/80-e5-usb-watch': (
        'openwrt/overlay/etc/hotplug.d/extcon/80-e5-usb-watch',
        0o755, None),
    'etc/hotplug.d/iface/90-e5-ttyd': (
        'openwrt/overlay/etc/hotplug.d/iface/90-e5-ttyd', 0o755, None),
    'etc/hotplug.d/iface/10-e5-usb0': (
        'devices/nx302j/overlay/etc/hotplug.d/iface/10-e5-usb0',
        0o644, None),
    'etc/uci-defaults/92-e5-default-boot': (
        'openwrt/overlay/etc/uci-defaults/92-e5-default-boot',
        0o755, None),
    'etc/uci-defaults/95-disable-ap-uapsd': (
        'openwrt/overlay/etc/uci-defaults/95-disable-ap-uapsd',
        0o755, None),
    'etc/uci-defaults/95-e5-sms-forward': (
        'openwrt/overlay/etc/uci-defaults/95-e5-sms-forward',
        0o755, None),
    'etc/uci-defaults/96-e5-usb-ipv4': (
        'openwrt/overlay/etc/uci-defaults/96-e5-usb-ipv4',
        0o755, None),
    'etc/uci-defaults/98-e5-lan-address': (
        'openwrt/overlay/etc/uci-defaults/98-e5-lan-address',
        0o644, None),
    'usr/sbin/e5-sim': (
        'openwrt/overlay/usr/sbin/e5-sim', 0o755, None),
    'usr/libexec/e5-luci-revision': (
        'openwrt/overlay/usr/libexec/e5-luci-revision', 0o755, None),
    'usr/libexec/e5-ttyd-bind': (
        'openwrt/overlay/usr/libexec/e5-ttyd-bind', 0o755, None),
    'usr/libexec/e5-usb-watch': (
        'openwrt/overlay/usr/libexec/e5-usb-watch', 0o755, None),
    'usr/libexec/e5-usb-watch.uc': (
        'openwrt/overlay/usr/libexec/e5-usb-watch.uc', 0o644, None),
    'usr/libexec/e5-call-history': (
        'openwrt/overlay/usr/libexec/e5-call-history', 0o755, None),
    'usr/share/e5/call-history.uc': (
        'openwrt/overlay/usr/share/e5/call-history.uc', 0o644, None),
    'lib/upgrade/keep.d/e5-cpu': (
        'openwrt/luci-app-t551m/root/lib/upgrade/keep.d/e5-cpu',
        0o644, None),
    'lib/upgrade/keep.d/unisoc-forward': (
        'openwrt/luci-app-t551m/root/lib/upgrade/keep.d/unisoc-forward',
        0o644, None),
    'etc/uci-defaults/97-unisoc-upgrade-policy': (
        'openwrt/luci-app-t551m/root/etc/uci-defaults/97-unisoc-upgrade-policy',
        0o755, None),
    'etc/uci-defaults/98-unisoc-ttl': (
        'openwrt/luci-app-t551m/root/etc/uci-defaults/98-unisoc-ttl',
        0o755, None),
    'etc/uci-defaults/98-unisoc-wifi-sleep': (
        'openwrt/luci-app-t551m/root/etc/uci-defaults/98-unisoc-wifi-sleep',
        0o755, None),
    'etc/uci-defaults/99-disable-channel-analysis': (
        'openwrt/luci-app-t551m/root/etc/uci-defaults/99-disable-channel-analysis',
        0o755, None),
    'etc/uci-defaults/99-unisoc-wifi-widths': (
        'openwrt/luci-app-t551m/root/etc/uci-defaults/99-unisoc-wifi-widths',
        0o755, None),
    'usr/libexec/unisoc-modem/t551m-at': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/t551m-at',
        0o755, None),
    'usr/libexec/unisoc-modem/forward-native': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/forward-native',
        0o755, None),
    'usr/libexec/unisoc-modem/lock': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/lock',
        0o755, None),
    'usr/libexec/unisoc-modem/lock-control': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/lock-control',
        0o755, None),
    'usr/libexec/unisoc-modem/boot-status': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/boot-status',
        0o755, None),
    'usr/libexec/unisoc-boot-default': (
        'openwrt/overlay/usr/libexec/unisoc-boot-default',
        0o644, None),
    'usr/share/ucode/unisoc/boot-default.uc': (
        'openwrt/overlay/usr/share/ucode/unisoc/boot-default.uc',
        0o644, None),
    'usr/libexec/unisoc-modem/boot-temporary.uc': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/boot-temporary.uc',
        0o644, None),
    'usr/libexec/unisoc-modem/wifi-station-metrics': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/wifi-station-metrics',
        0o755, None),
    'usr/libexec/unisoc-modem/euicc': (
        'openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/euicc',
        0o755, None),
    'usr/libexec/rpcd/unisoc-network-performance': (
        'openwrt/luci-app-t551m/root/usr/libexec/rpcd/unisoc-network-performance',
        0o755, None),
    'usr/libexec/rpcd/unisoc-euicc': (
        'openwrt/luci-app-t551m/root/usr/libexec/rpcd/unisoc-euicc',
        0o755, None),
    'usr/libexec/unisoc-battery/checkpoint.uc': (
        'openwrt/overlay/usr/libexec/unisoc-battery/checkpoint.uc',
        0o644, None),
    'usr/libexec/unisoc-battery/events.uc': (
        'openwrt/overlay/usr/libexec/unisoc-battery/events.uc',
        0o644, None),
    'usr/libexec/unisoc-battery/read.uc': (
        'openwrt/overlay/usr/libexec/unisoc-battery/read.uc',
        0o644, None),
    'usr/libexec/unisoc-battery/watch.uc': (
        'openwrt/overlay/usr/libexec/unisoc-battery/watch.uc',
        0o644, None),
    'www/luci-static/resources/modemmanager_helper.js': (
        'openwrt/overlay/www/luci-static/resources/modemmanager_helper.js',
        0o644, None),
    'www/luci-static/resources/view/modemmanager/status.js': (
        'openwrt/overlay/www/luci-static/resources/view/modemmanager/status.js',
        0o644, None),
}

MODEM_NODE_PERMS_MARKER = '# NX302J modem loader nodes:'
MODEM_NODE_PERMS_BLOCK = """# NX302J modem loader nodes: system:system 0660, matching stock Android.
for node in /dev/modem /dev/pmsys /dev/chsys /dev/phycp /dev/cp_dump; do
    [ ! -c "$node" ] || { chown 1000:1000 "$node"; chmod 0660 "$node"; }
done
"""


def stage_modem_node_perms(root):
    """Extend the shared Android node policy with the NX302J loader devices."""
    root = Path(root)
    path = root / 'opt/e5/node-perms.sh'
    text = path.read_text(encoding='utf-8')
    if MODEM_NODE_PERMS_MARKER in text:
        return False
    anchor = '\nexit 0\n'
    if text.count(anchor) != 1:
        raise ValueError('Unexpected node-perms.sh exit anchor')
    path.write_text(
        text.replace(anchor, '\n' + MODEM_NODE_PERMS_BLOCK + anchor),
        encoding='utf-8',
        newline='\n',
    )
    path.chmod(0o755)
    return True


UPSTREAM_E5_SERVICES = (
    'e5-vendor',
    'e5-hw',
    'e5-modem-log',
    'e5-cpu',
    'e5-sms-notify',
    'e5-voice-audio',
    't551m-at',
    'e5-luci',
    'e5-usb-watch',
    'e5-telnetd',
    'unisoc-sms-forward',
)

IDENTITY_MODEL = '努比亚小牛 NX302J'
IDENTITY_HOSTNAME = 'Xiaoniu'
LEGACY_HOSTNAMES = {'openwrt', 'm300', 'u30air', 'nx302j'}
BOOT_CMDLINE = (
    'earlycon=sprd_serial,0x20210000,115200n8 '
    'console=ttyS1,115200n8 loglevel=3 log_buf_len=4M '
    'softlockup_panic=1 hardlockup_panic=1 printk.devkmsg=on '
    'rdinit=/init panic=5 clk_ignore_unused pd_ignore_unused '
    'regulator_ignore_unused fw_devlink=permissive'
)
IDENTITY_HOOKS = (
    ('etc/init.d/e5-board-identity', 'openwrt/overlay/etc/init.d/e5-board-identity'),
    (
        'etc/uci-defaults/90-e5-nx302j-network',
        'openwrt/overlay/etc/uci-defaults/90-e5-nx302j-network',
    ),
    ('etc/uci-defaults/97-e5-hostname', 'openwrt/overlay/etc/uci-defaults/97-e5-hostname'),
    (
        'etc/uci-defaults/98-e5-nx302j-wireless',
        'openwrt/overlay/etc/uci-defaults/98-e5-nx302j-wireless',
    ),
)

UNSAFE_UPSTREAM_DEFAULTS = {
    'etc/uci-defaults/90-e5': (
        '8af7e8c7206cc135333c5c324b617a031212ab0fb0e01ccb3c54dc4785d8cf1b'
    ),
    'etc/uci-defaults/91-e5-wireless': (
        '1b404a6ae378e45f3f69c21d8fe8c43ab1f6c83f952d8e273c740e21a46612c0'
    ),
    'etc/uci-defaults/93-e5-luci': (
        'ba4e2a70f9e26ba0fca07ae486d498d1e214c43bcd1430510612736974462f9c'
    ),
}

BOOT_COMPAT_FILES = {
    'usr/libexec/nx-boot-compat/nx-next-boot': (
        'f5525730180c7a79f0e498ecb5a555e2b7c71e8f53e7b15c38f731ba74eb1075',
        0o755,
    ),
    'usr/libexec/nx-boot-compat/nxboot.uc': (
        '618b7127b92a44e46ea1e811802162c3689f563530c93452e3c0cd3ea7e6196d',
        0o644,
    ),
    'etc/init.d/e5-boot-ok': (
        'baa57950d13f7b62063bc5556487a5d9e2eb4d9442218299601e6976f2ff2530',
        0o755,
    ),
    'usr/libexec/rpcd/nxboot': (
        'c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432',
        0o755,
    ),
    'usr/share/luci/menu.d/luci-app-nxboot.json': (
        '28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e',
        0o644,
    ),
    'usr/share/rpcd/acl.d/luci-app-nxboot.json': (
        'e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5',
        0o644,
    ),
    'www/luci-static/resources/view/nxboot/switch.js': (
        'cce4222de2ac41c0aa6fc11c5e6a898a03d131fc279e3acc75431ca6787f9698',
        0o644,
    ),
    'usr/libexec/nx-boot-compat/nx-trial-guard': (
        'a7e2a5cb3fb8c17407164275eaf7d7ae76baedbc662ab09df03ba9f6a60fabef',
        0o755,
    ),
    'etc/init.d/nx-trial-guard': (
        'f7fd76f8127dfb8a1de8144c2f976082bf436b055edda11d419655a8a5e74644',
        0o755,
    ),
    'usr/libexec/nx-boot-compat/nx-handoff-sync': (
        '19273ee625503b33b998a3043c086204395bab05bd2e08a9ecd1a23257e9e7bb',
        0o755,
    ),
    'etc/init.d/nx-handoff-sync': (
        '3de005c59554ccd31fb73cfc098c9ada0c7f30e2ccd99c25fd472392f4190743',
        0o755,
    ),
    'usr/share/nx302j/android-return/module.prop': (
        '1c2056c205601ffc705c58501639b7ab193a8c03085d2a1358bd7f6431994c4b',
        0o644,
    ),
    'usr/share/nx302j/android-return/customize.sh': (
        '65ee03ef186872cdabda2f232a2bd649a0632380ea04a34ed0af05fa733b2e1a',
        0o755,
    ),
    'usr/share/nx302j/android-return/service.sh': (
        '5a3125651db44176b2b07da45dc1abe0b595ca830d50b35a6ab3239824e3c351',
        0o755,
    ),
    'usr/share/nx302j/android-return/nx-android-return.sh': (
        '47e6f4dcef803293961ef207688d94ea7afb1cf3f42333270c7c1943521333dd',
        0o755,
    ),
}
BOOT_HELPER_LINK = 'opt/e5/e5-next-boot'
BOOT_HELPER_TARGET = '/usr/libexec/nx-boot-compat/nx-next-boot'
BOOT_COMMAND_LINK = 'usr/bin/e5-next-boot'
BOOT_COMMAND_TARGET = '/opt/e5/e5-next-boot'
BOOT_OK_RC_LINK = 'etc/rc.d/S99e5-boot-ok'
BOOT_OK_RC_TARGET = '../init.d/e5-boot-ok'
BOOT_TRIAL_GUARD_RC_LINK = 'etc/rc.d/S20nx-trial-guard'
BOOT_TRIAL_GUARD_RC_TARGET = '../init.d/nx-trial-guard'
BOOT_HANDOFF_SYNC_RC_LINK = 'etc/rc.d/S21nx-handoff-sync'
BOOT_HANDOFF_SYNC_RC_TARGET = '../init.d/nx-handoff-sync'
LEGACY_BOOT_RC_LINK = 'etc/rc.d/S99nx-boot-default'
LEGACY_BOOT_RC_TARGET = '../init.d/nx-boot-default'
LEGACY_BOOT_FILES = {
    'etc/init.d/nx-boot-default': frozenset({
        '92a10b9d0f7aa811489ac8bac5ed1b64c06ad286059e71835c8e3a0194d3cb12',
        '635a43f4913e333ea36e409ef9570a193c2ef7fd5cfb00405bb6268805a0eef8',
        '8b99a5e604db9cb35ba65bd51e49b5cd85de927cdc16c73fe3a90abe920da25d',
    }),
    'usr/libexec/nx-boot-compat/boot-default.uc': frozenset({
        '03a4312390c434fd255c2a19f1ea4a1494b2dce20fa5e26ae711f69a64f8bfc5',
        'd658f475a33b73f040322a0e8add293670ad566c5ec9ce1ea4fed129d7f2f33a',
    }),
}

BOOT_READY_PROGRAM = """#!/bin/sh
# Require current-boot screen health or an independent SSH management channel
# before retiring a legacy c13 180-second guard and re-arming the bounded slot.
# A missing guard does not permit an early re-arm.
set -u
CONF=/etc/e5linux/default-boot
MARKER=/run/.trial-guard/health-ok

case "$(cat "$CONF" 2>/dev/null)" in
    linux|openwrt) ;;
    *) exit 0 ;;
esac

i=0
while [ "$i" -lt 75 ]; do
    boot_id=$(cat /proc/sys/kernel/random/boot_id 2>/dev/null) || boot_id=
    ready=0
    if [ -n "$boot_id" ] &&
       grep -qxF "NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot=$boot_id" \\
           "$MARKER" 2>/dev/null; then
        ready=1
    fi
    if [ "$(cat /sys/class/net/usb0/operstate 2>/dev/null)" = up ] &&
       [ -n "$(ip -4 -o addr show dev br-lan scope global 2>/dev/null)" ] &&
       pidof dropbear >/dev/null 2>&1; then
        if [ -e /sys/class/net/br-lan/brif/usb0 ]; then
            ready=1
        else
            master=$(readlink /sys/class/net/usb0/master 2>/dev/null ||
                     cat /sys/class/net/usb0/master 2>/dev/null || true)
            case "$master" in
                br-lan|*/br-lan) ready=1 ;;
            esac
        fi
    fi
    if [ "$ready" = 1 ]; then
        : > /run/stay || exit 1
        sync
        for process in /proc/[0-9]*; do
            pid=${process#/proc/}
            [ "$pid" = "$$" ] && continue
            command=$(cat "$process/cmdline" 2>/dev/null | tr '\\0' ' ' || true)
            case "$command" in
                *".trial-guard/run"*|*".trial-guard/busybox sleep"*)
                    kill -TERM "$pid" 2>/dev/null || true
                    ;;
            esac
        done
        /opt/e5/e5-next-boot --rearm >/dev/null 2>&1 || true
        exit 0
    fi
    i=$((i + 1))
    sleep 2
done
logger -t nx-boot-ready 'userspace health incomplete; trial guard retained' \
    2>/dev/null || true
exit 1
"""

BOOT_READY_SERVICE = """#!/bin/sh /etc/rc.common
# One-shot userspace liveness gate for the bounded NX302J trial boot.
START=99
USE_PROCD=1

start_service() {
    procd_open_instance boot-ready
    procd_set_param command /bin/sh /usr/libexec/nx302j/boot-ready
    procd_set_param stdout 1
    procd_set_param stderr 1
    procd_close_instance
}
"""

BOOT_READY_PROGRAM_PATH = 'usr/libexec/nx302j/boot-ready'
BOOT_READY_SERVICE_PATH = 'etc/init.d/nx-boot-ready'
BOOT_READY_RC_LINK = 'etc/rc.d/S99nx-boot-ready'

# Legacy service-manager links owned by earlier NX302J staging.  Only exact
# path/target pairs are removed before screen-recovery installs its sole
# graphics autostart entry; unrelated and held links remain untouched.
LEGACY_GRAPHICS_AUTOSTARTS = {
    'etc/rc.d/S99nx-e5': '../init.d/nx-e5',
}


def _legacy_hostname(value):
    key = re.sub(r'[\s_-]+', '', value.strip()).casefold()
    return not key or key in LEGACY_HOSTNAMES


def _write_if_changed(path, data, mode=None):
    data = data.encode('utf-8') if isinstance(data, str) else data
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and path.read_bytes() == data:
        if mode is not None and os.name != 'nt':
            if stat.S_IMODE(path.stat().st_mode) != mode:
                path.chmod(mode)
        return False
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.',
        suffix='.identity.tmp',
        dir=str(path.parent),
    )
    temp = Path(temporary)
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if mode is not None:
            temp.chmod(mode)
        try:
            os.replace(temp, path)
        except OSError:
            if os.name != 'nt':
                raise
            path.write_bytes(data)
            if temp.exists():
                temp.unlink()
    finally:
        if temp.exists():
            temp.unlink()
    return True


def _board_update(path):
    """Return updated board.json bytes, or None when no change is needed."""
    if not path.is_file():
        return None
    try:
        board = json.loads(path.read_text(encoding='utf-8'))
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError('Invalid /etc/board.json: ' + str(exc)) from exc
    if not isinstance(board, dict):
        raise ValueError('Invalid /etc/board.json object')
    model = board.get('model')
    if model is None:
        model = {}
        board['model'] = model
    elif not isinstance(model, dict):
        raise ValueError('Invalid model in /etc/board.json')
    if model.get('name') == IDENTITY_MODEL:
        return None
    model['name'] = IDENTITY_MODEL
    return json.dumps(board, ensure_ascii=False, indent=2) + '\n'


def _uci_value(raw):
    raw = raw.strip()
    if raw[:1] in ("'", '"'):
        quote = raw[0]
        escaped = False
        for index in range(1, len(raw)):
            char = raw[index]
            if char == quote and not escaped:
                suffix = raw[index + 1:].strip()
                return raw[1:index], suffix, quote
            escaped = char == '\\' and not escaped
            if char != '\\':
                escaped = False
        return raw[1:], '', quote
    value, marker, comment = raw.partition('#')
    suffix = '#' + comment.strip() if marker else ''
    return value.strip(), suffix, ''


def _system_hostname_update(path):
    """Migrate only known factory hostnames; return (bytes_or_None, hostname)."""
    if not path.is_file():
        return None, IDENTITY_HOSTNAME
    with path.open('r', encoding='utf-8', newline='') as stream:
        text = stream.read()
    lines = text.splitlines(keepends=True)
    in_system = False
    seen_system = False
    insert_at = None
    hostname_index = None
    hostname_prefix = None
    hostname_raw = None
    newline = '\n'
    for index, line in enumerate(lines):
        body = line.rstrip('\r\n')
        ending = line[len(body):]
        if re.match(r'^\s*config\s+system(?:\s|$)', body):
            if seen_system:
                break
            seen_system = True
            in_system = True
            insert_at = index + 1
            if ending:
                newline = ending
            continue
        if in_system and re.match(r'^\s*config\s+', body):
            break
        if in_system:
            match = re.match(r'^(\s*option\s+hostname\s+)(.*)$', body)
            if match:
                hostname_index = index
                hostname_prefix, hostname_raw = match.groups()
                break
    if not seen_system:
        return None, IDENTITY_HOSTNAME
    if hostname_index is not None:
        value, suffix, quote = _uci_value(hostname_raw)
        if not _legacy_hostname(value):
            return None, value.strip()
        body = lines[hostname_index].rstrip('\r\n')
        ending = lines[hostname_index][len(body):] or newline
        quote = quote or "'"
        lines[hostname_index] = (
            hostname_prefix + quote + IDENTITY_HOSTNAME + quote
            + ((' ' + suffix) if suffix else '') + ending
        )
        return ''.join(lines), IDENTITY_HOSTNAME
    if lines and insert_at == len(lines) and not lines[-1].endswith(('\n', '\r')):
        lines[-1] += newline
    lines.insert(insert_at, '\toption hostname \'' + IDENTITY_HOSTNAME + '\'' + newline)
    return ''.join(lines), IDENTITY_HOSTNAME


def _static_hostname_update(path, desired):
    if not path.is_file():
        return None
    current = path.read_text(encoding='utf-8').strip()
    if current and not _legacy_hostname(current):
        return None
    return desired + '\n'


def _mode_for(path, default=0o644):
    if path.exists():
        return stat.S_IMODE(path.stat().st_mode)
    return default


def stage_identity(root):
    """Apply the E5 NX302J identity to an offline OpenWrt root idempotently."""
    root = Path(root)
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != 'nx302j':
        raise ValueError('Identity profile belongs to another board')

    board_path = root / 'etc/board.json'
    board_data = _board_update(board_path)
    system_path = root / 'etc/config/system'
    system_data, desired_hostname = _system_hostname_update(system_path)
    hostname_path = root / 'etc/hostname'
    hostname_data = _static_hostname_update(hostname_path, desired_hostname)
    tmp_model_path = root / 'tmp/sysinfo/model'
    tmp_model_data = None
    if tmp_model_path.is_file() and tmp_model_path.read_text(encoding='utf-8').strip() != IDENTITY_MODEL:
        tmp_model_data = IDENTITY_MODEL + '\n'
    hooks = []
    for target, source in IDENTITY_HOOKS:
        source_path = TOP / source
        if not source_path.is_file():
            raise ValueError('Missing E5 identity hook: ' + source)
        data = source_path.read_bytes().replace(b'\r\n', b'\n')
        hooks.append((target, data))

    _write_if_changed(root / 'etc/e5/device-model', IDENTITY_MODEL + '\n', 0o644)
    _write_if_changed(root / 'etc/e5/device-hostname', IDENTITY_HOSTNAME + '\n', 0o644)
    _write_if_changed(root / 'etc/e5/e5-at-scoped', '1\n', 0o644)
    _write_if_changed(
        root / 'etc/e5/bluetooth-address-policy',
        'preserve\n',
        0o644,
    )
    _write_if_changed(root / 'etc/e5linux/default-boot', 'linux\n', 0o644)
    _write_if_changed(root / 'etc/e5/part-root', 'mu300root /dev/sda\n', 0o644)
    _write_if_changed(root / 'etc/e5/part-autoboot', b'', 0o644)
    # NX302J keeps Android in slot B and boots Linux from slot A.  The modem
    # loader must use Android B's firmware/NV; leaving this as A was observed
    # to load slot-A firmware and leave the NR SIPC channel offline.
    _write_if_changed(root / 'etc/e5/android-slot', 'b\n', 0o644)
    _write_if_changed(root / 'etc/e5/linux-slot', 'a\n', 0o644)
    _write_if_changed(root / 'etc/e5/modem-slot', 'b\n', 0o644)
    if board_data is not None:
        _write_if_changed(board_path, board_data, _mode_for(board_path))
    if system_data is not None:
        _write_if_changed(system_path, system_data, _mode_for(system_path))
    if hostname_data is not None:
        _write_if_changed(hostname_path, hostname_data, _mode_for(hostname_path))
    if tmp_model_data is not None:
        _write_if_changed(tmp_model_path, tmp_model_data, _mode_for(tmp_model_path))
    for target, data in hooks:
        _write_if_changed(root / target, data, 0o755)

    link = root / 'etc/rc.d/S11e5-board-identity'
    link.parent.mkdir(parents=True, exist_ok=True)
    expected = '../init.d/e5-board-identity'
    if link.is_symlink():
        if os.readlink(link) != expected:
            raise ValueError('Unexpected service link: ' + str(link))
    elif link.exists():
        raise ValueError('Service link occupied: ' + str(link))
    else:
        link.symlink_to(expected)



# Share the scale and profile guard with the standalone screen installer.
def stage_screen(root):
    runpy.run_path(str(HERE / 'infoscreen.py'))['stage_screen'](root)


SCREEN_POWER_MARKER = 'NX302J power supply paths:'
SCREEN_API_PERF_MARKER = 'NX302J infoscreen async modem performance:'
MODEM_CELL_CACHE_SCRIPT = """#!/bin/sh
# NX302J: refresh cell information outside the infoscreen HTTP request path.
set -eu
run=/tmp/run/e5-infoscreen/api
lock="$run/modem-cell-cache.lock"
mkdir -p "$run" || exit 1
if ! mkdir "$lock" 2>/dev/null; then
	owner=$(cat "$lock/pid" 2>/dev/null || true)
	if [ -n "$owner" ] && kill -0 "$owner" 2>/dev/null; then
		exit 0
	fi
	rm -rf "$lock"
	mkdir "$lock" 2>/dev/null || exit 0
fi
printf '%s\\n' "$$" > "$lock/pid"
tmp="$run/modem-cell-raw.json.$$"
trap 'rm -f "$tmp"; rm -rf "$lock" 2>/dev/null || true' EXIT HUP INT TERM
if mmcli -J -m any --timeout=5 --get-cell-info 2>/dev/null > "$tmp" &&
   [ -s "$tmp" ]; then
	mv -f "$tmp" "$run/modem-cell-raw.json"
	chmod 0644 "$run/modem-cell-raw.json" 2>/dev/null || true
	exit 0
fi
rm -f "$tmp"
exit 1
"""


def stage_screen_power_paths(root):
    """Adapt upstream infoscreen board reads to NX302J power and LAN values."""
    root = Path(root).resolve()
    api = root / 'usr/share/e5-infoscreen/api.uc'
    settings = root / 'usr/share/e5-infoscreen/settings.uc'
    if not api.is_file() or not settings.is_file():
        return {
            'status': 'skipped',
            'files': (),
            'changed': (),
        }
    if api.is_symlink() or settings.is_symlink():
        raise ValueError('Infoscreen power path target is a symlink')
    api_text = api.read_text(encoding='utf-8').replace('\r\n', '\n')
    original_api_text = api_text
    settings_text = settings.read_text(encoding='utf-8').replace('\r\n', '\n')
    changed = []

    if SCREEN_POWER_MARKER not in api_text:
        old_battery = (
            "\tlet b = '/sys/class/power_supply/battery/';\n"
            "\tlet cur = read_num(b + 'current_now'), volt = read_num(b + 'voltage_now');\n"
            "\treturn {\n"
            "\t\tcapacity: read_num(b + 'capacity'),"
        )
        new_battery = (
            "\t/* " + SCREEN_POWER_MARKER + " sc27xx-fgu / bq256xx-charger */\n"
            "\tlet b = '/sys/class/power_supply/sc27xx-fgu/';\n"
            "\tlet cur = read_num(b + 'current_now'), volt = read_num(b + 'voltage_now');\n"
            "\tlet capacity = read_num(b + 'capacity');\n"
            "\treturn {\n"
            "\t\tcapacity: capacity != null && capacity > 100 ? 100 : capacity,"
        )
        if api_text.count(old_battery) != 1:
            raise ValueError('Recognized infoscreen battery function anchor is missing')
        api_text = api_text.replace(old_battery, new_battery, 1)
        api_text = api_text.replace(
            "/sys/class/power_supply/battery/",
            "/sys/class/power_supply/sc27xx-fgu/",
        )
        api_text = api_text.replace(
            "/sys/class/power_supply/usb/online",
            "/sys/class/power_supply/bq256xx-charger/online",
        )
        old_paused = "paused: read_trim('/tmp/run/e5-charge/stopped') == '1',"
        new_paused = (
            "paused: (json(readfile('/run/e5-charge.json') ?? '{}')?.stopped == true),"
        )
        if api_text.count(old_paused) != 1:
            raise ValueError('Recognized infoscreen paused-state anchor is missing')
        api_text = api_text.replace(old_paused, new_paused, 1)

    if 'function lan_ipv4()' not in api_text:
        old_system = 'function system_status() {'
        lan_helper = (
            "function lan_ipv4() {\n"
            "\tlet value = cursor().get('network', 'lan', 'ipaddr');\n"
            "\tif (type(value) == 'array') value = length(value) ? value[0] : null;\n"
            "\tif (type(value) == 'string') value = split(value, '/')[0];\n"
            "\treturn type(value) == 'string' && length(value) ? value : '192.168.9.1';\n"
            "}\n\n"
        )
        if api_text.count(old_system) != 1:
            raise ValueError('Recognized infoscreen system function anchor is missing')
        api_text = api_text.replace(old_system, lan_helper + old_system, 1)
        old_lan = "\t\tlan_ip: '192.168.9.1'\n"
        new_lan = "\t\tlan_ip: lan_ipv4()\n"
        if api_text.count(old_lan) != 1:
            raise ValueError('Recognized infoscreen LAN address anchor is missing')
        api_text = api_text.replace(old_lan, new_lan, 1)
    elif (api_text.count('function lan_ipv4()') != 1 or
          api_text.count('lan_ip: lan_ipv4()') != 1):
        raise ValueError('Partial NX302J infoscreen LAN address adaptation')

    if SCREEN_API_PERF_MARKER not in api_text:
        old_ttl = 'const MODEM_TTL = 10;                        // seconds\n'
        new_ttl = (
            old_ttl
            + 'const MODEM_CELL_TTL = 30;                   // seconds\n'
        )
        if api_text.count(old_ttl) != 1:
            raise ValueError('Recognized infoscreen modem TTL anchor is missing')
        api_text = api_text.replace(old_ttl, new_ttl, 1)

        old_modem = 'function modem_status() {\n'
        modem_helpers = (
            '// ' + SCREEN_API_PERF_MARKER + ' reuse the per-card AT status\n'
            '// and let a detached mmcli refresh fill the cell cache.\n'
            'function cached_sim_signal() {\n'
            "\tlet data = null;\n"
            "\ttry { data = json(readfile('/run/t551m-sims.json') ?? 'null'); } catch (e) {}\n"
            "\tlet card = trim(readfile('/sys/module/sipc_wwan/parameters/card') ?? '');\n"
            "\tlet slot = (card == '1') ? 1 : 0;\n"
            '\tlet row = data?.sims?.[slot];\n'
            "\tlet now = +(split(readfile('/proc/uptime') ?? '0', ' ')[0]);\n"
            '\tif (row == null || row.slot != slot || row.present != true ||\n'
            '\t    row.error || now - row.updated > 20 || now < row.updated)\n'
            '\t\treturn null;\n'
            '\treturn row.signal ?? null;\n'
            '}\n\n'
            'function cached_modem_cells() {\n'
            "\tlet data = state_get('modem-cell-raw', MODEM_CELL_TTL);\n"
            '\tif (!data) {\n'
            "\t\tsystem('(setsid /usr/libexec/nx302j/modem-cell-cache >/dev/null 2>&1 &)');\n"
            "\t\tdata = state_get('modem-cell-raw');\n"
            '\t}\n'
            "\treturn data?.modem?.generic?.['cell-info'] ?? [];\n"
            '}\n\n'
        )
        if api_text.count(old_modem) != 1:
            raise ValueError('Recognized infoscreen modem function anchor is missing')
        api_text = api_text.replace(
            old_modem, modem_helpers + old_modem, 1
        )

        old_cached = (
            "\tlet sig = sh_json('mmcli -J -m any --timeout=5 --signal-get 2>/dev/null')?.modem?.signal ?? {};\n"
            "\tlet cells = sh_json('mmcli -J -m any --timeout=5 --get-cell-info 2>/dev/null')?.modem?.generic?.['cell-info'] ?? [];\n"
        )
        new_cached = (
            '\tlet sig = cached_sim_signal() ?? '
            "sh_json('mmcli -J -m any --timeout=5 --signal-get 2>/dev/null')?.modem?.signal ?? {};\n"
            '\tlet cells = cached_modem_cells();\n'
        )
        if api_text.count(old_cached) != 1:
            raise ValueError(
                'Recognized infoscreen modem cache anchor is missing'
            )
        api_text = api_text.replace(old_cached, new_cached, 1)
    elif (api_text.count(SCREEN_API_PERF_MARKER) != 1 or
          api_text.count('function cached_sim_signal()') != 1 or
          api_text.count('function cached_modem_cells()') != 1):
        raise ValueError('Partial NX302J infoscreen modem cache adaptation')

    if api_text != original_api_text:
        if _write_planned_file(
            root,
            'usr/share/e5-infoscreen/api.uc',
            api_text.encode('utf-8'),
            0o644,
        ):
            changed.append('usr/share/e5-infoscreen/api.uc')

    old_current = "/sys/class/power_supply/battery/current_now 2>/dev/null"
    new_current = "/sys/class/power_supply/sc27xx-fgu/current_now 2>/dev/null"
    if old_current in settings_text:
        settings_text = settings_text.replace(old_current, new_current, 1)
        if _write_planned_file(
            root,
            'usr/share/e5-infoscreen/settings.uc',
            settings_text.encode('utf-8'),
            0o644,
        ):
            changed.append('usr/share/e5-infoscreen/settings.uc')

    helper = 'usr/libexec/nx302j/modem-cell-cache'
    if _write_planned_file(
        root,
        helper,
        MODEM_CELL_CACHE_SCRIPT.encode('utf-8'),
        0o755,
    ):
        changed.append(helper)

    return {
        'status': 'integrated',
        'files': (
            api.relative_to(root).as_posix(),
            settings.relative_to(root).as_posix(),
            helper,
        ),
        'changed': tuple(changed),
    }


def stage_battery_history(root):
    """Use the shared E5 collector with the status from the NX302J charger."""
    root = Path(root)
    if (root / 'etc/e5/device-profile').read_text().strip() != 'nx302j':
        raise ValueError('Battery profile belongs to another board')
    common = HERE.parents[1] / 'openwrt/luci-app-t551m/root'
    for name, mode in [('usr/share/ucode/mu300/battery-history.uc', 0o644),
                       ('usr/libexec/unisoc-modem/battery-history', 0o755),
                       ('etc/init.d/unisoc-battery-history', 0o755)]:
        dest = root / name
        dest.parent.mkdir(parents=True, exist_ok=True)
        if dest.is_symlink():
            raise ValueError('Unexpected battery service symlink')
        dest.write_bytes((common / name).read_bytes().replace(b'\r\n', b'\n'))
        dest.chmod(mode)
    profile = root / 'usr/share/unisoc-battery-history/profile.json'
    profile.parent.mkdir(parents=True, exist_ok=True)
    if profile.is_symlink():
        raise ValueError('Unexpected battery profile symlink')
    profile.write_bytes(b'{"family":"e5","status_supplies":["bq256xx-charger"]}\n')
    for priority in ('S96', 'K12'):
        link = root / ('etc/rc.d/' + priority + 'unisoc-battery-history')
        link.parent.mkdir(parents=True, exist_ok=True)
        target = Path('../init.d/unisoc-battery-history')
        if link.is_symlink() and link.readlink() == target:
            continue
        link.symlink_to(target)


def stage_touch(root):
    """Load the OmniVision driver and recover a ROM-bootloader touch controller."""
    root = Path(root)
    if (root / 'etc/e5/device-profile').read_text().strip() != 'nx302j':
        raise ValueError('Touch profile belongs to another board')
    path = root / 'etc/modules.d/42-nx302j-touch'
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text('spi-sprd\nnx302j_ovt\n')
    script = (HERE / 'nx-touch-recover.init').read_bytes().replace(b'\r\n', b'\n')
    _write_if_changed(root / 'etc/init.d/nx-touch-recover', script, 0o755)
    if os.name != 'nt':
        _ensure_link(
            root,
            'etc/rc.d/S98nx-touch-recover',
            '../init.d/nx-touch-recover',
            replace=False,
        )


def stage_pwm_gate(root):
    """Keep the shared screen policy intact and gate NX302J's inherited PWM0."""
    root = Path(root)
    target = root / 'usr/libexec/e5-infoscreen/output-power'
    upstream = target.with_name('output-power.upstream')
    wrapper = HERE / 'overlay/usr/libexec/e5-infoscreen/output-power'

    if target.is_symlink() or upstream.is_symlink():
        raise ValueError('PWM output policy must not be a symlink')
    if not target.is_file() or not wrapper.is_file():
        raise ValueError('Missing shared or NX302J screen output policy')
    if upstream.exists():
        current = target.read_bytes()
        if (OUTPUT_POWER_MARKER not in current
                and current != upstream.read_bytes()):
            raise ValueError('Unexpected existing PWM output policy')
    else:
        if OUTPUT_POWER_MARKER in target.read_bytes():
            raise ValueError('NX302J PWM wrapper has no preserved upstream policy')
        upstream.write_bytes(target.read_bytes())
        upstream.chmod(0o755)
    target.write_bytes(wrapper.read_bytes().replace(b'\r\n', b'\n'))
    target.chmod(0o755)

    for source, destination in (
        ('overlay/usr/libexec/nx302j/pwm-gate',
         'usr/libexec/nx302j/pwm-gate'),
        ('overlay/etc/init.d/nx-pwm-gate',
         'etc/init.d/nx-pwm-gate'),
    ):
        path = root / destination
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes((HERE / source).read_bytes().replace(b'\r\n', b'\n'))
        path.chmod(0o755)
    link = root / 'etc/rc.d/S93nx-pwm-gate'
    link.parent.mkdir(parents=True, exist_ok=True)
    if link.is_symlink():
        if link.readlink().as_posix() != '../init.d/nx-pwm-gate':
            raise ValueError('Unexpected nx-pwm-gate autostart link')
    elif link.exists():
        raise ValueError('nx-pwm-gate autostart path is occupied')
    else:
        link.symlink_to('../init.d/nx-pwm-gate')
    return {
        'wrapper': 'usr/libexec/e5-infoscreen/output-power',
        'upstream': 'usr/libexec/e5-infoscreen/output-power.upstream',
        'service': 'etc/init.d/nx-pwm-gate',
        'module': '/lib/modules/<release>/nx302j_bl.ko',
    }


def _validate_device_overlay(source):
    source = Path(source).resolve()
    if source == Path(source.anchor) or not source.is_dir():
        raise ValueError('Invalid NX302J device overlay directory: ' + str(source))
    for relative in DEVICE_OVERLAY_TREES:
        tree = source / relative
        if tree.is_symlink() or not tree.is_dir():
            raise ValueError('Missing NX302J device overlay tree: ' + relative)
        for current, directories, files in os.walk(tree, followlinks=False):
            current_path = Path(current)
            for name in (*directories, *files):
                path = current_path / name
                rel = path.relative_to(source).as_posix()
                if path.is_symlink():
                    target = os.readlink(path).replace('\\', '/')
                    if target.startswith('/'):
                        allowed = DEVICE_OVERLAY_ABSOLUTE_SYMLINKS.get(rel)
                        if allowed != target:
                            raise ValueError(
                                'Unsafe absolute symlink in device overlay: '
                                + rel + ' -> ' + target
                            )
                    else:
                        resolved = posixpath.normpath(
                            posixpath.join(posixpath.dirname(rel), target)
                        )
                        if resolved == '..' or resolved.startswith('../'):
                            raise ValueError(
                                'Device overlay symlink escapes root: '
                                + rel + ' -> ' + target
                            )
                elif not path.is_dir() and not path.is_file():
                    raise ValueError(
                        'Unsupported special file in device overlay: ' + rel
                    )
    for relative in DEVICE_OVERLAY_REQUIRED:
        path = source / relative
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError('Missing required NX302J device file: ' + relative)
    return source


def stage_device_files(root, source):
    """Merge the device-owned sanitized firmware and Android vendor subset."""
    root = Path(root).resolve()
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != 'nx302j':
        raise ValueError('Device overlay profile belongs to another board')
    source = _validate_device_overlay(source)
    copied = 0
    for relative in DEVICE_OVERLAY_TREES:
        destination = root / relative
        if destination.is_symlink():
            raise ValueError('Device overlay target is a symlink: ' + relative)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copytree(
            source / relative,
            destination,
            symlinks=True,
            dirs_exist_ok=True,
        )
        copied += sum(
            1 for _root, _dirs, files in os.walk(destination) for _name in files
        )
    for relative in DEVICE_OVERLAY_REQUIRED:
        path = root / relative
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError('Device overlay did not stage required file: ' + relative)
    return {
        'source': str(source),
        'trees': DEVICE_OVERLAY_TREES,
        'files': copied,
    }


def stage_runtime_modules(root, candidate):
    """Autoload native modem/runtime modules; Bluetooth/WLAN stay board-ordered."""
    root = Path(root).resolve()
    candidate = Path(candidate).resolve()
    modules = candidate / 'modules'
    if modules.is_symlink() or not modules.is_dir():
        raise ValueError('Missing NX302J candidate modules: ' + str(modules))
    requested = [
        line.strip()
        for line in RUNTIME_MODULE_ORDER.read_text(encoding='utf-8').splitlines()
        if line.strip() and not line.lstrip().startswith('#')
    ]
    ordered = []
    skipped = []
    for name in requested:
        if name in RUNTIME_MODULE_EXCLUDED:
            continue
        if not (modules / name).is_file():
            if name in RUNTIME_MODULE_REQUIRED:
                raise ValueError('Missing required NX302J runtime module: ' + name)
            skipped.append(name)
            continue
        ordered.append(name[:-3] if name.endswith('.ko') else name)
    missing_required = sorted(RUNTIME_MODULE_REQUIRED.difference(requested))
    if missing_required:
        raise ValueError(
            'NX302J runtime module list omits required modules: '
            + ', '.join(missing_required)
        )
    text = (
        '# NX302J 6.18 native modem/runtime autoload '
        '(generated by devices/nx302j/stage.py)\n'
        + '\n'.join(ordered) + '\n'
    )
    changed = _write_planned_file(
        root, RUNTIME_MODULE_FILE, text.encode('utf-8'), 0o644
    )
    return {
        'file': RUNTIME_MODULE_FILE,
        'modules': ordered,
        'skipped': skipped,
        'changed': changed,
    }


def stage_lts_runtime(root, candidate):
    """Integrate NX302J 6.18 Bluetooth, WLAN, audio and ModemManager runtime assets."""
    root = Path(root).resolve()
    candidate = Path(candidate).resolve()
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != 'nx302j':
        raise ValueError('LTS runtime profile belongs to another board')
    for relative in DEVICE_OVERLAY_REQUIRED:
        path = root / relative
        if path.is_symlink() or not path.is_file() or not path.stat().st_size:
            raise ValueError('LTS runtime requires device overlay file: ' + relative)

    pskey = root / 'lib/firmware/sprd/marlin3lite_pskey.bin'
    pskey_bytes = pskey.read_bytes()
    if len(pskey_bytes) != 176:
        raise ValueError('Unexpected NX302J PSKEY layout')
    address_bytes = pskey_bytes[20:26][::-1]
    address = ':'.join(f'{value:02x}' for value in address_bytes)
    address_helper = runpy.run_path(str(HERE.parent / 'm8' / 'bluetooth-address.py'))
    address_helper['parse_address'](address)

    bt = runpy.run_path(str(HERE / 'bt-lts.py'))
    wlan = runpy.run_path(str(HERE / 'wlan-lts.py'))
    mm = runpy.run_path(str(HERE / 'mm-lts.py'))

    with tempfile.TemporaryDirectory(prefix='nx302j-btmac-') as temporary:
        btmac = Path(temporary) / 'btmac.txt'
        btmac.write_text(address + '\n', encoding='ascii')
        bt_report = bt['stage'](root, candidate=candidate, btmac=btmac)
    wlan_report = wlan['stage'](root)
    mm_report = mm['integrate'](
        root,
        candidate,
        apply=True,
        allow_offline_defaults=True,
    )
    if mm_report.get('status') != 'applied':
        blockers = '; '.join(mm_report.get('blockers') or [])
        raise ValueError('NX302J ModemManager integration failed: ' + blockers)
    sound = runpy.run_path(str(HERE / 'sound-lts.py'))
    audio_options = {
        'candidate_config': candidate / 'config',
    }
    if (candidate / 'SHA256SUMS').is_file():
        audio_options['candidate'] = candidate
    audio_report = sound['stage_sound'](
        root,
        candidate / 'modules',
        **audio_options,
    )
    modules_report = stage_runtime_modules(root, candidate)
    return {
        'bluetooth': bt_report,
        'wlan': wlan_report,
        'mm': mm_report,
        'audio': audio_report,
        'runtime_modules': modules_report,
    }


def early_module_order(kernel, release):
    """Return the bounded initramfs module order for an NX302J kernel bundle."""
    kernel = Path(kernel)
    if not re.fullmatch(r'6\.18\.\d+-nx302j-lts\d*', release):
        raise ValueError('Expected an NX302J 6.18 LTS kernel release')
    modules = kernel / 'modules'
    if modules.is_symlink() or not modules.is_dir():
        raise ValueError('Missing NX302J module directory: ' + str(modules))
    requested = (HERE / 'module-order-lts.txt').read_text(encoding='utf-8').split()
    resolve = runpy.run_path(str(HERE.parent / 'common' / 'bringup-probe.py'))['module_order']
    order = resolve(modules, requested, release)
    recorded = kernel / 'module-order.txt'
    if recorded.is_file() and recorded.read_text(encoding='utf-8').split() != order:
        raise ValueError('NX302J kernel bundle module-order.txt differs from resolved order')
    return order


def stage_aurora(root):
    """Patch Aurora, including the upstream first-boot Argon-to-Aurora path."""
    root = Path(root).resolve()
    present = {
        relative: root / relative
        for relative in ARGON_BASELINE
        if (root / relative).is_file()
    }
    if len(present) == len(ARGON_BASELINE):
        for relative, expected in ARGON_BASELINE.items():
            actual = hashlib.sha256(present[relative].read_bytes()).hexdigest()
            if actual != expected:
                raise ValueError(
                    f'Argon baseline mismatch for {relative}: '
                    f'expected {expected}, found {actual}'
                )
        packages = sorted((root / 'opt/e5/ui-packages').glob(
            'luci-theme-aurora-1.4.0-*.apk'))
        if len(packages) != 1:
            raise ValueError(
                'Argon base lacks the pinned Aurora first-boot package')
        aurora = runpy.run_path(str(AURORA_STAGE))
        patch_relative = aurora['PATCH_TARGET'].as_posix()
        payload, mode = aurora['files']()[patch_relative]
        target = root / patch_relative
        changed = not target.is_file() or target.read_bytes() != payload
        if changed:
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(payload)
            target.chmod(mode)
        return {
            'root': str(root),
            'theme': 'argon-firstboot-aurora',
            'changed': changed,
            'validated': dict(ARGON_BASELINE),
            'targets': {
                patch_relative: {
                    'sha256': hashlib.sha256(payload).hexdigest(),
                    'bytes': len(payload),
                    'changed': changed,
                    'mode': f'{mode:04o}',
                },
            },
        }
    if present:
        missing = sorted(set(ARGON_BASELINE) - set(present))
        raise ValueError('Incomplete upstream Argon theme: ' + ', '.join(missing))
    return runpy.run_path(str(AURORA_STAGE))['stage_root'](root)


def _legacy_boot_cleanup_paths(root):
    """Validate exact retired NX302J boot-compat artifacts before removal."""
    root = Path(root).resolve()
    removals = []
    for relative, allowed_hashes in LEGACY_BOOT_FILES.items():
        path = _safe_target(root, relative, output=False)
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_file():
            raise ValueError(
                'Unexpected NX302J legacy boot compatibility path: '
                + relative
            )
        data = path.read_bytes().replace(b'\r\n', b'\n')
        if hashlib.sha256(data).hexdigest() not in allowed_hashes:
            raise ValueError(
                'Unexpected NX302J legacy boot compatibility content: '
                + relative
            )
        removals.append(relative)

    link = _safe_target(root, LEGACY_BOOT_RC_LINK, output=False)
    if os.path.lexists(link):
        if not link.is_symlink():
            raise ValueError(
                'NX302J legacy boot service link occupied: ' + str(link)
            )
        actual = os.readlink(link).replace('\\', '/')
        if actual != LEGACY_BOOT_RC_TARGET:
            raise ValueError(
                'Unexpected NX302J legacy boot service link: ' + str(link)
            )
        removals.append(LEGACY_BOOT_RC_LINK)
    return removals


def stage_boot_compat(root):
    """Install NX302J boot control and its S99 auto-default integration."""
    root = Path(root)
    if (root / 'etc/e5/device-profile').read_text().strip() != 'nx302j':
        raise ValueError('Boot compatibility profile belongs to another board')

    sources = []
    for relative, (expected_hash, mode) in BOOT_COMPAT_FILES.items():
        if relative.startswith('usr/share/nx302j/android-return/'):
            source = BOOT_ANDROID_RETURN_ROOT / relative.rsplit('/', 1)[1]
        else:
            source = BOOT_COMPAT_ROOT / relative
        if source.is_symlink() or not source.is_file():
            raise ValueError('Missing NX302J boot compatibility source: ' + relative)
        data = source.read_bytes().replace(b'\r\n', b'\n')
        if hashlib.sha256(data).hexdigest() != expected_hash:
            raise ValueError('NX302J boot compatibility source hash mismatch: '
                             + relative)
        sources.append((relative, data, mode))

    for relative in (relative for relative, _, _ in sources):
        destination = root / relative
        if destination.is_symlink():
            raise ValueError('Unexpected NX302J boot compatibility symlink: '
                             + relative)
        if destination.exists() and not destination.is_file():
            raise ValueError('NX302J boot compatibility target is not a file: '
                             + relative)

    service_links = (
        (BOOT_OK_RC_LINK, BOOT_OK_RC_TARGET, 'S99e5-boot-ok'),
        (BOOT_TRIAL_GUARD_RC_LINK, BOOT_TRIAL_GUARD_RC_TARGET,
         'S20nx-trial-guard'),
        (BOOT_HANDOFF_SYNC_RC_LINK, BOOT_HANDOFF_SYNC_RC_TARGET,
         'S21nx-handoff-sync'),
    )
    link_plan = []
    for relative, target_text, allowed_name in service_links:
        link = _safe_target(root, relative, output=False)
        target = Path(target_text)
        if os.path.lexists(link):
            if not link.is_symlink():
                raise ValueError(
                    'NX302J boot service link occupied: ' + str(link)
                )
            current_target = link.readlink()
            if (current_target != target
                    and current_target.as_posix() != target.as_posix()):
                raise ValueError(
                    'Unexpected NX302J boot service link: ' + str(link)
                )
        link_plan.append((relative, link, target, allowed_name))
    rc_dir = root / 'etc/rc.d'
    if os.path.lexists(rc_dir):
        if rc_dir.is_symlink() or not rc_dir.is_dir():
            raise ValueError('Unsafe NX302J boot service directory: ' + str(rc_dir))
        with os.scandir(rc_dir) as entries:
            for entry in entries:
                for _relative, _link, _target, allowed_name in link_plan:
                    stem = allowed_name[3:]
                    if (re.fullmatch(r'S[0-9]+' + re.escape(stem), entry.name)
                            and entry.name != allowed_name):
                        prefix = (
                            'Duplicate NX302J auto-default service: '
                            if allowed_name == 'S99e5-boot-ok'
                            else 'Duplicate NX302J boot service: '
                        )
                        raise ValueError(
                            prefix
                            + 'etc/rc.d/' + entry.name
                        )
    legacy_removals = _legacy_boot_cleanup_paths(root)

    changed = []
    for relative, data, mode in sources:
        if _write_if_changed(root / relative, data, mode):
            changed.append(relative)
    for relative, link, target, _allowed_name in link_plan:
        if link.is_symlink():
            continue
        link.parent.mkdir(parents=True, exist_ok=True)
        link.symlink_to(target)
        changed.append(relative)
    if _ensure_link(
        root, BOOT_HELPER_LINK, BOOT_HELPER_TARGET, replace=True
    ):
        changed.append(BOOT_HELPER_LINK)
    if _ensure_link(
        root, BOOT_COMMAND_LINK, BOOT_COMMAND_TARGET, replace=True
    ):
        changed.append(BOOT_COMMAND_LINK)
    for relative in legacy_removals:
        if _remove_planned_path(root, relative):
            changed.append(relative)
    return {
        'status': 'integrated',
        'enabled': True,
        'service_mode': 'auto_default',
        'misc_source': '/run/e5linux/misc-dev',
        'rc_link': BOOT_OK_RC_LINK,
        'service_links': tuple(relative for relative, *_ in link_plan),
        'legacy_removed': tuple(legacy_removals),
        'changed': changed,
    }


def stage_boot_ready(root):
    """Install the bounded userspace liveness gate for boot slot re-arming."""
    root = Path(root)
    if (root / 'etc/e5/device-profile').read_text().strip() != 'nx302j':
        raise ValueError('Boot readiness profile belongs to another board')
    changed = []
    for relative, data, mode in (
        (BOOT_READY_PROGRAM_PATH, BOOT_READY_PROGRAM, 0o755),
        (BOOT_READY_SERVICE_PATH, BOOT_READY_SERVICE, 0o755),
    ):
        destination = root / relative
        if destination.is_symlink():
            raise ValueError('Unexpected NX302J boot readiness symlink: ' + relative)
        if destination.exists() and not destination.is_file():
            raise ValueError('NX302J boot readiness target is not a file: '
                             + relative)
        if _write_if_changed(
            destination,
            data.encode('utf-8').replace(b'\r\n', b'\n'),
            mode,
        ):
            changed.append(relative)
    if _ensure_link(
        root,
        BOOT_READY_RC_LINK,
        '../init.d/nx-boot-ready',
        replace=False,
    ):
        changed.append(BOOT_READY_RC_LINK)
    return {
        'status': 'integrated',
        'enabled': True,
        'program': BOOT_READY_PROGRAM_PATH,
        'rc_link': BOOT_READY_RC_LINK,
        'changed': tuple(changed),
    }



def _load_ufi_runtime_stage():
    return runpy.run_path(str(UFI_RUNTIME_STAGE))


UFI_RUNTIME_RC_LINKS = (
    ('etc/rc.d/S95ufi-tools', '../init.d/ufi-tools'),
    ('etc/rc.d/K15ufi-tools', '../init.d/ufi-tools'),
)
LEGACY_UFI_RC_LINK = 'etc/rc.d/S92ufi-tools'
LEGACY_UFI_PLUGIN_FILES = (
    'etc/config/ufi_tools',
    'etc/uci-defaults/95-ufi-tools',
    'usr/bin/ufi-vroot',
    'usr/libexec/ufi-tools/bin/busybox',
    'usr/libexec/ufi-tools/bin/toybox',
    'usr/libexec/ufi-tools/bionic/bin/linker64',
    'usr/libexec/ufi-tools/bionic/lib64/libc.so',
    'usr/libexec/ufi-tools/bionic/lib64/libdl.so',
    'usr/libexec/ufi-tools/bionic/lib64/libdl_android.so',
    'usr/libexec/ufi-tools/bionic/lib64/liblog.so',
    'usr/libexec/ufi-tools/bionic/lib64/libm.so',
    'usr/libexec/ufi-tools/daemon.uc',
    'usr/libexec/ufi-tools/shims/am',
    'usr/libexec/ufi-tools/shims/curl',
    'usr/libexec/ufi-tools/shims/dumpsys',
    'usr/libexec/ufi-tools/shims/getprop',
    'usr/libexec/ufi-tools/shims/logcat',
    'usr/libexec/ufi-tools/shims/pm',
    'usr/libexec/ufi-tools/shims/setprop',
    'usr/libexec/ufi-tools/shims/settings',
    'usr/libexec/ufi-tools/shims/sha256',
    'usr/libexec/ufi-tools/shims/su',
    'usr/libexec/ufi-tools/shims/svc',
    'usr/libexec/ufi-tools/vroot-mgr',
    'usr/share/luci/menu.d/luci-app-ufi-tools.json',
    'usr/share/rpcd/acl.d/luci-app-ufi-tools.json',
    'usr/share/ucode/ufi_tools/advanced.uc',
    'usr/share/ucode/ufi_tools/apn.uc',
    'usr/share/ucode/ufi_tools/auth.uc',
    'usr/share/ucode/ufi_tools/cellular.uc',
    'usr/share/ucode/ufi_tools/config.uc',
    'usr/share/ucode/ufi_tools/device.uc',
    'usr/share/ucode/ufi_tools/hash.uc',
    'usr/share/ucode/ufi_tools/hotspot.uc',
    'usr/share/ucode/ufi_tools/http.uc',
    'usr/share/ucode/ufi_tools/misc.uc',
    'usr/share/ucode/ufi_tools/platform.uc',
    'usr/share/ucode/ufi_tools/plugins.uc',
    'usr/share/ucode/ufi_tools/proxy.uc',
    'usr/share/ucode/ufi_tools/router.uc',
    'usr/share/ucode/ufi_tools/sms.uc',
    'usr/share/ucode/ufi_tools/tasks.uc',
    'usr/share/ucode/ufi_tools/theme.uc',
    'usr/share/ufi-tools/api.uc',
    'usr/share/ufi-tools/www/cgi-bin/ufi-api',
    'usr/share/ufi-tools/www/img/group.png',
    'usr/share/ufi-tools/www/img/hn.webp',
    'usr/share/ufi-tools/www/img/qq_group.png',
    'usr/share/ufi-tools/www/img/zsm.png',
    'usr/share/ufi-tools/www/img/zsm.webp',
    'www/luci-static/resources/view/ufi-tools/index.js',
)
LEGACY_UFI_PLUGIN_DIRS = (
    'usr/libexec/ufi-tools/bionic/bin',
    'usr/libexec/ufi-tools/bionic/lib64',
    'usr/libexec/ufi-tools/bionic',
    'usr/libexec/ufi-tools/bin',
    'usr/libexec/ufi-tools/shims',
    'usr/libexec/ufi-tools',
    'usr/share/ucode/ufi_tools',
    'usr/share/ufi-tools/www/cgi-bin',
    'www/luci-static/resources/view/ufi-tools',
)


def _cleanup_legacy_ufi_plugin(root):
    """Retire the NX-only ucode UFI plugin without touching upstream Python files."""
    root = Path(root).resolve()
    changed = []
    for relative in (LEGACY_UFI_RC_LINK, *LEGACY_UFI_PLUGIN_FILES):
        path = _safe_target(root, relative, output=True)
        if not os.path.lexists(path):
            continue
        if path.is_dir() and not path.is_symlink():
            raise ValueError('Legacy UFI path is unexpectedly a directory: ' + relative)
        if relative == LEGACY_UFI_RC_LINK:
            if not path.is_symlink():
                raise ValueError('Legacy UFI rc path is occupied: ' + relative)
            actual = os.readlink(path).replace('\\', '/')
            if actual != '../init.d/ufi-tools':
                raise ValueError(
                    'Unexpected legacy UFI rc link: ' + relative + ' -> ' + actual
                )
        path.unlink()
        changed.append(relative)
    for relative in LEGACY_UFI_PLUGIN_DIRS:
        path = _safe_target(root, relative, output=False)
        if not path.is_dir() or path.is_symlink():
            continue
        try:
            path.rmdir()
            changed.append(relative)
        except OSError:
            pass
    return tuple(changed)


def _ufi_tools_present(root):
    package = Path(root) / UFI_TOOLS_PACKAGE
    if package.is_symlink() or not package.is_dir():
        return False
    required = (
        Path('api/__init__.py'),
        Path('api/ui_compat.py'),
        Path('app.py'),
        Path('auth.py'),
        Path('control.py'),
    )
    return all(
        (path := package / relative).is_file() and not path.is_symlink()
        for relative in required
    )


def _load_ufi_stage():
    stage_dir = str(HOTSPOT_UFI_STAGE.parent)
    sentinel = object()
    previous = sys.modules.pop('stage', sentinel)
    sys.path.insert(0, stage_dir)
    try:
        return runpy.run_path(str(HOTSPOT_UFI_STAGE))
    finally:
        sys.path.remove(stage_dir)
        if previous is sentinel:
            sys.modules.pop('stage', None)
        else:
            sys.modules['stage'] = previous


def _ufi_runtime_source_ready(runtime_stage):
    source_overlay = Path(runtime_stage['SOURCE_OVERLAY'])
    package = source_overlay / runtime_stage['PACKAGE_TREE']
    if not source_overlay.exists():
        return False
    if not os.path.lexists(package):
        return False
    runtime_stage['_load_sources']()
    return True


def _ufi_runtime_authentication(root, runtime_stage):
    raw = runtime_stage['_read_target_config'](root)
    if raw is None:
        token = runtime_stage['_requested_token_hash'](None)
        if token is not None:
            return None, token
        legacy_root = root / 'var'
        if legacy_root.is_symlink() and os.readlink(legacy_root) in ('/tmp', 'tmp'):
            # OpenWrt images use /var -> /tmp. A clean prepared root therefore
            # has no persistent legacy config under /var.
            return None, None
        legacy = runtime_stage['_checked_path'](
            root,
            UFI_LEGACY_CONFIG.as_posix(),
        )
        if not os.path.lexists(legacy):
            return None, None
        if not legacy.is_file():
            raise ValueError(
                'offline root path is not a regular file: '
                + UFI_LEGACY_CONFIG.as_posix()
            )
        raw = legacy.read_bytes()
    _config, problem = runtime_stage['_inspect_config'](raw)
    if problem is not None:
        raise ValueError(runtime_stage['_config_problem_message'](problem))
    return raw, None


def _copy_ufi_runtime_config(planned, runtime_stage, raw):
    if raw is None:
        return
    target = planned / runtime_stage['TARGET_CONFIG']
    target.parent.mkdir(parents=True)
    target.write_bytes(raw)
    if os.name != 'nt':
        target.chmod(0o600)


def _copy_hotspot_inputs(root, planned, hotspot_stage):
    for relative in (
        hotspot_stage['HOTSPOT'],
        hotspot_stage['COMMON_API'],
        hotspot_stage['E5_DASH'],
    ):
        source = hotspot_stage['_check_components'](
            root,
            relative,
            output=False,
        )
        if not os.path.lexists(source):
            continue
        if not source.is_file():
            raise ValueError('Offline-root input is not a file: ' + relative)
        destination = planned / relative
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(source, destination)


def _collect_staged_files(root, reports):
    outputs = {}
    root = Path(root)
    for report in reports:
        for relative in report['files']:
            path = root / relative
            if path.is_symlink() or not path.is_file():
                raise ValueError('Staged output is not a regular file: ' + relative)
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != 'nt' else 0o644
            outputs[relative] = (path.read_bytes(), mode)
    return outputs


def _stage_ufi_overlay(root):
    root = Path(root).resolve()
    legacy_changed = list(_cleanup_legacy_ufi_plugin(root))
    hotspot_stage = runpy.run_path(str(HOTSPOT_STAGE))
    runtime_stage = _load_ufi_runtime_stage()
    if not _ufi_runtime_source_ready(runtime_stage):
        hotspot = hotspot_stage['stage'](root)
        return {
            'status': 'hotspot_only',
            'reason': 'UFI-TOOLS runtime source not present',
            'hotspot': hotspot,
            'files': (),
            'changed': tuple(legacy_changed),
            'transaction_changed': tuple(legacy_changed) + tuple(hotspot['changed']),
        }
    runtime_config, token_hash = _ufi_runtime_authentication(root, runtime_stage)
    if runtime_config is None and token_hash is None:
        hotspot = hotspot_stage['stage'](root)
        reason = (
            'strong UFI-TOOLS authentication not configured'
            if _ufi_tools_present(root)
            else 'UFI-TOOLS package not present'
        )
        return {
            'status': 'hotspot_only',
            'reason': reason,
            'hotspot': hotspot,
            'files': (),
            'changed': tuple(legacy_changed),
            'transaction_changed': tuple(legacy_changed) + tuple(hotspot['changed']),
        }
    ufi_stage = _load_ufi_stage()
    if _ufi_tools_present(root):
        ufi_stage['_pinned_baseline'](root)

    # Use the runtime helper's public stage API in an isolated mirror. The real
    # root receives one combined write transaction only after runtime
    # authentication, the complete source manifest, and both overlays pass.
    with tempfile.TemporaryDirectory(prefix='nx302j-ufi-plan-') as temporary:
        planned = Path(temporary).resolve()
        (planned / 'etc/e5').mkdir(parents=True)
        (planned / 'etc/e5/device-profile').write_text('nx302j\n', encoding='ascii')
        _copy_ufi_runtime_config(planned, runtime_stage, runtime_config)
        runtime_report = runtime_stage['stage'](planned, token_hash=token_hash)
        _copy_hotspot_inputs(root, planned, hotspot_stage)
        hotspot_report = hotspot_stage['stage'](planned)
        ufi_report = ufi_stage['stage'](planned)
        combined = _collect_staged_files(
            planned,
            (runtime_report, hotspot_report, ufi_report),
        )

    changed = list(runtime_stage['_write_outputs'](root, combined))
    for relative in hotspot_stage['cleanup_legacy_luci'](root):
        if relative not in changed:
            changed.append(relative)
    for relative, target in UFI_RUNTIME_RC_LINKS:
        if _ensure_link(root, relative, target, replace=False):
            changed.append(relative)
    changed = tuple(changed)
    hotspot_stage['_validate_upstream_luci'](root)
    runtime_files = set(runtime_report['files'])
    hotspot_files = set(hotspot_report['files'])
    ufi_files = set(ufi_report['files'])
    runtime = {
        'root': str(root),
        'files': tuple(runtime_report['files']),
        'changed': tuple(path for path in changed if path in runtime_files),
    }
    hotspot = {
        'root': str(root),
        'files': tuple(hotspot_report['files']),
        'changed': tuple(path for path in changed if path in hotspot_files),
    }
    ufi = {
        'root': str(root),
        'files': tuple(ufi_report['files']),
        'changed': tuple(path for path in changed if path in ufi_files),
    }
    return {
        'status': 'integrated',
        'runtime': runtime,
        'hotspot': hotspot,
        'legacy': tuple(legacy_changed),
        'files': ufi['files'],
        'changed': ufi['changed'],
        'transaction_changed': tuple(legacy_changed) + tuple(changed),
    }


def stage_ufi_runtime(root):
    """Require the upstream Python UFI runtime plus NX board overlays."""
    root = Path(root).resolve()
    marker = root / 'etc/e5/device-profile'
    if marker.is_symlink() or not marker.is_file():
        raise ValueError('UFI-TOOLS profile marker is unavailable')
    if marker.read_text(encoding='utf-8').strip() != 'nx302j':
        raise ValueError('UFI-TOOLS profile belongs to another board')
    report = _stage_ufi_overlay(root)
    if report.get('status') != 'integrated':
        raise ValueError(
            'UFI-TOOLS Python runtime is not authenticated: '
            + str(report.get('reason') or report.get('status'))
        )
    return report


def stage_release_align(root):
    """Install the shared OTA runtime and guarded screen update entry."""
    root = Path(root).resolve()
    epoch = None
    release_file = root / 'etc/e5/release.json'
    if release_file.is_file() and not release_file.is_symlink():
        try:
            current = json.loads(release_file.read_text(encoding='utf-8'))
        except (OSError, UnicodeError, ValueError):
            current = None
        if isinstance(current, dict):
            value = current.get('build_epoch')
            if type(value) is int and value > 0:
                epoch = value
    implementation = runpy.run_path(str(HERE / 'release-align' / 'stage.py'))
    return implementation['stage'](root, epoch=epoch)


def stage_upstream_release_helpers(root):
    """Align the stock sysupgrade guard and upstream container helpers."""
    root = Path(root).resolve()
    changed = []
    guard_source = TOP / 'openwrt/overlay/usr/libexec/e5-sysupgrade'
    if guard_source.is_file() and not guard_source.is_symlink():
        guard = guard_source.read_bytes().replace(b'\r\n', b'\n')
        stock = root / 'sbin/sysupgrade'
        preserved = root / 'sbin/sysupgrade.openwrt'
        stock_available = preserved.is_file() and not preserved.is_symlink()
        if stock.is_file() and not stock.is_symlink():
            current = stock.read_bytes().replace(b'\r\n', b'\n')
            if current != guard and not stock_available:
                if _write_planned_file(
                    root, 'sbin/sysupgrade.openwrt', current, 0o755
                ):
                    changed.append('sbin/sysupgrade.openwrt')
                stock_available = True
        for target, source in (
            ('usr/libexec/e5-sysupgrade', guard_source),
            ('usr/libexec/e5-container-setup',
             TOP / 'openwrt/overlay/usr/libexec/e5-container-setup'),
            ('usr/libexec/e5-dockerd',
             TOP / 'openwrt/overlay/usr/libexec/e5-dockerd'),
        ):
            if source.is_file() and not source.is_symlink():
                data = source.read_bytes().replace(b'\r\n', b'\n')
                if _write_planned_file(root, target, data, 0o755):
                    changed.append(target)
        if stock_available and _write_planned_file(
            root, 'sbin/sysupgrade', guard, 0o755
        ):
            changed.append('sbin/sysupgrade')
    return {
        'status': 'aligned',
        'files': [
            'usr/libexec/e5-sysupgrade',
            'usr/libexec/e5-container-setup',
            'usr/libexec/e5-dockerd',
            'sbin/sysupgrade',
            'sbin/sysupgrade.openwrt',
        ],
        'changed': tuple(changed),
    }


def stage_luci_screen(root):
    """Install the complete C13-managed LuCI screen controls."""
    installer = runpy.run_path(str(LUCI_SCREEN_STAGE))
    changed = installer['install'](Path(root))
    return {
        'status': 'integrated',
        'files': tuple(installer['MANAGED_FILES']),
        'changed': tuple(changed),
    }


def _load_component(path):
    return runpy.run_path(str(path))


def _load_stage_runtime():
    name = 'nx302j_stage_runtime_for_stage'
    spec = importlib.util.spec_from_file_location(name, STAGE_RUNTIME_PATH)
    if spec is None or spec.loader is None:
        raise ValueError('Cannot load stage runtime: ' + str(STAGE_RUNTIME_PATH))
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


def _load_charge_policy_builder():
    tools_dir = str(CHARGE_POLICY_BUILDER.parent)
    sys.path.insert(0, tools_dir)
    try:
        return _load_component(CHARGE_POLICY_BUILDER)
    finally:
        try:
            sys.path.remove(tools_dir)
        except ValueError:
            pass


def _safe_target(root, relative, *, output=False):
    root = Path(root).resolve()
    relative = Path(relative)
    if (
        relative.is_absolute()
        or not relative.parts
        or '..' in relative.parts
    ):
        raise ValueError('Unsafe offline-root path: ' + str(relative))
    current = root
    for part in relative.parts[:-1]:
        current = current / part
        if current.is_symlink():
            raise ValueError('Refusing symlink in offline-root path: '
                             + relative.as_posix())
        if current.exists() and not current.is_dir():
            raise ValueError('Offline-root parent is not a directory: '
                             + relative.as_posix())
    target = root.joinpath(*relative.parts)
    if output:
        if target.is_symlink():
            raise ValueError('Refusing symlink target: ' + relative.as_posix())
        if target.exists() and not target.is_file():
            raise ValueError('Output target is not a regular file: '
                             + relative.as_posix())
    return target


def _write_planned_file(root, relative, data, mode):
    root = Path(root).resolve()
    if isinstance(data, str):
        data = data.encode('utf-8')
    target = _safe_target(root, relative, output=True)
    target.parent.mkdir(parents=True, exist_ok=True)
    if target.is_file():
        current = target.read_bytes()
        mode_matches = (
            os.name == 'nt'
            or stat.S_IMODE(target.stat().st_mode) == mode
        )
        if current == data and mode_matches:
            return False
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + target.name + '.',
        suffix='.nx302j-plan.tmp',
        dir=str(target.parent),
    )
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, mode)
        try:
            os.replace(temporary, target)
        except OSError:
            if os.name != 'nt':
                raise
            target.write_bytes(data)
            os.unlink(temporary)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _relative_paths(root, values):
    resolved_root = Path(root).resolve()
    result = []
    for value in values:
        path = Path(value)
        if path.is_absolute():
            try:
                path = path.resolve().relative_to(resolved_root)
            except ValueError:
                path = Path(os.path.relpath(path.resolve(), resolved_root))
        result.append(path.as_posix())
    return tuple(result)


def _ensure_link(root, relative, target, *, replace=False):
    root = Path(root).resolve()
    path = _safe_target(root, relative, output=False)
    if os.path.lexists(path):
        if path.is_symlink():
            actual = os.readlink(path).replace('\\', '/')
            if actual == target:
                return False
            if target.startswith('/') and not actual.startswith('/'):
                # Windows test runners create absolute symlinks without the
                # leading slash on the host; on POSIX the link must be exact.
                if os.name == 'nt' and actual == target.lstrip('/'):
                    return False
            if not replace:
                raise ValueError(
                    'Unexpected service link: ' + relative + ' -> ' + actual
                )
            path.unlink()
        elif replace and path.is_file():
            path.unlink()
        else:
            raise ValueError('Service link occupied: ' + relative)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path, target_is_directory=False)
    return True


def _remove_planned_path(root, relative):
    root = Path(root).resolve()
    path = _safe_target(root, relative, output=False)
    if not os.path.lexists(path):
        return False
    if path.is_dir() and not path.is_symlink():
        raise ValueError('Refusing to remove directory: ' + relative)
    path.unlink()
    return True


def stage_busybox_applets(root):
    """Repair retired MU300 applet links and install the shared BusyBox applets."""
    root = Path(root).resolve()
    changed = []
    for directory in ('bin', 'sbin', 'usr/bin', 'usr/sbin'):
        parent = root / directory
        if not parent.is_dir():
            continue
        for path in sorted(parent.iterdir()):
            if not path.is_symlink():
                continue
            try:
                target = os.readlink(path).replace('\\', '/')
            except OSError:
                continue
            if target.startswith('/opt/mu300/') or '/opt/mu300/' in target:
                path.unlink()
                changed.append(path.relative_to(root).as_posix())
    for name in BUSYBOX_APPLETS:
        relative = 'usr/bin/' + name
        path = root / relative
        if path.is_symlink():
            target = os.readlink(path).replace('\\', '/')
            if target == '/opt/e5/bin/busybox':
                continue
            if target.startswith('/opt/mu300/') or '/opt/mu300/' in target:
                path.unlink()
            else:
                continue
        elif path.exists():
            continue
        if _ensure_link(root, relative, '/opt/e5/bin/busybox', replace=False):
            changed.append(relative)
    return tuple(sorted(set(changed)))


def cleanup_legacy_mu300_runtime(root):
    """Remove stale MU300 profile hooks from upgraded NX302J roots."""
    changed = []
    for relative in LEGACY_MU300_PROFILE_FILES:
        if _remove_planned_path(root, relative):
            changed.append(relative)
    return tuple(changed)


def cleanup_legacy_cpu_voltage(root):
    """Remove retired NX CPU voltage services and exact rc.d links."""
    root = Path(root).resolve()
    pending = []
    for relative in LEGACY_CPU_VOLTAGE_FILES:
        path = _safe_target(root, relative, output=False)
        if not os.path.lexists(path):
            continue
        if path.is_dir() and not path.is_symlink():
            raise ValueError(
                'Retired NX CPU voltage path is a directory: ' + relative
            )
        pending.append((relative, path))
    rc_dir = root / 'etc/rc.d'
    if os.path.lexists(rc_dir):
        if rc_dir.is_symlink() or not rc_dir.is_dir():
            raise ValueError('Unsafe rc.d directory: ' + str(rc_dir))
        with os.scandir(rc_dir) as entries:
            for entry in sorted(entries, key=lambda item: item.name):
                match = LEGACY_CPU_VOLTAGE_LINKS.fullmatch(entry.name)
                if match is None:
                    continue
                link = Path(entry.path)
                if not link.is_symlink():
                    raise ValueError(
                        'Retired NX CPU voltage link is occupied: '
                        'etc/rc.d/' + entry.name
                    )
                service = match.group(1)
                target = os.readlink(link).replace('\\', '/')
                if target not in (
                    '../init.d/' + service,
                    '/etc/init.d/' + service,
                ):
                    raise ValueError(
                        'Unexpected retired NX CPU voltage link target: '
                        'etc/rc.d/' + entry.name + ' -> ' + target
                    )
                pending.append(('etc/rc.d/' + entry.name, link))
    changed = []
    for relative, path in pending:
        path.unlink()
        changed.append(relative)
    return tuple(sorted(set(changed)))


def stage_cpu_voltage_guard(root):
    """Allow NX302J voltage offsets only with the verified dual-slot SML."""
    root = Path(root).resolve()
    relative = 'usr/libexec/unisoc-modem/cpu-control'
    path = _safe_target(root, relative, output=False)
    if not path.is_file() or path.is_symlink():
        raise ValueError('Missing upstream CPU control backend: ' + relative)
    data = path.read_bytes().replace(b'\r\n', b'\n')
    if CPU_VOLTAGE_GUARD_MARKER in data:
        return ()
    if data.count(CPU_VOLTAGE_GUARD_ANCHOR) != 1:
        raise ValueError('Unexpected upstream CPU voltage capability anchor')
    if CPU_VOLTAGE_GUARD_LEGACY in data:
        patched = data.replace(
            CPU_VOLTAGE_GUARD_LEGACY,
            CPU_VOLTAGE_GUARD_CODE,
            1,
        )
    else:
        if b'NX302J CPU voltage offsets are disabled' in data:
            raise ValueError('Partial legacy NX302J CPU voltage guard')
        patched = data.replace(
            CPU_VOLTAGE_GUARD_ANCHOR,
            CPU_VOLTAGE_GUARD_CODE + CPU_VOLTAGE_GUARD_ANCHOR,
            1,
        )
    compile(patched, relative, 'exec')
    if not _write_planned_file(root, relative, patched, 0o755):
        return ()
    return (relative,)


def cleanup_unsafe_upstream_defaults(root):
    """Remove only exact upstream defaults that conflict with NX302J ownership."""
    root = Path(root).resolve()
    changed = []
    for relative, expected in UNSAFE_UPSTREAM_DEFAULTS.items():
        path = _safe_target(root, relative, output=False)
        if not os.path.lexists(path):
            continue
        if path.is_symlink() or not path.is_file():
            continue
        data = path.read_bytes().replace(b'\r\n', b'\n')
        if hashlib.sha256(data).hexdigest() != expected:
            continue
        path.unlink()
        changed.append(relative)
    return tuple(sorted(changed))


def _file_state(path):
    path = Path(path)
    if not os.path.lexists(path):
        return None
    if path.is_symlink():
        return ('link', os.readlink(path))
    if path.is_file():
        return ('file', path.read_bytes())
    return ('dir',)


def stage_shared_nv_runtime(root):
    """Apply the shared E5 NV/boot handshake from pristine upstream inputs.

    devices/e5/stage.py:stage_nv() transforms the raw vendor script and service
    in place.  Reset both inputs from tracked e12e6b0 sources first so repeated
    staging is deterministic and never appends duplicate patch blocks.
    """
    root = Path(root).resolve()
    raw_inputs = (
        ('etc/init.d/e5-vendor',
         TOP / 'openwrt/overlay/etc/init.d/e5-vendor', 0o755),
        ('opt/e5/vendor-start.sh',
         TOP / 'rootfs/overlay/opt/e5/vendor-start.sh', 0o755),
    )
    report = {
        'etc/init.d/e5-vendor',
        'opt/e5/vendor-start.sh',
        'opt/e5/t551m-nv-prepare',
        'opt/e5/t551m-nv-verify',
        'opt/e5/t551m-nv-stop',
        'usr/lib/e5/block_storage.py',
        'usr/lib/e5/storage.sh',
    }
    before = {
        relative: _file_state(root / relative)
        for relative in report
    }
    for relative, source, mode in raw_inputs:
        if source.is_symlink() or not source.is_file():
            raise ValueError('Missing upstream E5 runtime source: ' + relative)
        _write_planned_file(
            root,
            relative,
            source.read_bytes().replace(b'\r\n', b'\n'),
            mode,
        )
    shared = runpy.run_path(str(HERE.parent / 'e5' / 'stage.py'))
    shared['stage_nv'](root)
    for relative in report:
        path = root / relative
        if path.is_file() and not path.is_symlink():
            data = path.read_bytes()
            normalized = data.replace(b'\r\n', b'\n').replace(b'\r', b'\n')
            if normalized != data:
                path.write_bytes(normalized)
                path.chmod(0o755 if relative.startswith(('etc/init.d/', 'opt/e5/t551m-')) else 0o644)
    return tuple(sorted(
        relative for relative in report
        if _file_state(root / relative) != before[relative]
    ))


def _stage_upstream_file(root, target, source_relative, mode, preserve_marker=None):
    source = TOP / source_relative
    if source.is_symlink() or not source.is_file():
        return False
    path = _safe_target(root, target, output=False)
    if (
        preserve_marker
        and path.is_file()
        and not path.is_symlink()
        and preserve_marker in path.read_bytes().replace(b'\r\n', b'\n')
    ):
        return False
    data = source.read_bytes().replace(b'\r\n', b'\n')
    return _write_planned_file(root, target, data, mode)


def _stage_upstream_logdw(root, changed):
    root = Path(root).resolve()
    target = root / 'opt/e5/bin/logdw'
    for source_relative in (
        'openwrt/src/logdw',
        'openwrt/out/logdw',
        'rootfs/overlay/opt/e5/bin/logdw',
    ):
        source = TOP / source_relative
        if source.is_file() and not source.is_symlink():
            if _write_planned_file(
                root, 'opt/e5/bin/logdw', source.read_bytes(), 0o755
            ):
                changed.append('opt/e5/bin/logdw')
            return
    if target.is_file() and not target.is_symlink():
        executable = (
            os.name == 'nt'
            or bool(stat.S_IMODE(target.stat().st_mode) & 0o111)
        )
        if executable:
            return
    fallback = TOP / 'rootfs/overlay/opt/e5/logdw.py'
    if not fallback.is_file() or fallback.is_symlink():
        return
    wrapper = (
        b'#!/bin/sh\n'
        b'# Compatibility launcher for the upstream E5 Python logdw sink.\n'
        b'exec /usr/bin/python3 /opt/e5/logdw.py "$@"\n'
    )
    if _write_planned_file(root, 'opt/e5/bin/logdw', wrapper, 0o755):
        changed.append('opt/e5/bin/logdw')


def _init_priorities(data):
    text = data.decode('utf-8', 'replace')
    start = re.search(r'^START=([0-9]+)\s*$', text, re.M)
    stop = re.search(r'^STOP=([0-9]+)\s*$', text, re.M)
    return (
        start.group(1) if start else None,
        stop.group(1) if stop else None,
    )


def _sync_upstream_service_links(root, service):
    root = Path(root).resolve()
    init_path = root / 'etc/init.d' / service
    if not init_path.is_file() or init_path.is_symlink():
        return []
    start, stop = _init_priorities(init_path.read_bytes())
    expected = {}
    if start is not None:
        expected['S' + start + service] = '../init.d/' + service
    if stop is not None:
        expected['K' + stop + service] = '../init.d/' + service

    rc_dir = root / 'etc/rc.d'
    if os.path.lexists(rc_dir):
        if rc_dir.is_symlink() or not rc_dir.is_dir():
            raise ValueError('Unsafe rc.d directory: ' + str(rc_dir))
    else:
        rc_dir.mkdir(parents=True, exist_ok=True)

    changed = []
    pattern = re.compile(r'^[SK][0-9]+' + re.escape(service) + r'$', re.ASCII)
    for entry in sorted(os.scandir(rc_dir), key=lambda item: item.name):
        if not pattern.fullmatch(entry.name) or entry.name in expected:
            continue
        path = Path(entry.path)
        if not path.is_symlink():
            raise ValueError(
                'Unexpected occupied upstream service link: '
                + 'etc/rc.d/' + entry.name
            )
        target = os.readlink(path).replace('\\', '/')
        if target not in ('../init.d/' + service, '/etc/init.d/' + service):
            raise ValueError(
                'Unexpected upstream service link: '
                + 'etc/rc.d/' + entry.name + ' -> ' + target
            )
        path.unlink()
        changed.append('etc/rc.d/' + entry.name)

    for name, target in sorted(expected.items()):
        relative = 'etc/rc.d/' + name
        path = rc_dir / name
        if os.path.lexists(path):
            if path.is_symlink() and os.readlink(path).replace('\\', '/') == target:
                continue
            raise ValueError('Unexpected upstream service link: ' + relative)
        os.symlink(target, path)
        changed.append(relative)
    return changed


def _migrate_uci_option(text, option, desired, replaceable):
    """Replace a known legacy value or insert the upstream default."""
    lines = text.splitlines(keepends=True)
    pattern = re.compile(
        r'^(\s*option\s+' + re.escape(option) +
        r'\s+)(?:\'([^\']*)\'|"([^"]*)"|([^\s#]+))(.*)$'
    )
    insert_at = None
    for index, line in enumerate(lines):
        body = line.rstrip('\r\n')
        ending = line[len(body):] or '\n'
        match = pattern.match(body)
        if match:
            value = next(
                value for value in match.groups()[1:4] if value is not None
            )
            if value in replaceable:
                lines[index] = (
                    match.group(1) + "'" + desired + "'" + match.group(5) + ending
                )
                return ''.join(lines)
            return text
        if insert_at is None and re.match(
            r'^\s*config\s+core\s+[\'"]main[\'"]\s*$', body
        ):
            insert_at = index + 1
    if insert_at is None:
        return text
    if insert_at == len(lines) and lines and not lines[-1].endswith(('\n', '\r')):
        lines[-1] += '\n'
    lines.insert(
        insert_at,
        '\toption ' + option + " '" + desired + "'\n",
    )
    return ''.join(lines)


def _stage_native_modem_defaults(root, changed):
    """Align ModemManager/LuCI consumers with upstream e12e6b0."""
    root = Path(root).resolve()
    config_path = root / 'etc/config/e5-sim'
    if not config_path.exists():
        source = TOP / 'openwrt/overlay/etc/config/e5-sim'
        if _write_planned_file(
            root,
            'etc/config/e5-sim',
            source.read_bytes().replace(b'\r\n', b'\n'),
            0o644,
        ):
            changed.append('etc/config/e5-sim')

    modem_path = root / 'etc/config/unisoc_modem'
    if modem_path.is_file() and not modem_path.is_symlink():
        text = modem_path.read_text(encoding='utf-8')
        updated = text
        updated = _migrate_uci_option(
            updated, 'at_backend', 'custom', {'auto', 'mu300'}
        )
        updated = _migrate_uci_option(
            updated, 'at_port', '/dev/stty_nr2', {'/dev/stty_nr1'}
        )
        updated = _migrate_uci_option(
            updated,
            'at_command',
            '/usr/libexec/unisoc-modem/t551m-at',
            {'/usr/libexec/unisoc-modem/nx-mm-at'},
        )
        updated = _migrate_uci_option(
            updated, 'replay_timeout', '90', {'0'}
        )
        if updated != text and _write_planned_file(
            root, 'etc/config/unisoc_modem',
            updated.encode('utf-8'), _mode_for(modem_path, 0o644),
        ):
            changed.append('etc/config/unisoc_modem')

    protocol = root / 'www/luci-static/resources/protocol/modemmanager.js'
    if protocol.is_file() and not protocol.is_symlink():
        text = protocol.read_text(encoding='utf-8')
        if "o.value('keep'" not in text:
            updated, count = re.subn(
                r"(o\.value\(\s*'custom'\s*,\s*'custom'\s*\);)",
                r"\1o.value('keep', _('Keep existing initial EPS bearer'));",
                text,
            )
            if count != 1:
                raise ValueError(
                    'Unexpected ModemManager LuCI initial-EPS option'
                )
            if _write_planned_file(
                root,
                'www/luci-static/resources/protocol/modemmanager.js',
                updated.encode('utf-8'),
                0o644,
            ):
                changed.append(
                    'www/luci-static/resources/protocol/modemmanager.js'
                )

    adapter = HERE / 'overlay/usr/libexec/unisoc-battery/adapter.uc'
    if _write_planned_file(
        root,
        'usr/libexec/unisoc-battery/adapter.uc',
        adapter.read_bytes().replace(b'\r\n', b'\n'),
        0o644,
    ):
        changed.append('usr/libexec/unisoc-battery/adapter.uc')


def stage_upstream_services(root):
    """Install the upstream E5 runtime units."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('Offline root is not a directory: ' + str(root))
    marker = root / 'etc/e5/device-profile'
    if marker.is_file():
        try:
            profile = marker.read_text(encoding='utf-8').strip()
        except (OSError, UnicodeDecodeError) as exc:
            raise ValueError('Cannot read NX302J device profile') from exc
        if profile != 'nx302j':
            raise ValueError('Upstream service profile belongs to another board')

    changed = []
    changed.extend(cleanup_legacy_mu300_runtime(root))
    changed.extend(cleanup_legacy_cpu_voltage(root))
    changed.extend(cleanup_unsafe_upstream_defaults(root))
    changed.extend(stage_busybox_applets(root))
    for target, (source, mode, preserve_marker) in UPSTREAM_E5_FILES.items():
        if _stage_upstream_file(
            root, target, source, mode, preserve_marker=preserve_marker
        ):
            changed.append(target)
    changed.extend(stage_cpu_voltage_guard(root))
    changed.extend(stage_shared_nv_runtime(root))
    # NX302J-specific runtime behavior stays in the board overlay only where
    # the shared upstream implementation cannot be used unchanged.
    for target, source in (
        ('usr/libexec/e5-sms-receive', HERE / 'overlay' / 'e5-sms-receive'),
        ('etc/init.d/e5-audio', HERE / 'overlay' / 'e5-audio'),
    ):
        if source.is_file():
            if _write_planned_file(root, target, source.read_bytes().replace(b'\r\n', b'\n'), 0o755):
                changed.append(target)

    _stage_upstream_logdw(root, changed)
    _stage_native_modem_defaults(root, changed)

    if (root / 'opt/e5/e5-at').is_file():
        if _ensure_link(
            root, 'usr/bin/e5-at', '/opt/e5/e5-at',
            replace=True,
        ):
            changed.append('usr/bin/e5-at')
    if (root / 'opt/e5/e5-next-boot').is_file():
        if _ensure_link(
            root, 'usr/bin/e5-next-boot', '/opt/e5/e5-next-boot',
            replace=True,
        ):
            changed.append('usr/bin/e5-next-boot')
    for service in UPSTREAM_E5_SERVICES:
        changed.extend(_sync_upstream_service_links(root, service))

    files = []
    for target in UPSTREAM_E5_FILES:
        path = root / target
        if path.is_file() and not path.is_symlink():
            files.append(target)
    for relative in (
        'opt/e5/bin/logdw',
        'usr/bin/e5-at',
        'usr/bin/e5-next-boot',
    ):
        path = root / relative
        if os.path.lexists(path):
            files.append(relative)
    return {
        'status': 'integrated',
        'root': str(root),
        'services': tuple(UPSTREAM_E5_SERVICES),
        'files': tuple(sorted(set(files))),
        'changed': tuple(sorted(set(changed))),
    }


def stage_screen_controls(root):
    """Apply NX302J brightness, idle and touch controls to LuCI screen."""
    generator = _load_component(SCREEN_CONTROLS_STAGE)
    changed = _relative_paths(root, generator['stage'](Path(root)))
    return {
        'status': 'integrated',
        'root': str(Path(root).resolve()),
        'files': (generator['FORM_PATH'],),
        'changed': changed,
    }


def stage_screen_recovery(root):
    """Install the bounded screen recovery runtime and init script."""
    root = Path(root).resolve()
    generator = _load_component(SCREEN_RECOVERY_STAGE)
    files = tuple(path.as_posix() for path in generator['MANAGED_FILES'])
    removals = []
    for relative, expected_target in LEGACY_GRAPHICS_AUTOSTARTS.items():
        parts = Path(relative).parts
        current = root
        for part in parts[:-1]:
            current = current / part
            if current.is_symlink():
                raise ValueError(
                    'Refusing symlink in legacy graphics autostart path: '
                    + relative
                )
            if current.exists() and not current.is_dir():
                raise ValueError(
                    'Legacy graphics autostart parent is not a directory: '
                    + relative
                )
        link = root.joinpath(*parts)
        if not os.path.lexists(link):
            continue
        if not link.is_symlink():
            raise ValueError(
                'Legacy graphics autostart is occupied: ' + relative
            )
        actual_target = os.readlink(link).replace('\\', '/')
        if actual_target != expected_target:
            raise ValueError(
                'Unexpected legacy graphics autostart target: '
                + relative + ' -> ' + actual_target
            )
        removals.append((relative, link, actual_target))

    for _relative, link, _target in removals:
        link.unlink()

    removed = tuple(relative for relative, _link, _target in removals)
    try:
        generated_changed = _relative_paths(
            root,
            generator['stage'](root),
        )
    except BaseException:
        for _relative, link, target in reversed(removals):
            if not os.path.lexists(link):
                link.parent.mkdir(parents=True, exist_ok=True)
                link.symlink_to(target)
        raise
    return {
        'status': 'integrated',
        'root': str(root),
        'files': files,
        'autostart': generator['AUTOSTART_LINK'].as_posix(),
        'removed_legacy': removed,
        'changed': removed + generated_changed,
    }


def stage_charge_rpc(root):
    """Stage the native e5-charge RPC and the shared NX302J policy."""
    builder = _load_charge_policy_builder()
    generator = _load_component(CHARGE_RPC_STAGE)
    outputs = generator['files'](builder['charge_policy']())
    root = Path(root).resolve()
    changed = []
    for relative, (data, mode) in outputs.items():
        if _write_planned_file(root, relative, data, mode):
            changed.append(Path(relative).as_posix())
    for name in ('S85e5-charge', 'K10e5-charge'):
        relative = 'etc/rc.d/' + name
        if _ensure_link(root, relative, '../init.d/e5-charge', replace=False):
            changed.append(relative)
    return {
        'status': 'integrated',
        'root': str(root),
        'files': tuple(Path(name).as_posix() for name in outputs),
        'changed': tuple(changed),
    }


def stage_charge_boot_gate(root):
    """Install the bounded charger boot gate and activate only a fresh config."""
    root = Path(root).resolve()
    if not root.is_dir():
        raise ValueError('Offline root is unavailable: ' + str(root))
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file() or marker.read_text().strip() != 'nx302j':
        raise ValueError('Charge boot gate profile belongs to another board')
    config = root / 'etc/config/e5-charge'
    if config.is_symlink():
        raise ValueError('e5-charge UCI file is a symlink')
    with tempfile.TemporaryDirectory(prefix='nx302j-charge-gate-') as temporary:
        builder = _load_component(CHARGE_BOOT_GATE_BUILDER)
        report = builder['build'](Path(temporary) / 'candidate')
        candidate = Path(report['candidate'])
        manifest = json.loads(
            (candidate / 'manifest.json').read_text(encoding='utf-8')
        )
        changed = []
        installed = []
        for item in manifest['files']:
            relative = Path(item['path'])
            target_rel = relative.as_posix()
            installed.append(target_rel)
            if item['type'] == 'file':
                data = (candidate / 'root' / relative).read_bytes()
                mode = int(item['mode'], 8)
                if _write_planned_file(root, target_rel, data, mode):
                    changed.append(target_rel)
            elif item['type'] == 'symlink':
                if _ensure_link(root, target_rel, item['target']):
                    changed.append(target_rel)
            else:
                raise ValueError('Unsupported charge gate file type: ' + target_rel)
    uci_activated = False
    if config.is_file():
        library = _load_component(CHARGE_BOOT_GATE_LIBRARY)
        text = config.read_text(encoding='utf-8')
        options = library['parse_uci_main'](text)
        library['validate_baseline_options'](options)
        if 'nx_gate' not in options:
            rendered = library['render_uci_activation'](text, '1')
            if _write_planned_file(
                root, 'etc/config/e5-charge', rendered.encode('utf-8'), 0o644
            ):
                changed.append('etc/config/e5-charge')
            uci_activated = True
    upstream_gate_link = root / 'etc/rc.d/S14e5-charge-mode'
    if os.path.lexists(upstream_gate_link):
        if (not upstream_gate_link.is_symlink()
                or os.readlink(upstream_gate_link)
                != '../init.d/e5-charge-mode'):
            raise ValueError(
                'Unexpected upstream charge boot gate link: '
                + str(upstream_gate_link)
            )
        upstream_gate_link.unlink()
        changed.append('etc/rc.d/S14e5-charge-mode')
    return {
        'status': 'integrated',
        'root': str(root),
        'files': tuple(installed),
        'changed': tuple(changed),
        'uci_activated': uci_activated,
    }


def stage_nv_compat(root):
    """Install the read-only NX302J e5-nv RPC replacement."""
    component = _load_component(NV_COMPAT_STAGE)
    raw_report = component['stage'](Path(root))
    report = dict(raw_report)
    report['status'] = 'integrated'
    report['root'] = str(Path(root).resolve())
    report['files'] = tuple(raw_report['files'])
    report['changed'] = _relative_paths(root, raw_report['changed'])
    return report


def _copy_mirror_tree(source, planned):
    source = Path(source).resolve()
    planned = Path(planned).resolve()
    redirects = {}

    def copy_directory(current_source, current_planned):
        current_planned.mkdir(parents=True, exist_ok=True)
        with os.scandir(current_source) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
        for entry in entries:
            source_path = Path(entry.path)
            target_path = current_planned / entry.name
            if entry.is_symlink():
                original_target = os.readlink(source_path)
                is_directory = False
                if os.path.isabs(original_target):
                    target_posix = original_target.replace('\\', '/')
                    if re.match(r'^[A-Za-z]:', target_posix):
                        raise ValueError(
                            'Unsupported absolute symlink: '
                            + source_path.relative_to(source).as_posix()
                        )
                    logical = posixpath.normpath(target_posix.lstrip('/'))
                    if logical == '.':
                        logical = ''
                    if (
                        logical == '..'
                        or logical.startswith('../')
                        or logical.startswith('/')
                    ):
                        raise ValueError(
                            'Symlink escapes offline root: '
                            + source_path.relative_to(source).as_posix()
                        )
                    relative_link = source_path.relative_to(source).as_posix()
                    start = posixpath.dirname(relative_link) or '.'
                    linked = posixpath.relpath(logical or '.', start=start)
                    intended = source.joinpath(*logical.split('/')) if logical else source
                    is_directory = intended.is_dir()
                    os.symlink(
                        linked,
                        target_path,
                        target_is_directory=is_directory,
                    )
                    redirects[relative_link] = (original_target, linked)
                else:
                    target_posix = original_target.replace('\\', '/')
                    if re.match(r'^[A-Za-z]:', target_posix):
                        raise ValueError(
                            'Unsupported absolute symlink: '
                            + source_path.relative_to(source).as_posix()
                        )
                    relative_link = source_path.relative_to(source).as_posix()
                    resolved = posixpath.normpath(
                        posixpath.join(posixpath.dirname(relative_link), target_posix)
                    )
                    if (
                        resolved == '..'
                        or resolved.startswith('../')
                        or resolved.startswith('/')
                    ):
                        raise ValueError(
                            'Symlink escapes offline root: ' + relative_link
                        )
                    is_directory = source_path.is_dir()
                    os.symlink(
                        original_target,
                        target_path,
                        target_is_directory=is_directory,
                    )
            elif entry.is_dir(follow_symlinks=False):
                copy_directory(source_path, target_path)
            elif entry.is_file(follow_symlinks=False):
                shutil.copy2(source_path, target_path)
            else:
                raise ValueError(
                    'Unsupported filesystem entry in offline root: '
                    + source_path.relative_to(source).as_posix()
                )

    copy_directory(source, planned)
    return redirects


def _snapshot_tree(root, redirects=None):
    root = Path(root).resolve()
    redirects = redirects or {}
    snapshot = {}

    def walk(current, relative):
        with os.scandir(current) as iterator:
            entries = sorted(iterator, key=lambda item: item.name)
        for entry in entries:
            path = Path(entry.path)
            item = (
                entry.name
                if not relative
                else relative + '/' + entry.name
            )
            if entry.is_symlink():
                target = os.readlink(path)
                if item in redirects and target == redirects[item][1]:
                    target = redirects[item][0]
                snapshot[item] = ('link', target)
            elif entry.is_dir(follow_symlinks=False):
                snapshot[item] = ('dir',)
                walk(path, item)
            elif entry.is_file(follow_symlinks=False):
                mode = (
                    stat.S_IMODE(os.lstat(path).st_mode)
                    if os.name != 'nt'
                    else None
                )
                snapshot[item] = ('file', path.read_bytes(), mode)
            else:
                raise ValueError(
                    'Unsupported filesystem entry in offline root: ' + item
                )

    walk(root, '')
    return snapshot


def _diff_snapshots(before, after):
    remove_entries = []
    remove_dirs = []
    create_dirs = []
    writes = []
    create_links = []
    changed = set()
    for relative in sorted(set(before) | set(after)):
        old = before.get(relative)
        new = after.get(relative)
        if old == new:
            continue
        if old is None:
            changed.add(relative)
            if new[0] == 'dir':
                create_dirs.append(relative)
            elif new[0] == 'file':
                writes.append((relative, new[1], new[2]))
            elif new[0] == 'link':
                create_links.append((relative, new[1]))
            continue
        if new is None:
            changed.add(relative)
            if old[0] == 'dir':
                remove_dirs.append(relative)
            else:
                remove_entries.append(relative)
            continue
        if old[0] == 'file' and new[0] == 'file':
            changed.add(relative)
            writes.append((relative, new[1], new[2]))
            continue
        if old[0] == 'dir' and new[0] == 'dir':
            continue
        changed.add(relative)
        if old[0] == 'dir':
            remove_dirs.append(relative)
        else:
            remove_entries.append(relative)
        if new[0] == 'dir':
            create_dirs.append(relative)
        elif new[0] == 'file':
            writes.append((relative, new[1], new[2]))
        elif new[0] == 'link':
            create_links.append((relative, new[1]))
    return {
        'remove_entries': tuple(remove_entries),
        'remove_dirs': tuple(
            sorted(
                remove_dirs,
                key=lambda item: (item.count('/'), item),
                reverse=True,
            )
        ),
        'create_dirs': tuple(
            sorted(
                create_dirs,
                key=lambda item: (item.count('/'), item),
            )
        ),
        'writes': tuple(writes),
        'create_links': tuple(create_links),
        'changed': changed,
    }


def _commit_planned_tree(real_root, planned_root, redirects, plan):
    runtime = _load_stage_runtime()
    transaction = runtime._Transaction()
    try:
        for relative in plan['remove_entries']:
            transaction.remove_file(real_root.joinpath(*relative.split('/')))
        for relative in plan['remove_dirs']:
            transaction.remove_dir(real_root.joinpath(*relative.split('/')))
        for relative in plan['create_dirs']:
            transaction.ensure_dir(real_root.joinpath(*relative.split('/')))
        for relative, data, mode in plan['writes']:
            transaction.write_file(
                real_root.joinpath(*relative.split('/')),
                data,
                0o644 if mode is None else mode,
            )
        for relative, target in plan['create_links']:
            planned_link = planned_root.joinpath(*relative.split('/'))
            transaction.symlink(
                real_root.joinpath(*relative.split('/')),
                target,
                planned_link.is_dir(),
            )
        committed = _snapshot_tree(real_root)
        desired = _snapshot_tree(planned_root, redirects)
        if committed != desired:
            raise ValueError('Committed staging tree differs from planned tree')
    except BaseException:
        transaction.rollback()
        raise
    transaction.undo.clear()


def _replace_planned_prefix(value, planned, real):
    planned_text = str(planned)
    real_text = str(real)
    if value == planned_text:
        return real_text
    for separator in (os.sep, '/'):
        prefix = planned_text + separator
        if value.startswith(prefix):
            return real_text + value[len(planned_text):]
    return value


def _rewrite_report_paths(value, planned, real):
    if isinstance(value, dict):
        return {
            key: _rewrite_report_paths(item, planned, real)
            for key, item in value.items()
        }
    if isinstance(value, list):
        return [_rewrite_report_paths(item, planned, real) for item in value]
    if isinstance(value, tuple):
        return tuple(_rewrite_report_paths(item, planned, real) for item in value)
    if isinstance(value, str):
        return _replace_planned_prefix(value, planned, real)
    return value


def _filter_report_changes(value, actual_changed):
    if isinstance(value, dict):
        result = {}
        for key, item in value.items():
            if (
                key in ('changed', 'transaction_changed')
                and isinstance(item, (list, tuple, set))
                and all(isinstance(entry, str) for entry in item)
            ):
                filtered = [entry for entry in item if entry in actual_changed]
                if isinstance(item, tuple):
                    filtered = tuple(filtered)
                elif isinstance(item, set):
                    filtered = set(filtered)
                result[key] = filtered
            else:
                result[key] = _filter_report_changes(item, actual_changed)
        return result
    if isinstance(value, list):
        return [_filter_report_changes(item, actual_changed) for item in value]
    if isinstance(value, tuple):
        return tuple(
            _filter_report_changes(item, actual_changed)
            for item in value
        )
    return value



def stage(root, *, profile='nx302j', audio=False, bluetooth=None, panfrost=False):
    if profile != 'nx302j':
        raise ValueError('Expected nx302j profile')
    root = Path(root)
    if not root.is_dir():
        raise ValueError('Offline root is not a directory: ' + str(root))
    real_root = root.resolve()
    with tempfile.TemporaryDirectory(prefix='nx302j-stage-plan-') as temporary:
        planned_root = Path(temporary).resolve() / 'root'
        redirects = _copy_mirror_tree(real_root, planned_root)

        marker = planned_root / 'etc/e5/device-profile'
        if marker.exists() and marker.read_text().strip() != profile:
            raise ValueError('Refusing to convert an existing device profile')
        marker.parent.mkdir(parents=True, exist_ok=True)
        marker.write_text(profile + '\n')
        for script in ('wifi-common.py', 'battery-guard.py'):
            runpy.run_path(str(HERE.parent / script))['stage'](planned_root)
        # modem-recovery builds a host helper with WSL on Windows.  The NX
        # image already carries the same passive CP recovery service in the
        # shared root; do not invoke a host compiler during offline staging.
        if os.name != 'nt':
            runpy.run_path(str(HERE.parent / 'modem-recovery.py'))['stage'](planned_root)
        shared = runpy.run_path(str(HERE.parent / 'e5' / 'stage.py'))
        copy, link = shared['copy'], shared['link']
        for name in ('etc/init.d/e5-board-identity', 'etc/uci-defaults/97-e5-hostname'):
            copy(planned_root, TOP / 'openwrt/overlay' / name, name)
        link(planned_root, 'S11e5-board-identity', 'e5-board-identity')
        for path in (TOP / 'rootfs/overlay/opt/e5').iterdir():
            if path.name == 'e5-next-boot':
                continue
            if path.is_file():
                copy(planned_root, path, 'opt/e5/' + path.name)
        # Shared UI staging expects an E5-compatible base tree.  NX supplies
        # that base with its board-owned startup service and applies the
        # shared UI with the generic m8 profile to remove donor band defaults.
        vendor = planned_root / 'etc/init.d/e5-vendor'
        if not vendor.is_file() or b'START=09' not in vendor.read_bytes():
            vendor.parent.mkdir(parents=True, exist_ok=True)
            vendor.write_text('#!/bin/sh /etc/rc.common\nSTART=09\nSTOP=10\n')
            vendor.chmod(0o755)
        if os.name == 'nt':
            # Host-side offline staging: install the same shared UI source
            # files directly without invoking WSL/ARM64 compilation.  Linux
            # builders still execute the complete t551m/ui.py path below.
            common = runpy.run_path(str(HERE.parent / 'common' / 'infoscreen' / 'stage.py'))
            for name, content in common['sources']().items():
                dest = planned_root / 'usr/share/e5-infoscreen' / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(content.replace('\r\n', '\n').encode())
                dest.chmod(0o644)
            for source, name in (
                ('base/session', 'usr/libexec/e5-infoscreen/session'),
                ('base/update', 'usr/libexec/e5-infoscreen/update'),
                ('base/update-job', 'usr/libexec/e5-infoscreen/update-job'),
                ('base/service', 'etc/init.d/e5-infoscreen'),
                ('base/plugin', 'usr/libexec/e5-infoscreen/plugin'),
                ('sim-service', 'etc/init.d/t551m-sim-status'),
                ('details-radio.py', 'usr/libexec/t551m-screen-details'),
                ('power-service', 'etc/init.d/t551m-screen-power'),
                ('output-power.uc', 'usr/libexec/e5-infoscreen/output-power'),
                ('wallpaper-rpc.py', 'usr/libexec/rpcd/t551m-screen'),
            ):
                dest = planned_root / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes((HERE.parent / 'common' / 'infoscreen' / source).read_bytes().replace(b'\r\n', b'\n'))
                dest.chmod(0o755)
            (planned_root / 'etc/e5-infoscreen').mkdir(parents=True, exist_ok=True)
            (planned_root / 'usr/share/e5-infoscreen/www/plugins').mkdir(parents=True, exist_ok=True)
            (planned_root / 'usr/share/e5-infoscreen/builtin/phone').mkdir(parents=True, exist_ok=True)
            for source in (HERE.parent / 'common' / 'infoscreen' / 'phone').iterdir():
                if source.is_file():
                    dest = planned_root / 'usr/share/e5-infoscreen/builtin/phone' / source.name
                    dest.write_bytes(source.read_bytes().replace(b'\r\n', b'\n'))
                    dest.chmod(0o644)
            phone_link = planned_root / 'usr/share/e5-infoscreen/www/plugins/phone'
            if not phone_link.exists() and not phone_link.is_symlink():
                phone_link.symlink_to('../../builtin/phone', target_is_directory=True)
            for name in ('t551m-screen-power', 'e5-screen-output', 't551m-sim-status', 'e5-voice-native'):
                target = planned_root / 'usr/libexec' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'\x7fELF\x02\x01' + b'\x00' * 58)
                target.chmod(0o755)
            (planned_root / 'usr/share/e5/voice-routes.json').parent.mkdir(parents=True, exist_ok=True)
            (planned_root / 'usr/share/e5/voice-routes.json').write_bytes(b'{}\n')
            for name in ('snd-soc-sprd-platform.ko', 'snd-soc-sprd-dmaengine-pcm.ko'):
                target = planned_root / 'lib/modules/6.18.54-nx302j-lts3/audio' / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b'')
        else:
            runpy.run_path(str(HERE.parent / 't551m' / 'ui.py'))['stage'](
                planned_root, profile='nx302j')
        copy(planned_root, HERE.parent / 'm8' / 'bluetooth-address.py',
             'usr/libexec/m8-bluetooth-address')
        keys = planned_root / 'etc/bluetooth/keys'
        keys.mkdir(parents=True, exist_ok=True)
        keys.chmod(0o700)
        bt_config = planned_root / 'etc/bluetooth/main.conf'
        if bt_config.is_file():
            bt_config.write_text(bt_config.read_text().replace('Name = E5\n', 'Name = OpenWrt\n'))
        bt = planned_root / 'etc/init.d/e5-bt'
        if bt.is_file():
            text = bt.read_text()
            if '/usr/libexec/m8-bluetooth-address' not in text:
                anchor = '\t[ -e /dev/ttyBT0 ] || return 0'
                if text.count(anchor) != 1:
                    raise ValueError('Unexpected Bluetooth startup')
                bt.write_text(text.replace(anchor, anchor + '\n\t/usr/libexec/m8-bluetooth-address || return 1'))
        for name, target in (
            ('charge-mode.py', 'usr/libexec/e5-charge-mode'),
            ('charge-screen.py', 'usr/libexec/e5-charge-screen'),
            ('charge-art.zip', 'usr/share/e5-charge/art.zip'),
            ('charge-mode-service', 'etc/init.d/e5-charge-mode'),
            ('usb-service', 'etc/init.d/t551m-usb'),
            ('usb-host-storage.modules', 'etc/modules.d/usb-host-storage'),
            ('usb-host-network.modules', 'etc/modules.d/usb-host-network'),
        ):
            copy(planned_root, TOP / 'devices/t551m' / name, target,
                 0o644 if name.endswith(('.zip', '.modules')) else 0o755)
        link(planned_root, 'S25t551m-usb', 't551m-usb')
        (planned_root / 'usr/share/e5-infoscreen/ADAPTATION').write_text(profile + '-mobile-v1\n')
        config = planned_root / 'etc/config/unisoc_modem'
        if config.is_file():
            text = config.read_text()
            if 'option lte_supported_bands ' in text:
                config.write_text(''.join(line for line in text.splitlines(keepends=True)
                                          if 'option lte_supported_bands ' not in line))
        stage_identity(planned_root)
        upstream_services = stage_upstream_services(planned_root)
        stage_modem_node_perms(planned_root)
        stage_battery_history(planned_root)
        stage_screen(planned_root)
        luci_screen = stage_luci_screen(planned_root)
        screen_controls = stage_screen_controls(planned_root)
        screen_recovery = stage_screen_recovery(planned_root)
        stage_touch(planned_root)
        pwm_gate = stage_pwm_gate(planned_root)
        _write_planned_file(
            planned_root,
            'etc/e5/storage-kind',
            'ufs\n',
            0o644,
        )
        runpy.run_path(str(UFS_STAGE))['stage'](planned_root)
        aurora = stage_aurora(planned_root)
        boot_compat = stage_boot_compat(planned_root)
        boot_ready = stage_boot_ready(planned_root)
        nv_compat = stage_nv_compat(planned_root)
        charge_rpc = stage_charge_rpc(planned_root)
        charge_boot_gate = stage_charge_boot_gate(planned_root)
        ufi_overlay = _stage_ufi_overlay(planned_root)
        screen_power = stage_screen_power_paths(planned_root)
        release_align = stage_release_align(planned_root)
        release_helpers = stage_upstream_release_helpers(planned_root)
        if audio:
            runpy.run_path(str(HERE / 'audio-stage.py'))['stage_audio'](
                planned_root
            )
        if bluetooth:
            runpy.run_path(str(HERE / 'bluetooth-stage.py'))['stage_bt'](
                planned_root,
                *bluetooth,
            )
        if panfrost:
            runpy.run_path(str(HERE / 'gpu-lts.py'))['stage_gpu'](planned_root)

        before = _snapshot_tree(real_root)
        after = _snapshot_tree(planned_root, redirects)
        plan = _diff_snapshots(before, after)
        _commit_planned_tree(real_root, planned_root, redirects, plan)

    report = {
        'profile': profile,
        'root': str(real_root),
        'upstream_services': upstream_services,
        'aurora': aurora,
        'boot_compat': boot_compat,
        'boot_ready': boot_ready,
        'screen_controls': screen_controls,
        'screen_recovery': screen_recovery,
        'pwm_gate': pwm_gate,
        'nv_compat': nv_compat,
        'charge_rpc': charge_rpc,
        'charge_boot_gate': charge_boot_gate,
        'screen_power': screen_power,
        'luci_screen': luci_screen,
        'ufi_overlay': ufi_overlay,
        'release_align': release_align,
        'release_helpers': release_helpers,
    }
    report = _rewrite_report_paths(report, planned_root, real_root)
    return _filter_report_changes(report, plan['changed'])


def stage_prepared_root(root):
    """Board hook used by the shared clean-root preparation pipeline."""
    return stage(root, panfrost=True)


def post_prepare(root):
    """Reapply NX302J's stabilized OTA runtime after shared OTA staging."""
    return stage_release_align(root)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--with-panfrost', action='store_true', help='Use the gated LTS Mesa session')
    parser.add_argument('--with-audio', action='store_true', help='Use the four NX302J XML files in lib/firmware')
    parser.add_argument('--with-bluetooth', nargs=3, type=Path, metavar=('PSKEY_INI','RF_INI','BTMAC_TXT'),
                        help='Use only the matching pair and address from this NX302J')
    args = parser.parse_args()
    report = stage(
        args.root,
        audio=args.with_audio,
        bluetooth=args.with_bluetooth,
        panfrost=args.with_panfrost,
    )
    print(json.dumps(report, ensure_ascii=False, indent=2))
