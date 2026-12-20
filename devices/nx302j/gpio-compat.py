#!/usr/bin/env python3
"""NX302J: make the vendor WCN sources compile against a 7.x kernel's GPIO API.

This is the only fix in devices/nx302j/ that is a pure build-compat shim rather
than a behaviour change, and it is required: without it a clean build of wcn_bsp
fails on six implicit declarations.

Why it is needed here and not in the E5's tree
----------------------------------------------
7.x split <linux/gpio.h> into gpio/consumer.h plus gpio/legacy.h, and legacy.h is
only reached through <linux/gpio.h> when CONFIG_GPIOLIB_LEGACY is set.  This
board's kernel has it set (checked in out-7.2.8/.config), so the declarations
exist -- but the vendor sources call the integer-numbered API and never include
<linux/gpio.h> themselves.  platform/wcn_boot.c includes only <linux/of_gpio.h>.

The previously shipped wcn_bsp.ko hid this: its platform/wcn_boot.o was stale and
had never been rebuilt against 7.2.8.  A clean build reports:

    wcn_boot.c:1296: error: implicit declaration of function 'gpio_is_valid'
    wcn_boot.c:1383: error: implicit declaration of function 'gpio_request'
    wcn_boot.c:1542: error: implicit declaration of function 'gpio_free'
    wcn_boot.c:1851: error: implicit declaration of function 'gpio_direction_input'
    wcn_boot.c:1852: error: implicit declaration of function 'gpio_get_value'
    wcn_boot.c:1998: error: implicit declaration of function 'gpio_direction_output'

The module's own force-included compatibility header already carries ~20 other
5.4 -> 7.x shims, so the include belongs there rather than as six extern
prototypes in wcn_boot.c.  The helper follows the `-include` directive in the
module Makefiles instead of assuming a vendor-specific header name.

Behaviour note: previously <linux/gpio.h> was absent, so those calls went out as
implicit declarations resolved by the linker against the kernel-exported
symbols.  Using the header instead reaches the same exported functions through
legacy.h's static inlines.  For the integer-numbered API both forms call the same
gpiolib entry point.
"""
from pathlib import Path
import re

MARKER = 'NX302J_LEGACY_GPIO'

BLOCK = '''
/*
 * NX302J_LEGACY_GPIO: 7.x split <linux/gpio.h> into consumer.h + legacy.h, and
 * legacy.h is only pulled in through <linux/gpio.h> when CONFIG_GPIOLIB_LEGACY
 * is set.  The vendor sources call the integer-numbered API and never include
 * <linux/gpio.h> themselves (wcn_boot.c includes <linux/of_gpio.h> only), so on
 * a clean build every gpio_request()/gpio_direction_output()/gpio_get_value()
 * is an implicit declaration.  Include it here, once, for all of them.
 */
#include <linux/gpio.h>
'''

NEEDED = ('gpio_is_valid', 'gpio_request', 'gpio_free',
          'gpio_direction_input', 'gpio_get_value', 'gpio_direction_output')

_FORCE_INCLUDE = re.compile(
    r'(?:^|\s)-include\s+(?:<([^>]+)>|"([^"]+)"|\'([^\']+)\'|([^\s]+))'
)


def _force_include_paths(root):
    root = Path(root)
    makefiles = [root / 'Makefile']
    makefiles.extend(sorted(root.glob('*/Makefile')))
    for makefile in makefiles:
        if not makefile.is_file():
            continue
        text = makefile.read_text(errors='replace').replace('\\\n', ' ')
        for match in _FORCE_INCLUDE.finditer(text):
            token = next(group for group in match.groups() if group)
            token = token.strip().strip('"\'')
            token = re.sub(r'^\$\([^)]+\)/', '', token)
            token = token[2:] if token.startswith('./') else token
            candidates = [makefile.parent / token, root / token]
            for candidate in candidates:
                try:
                    candidate.resolve().relative_to(root.resolve())
                except ValueError:
                    continue
                if candidate.is_file():
                    yield candidate
                    break


def compat_header(root):
    root = Path(root)
    for candidate in _force_include_paths(root):
        return candidate
    include_dir = root / 'kinclude'
    if include_dir.is_dir():
        for candidate in sorted(include_dir.rglob('*compat*.h')):
            if candidate.is_file():
                return candidate
    raise ValueError(
        'no force-included compatibility header found under ' + str(root))


def apply(root):
    path = compat_header(root)
    text = path.read_text()
    if MARKER in text:
        if '#include <linux/gpio.h>' not in text:
            raise ValueError('Partial legacy GPIO adaptation')
        return
    if '#include <linux/gpio.h>' in text:
        return
    if not text.rstrip().endswith('#endif'):
        raise ValueError('Unexpected force-included compatibility header shape')
    index = text.rstrip().rfind('#endif')
    text = text[:index] + BLOCK + '\n' + text[index:]
    path.write_text(text)


def missing_symbols(root):
    """Return the six GPIO entry points still used without a declaration."""
    module = Path(root)
    source = None
    for candidate in module.rglob('wcn_boot.c'):
        source = candidate
        break
    if source is None:
        raise ValueError('wcn_boot.c not found under ' + str(module))
    text = source.read_text(errors='replace')
    header = compat_header(module).read_text()
    declared = '#include <linux/gpio.h>' in header
    return [] if declared else [name for name in NEEDED if name + '(' in text]


if __name__ == '__main__':
    import sys
    apply(sys.argv[1])
