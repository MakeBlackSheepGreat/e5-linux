#!/usr/bin/env python3
"""NX302J: make the kernel-tree of_get_named_gpio() shim strip the DT suffix.

This is the fix for "recompiling wcn_bsp breaks WiFi bring-up".

The symptom, measured on the device:

    sprd-wlan: Power on WCN (0 time)
    WCN BASEmarlin chip en pull up
    WCN BASEreset gpio error            <- reset pulse skipped
    WCN SDIO: sdiohal_scan_card
    Error: Driver 'sdiohal' is already registered, aborting...
    WCN SDIO: wait scan card time out
    sprd-wlan: failed to power on WCN!   -> no phy0, no wlan0

Why it only appeared after a rebuild
------------------------------------
7.x dropped <linux/of_gpio.h>. Two shims exist for it:

  mod-build/wcn_bsp/kinclude/linux/of_gpio.h   strips -gpios/-gpio, then calls
                                               fwnode_gpiod_get_index()
  <kernel>/include/linux/of_gpio.h             added 2026-11-21 for the
                                               sprd_disp port, passes propname
                                               through unchanged

kbuild puts the kernel include path ahead of any module -I, so the *kernel*
copy wins for both in-tree and out-of-tree builds, and the kinclude copy is dead
weight.  fwnode_gpiod_get_index() appends the "-gpios"/"-gpio" suffix itself, so
handing it "reset-gpios" makes it look for "reset-gpios-gpios": the lookup fails,
of_get_named_gpio() returns a negative errno, gpio_is_valid() is false, and the
reset line is never toggled.

The shipped wcn_bsp.ko predates 2026-11-21, so its objects were compiled when
the kernel tree had no of_gpio.h at all and the kinclude copy was live.  The
first rebuild after that date silently switched implementations — which is why
the binary-level power path looked identical while behaviour changed: the change
is in the *inlined shim*, not in the power functions.

Binary proof that this file is the whole difference
--------------------------------------------------
Between the factory .ko (169fc545) and the current build (2182c567):

  sized_strscpy import        factory 1, broken build 0, fixed build 1
  imported symbol set         fixed build: identical to factory
  sdiohal_init                266 instructions, diff 0
  sdiohal_scan_card            71 instructions, diff 0

Callers that depend on the suffix form (all of them pass the full DT name):
  wcn_bsp/platform/wcn_boot.c    "reset-gpios" "enable-gpios" "m2-wakeup-ap-gpios"
                                 "xtal-26m-clk-type-gpio"
  wcn_bsp/sdio/sdiohal_main.c    "m2-wakeup-ap-gpios"
  sprd_disp/qogirn6pro/global_dp.c  "dp-gpios"

Note the singular spelling in "xtal-26m-clk-type-gpio", hence both suffixes.
"""
from pathlib import Path

MARKER = 'NX302J of_gpio shim: fwnode lookup takes the name without -gpios'

SCRIPT = '''/* SPDX-License-Identifier: GPL-2.0 */
/*
 * ''' + MARKER + '''
 *
 * 7.x removed <linux/of_gpio.h>. The legacy GPIO *number* API it fed still
 * exists, and the Unisoc vendor code (sprd_disp, wcn_bsp) still calls
 * of_get_named_gpio() with the full DT property name.
 *
 * The fwnode lookup below takes the property name WITHOUT its -gpios/-gpio
 * suffix -- it appends the suffix itself. Passing "reset-gpios" through
 * unchanged makes it search for "reset-gpios-gpios", which never exists, so
 * every lookup fails and the caller sees an invalid gpio number. Strip the
 * suffix first (both spellings: "reset-gpios" and "xtal-26m-clk-type-gpio").
 *
 * Symmetry note: mod-build/wcn_bsp/kinclude/linux/of_gpio.h carries the same
 * implementation but never wins the include search, because kbuild puts the
 * kernel include path first. Keep them in step anyway.
 */
#ifndef _LINUX_OF_GPIO_H
#define _LINUX_OF_GPIO_H

#include <linux/err.h>
#include <linux/gpio.h>
#include <linux/gpio/consumer.h>
#include <linux/of.h>
#include <linux/string.h>

static inline int of_get_named_gpio(const struct device_node *np,
				    const char *propname, int index)
{
	struct gpio_desc *desc;
	char con[64];
	size_t n;
	int gpio;

	strscpy(con, propname, sizeof(con));
	n = strlen(con);
	if (n > 6 && !strcmp(con + n - 6, "-gpios"))
		con[n - 6] = '\\0';
	else if (n > 5 && !strcmp(con + n - 5, "-gpio"))
		con[n - 5] = '\\0';

	desc = fwnode_gpiod_get_index(of_fwnode_handle((struct device_node *)np),
				      con, index, GPIOD_ASIS, "nx302j-of-gpio");
	if (IS_ERR(desc))
		return PTR_ERR(desc);
	gpio = desc_to_gpio(desc);
	gpiod_put(desc);
	return gpio;
}

#endif
'''


def header(kernel):
    kernel = Path(kernel)
    path = kernel / 'include/linux/of_gpio.h'
    if not (kernel / 'include/linux').is_dir():
        raise ValueError('not a kernel tree: ' + str(kernel))
    return path


def apply(kernel):
    path = header(kernel)
    body = path.read_text() if path.is_file() else ''
    if MARKER in body:
        if "strcmp(con + n - 6, \"-gpios\")" not in body:
            raise ValueError('Partial of_gpio suffix fix')
        return
    if body and '"-gpios"' in body and 'strscpy' not in body:
        # The 2026-11-21 variant: correct skeleton, missing the suffix strip.
        # Overwrite wholesale rather than patching one line, so the comment
        # explaining the failure travels with the code.
        pass
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(SCRIPT)


if __name__ == '__main__':
    import sys
    apply(sys.argv[1])
