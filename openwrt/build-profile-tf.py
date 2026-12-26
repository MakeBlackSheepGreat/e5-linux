#!/usr/bin/env python3
"""Assemble a clean TF installer from tested package binaries and matching kernels.

Linux/WSL, root required. Inputs are explicit; no connected device is accessed.
The clean base must be firmware/credential-free. This is incremental assembly,
not a full OpenWrt SDK rebuild. Each output records source and input hashes.
"""
import argparse
import gzip
import hashlib
import importlib.util
import json
import os
import re
from pathlib import Path
import runpy
import shlex
import shutil
import stat
import subprocess
import tarfile
import time
import zipfile

TOP = Path(__file__).resolve().parents[1]
MODELS = {'e5': ['E5'], 't551m': ['T551M'], 'm8': ['VIPME M8'], 't512n': ['T512N'], 'yuanhang41s': ['ZTE 7546N'], 'k1': ['angelcare K1'], 'lym10k': ['LYM-10K'], 'changxing60': ['ZTE 7552N'], 'y60': ['CP23NV3'], 'nx302j': ['NX302J']}


def digest(path):
    h = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def run(*args, **kwargs):
    subprocess.run([str(x) for x in args], check=True, **kwargs)


def run_apk_retry(apk, root, *args):
    """Retry transient OpenWrt CDN EOFs without restarting the staging tree."""
    for attempt in range(1, 4):
        result = subprocess.run(host_apk_command(apk, root, *args))
        if result.returncode == 0:
            return
        if attempt == 3:
            raise subprocess.CalledProcessError(result.returncode, result.args)
        print(
            f'Retrying apk {args[0]} (attempt {attempt + 1}/3)',
            flush=True,
        )
        time.sleep(3)


def profile_boot_cmdline(profile, stage=None):
    if profile == 'nx302j':
        if stage is None:
            stage = runpy.run_path(str(TOP / 'devices/nx302j/stage.py'))
        return stage['BOOT_CMDLINE']
    if profile in ('t512n', 'lym10k'):
        return 'e5.lkpad=0000000000'
    return ''


def expected_boot_cmdline(profile, stage=None):
    cmdline = profile_boot_cmdline(profile, stage)
    return ' '.join(part for part in (cmdline, 'e5.part_v=2') if part)


def installed_packages(root):
    return set(re.findall(
        r'^P:(.+)$', (root / 'lib/apk/db/installed').read_text(), re.M))


def host_apk_command(apk, root, *args):
    command = [
        str(apk), '--root', str(root), '--arch', 'aarch64_generic',
        '--allow-untrusted', '--no-progress',
    ]
    if not args or args[0] != 'update':
        command.append('--no-scripts')
    command.extend(args)
    return command


