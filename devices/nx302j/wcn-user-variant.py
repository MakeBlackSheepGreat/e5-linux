#!/usr/bin/env python3
"""Default the WCN BSP to the production (user) assert policy for out-of-tree builds.

Android's Kbuild takes part of this driver's behaviour from its build variant:

    ifeq ($(TARGET_BUILD_VARIANT),user)
    ccflags-y += -DFLAG_WCN_USER
    endif

A hand-run `make -M=<dir>` sets no TARGET_BUILD_VARIANT, so FLAG_WCN_USER is
never defined and the driver takes every #else branch.  One of them is the assert
policy in platform/sysfs.c:

    #ifdef FLAG_WCN_USER
        atomic_set(&sysfs_info.is_reset, 0x1);   /* reset the chip, carry on */
    #else
        atomic_set(&sysfs_info.is_reset, 0x0);   /* dump, leave the card dead */
    #endif

Because the loopcheck treats one missed `at+loopcheck` round (4 s) as an assert,
the userdebug default turns a single late answer into a radio that is dead for
the rest of the boot.

Measured on NX302J before this patch:

    /sys/class/misc/wcn/devices/reset_dump  ->  dump
    dmesg | grep -c 'carddump flag set'     ->  non-zero

and after a runtime switch to `reset`, `carddump flag set` counted 0.  This
script makes that the compile-time default so no sysfs write is needed and a
freshly flashed boot starts in the right policy.

Difference from e5's own fix (kernel/patches/0007-wcn-user-variant.patch): that
one adds CONFIG_UNISOC_WCN_BSP_USER_VARIANT, which needs a Kconfig entry.  This
board's wcn_bsp is an out-of-tree module with no Kconfig, so the switch is a
Makefile variable instead.  Default is `user`; pass NX302J_WCN_VARIANT=userdebug
to get the old behaviour back for an experiment.

Note that `strings wcn_bsp.ko | grep 'carddump flag set'` cannot tell the two
variants apart -- both keep the format string.  The only valid acceptance check
is the device's own default: /sys/class/misc/wcn/devices/reset_dump == reset,
with no sysfs write since boot.
"""
from pathlib import Path
import re
import sys

MARKER = 'NX302J_WCN_VARIANT'

BLOCK = """
# NX302J: an out-of-tree build sets no TARGET_BUILD_VARIANT, so the driver would
# take every #else branch -- including WCN_ASSERT_ONLY_DUMP, which marks the SDIO
# card dead after one late loopcheck answer. Default to the production policy.
ifeq ($(origin NX302J_WCN_VARIANT), undefined)
NX302J_WCN_VARIANT := user
endif
ifeq ($(NX302J_WCN_VARIANT),user)
ccflags-y += -DFLAG_WCN_USER
endif
"""

ORIGINAL = """ifeq ($(TARGET_BUILD_VARIANT),user)
ccflags-y += -DFLAG_WCN_USER
endif
"""

TARGETS = ('Makefile', 'platform/Makefile')


def apply(module):
    """Idempotently patch both Makefiles of an out-of-tree wcn_bsp tree."""
    module = Path(module)
    for relative in TARGETS:
        path = module / relative
        text = path.read_text()
        if MARKER in text:
            if 'NX302J_WCN_VARIANT := user' not in text:
                raise ValueError('Partial WCN variant adaptation: ' + relative)
            if text.count('ccflags-y += -DFLAG_WCN_USER') != 2:
                raise ValueError('Unexpected FLAG_WCN_USER count: ' + relative)
            continue
        if text.count(ORIGINAL) != 1:
            raise ValueError('Unexpected TARGET_BUILD_VARIANT block: ' + relative)
        text = text.replace(ORIGINAL, ORIGINAL + BLOCK, 1)
        if text.count('ccflags-y += -DFLAG_WCN_USER') != 2:
            raise ValueError('FLAG_WCN_USER not added twice: ' + relative)
        path.write_text(text)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        raise SystemExit('usage: wcn-user-variant.py <wcn_bsp module dir>')
    apply(sys.argv[1])
