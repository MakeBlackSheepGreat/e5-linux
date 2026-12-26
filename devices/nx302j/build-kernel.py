#!/usr/bin/env python3
"""Build NX302J in an explicit, reusable UMS9620 source/object workspace."""
import argparse
import hashlib
import json
import os
from pathlib import Path
import re
import runpy
import shutil
import subprocess
import tarfile

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]

# NX302J deliberately clears the stock LK handoff state in probe so the first
# DRM modeset owns the only panel regulator reference.  The generic E5
# test_display_handoff.py asserts the opposite stock behaviour and therefore
# does not apply to this board.  display-lts.py enforces the NX302J invariant.
COMMON_DISPLAY_VALIDATORS = (
    'test_display_clock_context.py',
    'test_display_bindings.py',
    'test_power_probe.py',
)

# The NX302J initramfs root gate accepts exactly the 256 runtime modules and
# rejects the legacy PCM platform provider.  The selected provider is
# sprd-dmaengine-pcm.ko, so do not ship the conflicting module in the candidate.
EXCLUDED_MODULES = frozenset({
    'snd-soc-sprd-platform.ko',
})
BOARD_MODULE = 'nx302j_bl.ko'


def delivery_module_names(module_order, excluded=EXCLUDED_MODULES):
    names = []
    seen = set()
    for line in module_order:
        name = Path(line).with_suffix('.ko').name
        if name in excluded:
            continue
        if name in seen:
            raise ValueError('Colliding module basename: ' + name)
        seen.add(name)
        names.append(name)
    return names


def config(base, here=HERE):
    if 'CONFIG_SPRD_UMS9620_CLK=y' not in base or 'CONFIG_PINCTRL_SPRD_QOGIRN6PRO=y' not in base:
        raise ValueError('Use the tested UMS9620 baseline, not an E5/T551M configuration')
    text = base + '\n' + (here / 'kernel.config').read_text()
    text = re.sub(r' e5\.openwrt=[^ "\n]+', '', text)
    values = {}
    for line in text.splitlines():
        if line.startswith('CONFIG_') and '=' in line:
            key, value = line.split('=', 1); values[key] = value
        elif line.startswith('# CONFIG_') and line.endswith(' is not set'):
            values[line[2:-11]] = 'n'
    values['CONFIG_LOCALVERSION_AUTO'] = 'n'
    return ''.join(k + '=' + v + '\n' for k, v in values.items())