def write_host_wrappers(work, root, apk, qemu):
    hostbin = work / 'hostbin'
    hostbin.mkdir()
    ucode = hostbin / 'ucode'
    ucode.write_text(
        '#!/bin/sh\n'
        'unset LD_PRELOAD\n'
        f'exec {shlex.quote(str(qemu))} -L {shlex.quote(str(root))} '
        f'{shlex.quote(str(root / "usr/bin/ucode"))} "$@"\n'
    )
    ucode.chmod(0o755)
    apk_wrapper = hostbin / 'apk'
    apk_wrapper.write_text(
        '#!/bin/sh\n'
        f'exec {shlex.quote(str(apk))} "$@"\n'
    )
    apk_wrapper.chmod(0o755)
    return hostbin


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--profile', choices=MODELS, required=True)
    for name in ('base', 'defaults', 'kernel', 'stock-boot', 'misc-head', 'busybox', 'work', 'output', 'block-apk'):
        p.add_argument('--' + name, type=Path, required=True)
    p.add_argument('--apk-image', default='mu300-openwrt-base:25.12.5')
    p.add_argument('--wifi-apks', type=Path, default=TOP / 'work/wifi-sae')
    p.add_argument('--iwinfo-apks', type=Path, default=TOP / 'work/iwinfo-ap-scan')
    p.add_argument('--lpac-apks', type=Path, required=True)
    p.add_argument('--release-version', help='Optional explicit private release version')
    p.add_argument('--cc', default='aarch64-linux-gnu-gcc')
    p.add_argument('--host-apk', type=Path,
                   help='x86_64 apk tool for hosts without reliable arm64 user emulation')
    p.add_argument('--qemu-aarch64', type=Path,
                   default=Path('/usr/bin/qemu-aarch64-static'))
    p.add_argument('--device-files', type=Path,
                   help='NX302J-only sanitized device firmware and Android vendor subset')
    p.add_argument('--fonts', type=Path, default=TOP / 'work/openwrt/fonts',
                   help='Noto Sans CJK font directory for NX302J standalone builds')
    a = p.parse_args()
    runpy.run_path(str(TOP / 'openwrt/bundle/flash.py'))['validate_installer_busybox'](a.busybox)
    wifi_build = runpy.run_path(str(TOP / 'openwrt/wifi-sae-state.py'))['inspect'](a.wifi_apks)
    iwinfo_build = runpy.run_path(str(TOP / 'openwrt/iwinfo-ap-scan-state.py'))['inspect'](a.iwinfo_apks)
    runpy.run_path(str(TOP / 'openwrt/lpac-state.py'))['inspect'](a.lpac_apks)
    wifi_args = ' '.join('/wifi-sae/' + n for n in sorted(wifi_build['apks']))
    iwinfo_args = ' '.join('/iwinfo-ap-scan/' + n for n in sorted(iwinfo_build['apks']))
    if os.geteuid() != 0 or a.work.exists():
        p.error('Run as root with a new work directory')
    expected_id = runpy.run_path(str(TOP / 'tools/ci-release.py'))['block_build_id']()
    if Path(str(a.block_apk) + '.build-id').read_text().strip() != expected_id:
        raise ValueError('block-mount is not built from the current probe guard')
    if Path(str(a.block_apk) + '.sha256').read_text().split()[0] != digest(a.block_apk):
        raise ValueError('block-mount APK checksum mismatch')
    # A sanitized prebuilt base may carry an older daemon. Refresh it from
    # the source-verified APKs so a userspace fix cannot disappear in a repack.
    modem_state = runpy.run_path(str(TOP / 'tools/openwrt-package-state.py'))
    modem_build = modem_state['inspect']('25.12.5')
    if json.loads(modem_state['STATE'].read_text()) != modem_build:
        raise ValueError('ModemManager APKs are stale; rebuild them before packaging')
    modem_names = sorted(modem_build['apks'])
    if len(modem_names) != 2 or not all(re.fullmatch(r'modemmanager(?:-rpcd)?-1\.24\.0-r\d+\.apk', n) for n in modem_names):
        raise ValueError('Unexpected ModemManager package set')
    modem_args = ' '.join('/modem/' + n for n in modem_names)
    modem_daemon = next(n for n in modem_names if n.startswith('modemmanager-1'))
    a.work.mkdir(parents=True)
    root = a.work / 'root'
    release = runpy.run_path(str(TOP / 'upstream/check-container-support.py'))['check'](a.kernel)
    kernel_tags = ('-yuanhang41s-', '-yh41s-') if a.profile == 'yuanhang41s' else (f'-{a.profile}-',)
    if not any(tag in release for tag in kernel_tags):
        raise ValueError('Wrong kernel profile: ' + release)
    if b'e5.openwrt=' in (a.kernel / 'Image').read_bytes():
        raise ValueError('Trial kernel forces userdata boot; rebuild without e5.openwrt= for TF')
    prepare = runpy.run_path(str(TOP / 'devices/m8/prepare-root.py'))['prepare']
    prepare(a.base, root, a.defaults, profile=a.profile)
    if a.profile == 'nx302j':
        font_dir = root / 'usr/share/fonts/e5-noto'
        font_dir.mkdir(parents=True, exist_ok=True)
        for name in ('NotoSansCJK-Regular.ttc', 'NotoSansCJK-Bold.ttc'):
            source = a.fonts / name
            if source.is_symlink() or not source.is_file():
                raise ValueError('NX302J build requires Noto CJK font: ' + str(source))
            target = font_dir / name
            shutil.copyfile(source, target)
            target.chmod(0o644)
    nx_profile_stage = None
    nx_device_report = None
    nx_lts_report = None
    nx_ufi_report = None
    if a.profile == 'nx302j':
        nx_profile_stage = runpy.run_path(
            str(TOP / 'devices/nx302j/stage.py'))
        if a.device_files is not None:
            nx_device_report = nx_profile_stage['stage_device_files'](
                root, a.device_files)
        else:
            for relative in nx_profile_stage['DEVICE_OVERLAY_REQUIRED']:
                path = root / relative
                if path.is_symlink() or not path.is_file() or not path.stat().st_size:
                    raise ValueError(
                        'NX302J build requires --device-files or staged device file: '
                        + relative)
    for name in ('S22e5-modemd', 'K09e5-modemd'):
        link = root / 'etc/rc.d' / name
        if not link.is_symlink() or os.readlink(link) != '../init.d/e5-modemd' or not link.is_file():
            raise ValueError('CP assert recovery service is not enabled: ' + name)
    for name in ('S23e5-modem-log', 'K08e5-modem-log'):
        link = root / 'etc/rc.d' / name
        if not link.is_symlink() or os.readlink(link) != '../init.d/e5-modem-log' or not link.is_file():
            raise ValueError('CP log drain service is not enabled: ' + name)
    helpers = {}
    for n, target in (('logdw', 'opt/e5/bin/logdw'), ('e5-vibrate', 'usr/bin/e5-vibrate'),
                      ('e5-ctl-raw', 'opt/e5/e5-ctl-raw'), ('e5-modemd', 'usr/sbin/e5-modemd'),
                      ('e5-sim-probe', 'usr/libexec/e5-sim-probe')):
        src = TOP / ('openwrt/src/' + n + '.c')
        run(a.cc, '-static', '-Os', '-s', '-Wall', '-o', root / target, src)
        helpers[target] = {'source_sha256': digest(src), 'binary_sha256': digest(root / target)}
    if a.profile == 'nx302j':
        src = TOP / 'devices/nx302j/nx-touch-class.c'
        target = 'usr/lib/libnx-touch-class.so'
        # The shim targets OpenWrt's musl userspace.  Keep it self-contained
        # with no DT_NEEDED libc so the glibc-cross compiler emits a portable
        # AArch64 ELF; symbols resolve from the already-loaded musl process.
        run(a.cc, '-shared', '-fPIC', '-Os', '-s', '-fno-stack-protector',
            '-U_FORTIFY_SOURCE', '-D_FORTIFY_SOURCE=0', '-nostdlib',
            '-o', root / target, src)
        helpers[target] = {
            'source_sha256': digest(src),
            'binary_sha256': digest(root / target),
        }
    target = 'usr/libexec/unisoc-modem/sml-voltage-check'
    helpers[target] = {'source_sha256': digest(TOP/'devices/common/sml-voltage-check.c'),
                       'binary_sha256': digest(root/target)}
    # Keep the pristine upstream first-boot hooks present in the clean base.
    # The common stager refreshes their repository-owned replacements.
    for kind in ('storage', 'network'):
        target = root / ('etc/modules.d/55-usb-host-' + kind)
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes((TOP / f'devices/t551m/usb-host-{kind}.modules').read_bytes().replace(b'\r\n', b'\n'))
        # Avoid loading the same list twice under old aliases.
        for old in (f'etc/modules.d/usb-host-{kind}', f'etc/modules.d/56-usb-host-{kind}'):
            (root / old).unlink(missing_ok=True)
    # apk handles the package database/dependencies; never copy just /sbin/block.
    if a.host_apk:
        if not a.host_apk.is_file() or not a.qemu_aarch64.is_file():
            p.error('--host-apk and --qemu-aarch64 must point to executable files')
        apk = a.host_apk.resolve()
        qemu = a.qemu_aarch64.resolve()
        hostbin = write_host_wrappers(a.work, root, apk, qemu)
        env = dict(os.environ,
                   PATH=str(hostbin) + os.pathsep + os.environ.get('PATH', ''))
        local_apks = [
            a.block_apk,
            *(TOP / 'out/openwrt' / n for n in modem_names),
            *(a.wifi_apks / n for n in sorted(wifi_build['apks'])),
            *(a.iwinfo_apks / n for n in sorted(iwinfo_build['apks'])),
        ]
        run(*host_apk_command(
            apk, root, '--no-network', 'add', '--force-reinstall',
            *local_apks))
        verify = a.work / 'modem-verify'
        verify.mkdir()
        run(apk, '--allow-untrusted', '--destination', verify, 'extract',
            TOP / 'out/openwrt' / modem_daemon)
        if ((root / 'usr/sbin/ModemManager').read_bytes() !=
                (verify / 'usr/sbin/ModemManager').read_bytes()):
            raise ValueError('installed ModemManager differs from verified APK')
        for script in ('disable-channel-analysis', 'limit-wifi-widths'):
            run(hostbin / 'ucode', root / 'usr/libexec/unisoc-modem' / script,
                root, env=env)
        required = {
            'dnsmasq-full', 'ttyd', 'luci-app-ttyd',
            'luci-i18n-ttyd-zh-cn', 'luci-i18n-ttyd-tr', 'iw-full',
            'python3-openssl', 'ca-bundle', 'rpcd-mod-ucode', 'ucode-mod-fs',
            'ucode-mod-ubus', 'ucode-mod-uci', 'ucode-mod-uloop',
            'ucode-mod-rtnl', 'ucode-mod-nl80211', 'ucode-mod-socket',
            'alsa-lib', 'alsa-ucm-conf', 'alsa-utils',
            'pulseaudio-daemon-avahi', 'pulseaudio-tools',
        }
        missing = sorted(required - installed_packages(root))
        if missing:
            run_apk_retry(apk, root, 'update')
            run_apk_retry(apk, root, 'add', *missing)
        run('sh', TOP / 'openwrt/upgrade-uhttpd.sh', root, env=env)
        run('sh', root / 'usr/libexec/e5-ttyd-bind', root, env=env)
        for name in ('S99ttyd', 'K50ttyd'):
            link = root / 'etc/rc.d' / name
            link.parent.mkdir(parents=True, exist_ok=True)
            if link.is_symlink() or link.exists():
                link.unlink()
            link.symlink_to('../init.d/ttyd')
        run(hostbin / 'ucode',
            root / 'usr/libexec/unisoc-modem/disable-stock-upgrade',
            root, env=env)
    else:
        run('docker', 'run', '--rm', '--platform', 'linux/arm64',
            '-v', f'{root}:/target', '-v', f'{a.block_apk.resolve()}:/input/block.apk:ro',
            '-v', f'{TOP / "out/openwrt"}:/modem:ro',
            '-v', f'{a.wifi_apks.resolve()}:/wifi-sae:ro',
            '-v', f'{a.iwinfo_apks.resolve()}:/iwinfo-ap-scan:ro',
            '-v', f'{TOP / "openwrt/upgrade-uhttpd.sh"}:/upgrade-uhttpd.sh:ro',
            '--entrypoint', '/bin/sh', a.apk_image, '-ec',
            # Match the existing MU300 builder: transient index/download failures
            # retry in this staging tree, without restarting every model's package.
            'apk_retry() { attempt=1; while ! apk "$@"; do '
            '[ "$attempt" -lt 3 ] || return 1; attempt=$((attempt + 1)); '
            'echo "Retrying apk download (attempt $attempt/3)" >&2; sleep 3; done; }; '
            'apk --root /target --no-scripts --no-network add --allow-untrusted /input/block.apk ' + modem_args + ' ' + wifi_args + ' ' + iwinfo_args + ' && '
            'mkdir /tmp/modem-verify && apk extract --allow-untrusted --destination /tmp/modem-verify /modem/' + modem_daemon + ' && '
            'cmp /target/usr/sbin/ModemManager /tmp/modem-verify/usr/sbin/ModemManager && '
            'ucode /target/usr/libexec/unisoc-modem/disable-channel-analysis /target && '
            'ucode /target/usr/libexec/unisoc-modem/limit-wifi-widths /target && '
            # Incremental builds must also add newly mandatory packages to old bases.
            'apk_retry --root /target update >/dev/null && '
            'sh /upgrade-uhttpd.sh /target && '
            'apk_retry --root /target --no-scripts add dnsmasq-full ttyd luci-app-ttyd luci-i18n-ttyd-zh-cn luci-i18n-ttyd-tr iw-full '
            'python3-openssl ca-bundle rpcd-mod-ucode ucode-mod-fs ucode-mod-ubus ucode-mod-uci ucode-mod-uloop ucode-mod-rtnl ucode-mod-nl80211 ucode-mod-socket '
            'alsa-lib alsa-ucm-conf alsa-utils pulseaudio-daemon-avahi pulseaudio-tools && '
            'sh /target/usr/libexec/e5-ttyd-bind /target && '
            'ln -sf ../init.d/ttyd /target/etc/rc.d/S99ttyd && '
            'ln -sf ../init.d/ttyd /target/etc/rc.d/K50ttyd && '
            'ucode /target/usr/libexec/unisoc-modem/disable-stock-upgrade /target')
    runpy.run_path(str(TOP / 'devices/t551m/network-startup.py'))['patch_root'](root, a.profile)
    if a.host_apk:
        runpy.run_path(str(TOP / 'openwrt/stage-lpac.py'))['install'](
            root, a.lpac_apks, host_apk=a.host_apk, qemu_aarch64=a.qemu_aarch64)
    else:
        runpy.run_path(str(TOP / 'openwrt/stage-lpac.py'))['install'](root, a.lpac_apks, a.apk_image)
    runpy.run_path(str(TOP / 'tools/stage-flow-offload.py'))['stage'](root)
    runpy.run_path(str(TOP / 'tools/stage-ntp.py'))['stage'](root)
    runpy.run_path(str(TOP / 'tools/stage-package-manager.py'))['stage'](root)
    # The SMS forward signs DingTalk webhooks with the openssl CLI and sends SMTP
    # through msmtp; the clean base carries the backend files without the packages.
    # (downloads.openwrt.org interrupts mid-index often enough that the same
    #  retry loop mu300-linux's builder uses belongs here too)
    if a.host_apk:
        missing = sorted({'openssl-util', 'msmtp'} - installed_packages(root))
        if missing:
            run_apk_retry(a.host_apk, root, 'update')
            run_apk_retry(a.host_apk, root, 'add', *missing)
    else:
        run('docker', 'run', '--rm', '--platform', 'linux/arm64',
            '-v', f'{root}:/target', '--entrypoint', '/bin/sh', a.apk_image, '-ec',
            'ok=; for n in 1 2 3; do apk --root /target --no-scripts add openssl-util msmtp && '
            '{ ok=1; break; }; echo "apk download interrupted (attempt $n), retrying" >&2; sleep 3; done; '
            '[ -n "$ok" ]')
    # Distribution APK dependencies can unpack stock-kernel modules. The
    # firmware uses the registered model kernel (including NF_CT_NETLINK).
    module_root = root / 'lib/modules'
    if module_root.is_symlink() or not module_root.resolve().is_relative_to(root.resolve()):
        raise ValueError('Kernel module staging escaped the prepared root')
    module_root.mkdir(parents=True, exist_ok=True)
    for directory in module_root.iterdir():
        if directory.name != release:
            if directory.is_symlink() or not directory.is_dir():
                raise ValueError('Unexpected kernel module path: ' + str(directory))
            shutil.rmtree(directory)
    runpy.run_path(str(TOP / 'upstream/stage-root-modules.py'))['stage'](a.kernel, root)
    if a.profile == 'nx302j':
        nx_lts_report = nx_profile_stage['stage_lts_runtime'](root, a.kernel)
        nx_ufi_report = nx_profile_stage['stage_ufi_runtime'](root)
    packages = (root/'lib/apk/db/installed').read_text()
    if not re.search(r'^P:dnsmasq-full$', packages, re.M) or re.search(r'^P:dnsmasq$', packages, re.M):
        raise ValueError('Expected dnsmasq-full without a second reduced provider')
    forward = {}
    for pkg in ('openssl-util', 'msmtp'):
        match = re.search(rf'^P:{pkg}$\n^V:(\S+)$', (root / 'lib/apk/db/installed').read_text(), re.M)
        if not match:
            raise ValueError(f'the TF image has no {pkg}: the SMS forward needs it')
        forward[pkg] = match.group(1)
    (root / 'etc/e5/block-mount.build-id').write_bytes(Path(str(a.block_apk) + '.build-id').read_bytes())
    (root / 'etc/e5/wifi-sae.build-id').write_text(wifi_build['build_id'] + '\n')
    (root / 'etc/e5/iwinfo-ap-scan.build-id').write_text(iwinfo_build['build_id'] + '\n')
    if not (root/'usr/lib/libiwinfo.so.20230701').is_file():
        raise ValueError('AP scan library missing from rootfs')
    (root / 'etc/e5/wifi-sae.source-info').write_bytes((a.wifi_apks / 'source-info').read_bytes())
    # Do not execute target init scripts on the build host.
    fstab = (root / 'etc/init.d/fstab').read_text()
    for action, prefix in (('START', 'S'), ('STOP', 'K')):
        match = re.search(r'^' + action + r'=(\d+)$', fstab, re.M)
        if match:
            path = root / 'etc/rc.d' / (prefix + match[1].zfill(2) + 'fstab')
            if not path.is_symlink():
                path.symlink_to('../init.d/fstab')
    # Avoid host umasks/CRLF or stale Python bytecode in target scripts.
    for directory, dirs, files in os.walk(root, followlinks=False):
        for name in files:
            path = Path(directory) / name
            if path.is_symlink():
                os.lchown(path, 0, 0)
                continue
            data = path.read_bytes()
            if data.startswith(b'#!'):
                path.write_bytes(data.replace(b'\r\n', b'\n'))
                path.chmod(0o755)
            os.chown(path, 0, 0)
        for name in dirs:
            os.lchown(Path(directory) / name, 0, 0)
    # apk may create a temporary cache, which has no place in the image.
    for child in (root / 'tmp').iterdir():
        if child.is_dir() and not child.is_symlink():
            shutil.rmtree(child)
        else:
            child.unlink()
    epoch = int(time.time())
    rev = subprocess.check_output(['git', '-c', 'safe.directory=' + str(TOP), '-C', str(TOP), 'rev-parse', 'HEAD'], text=True).strip()
    release_info = runpy.run_path(str(TOP / 'tools/release-identity.py'))['identify'](
        TOP, a.profile, release, epoch=epoch, version=a.release_version)
    name = release_info['package_name']
    package = a.work / name
    files = package / 'files'
    files.mkdir(parents=True)
    shutil.copyfile(a.busybox, files / 'busybox')
    (files / 'busybox').chmod(0o755)
    shutil.copyfile(a.kernel / 'config', files / 'kernel.config')
    shutil.copyfile(a.kernel / 'modules.in-tree', files / 'modules.in-tree')
    init = a.work / 'init'
    init.write_bytes((TOP / 'boot/init').read_bytes().replace(b'\r\n', b'\n'))
    boot_order = a.kernel/'module-order.txt'
    ufs_args = []
    if a.profile in ('changxing60', 'nx302j'):
        helper = root/'usr/libexec/e5-ufs-id'
        shutil.copyfile(helper, files/'e5-ufs-id')
        ufs_args = ['--ufs-helper', helper]
    profile_stage = nx_profile_stage
    if a.profile in ('changxing60', 'nx302j'):
        if profile_stage is None:
            profile_stage = runpy.run_path(
                str(TOP/'devices'/a.profile/'stage.py'))
        ordered = profile_stage['early_module_order'](a.kernel,release)
        boot_order = a.work/'release-module-order.txt'
        boot_order.write_text('\n'.join(ordered)+'\n')
    boot_cmdline = profile_boot_cmdline(a.profile, profile_stage)
    run('python3', TOP / 'boot/build-boot-image.py', '--stock-boot', a.stock_boot,
        '--misc-head', a.misc_head, '--kernel', a.kernel / 'Image.lk',
        '--modules', a.kernel / 'modules', '--module-order', boot_order,
        '--busybox', a.busybox, *ufs_args, '--init', init, '--cmdline',
        boot_cmdline, '--out', files / 'boot.img')
    boot = json.loads((files / 'boot.json').read_text())
    expected_command = expected_boot_cmdline(a.profile, profile_stage)
    assert boot['overlay_files'] == 0 and boot['cmdline'] == expected_command
    (files / 'boot.misc-slot-b-trial.bin').rename(files / 'boot-misc-slot-b.bin')
    sources = {}
    # Includes uncommitted source fixes, so HEAD alone cannot misidentify a build.
    names = subprocess.check_output(['git', '-c', 'safe.directory=' + str(TOP), '-C', str(TOP),
                                     'ls-files', '--cached', '--others', '--exclude-standard', '-z']).decode().split('\0')
    for n in sorted(set(names)):
        if n.startswith(('boot/', 'devices/', 'magisk/', 'openwrt/', 'rootfs/overlay/', 'tools/', 'upstream/')) and (TOP / n).is_file():
            sources[n] = digest(TOP / n)
    (files / 'RELEASE.json').write_text(json.dumps(release_info, indent=2) + '\n')
    (root / 'etc/e5/release.json').write_text(json.dumps(release_info, indent=2) + '\n')
    info = {'private_version': release_info['private_version'], 'source_fingerprint': release_info['source_fingerprint'],
            'name': name, 'profile': a.profile, 'source_commit': rev,
            'build_epoch': epoch, 'kernel_release': release, 'openwrt': '25.12.5',
            'build_type': 'incremental assembly; tested package binaries, current sources, rebuilt initramfs',
            'docker_preinstalled': False, 'root_image_bytes': 2147483648,
            'boot_sha256': boot['sha256'], 'block_mount_sha256': digest(a.block_apk),
            'wifi_sae_packages': wifi_build,
            'forward_packages': forward,
            'hardware_validation': 'TF installer and final image not flashed; offline checks only',
            'kernel_manifest': json.loads((a.kernel / 'container-support.json').read_text()),
            'compiled_helpers': helpers,
            'modemmanager_sha256': digest(root / 'usr/sbin/ModemManager'),
            'modemmanager_packages': modem_build['apks'],
            'nx_device_files': nx_device_report,
            'nx_lts_runtime': nx_lts_report,
            'nx_ufi_runtime': nx_ufi_report,
            'sources': sources}
    for dest in (root / 'etc/e5/build.json', files / 'BUILD.json'):
        dest.write_text(json.dumps(info, ensure_ascii=False, indent=2) + '\n')
    (root / 'etc/e5/image-version').write_text(release_info['image_version'] + '\n')
    (root / 'etc/e5/build-time').write_text(str(epoch) + '\n')
    feature = root / 'etc/e5/feature-port.json'
    if feature.exists():
        data = json.loads(feature.read_text())
        data.update(status='tf-package', hardware_validation=info['hardware_validation'])
        feature.write_text(json.dumps(data, indent=2) + '\n')
    audit(root, a.profile, release)
    image = a.work / 'openwrt.ext4'
    # resize2fs preserves this inode density when growing onto the full TF.
    run('mke2fs', '-q', '-t', 'ext4', '-i', '8192', '-L', 'e5-openwrt', '-m', '1', '-d', root, image, '2048M')
    run('e2fsck', '-fn', image)
    with (files / 'openwrt.ext4.gz').open('wb') as out:
        run('gzip', '-1', '-c', image, stdout=out)
    runpy.run_path(str(TOP / 'openwrt/prepare-ext4-tools.py'))['build'](root, files / 'ext4-tools.tar')
    runpy.run_path(str(TOP / 'openwrt/prepare-ext4-tools.py'))['build_lock'](root, files / 'ext4-tools.tar', files / 'install-lock-tools.tar')
    runpy.run_path(str(TOP / 'openwrt/bundle/install-entrypoints.py'))['assemble'](package)
    extras = package / 'extras'; extras.mkdir()
    shutil.copy2(TOP / 'openwrt/bundle/【没刷op的别用，百分百变砖】op系统切换器.js', extras / 'openwrt-system-switch-plugin.js')
    for n in ('device-install-image.sh', 'device-flash-boot.sh', 'device-install-part.sh', 'device-stage-part-update.sh'):
        shutil.copy2(TOP / 'openwrt' / n, files / n)
    (files / 'part-write.sh').write_bytes((TOP / 'openwrt/bundle/part-write.sh').read_bytes().replace(b'\r\n', b'\n'))
    (files / 'nv-persistence.py').write_bytes((TOP / 'openwrt/luci-app-t551m/root/usr/lib/e5/nv_persistence.py').read_bytes().replace(b'\r\n', b'\n'))
    for src in ('openwrt/bundle/collect-device-files.sh', 'openwrt/overlay/usr/libexec/e5-gpt', 'tools/android-bootchain.sh', 'boot/storage.sh'):
        target = files / Path(src).name
        target.write_bytes((TOP / src).read_bytes().replace(b'\r\n', b'\n'))
        target.chmod(0o755)
    tools = package / 'scripts/tools'
    tools.mkdir(parents=True, exist_ok=True)
    for n in ('e5-telnet.py', 'e5-update.py', 'sprd-bt-config.py'):
        shutil.copy2(TOP / 'tools' / n, tools / n)
    shutil.copytree(TOP / 'tools/vbc-profile', tools / 'vbc-profile', ignore=shutil.ignore_patterns('__pycache__'))
    shutil.copy2(TOP / 'LICENSE', package / 'docs/LICENSE')
    (files / 'device-profile.json').write_text(json.dumps({'profile': a.profile, 'android_models': MODELS[a.profile]}) + '\n')
    (files / 'VERSION').write_text(name + ' (' + release + ')\n')
    run(a.cc, '-static', '-Os', '-s', '-Wall', '-Wextra', '-Werror',
        '-o', files / 'e5-bootctl', TOP / 'magisk/e5-linux-switch/bootctl.c')
    checks = runpy.run_path(str(TOP / 'openwrt/bundle/finalize-package.py'))['finalize'](
        package, a.profile, files / 'e5-bootctl')
    spec = importlib.util.spec_from_file_location('packaged_flash', package / 'OpenWrt-Installer.py')
    flash = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(flash)
    flash.check_package()
    assert flash.gz_usize(str(files / 'openwrt.ext4.gz')) == 2147483648
    a.output.mkdir(parents=True, exist_ok=True)
    archive = a.work / (name + '.zip')
    runpy.run_path(str(TOP / 'openwrt/bundle/finalize-package.py'))['write_zip'](package, archive)
    with zipfile.ZipFile(archive) as z:
        assert z.testzip() is None
        for n, want in checks.items():
            with z.open(n) as stream:
                h = hashlib.sha256()
                while chunk := stream.read(1024 * 1024):
                    h.update(chunk)
            assert h.hexdigest() == want, n
    target = a.output / archive.name
    shutil.copyfile(archive, target)
    assert digest(target) == digest(archive)
    (a.output / (archive.name + '.sha256')).write_text(digest(target) + '  ' + target.name + '\n')
    shutil.copyfile(files / 'BUILD.json', a.output / (name + '.json'))
    print('RELEASE:', target, target.stat().st_size, flush=True)


