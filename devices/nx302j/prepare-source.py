#!/usr/bin/env python3
"""Apply every NX302J source-level WiFi fix to a module tree, in one place.

Why this file exists next to prepare-kernel.py
----------------------------------------------
devices/<board>/prepare-kernel.py is handed a *kernel* root, and the shared
patchers under devices/common/ assume the SC2355 drivers are in-tree at
drivers/unisoc_platform/sprd_wlan_combo/.  This board builds wcn_bsp and
sprd_wlan_combo as out-of-tree modules from work72/mod-build/, so there is no
kernel root to hand over at patch time.  This entry point takes the module tree
instead and applies the board's own patchers to the two module directories.

It is deliberately a separate entry point rather than more code inside
prepare-kernel.py: prepare-kernel.py must stay runnable in the E5 mainline world
where the kernel root does exist, and must not silently do nothing there.

What it applies (all idempotent, all fail loudly on an unexpected tree)
----------------------------------------------------------------------
  wcn_bsp/           gpio-compat.py         7.x legacy GPIO declarations
  wcn_bsp/           wcn-user-variant.py    NX302J_WCN_VARIANT (assert policy)
  sprd_wlan_combo/   wifi-tx.py             AP multicast leaves CMD_TX_DATA
  sprd_wlan_combo/   wifi-completion.py     never drop a completed SDIO buffer
  sprd_wlan_combo/   wifi-ap-queue.py       wake TX after AP startup succeeds
  <kernel>           of-gpio-suffix.py      of_get_named_gpio must strip -gpios
                                             (needs --kernel; this is the fix for
                                             "recompiled wcn_bsp kills WiFi")

Not applied, with the reason recorded in devices/nx302j/README.md:
  wcn-firmware (XPE)  this board's eFuse says XPE=0 (T-type), so the full 3 MiB
                      image is the correct download; the fix targets X-type parts
  wifi-ba             this tree predates the E5's split-out BA functions
"""
from pathlib import Path
import argparse
import runpy

HERE = Path(__file__).resolve().parent

# (patcher, module directory name under the module tree)
PLAN = (
    ('gpio-compat.py', 'wcn_bsp'),
    ('wcn-user-variant.py', 'wcn_bsp'),
    ('wifi-tx.py', 'sprd_wlan_combo'),
    ('wifi-completion.py', 'sprd_wlan_combo'),
    ('wifi-ap-queue.py', 'sprd_wlan_combo'),
)

# Patchers that need the kernel tree rather than the module tree.
KERNEL_PLAN = ('of-gpio-suffix.py',)


def apply(modules, kernel=None):
    modules = Path(modules).resolve()
    if not modules.is_dir():
        raise ValueError('Module tree not found: ' + str(modules))
    applied = []
    for patcher, module in PLAN:
        target = modules / module
        if not target.is_dir():
            raise ValueError('Missing module directory: ' + str(target))
        runpy.run_path(str(HERE / patcher))['apply'](target)
        applied.append(patcher + ' -> ' + module)
    if kernel is not None:
        kernel = Path(kernel).resolve()
        for patcher in KERNEL_PLAN:
            runpy.run_path(str(HERE / patcher))['apply'](kernel)
            applied.append(patcher + ' -> ' + kernel.name)
    return applied


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('modules', type=Path,
                        help='module tree, e.g. work72/mod-build')
    parser.add_argument('--kernel', type=Path, default=None,
                        help='kernel tree; required for the of_gpio suffix fix, '
                             'which every module in this tree compiles against')
    args = parser.parse_args()
    for line in apply(args.modules, args.kernel):
        print(line)
