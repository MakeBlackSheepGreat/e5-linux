#!/usr/bin/env python3
"""Stage the NX302J screen settings integration into an offline root.

This increment must run after the shared infoscreen/runtime files exist under
``/opt/nx-e5`` and after the NX302J USB role and network generators have been
applied.  It installs the Python bridge and patches only the Python module list
and the native charge routing hook.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import sys
import tempfile

def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != "nt":
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass



HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
PROFILE = "nx302j"
PROFILE_PATH = Path("etc/e5/device-profile")
NXPAGES_PATH = Path("opt/nx-e5/nxpages.py")
NXAPI_PATH = Path("opt/nx-e5/nx-api.uc")

PAGES_MARKER = "# NX302J_SCREEN_SETTINGS_PAGES_V1"
CHARGE_MARKER = "/* NX302J_SCREEN_SETTINGS_CHARGE_V1 */"
CHARGE_READY_MARKER = "/* NX302J_SCREEN_SETTINGS_CHARGE_READY_V1 */"

PAGES_IMPORT_ANCHOR = (
    "import nxupstream,nxusage,nxapps,nxoverview,nxmodemui,"
    "nxradioext,nxwifiui,nxdeviceui\n\n"
    "MODULES=(nxupstream,nxusage,nxoverview,nxmodemui,nxradioext,"
    "nxwifiui,nxdeviceui,nxapps)"
)
PAGES_IMPORT_PATCH = (
    "import nxupstream,nxusage,nxapps,nxoverview,nxmodemui,"
    "nxradioext,nxwifiui,nxdeviceui\n"
    "import nx_screen_settings\n"
    + PAGES_MARKER
    + "\n\nMODULES=(nx_screen_settings,nxupstream,nxusage,nxoverview,"
    "nxmodemui,nxradioext,nxwifiui,nxdeviceui,nxapps)"
)

CHARGE_ANCHOR = """        if (name == '/settings/charge') return native_reply(charge(post,item));
        if (name == '/backlight') return post ? native_reply(screen('backlight',item)) : fail(405);
        if (!post) {
            let r=screen('GET',{});
            if (r.items) {
                let lang=require('uci').cursor().get('e5-infoscreen','main','lang');
                push(r.items,{id:'lang',type:'choice',label:{zh:'语言',en:'Language'},value:lang == 'en' ? 'en' : 'zh',
                    options:[{value:'zh',label:'中文'},{value:'en',label:'English'}]});
            }
            return native_reply(r);
        }
        // Only language goes through the status cache and upstream UCI handler.
        if (name=='/settings/screen' && item.id !== 'lang') return native_reply(screen('POST',item));
"""
CHARGE_PATCH = f"""        {CHARGE_MARKER}
        if (name == '/settings/charge') {{
            if (!post) return native_reply(upstreamCharge());
            if (item.id != 'power_on') return native_reply(charge(true,item));
        }} else {{
            if (name == '/backlight') return post ? native_reply(screen('backlight',item)) : fail(405);
            if (!post) return native_reply(screenView());
            // Only language goes through the status cache and upstream UCI handler.
            if (name=='/settings/screen' && item.id !== 'lang') return native_reply(screen('POST',item));
        }}