def audit(root, profile, release):
    menus = [json.loads(p.read_text()) for p in (root/'usr/share/luci/menu.d').glob('*.json')]
    assert any('admin/vpn' in menu for menu in menus), 'Missing LuCI parent for later VPN plugin installs'
    runpy.run_path(str(TOP/'openwrt/stage-lpac.py'))['audit'](root)
    for name in ('usr/sbin/unisoc-ra-renew','etc/init.d/unisoc-ra-renew'):
        assert (root/name).read_bytes() == (TOP/'openwrt/overlay'/name).read_bytes().replace(b'\r\n',b'\n'), name
        assert os.access(root/name, os.X_OK), name
    for name in ('S98unisoc-ra-renew','K10unisoc-ra-renew'):
        assert os.readlink(root/'etc/rc.d'/name) == '../init.d/unisoc-ra-renew'
    assert (root / 'etc/e5/device-profile').read_text().strip() == profile
    assert json.loads((root / 'usr/share/unisoc-battery-history/profile.json').read_text())['family'] == 'e5'
    for name in ('usr/share/ucode/mu300/battery-history.uc',
                 'www/luci-static/resources/view/mu300/battery.js'):
        assert (root / name).is_file(), name
    for name in ('etc/init.d/unisoc-battery-history', 'usr/libexec/unisoc-modem/battery-history'):
        assert os.access(root / name, os.X_OK), name
    assert (root / 'etc/rc.d/S96unisoc-battery-history').is_symlink()
    assert (root / 'etc/rc.d/K12unisoc-battery-history').is_symlink()
    assert not (root / 'etc/e5/battery').exists(), 'Device battery history must not ship in releases'
    assert [p.name for p in (root / 'lib/modules').iterdir()] == [release]
    for directory in ('etc/dropbear', 'etc/ssh', 'root', 'tmp'):
        assert not any((root / directory).iterdir()), directory
    android = root / 'opt/e5/android'
    if profile == 'nx302j':
        for name in ('vendor/bin/modem_control', 'vendor/bin/cp_diskserver',
                     'vendor/bin/refnotify', 'dev/__properties__/property_info'):
            path = android / name
            assert path.is_file() and path.stat().st_size, name
        assert not (android / 'proc').exists() and not (android / 'sys').exists()
        for name in ('NotoSansCJK-Regular.ttc', 'NotoSansCJK-Bold.ttc'):
            path = root / 'usr/share/fonts/e5-noto' / name
            assert path.is_file() and path.stat().st_size > 10_000_000, name
        session = root / 'usr/libexec/e5-infoscreen/session'
        upstream_session = root / 'usr/libexec/e5-infoscreen/session.upstream'
        assert session.is_file() and upstream_session.is_file(), 'NX302J GPU launcher'
        assert b'NX302J_GPU_LTS_LAUNCHER_V1' in session.read_bytes(), 'NX302J GPU launcher'
        assert (root / 'usr/lib/libEGL.so.1').is_file(), 'system libEGL is required'
        assert list((root / 'usr/lib').glob('libgallium-*.so')), 'system libgallium is required'
    else:
        assert not any(android.iterdir()), 'opt/e5/android'
    for name in ('etc/e5/install.conf', 'etc/e5/sd-root', 'etc/e5/contacts.json', 'etc/e5-sms',
                 'etc/unisoc-modem', 'etc/uhttpd.key', 'etc/uhttpd.crt', 'usr/bin/dockerd',
                 'usr/bin/docker', 'usr/bin/containerd', 'usr/bin/runc',
                 'usr/bin/xray', 'usr/bin/sing-box', 'usr/sbin/openvpn', 'usr/bin/tailscaled'):
        assert not (root / name).exists(), name
    firmware = root / 'lib/firmware'
    if profile == 'nx302j':
        allowed_firmware = {
            'audio_structure', 'aw87xxx_acf.bin', 'bt_configure_pskey.ini',
            'bt_configure_pskey_aa.ini', 'bt_configure_rf.ini',
            'bt_configure_rf_aa.ini', 'codec.xml', 'cvs', 'dsp_vbc',
            'fm_board_config.ini', 'gnssmodem.bin', 'l_agdsp_b.img',
            'nx302j-audio_config.xml', 'nx302j-audio_pga.xml',
            'nx302j-audio_route.xml', 'nx302j-media-max',
            'ovt_6_56_default_firmware_huaying.img', 'regulatory.db',
            'regulatory.db.p7s', 'rtl_nic', 'sprd', 'wcnmodem.bin',
            'wifi_board_config.ini', 'wifi_board_config_aa.ini',
        }
        assert all(p.name in allowed_firmware for p in firmware.iterdir())
        for name in ('bt_configure_pskey.ini', 'bt_configure_rf.ini',
                     'sprd/marlin3lite_pskey.bin', 'sprd/marlin3lite_rf.bin',
                     'wcnmodem.bin', 'wifi_board_config.ini'):
            path = firmware / name
            assert path.is_file() and path.stat().st_size, name
    else:
        assert all(p.name in ('regulatory.db', 'regulatory.db.p7s', 'rtl_nic')
                   for p in firmware.iterdir())
    assert (root / 'etc/shadow').read_text().startswith('root::')
    assert (root / 'etc/machine-id').read_text() == ''
    # Sanitized incremental bases can still carry the reduced iw package.
    # That binary omits Supported Ciphers, so capability filtering stays inert.
    packages = (root / 'lib/apk/db/installed').read_text()
    assert re.search(r'^P:iw-full$', packages, re.M), 'Full iw capabilities are required'
    for package in ('rpcd-mod-ucode', 'ucode-mod-fs', 'ucode-mod-ubus',
                    'ucode-mod-uci', 'ucode-mod-uloop', 'ucode-mod-rtnl',
                    'ucode-mod-nl80211', 'ucode-mod-socket'):
        assert re.search(r'^P:' + re.escape(package) + r'$', packages, re.M), package
    for name in ('sbin/block', 'lib/libblkid-tiny.so', 'etc/init.d/fstab',
                 'lib/netifd/hostapd-unisoc.sh', 'usr/share/ucode/wifi/unisoc-sae.uc',
                 'etc/e5/wifi-sae.build-id',
                 'etc/e5/iwinfo-ap-scan.build-id', 'usr/lib/libiwinfo.so.20230701',
                 'usr/sbin/ModemManager', 'usr/libexec/e5-infoscreen/session',
                 'usr/bin/openssl', 'usr/bin/msmtp', 'usr/bin/python3',
                 'opt/e5/t551m-at', 'opt/e5/t551m-atd', 'usr/libexec/e5-mm-state',
                 'usr/libexec/e5-background', 'usr/libexec/e5-background-cpus',
                 'usr/libexec/e5-charge-core.uc', 'usr/libexec/e5-usb-watch.uc',
                 'usr/libexec/unisoc-modem/device-usb', 'usr/libexec/unisoc-modem/usb-link.uc',
                 'usr/share/ucode/e5/dash.uc', 'usr/share/rpcd/ucode/e5status.uc'):
        assert (root / name).stat().st_size, name
    modem = (root / 'etc/config/unisoc_modem').read_text()
    # The selector is shared by every model. Keep the board's default
    # separate from an explicit 134/152 user override.
    assert re.search(r"^\s*option\s+auto_work_mode\s+['\"]?(default|134|152)['\"]?\s*$", modem, re.M)
    expected_mode = '152'
    assert re.search(r"^\s*option\s+auto_work_mode_default\s+['\"]?" + expected_mode + r"['\"]?\s*$", modem, re.M)
    if profile == 'm8':
        assert (root / 'etc/e5/receiver-volume-ceiling').read_text().strip() == '5'
    if profile == 'nx302j':
        for name in (
            'etc/modules.d/00-nx302j-bt',
            'etc/modules.d/50-nx302j-wlan',
            'etc/modules.d/10-nx302j-runtime',
            'etc/init.d/e5-bt',
            'etc/init.d/e5-sipc-wwan',
            'lib/udev/rules.d/78-mm-e5-sipc.rules',
            'etc/init.d/ufi-tools',
            'usr/bin/ufi-tools',
            'usr/libexec/nx302j/ufi-tools-launch.py',
            'usr/libexec/nx302j/ufi-hotspot.uc',
            'usr/libexec/nx302j/ufi-device.uc',
            'usr/lib/ufi-tools/ufitools/app.py',
            'usr/lib/ufi-tools/ufitools/api/ui_compat.py',
            'usr/lib/ufi-tools/ufitools/api/nx_ufi.py',
            'usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py',
        ):
            assert (root / name).stat().st_size, name
        assert os.access(root / 'etc/init.d/ufi-tools', os.X_OK)
        assert os.access(root / 'usr/bin/ufi-tools', os.X_OK)
        assert stat.S_IMODE((root / 'etc/ufi-tools').stat().st_mode) == 0o700
        config_path = root / 'etc/ufi-tools/config.json'
        assert stat.S_IMODE(config_path.stat().st_mode) == 0o600
        config = json.loads(config_path.read_text(encoding='utf-8'))
        token = str(config.get('login_token', '')).lower()
        assert config.get('login_token_enabled') is True
        assert re.fullmatch(r'[0-9a-f]{64}', token)
        assert config.get('kano_weak_token') is not True
        assert token != (
            '8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6f2ab448a918'
        )
        for forbidden in (
            'etc/config/ufi_tools',
            'etc/uci-defaults/95-ufi-tools',
            'etc/rc.d/S92ufi-tools',
            'usr/bin/ufi-vroot',
            'usr/libexec/ufi-tools',
            'usr/share/ucode/ufi_tools',
            'usr/share/ufi-tools/www/cgi-bin',
        ):
            assert not (root / forbidden).exists(), forbidden
        for name, target in (
            ('S23e5-sipc-wwan', '../init.d/e5-sipc-wwan'),
            ('S61e5-bt', '../init.d/e5-bt'),
            ('S96e5-apn-auto', '../init.d/e5-apn-auto'),
            ('S95ufi-tools', '../init.d/ufi-tools'),
            ('K15ufi-tools', '../init.d/ufi-tools'),
        ):
            link = root / 'etc/rc.d' / name
            assert link.is_symlink() and os.readlink(link) == target, name
    print('Clean root audit passed:', profile, flush=True)


if __name__ == '__main__':
    main()
