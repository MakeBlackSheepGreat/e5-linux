#!/usr/bin/env python3
"""Add NX302J hardware controls to the shared LuCI screen form.

This is an incremental stage over the nine files produced by
``devices/nx302j/luci-screen.py``.  It changes only the generated LuCI
``settings.js`` form and leaves the existing menu, ACL, wallpaper RPC and
user configuration files untouched.

The runtime UCI-to-device binding is deliberately outside this stage.  The
form writes these UCI options and leaves their application to the NX302J
control service:

* ``e5-infoscreen.main.brightness``: raw level 13..255
* ``e5-infoscreen.main.idle``: seconds 0..600, a multiple of 15
* ``e5-infoscreen.main.touch``: boolean, with a maximum 30 second pause
"""

from __future__ import annotations

import argparse
import os
from pathlib import Path
import runpy
import stat


HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
BASE_MODULE_PATH = NX_ROOT / "luci-screen.py"
PROFILE = "nx302j"
FORM_PATH = "www/luci-static/resources/view/e5-infoscreen/settings.js"

_base = runpy.run_path(str(BASE_MODULE_PATH))
MANAGED_FILES = tuple(_base["MANAGED_FILES"])

MARKER = "// NX302J_SCREEN_CONTROLS_V1: generated from the shared upstream form."
BASE_INTRO = (
    "'保存并应用后，界面偏好和导航会同步到手机。"
    "亮度、触摸与息屏时间可在手机屏幕设置中调整。'"
)
PATCHED_INTRO = (
    "'保存并应用后，界面偏好、导航、亮度和自动息屏会同步到手机。"
    "关闭触摸后最多 30 秒自动恢复。'"
)
SECTION_ANCHOR = (
    "\t\ts.addremove = false;\n\n"
    "\t\tvar o = s.option(form.ListValue, 'lang', '语言');"
)
SECTION_REPLACEMENT = (
    "\t\ts.addremove = false;\n\n"
    "\t\tvar o = s.option(form.Value, 'brightness', '背光亮度', "
    "'使用 13-255 的原始背光等级。');\n"
    "\t\to.datatype = 'and(uinteger,range(13,255))'; "
    "o.default = '102'; o.rmempty = false;\n"
    "\t\to = s.option(form.Value, 'idle', '自动息屏时间（秒）', "
    "'0 表示常亮；最大 600 秒，必须为 15 秒的倍数。');\n"
    "\t\to.datatype = 'and(uinteger,range(0,600))'; "
    "o.default = '60'; o.rmempty = false;\n"
    "\t\to.validate = function(section_id, value) {\n"
    "\t\t\tif (!isFinite(+value) || +value % 15 != 0) "
    "return '必须是 15 秒的倍数';\n"
    "\t\t\treturn true;\n"
    "\t\t};\n"
    "\t\to = s.option(form.Flag, 'touch', '启用触摸', "
    "'关闭后最多 30 秒自动恢复。');\n"
    "\t\to.default = '1'; o.rmempty = false;\n\n"
    "\t\to = s.option(form.ListValue, 'lang', '语言');"
)

PATCHED_TOKENS = (
    MARKER,
    "form.Value, 'brightness'",
    "range(13,255)",
    "form.Value, 'idle'",
    "range(0,600)",
    "% 15",
    "form.Flag, 'touch'",
    "最多 30 秒",
)


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ValueError(
            f"Unexpected LuCI form {label} (expected exactly one anchor)"
        )
    return text.replace(old, new, 1)


def _validate_root(root: Path) -> Path:
    root = Path(root).resolve()
    marker = root / "etc/e5/device-profile"
    if not marker.is_file():
        raise ValueError("Missing NX302J device profile")
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except UnicodeDecodeError as error:
        raise ValueError("Invalid NX302J device profile") from error
    if profile != PROFILE:
        raise ValueError("Screen profile belongs to another board")
    for name in MANAGED_FILES:
        path = root / name
        if path.is_symlink() or not path.is_file():
            raise ValueError("Missing luci-screen.py output: " + name)
    return root


def _validate_patched(text: str) -> None:
    for token in PATCHED_TOKENS:
        if token not in text:
            raise ValueError("Incomplete NX302J LuCI screen controls")
    if text.count(MARKER) != 1:
        raise ValueError("Unexpected NX302J LuCI screen marker")


def _patched_text(text: str) -> str:
    if MARKER in text:
        _validate_patched(text)
        return text

    text = _replace_once(text, BASE_INTRO, PATCHED_INTRO, "introduction")
    text = _replace_once(
        text, SECTION_ANCHOR, SECTION_REPLACEMENT, "screen section",
    )
    return _replace_once(
        text,
        "'use strict';",
        "'use strict';\n" + MARKER,
        "module header",
    )


def _write_atomic(path: Path, data: bytes) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = (
        stat.S_IMODE(path.stat().st_mode)
        if path.exists()
        else 0o644
    )
    temporary = path.with_name("." + path.name + ".nx-screen-controls.tmp")
    try:
        temporary.write_bytes(data)
        if os.name != "nt":
            temporary.chmod(mode)
        os.replace(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def check(root: Path) -> tuple[str, ...]:
    """Return the managed path that would change, or an empty tuple."""
    root = _validate_root(Path(root))
    path = root / FORM_PATH
    text = path.read_text(encoding="utf-8")
    updated = _patched_text(text)
    return () if updated == text else (FORM_PATH,)


def stage(root: Path) -> tuple[str, ...]:
    """Patch an existing NX302J luci-screen.py output tree in place."""
    root = _validate_root(Path(root))
    path = root / FORM_PATH
    text = path.read_text(encoding="utf-8")
    updated = _patched_text(text)
    if updated == text:
        return ()
    _write_atomic(path, updated.encode("utf-8"))
    return (FORM_PATH,)


def stage_empty(root: Path) -> tuple[str, ...]:
    """Generate the shared LuCI files, then apply the NX302J form delta."""
    root = Path(root).resolve()
    _base["stage_empty"](root)
    return stage(root)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    action = parser.add_mutually_exclusive_group(required=True)
    action.add_argument(
        "--root", type=Path,
        help="existing NX302J luci-screen.py output tree to patch")
    action.add_argument(
        "--stage-empty", type=Path,
        help="generate luci-screen.py output and apply the NX302J form delta")
    action.add_argument(
        "--check", type=Path,
        help="validate an existing tree without writing")
    args = parser.parse_args(argv)
    if args.stage_empty is not None:
        changed = stage_empty(args.stage_empty)
    elif args.check is not None:
        changed = check(args.check)
    else:
        changed = stage(args.root)
    print("changed: " + (", ".join(changed) if changed else "none"))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