"""

CHARGE_READY_ANCHOR = """    let power = by.power_on;
    if (power) {"""
CHARGE_READY_PATCH = f"""    {CHARGE_READY_MARKER}
    let gate_present = access('/etc/rc.d/S08nx-charge-mode', 'x');
    let power_ready = policy?.ok === true &&
        policy?.supported === true && policy?.available === true &&
        gate_present;
    let power = power_ready ? by.power_on : null;
    if (power) {{"""
CHARGE_FALLBACK_ANCHOR = """            error:'screen_power_boot_gate_missing',
            note:{zh:'启动门控未安装，设置不可写',
                  en:'Charge boot gate is missing'} });"""
CHARGE_FALLBACK_PATCH = """            error: !gate_present ? 'screen_power_boot_gate_missing'
                : policy?.supported === false ? 'screen_power_unsupported'
                : 'screen_power_unavailable',
            note: !gate_present
                ? {zh:'启动门控未安装，设置不可写',
                   en:'Charge boot gate is missing'}
                : policy?.supported === false
                ? {zh:'当前充电策略不支持该板型，设置不可写',
                   en:'Charging policy is unsupported'}
                : {zh:'充电后端不可用，设置不可写',
                   en:'Charging backend is unavailable'} });"""

FILES = (
    (
        Path("opt/nx-e5/nx_screen_contracts.py"),
        HERE / "contracts.py",
        0o644,
    ),
    (
        Path("opt/nx-e5/nx_screen_settings.py"),
        HERE / "nx_screen_settings.py",
        0o644,
    ),
    (
        Path("opt/nx-e5/screen_boot_control.py"),
        NX_ROOT / "screen-boot-control" / "screen_boot_control.py",
        0o644,
    ),
    (
        Path("opt/nx-e5/nx_notify_control.py"),
        NX_ROOT / "screen-notify-control" / "nx_notify_control.py",
        0o644,
    ),
    (
        Path("opt/nx-e5/screen_power_control.py"),
        NX_ROOT / "screen-power-control" / "screen_power_control.py",
        0o755,
    ),
)


class GenerationError(ValueError):
    pass


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalized(data: bytes) -> bytes:
    return data.replace(b"\r\n", b"\n")


def _text(data: bytes, label: str) -> str:
    try:
        return normalized(data).decode("utf-8")
    except UnicodeDecodeError as error:
        raise GenerationError(label + " is not UTF-8") from error


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise GenerationError(
            f"expected one {label} anchor, found {count}"
        )
    return text.replace(old, new, 1)


def target(
    root: Path,
    relative: Path,
    *,
    output: bool = False,
) -> Path:
    if relative.is_absolute() or ".." in relative.parts or not relative.parts:
        raise GenerationError("unsafe target path")
    current = root
    for index, part in enumerate(relative.parts):
        current = current / part
        if current.is_symlink():
            raise GenerationError("refusing symlink target: " + str(relative))
        if not output and not current.exists():
            break
        if current.exists() and index < len(relative.parts) - 1:
            if not current.is_dir():
                raise GenerationError(
                    "target parent is not a directory: " + str(relative)
                )
        if index == len(relative.parts) - 1 and current.exists():
            if not current.is_file():
                raise GenerationError(
                    "target is not a regular file: " + str(relative)
                )
    return root / relative


def patch_pages(raw: bytes) -> bytes:
    text = _text(raw, "nxpages.py")
    if PAGES_MARKER in text:
        if text.count(PAGES_MARKER) != 1:
            raise GenerationError("duplicate nxpages marker")
        if "import nx_screen_settings" not in text:
            raise GenerationError("partial nxpages Python import patch")
        if "MODULES=(nx_screen_settings," not in text:
            raise GenerationError("partial nxpages MODULES patch")
        return text.encode("utf-8")
    text = _replace_once(
        text,
        PAGES_IMPORT_ANCHOR,
        PAGES_IMPORT_PATCH,
        "nxpages module list",
    )
    return text.encode("utf-8")


def patch_nxapi(raw: bytes) -> bytes:
    text = _text(raw, "nx-api.uc")
    if CHARGE_MARKER in text:
        if text.count(CHARGE_MARKER) != 1:
            raise GenerationError("duplicate nx-api charge marker")
        if "item.id != 'power_on'" not in text:
            raise GenerationError("partial nx-api charge patch")
    else:
        text = _replace_once(
            text,
            CHARGE_ANCHOR,
            CHARGE_PATCH,
            "nx-api screen/charge routing",
        )
    if CHARGE_READY_MARKER in text:
        if text.count(CHARGE_READY_MARKER) != 1:
            raise GenerationError("duplicate nx-api charge readiness marker")
        for token in ("let power_ready =", "'screen_power_unavailable'"):
            if token not in text:
                raise GenerationError("partial nx-api charge readiness patch")
    else:
        text = _replace_once(
            text,
            CHARGE_READY_ANCHOR,
            CHARGE_READY_PATCH,
            "nx-api charge readiness guard",
        )
        text = _replace_once(
            text,
            CHARGE_FALLBACK_ANCHOR,
            CHARGE_FALLBACK_PATCH,
            "nx-api charge readiness fallback",
        )
    return text.encode("utf-8")


def _source_bytes(path: Path, label: str) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise GenerationError("missing source " + label)
    data = normalized(path.read_bytes())
    if not data.endswith(b"\n"):
        data += b"\n"
    return data


def plan(root: Path) -> list[tuple[Path, bytes, int]]:
    if not root.is_dir():
        raise GenerationError("target root is not a directory")
    root = root.resolve()
    if root == Path(root.anchor):
        raise GenerationError("refusing host filesystem root")
    profile = target(root, PROFILE_PATH)
    if not profile.is_file():
        raise GenerationError("target is not an nx302j OpenWrt root")
    if profile.read_text(encoding="utf-8").strip() != PROFILE:
        raise GenerationError("target is not an nx302j OpenWrt root")
    pages = target(root, NXPAGES_PATH)
    nxapi = target(root, NXAPI_PATH)
    if not pages.is_file() or not nxapi.is_file():
        raise GenerationError(
            "missing /opt/nx-e5 nxpages.py or nx-api.uc runtime files"
        )

    patched_pages = patch_pages(pages.read_bytes())
    patched_nxapi = patch_nxapi(nxapi.read_bytes())
    changes: list[tuple[Path, bytes, int]] = []
    if normalized(pages.read_bytes()) != patched_pages:
        changes.append(
            (
                pages,
                patched_pages,
                stat.S_IMODE(pages.stat().st_mode) or 0o644,
            )
        )
    if normalized(nxapi.read_bytes()) != patched_nxapi:
        changes.append(
            (
                nxapi,
                patched_nxapi,
                stat.S_IMODE(nxapi.stat().st_mode) or 0o644,
            )
        )
    for relative, source, mode in FILES:
        destination = target(root, relative, output=True)
        data = _source_bytes(source, relative.name)
        if not destination.exists() or normalized(
            destination.read_bytes()
        ) != data:
            changes.append((destination, data, mode))
    return changes


def atomic_write(path: Path, data: bytes, mode: int) -> None:
    if path.is_symlink():
        raise GenerationError("refusing output symlink")
    path.parent.mkdir(parents=True, exist_ok=True)
    descriptor, temporary = tempfile.mkstemp(
        prefix="." + path.name + ".",
        suffix=".nx-screen-settings.tmp",
        dir=str(path.parent),
    )
    try:
        with os.fdopen(descriptor, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        if os.name != "nt":
            os.chmod(temporary, mode)
        _replace_file(temporary, path)
        if os.name != "nt":
            os.chmod(path, mode)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)


def check(root: Path) -> tuple[str, ...]:
    return tuple(str(path) for path, _data, _mode in plan(Path(root)))


def stage(root: Path) -> tuple[str, ...]:
    resolved = Path(root).resolve()
    changes = plan(resolved)
    for path, data, mode in changes:
        atomic_write(path, data, mode)
    return tuple(str(path) for path, _data, _mode in changes)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", required=True, type=Path)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args(argv)
    try:
        if args.check:
            pending = check(args.root)
            print(
                json.dumps(
                    {"ok": not pending, "pending": list(pending)},
                    ensure_ascii=False,
                )
            )
            return 0 if not pending else 2
        changed = stage(args.root)
        root = args.root.resolve()
        print(
            json.dumps(
                {
                    "ok": True,
                    "changed": list(changed),
                    "bridge_sha256": sha256(
                        (root / "opt/nx-e5/nx_screen_settings.py").read_bytes()
                    ),
                    "contracts_sha256": sha256(
                        (root / "opt/nx-e5/nx_screen_contracts.py").read_bytes()
                    ),
                },
                ensure_ascii=False,
            )
        )
        return 0
    except (OSError, UnicodeError, GenerationError) as error:
        print(
            "screen-settings-contract generate: " + str(error),
            file=sys.stderr,
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
