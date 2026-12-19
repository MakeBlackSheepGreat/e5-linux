#!/usr/bin/env python3
"""Stage the shared infoscreen UI for the NX302J 720x1612 panel.

Panel geometry is taken from the stock device tree node
``/lcds/lcd_td4160_huaying_huajiacai_6p56_omnivision``: all three timing sets
use 720x1612 active pixels.  The boot cmdline records the same panel as
``lcd_size=1612x720``.  The upstream E5 infoscreen layout is rendered with
Cog's 2x browser scale, giving a 360x806 logical layout.

This entry point stages files into an offline root only.  It records no DRM,
rendering, or touch verification result; those capabilities stay governed by
``profile.json`` and device measurements.
"""
import argparse
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]

PROFILE = 'nx302j'
PANEL = 'td4160'
PANEL_NODE = '/lcds/lcd_td4160_huaying_huajiacai_6p56_omnivision'
NATIVE_PIXELS = (720, 1612)
LOGICAL_PIXELS = (360, 806)
SCREEN_SCALE = '2.0'

COG_COMMAND = '/usr/bin/cog -P wl --bg-color=black'
COMMON_STAGE = TOP / 'devices/common/infoscreen/stage.py'
SESSION_PATH = Path('usr/libexec/e5-infoscreen/session')


def validate_profile(root, profile=PROFILE):
    """Require an NX302J marker before any staging write."""
    root = Path(root)
    if profile != PROFILE:
        raise ValueError('Screen profile belongs to another board')
    marker = root / 'etc/e5/device-profile'
    if not marker.is_file() or marker.read_text(encoding='utf-8').strip() != PROFILE:
        raise ValueError('Screen profile belongs to another board')
    return root


def scale_session(text):
    """Apply the exact NX302J Cog scale once and reject foreign scales."""
    if not isinstance(text, str):
        raise TypeError('Screen session must be text')
    if text.count(COG_COMMAND) != 1:
        raise ValueError('Unexpected screen browser command')
    marker = '--scale='
    if marker in text:
        scaled = COG_COMMAND + ' --scale=' + SCREEN_SCALE
        if text.count(marker) == 1 and text.count(scaled) == 1:
            return text
        raise ValueError('Unexpected existing browser scale')
    return text.replace(COG_COMMAND, COG_COMMAND + ' --scale=' + SCREEN_SCALE, 1)


def stage_screen(root):
    """Apply NX302J's display scaling to an already staged screen session."""
    root = validate_profile(root)
    session = root / SESSION_PATH
    if b'NX302J_GPU_LTS_LAUNCHER_V1' in session.read_bytes():
        session = session.with_name('session.upstream')
        if session.is_symlink() or not session.is_file():
            raise ValueError('Missing preserved NX302J upstream session')
    text = session.read_text(encoding='utf-8')
    updated = scale_session(text)
    if updated != text:
        session.write_bytes(updated.encode('utf-8'))


def stage(root, *, profile=PROFILE):
    """Stage the shared upstream infoscreen and NX302J scale into an offline root."""
    root = validate_profile(root, profile)
    shared = runpy.run_path(str(COMMON_STAGE))
    shared['stage'](root, profile=PROFILE)
    stage_screen(root)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    args = parser.parse_args(argv)
    stage(args.root)


if __name__ == '__main__':
    main()