def main(*, profile='nx302j', here=HERE):
    if profile != 'nx302j':
        raise ValueError('Unsupported NX302J profile')
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('kernel', 'build', 'base-config', 'out'):
        parser.add_argument('--' + name, type=Path, required=True)
    parser.add_argument('--jobs', type=int, default=8)
    parser.add_argument('--vendor-kernel', type=Path, required=True)
    args = parser.parse_args()
    if os.name == 'nt':
        parser.error('Use Linux/WSL and reuse the existing source/object directories')
    kernel, build, out = (p.resolve() for p in (args.kernel, args.build, args.out))
    baseline = args.base_config.read_bytes()
    nx = runpy.run_path(str(here / 'prepare-lts.py'))
    wanted = config(nx['platform_config'](baseline.decode()), here)
    if kernel == build or out == kernel or out == build or Path('/') in (build, out):
        parser.error('Source, object and delivery directories must be separate')
    if out.exists() and any(out.iterdir()):
        parser.error('Use an empty NX302J candidate output directory')
    nx['prepare'](kernel, args.vendor_kernel.resolve())
    for script in COMMON_DISPLAY_VALIDATORS:
        subprocess.run(['python3', str(TOP / 'devices/common' / script),
                        '--kernel', str(kernel)], check=True)
    display_lts = runpy.run_path(str(here / 'display-lts.py'))
    display_audit = display_lts['audit_sources'](kernel)
    if display_audit.get('blockers'):
        raise ValueError(
            'NX302J display contract failed: '
            + '; '.join(display_audit['blockers'])
        )
    subprocess.run(['python3', str(TOP / 'devices/test_wifi_scan.py'), str(kernel)], check=True)
    for test in ('test_fuel_gauge.py', 'test_fgu_latch.py', 'test_boot_soc.py',
                 'test_battery_periodic.py', 'test_capacity_remap.py'):
        subprocess.run(['python3', str(TOP / 'devices/common' / test), str(kernel)], check=True)
    build.mkdir(parents=True, exist_ok=True); out.mkdir(parents=True, exist_ok=True)
    (build / '.config').write_text(wanted)
    env = dict(os.environ, LOCALVERSION='')
    command = ['make', '-C', str(kernel), 'O=' + str(build), 'ARCH=arm64',
               'CROSS_COMPILE=aarch64-linux-gnu-']
    subprocess.run(command + ['olddefconfig'], env=env, check=True)
    nx['validate']((build / '.config').read_text())
    subprocess.run(command + ['-j' + str(args.jobs), 'Image', 'modules'], env=env, check=True)
    module_source = build / 'nx302j-bl-source'
    if module_source.exists():
        shutil.rmtree(module_source)
    module_source.mkdir()
    for name in ('Makefile', 'nx302j_bl.c'):
        shutil.copy2(here / 'pwm' / name, module_source / name)
    subprocess.run(
        command + [f'M={module_source}', '-j' + str(args.jobs), 'modules'],
        env=env,
        check=True,
    )
    board_module = module_source / BOARD_MODULE
    if not board_module.is_file():
        raise ValueError('NX302J board module was not built')
    release = (build / 'include/config/kernel.release').read_text().strip()
    if '-nx302j-' not in release:
        raise ValueError('Wrong profile release: ' + release)
    module_vermagic = re.search(
        rb'vermagic=([^\s\x00]+)', board_module.read_bytes()
    )
    if (
        not module_vermagic
        or module_vermagic[1] != release.encode('ascii')
    ):
        raise ValueError('NX302J board module vermagic differs from kernel')
    for source, target in (('arch/arm64/boot/Image', 'Image'), ('.config', 'config'),
            ('System.map', 'System.map'), ('modules.builtin', 'modules.builtin'),
            ('modules.builtin.modinfo', 'modules.builtin.modinfo'),
            ('include/config/kernel.release', 'kernel.release')):
        shutil.copy2(build / source, out / target)
    subprocess.run(['python3', str(TOP / 'upstream/wrap-image.py'),
                    str(out / 'Image'), str(out / 'Image.lk')], check=True)
    modules = out / 'modules'; modules.mkdir(exist_ok=True); names = set()
    order_lines = (build / 'modules.order').read_text().splitlines()
    delivered = set(delivery_module_names(order_lines))
    for line in order_lines:
        source = (build / line).with_suffix('.ko')
        if source.name not in delivered:
            continue
        names.add(source.name)
        target = modules / source.name
        shutil.copy2(source, target)
        subprocess.run(['aarch64-linux-gnu-strip', '--strip-debug', str(target)], check=True)
    if BOARD_MODULE in names:
        raise ValueError('Kernel build already owns the NX302J board module')
    names.add(BOARD_MODULE)
    shutil.copy2(board_module, modules / BOARD_MODULE)
    subprocess.run(
        ['aarch64-linux-gnu-strip', '--strip-debug',
         str(modules / BOARD_MODULE)],
        check=True,
    )
    for stale in modules.glob('*.ko'):
        if stale.name not in names:
            stale.unlink()
    resolve = runpy.run_path(str(TOP / 'devices/common/bringup-probe.py'))['module_order']
    early = resolve(modules, (here / 'module-order-lts.txt').read_text().split(), release)
    all_modules = resolve(modules, sorted(names), release)
    (out / 'resolved-all.txt').write_text('\n'.join(all_modules) + '\n')
    (out / 'module-order.txt').write_text('\n'.join(early) + '\n')
    def owned(info):
        info.uid = info.gid = 0; info.uname = info.gname = 'root'; return info
    with tarfile.open(out / 'modules.tar', 'w') as archive:
        for name in sorted(names):
            archive.add(modules / name, arcname='lib/modules/' + release + '/' + name, filter=owned)
    (out / 'baseline.json').write_text(json.dumps({
        'sha256': hashlib.sha256(baseline).hexdigest(), 'profile': profile,
        'source_commit': subprocess.check_output([
            'git', '-c', 'safe.directory=' + str(kernel), '-C', str(kernel),
            'rev-parse', 'HEAD'], text=True).strip()}, indent=2) + '\n')
    runpy.run_path(str(TOP / 'upstream/check-container-support.py'))['check'](out, record=True)
    print('Verified NX302J offline candidate only:', out)


if __name__ == '__main__':
    main()
