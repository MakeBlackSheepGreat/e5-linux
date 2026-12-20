#!/usr/bin/env python3
"""Apply the reviewed NX302J SELinux capability overlay to a full .config.

The tool is intentionally offline and conservative:

* the input must be an NX302J linux-lts-e5 baseline with CMDLINE_FORCE enabled
  and the four verified boot-stabilizer arguments;
* an enforcing boot parameter or another exclusive major LSM is rejected;
* the original file is never edited in place;
* applying the overlay twice produces identical bytes.

The result enables SELinux support in permissive-by-default mode. It does not
build a kernel, install userspace, mount selinuxfs, load a policy, or write to
any device.
"""
from __future__ import annotations

import argparse
import os
from pathlib import Path
import re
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
FRAGMENT = HERE / "selinux-permissive.fragment"

ASSIGNMENT = re.compile(r"^(CONFIG_[A-Z0-9_]+)=(.*)$")
UNSET = re.compile(r"^# (CONFIG_[A-Z0-9_]+) is not set$")
EXCLUSIVE = (
    "CONFIG_SECURITY_SMACK",
    "CONFIG_SECURITY_TOMOYO",
    "CONFIG_SECURITY_APPARMOR",
)
NON_SELINUX_DEFAULT_SECURITY = (
    "CONFIG_DEFAULT_SECURITY_DAC",
    "CONFIG_DEFAULT_SECURITY_SMACK",
    "CONFIG_DEFAULT_SECURITY_TOMOYO",
    "CONFIG_DEFAULT_SECURITY_APPARMOR",
)
OTHER_MAJOR_DEFAULT_SECURITY = (
    "CONFIG_DEFAULT_SECURITY_SMACK",
    "CONFIG_DEFAULT_SECURITY_TOMOYO",
    "CONFIG_DEFAULT_SECURITY_APPARMOR",
)
OTHER_MAJOR_LSM_TOKENS = ("smack", "tomoyo", "apparmor")
REQUIRED_BASE = {
    "CONFIG_SYSFS": "y",
    "CONFIG_MULTIUSER": "y",
    "CONFIG_NET": "y",
    "CONFIG_INET": "y",
    "CONFIG_SECCOMP": "y",
    "CONFIG_SECCOMP_FILTER": "y",
    "CONFIG_CMDLINE_FORCE": "y",
}
BOOT_STABILIZERS = {
    "fw_devlink=permissive",
    "pd_ignore_unused",
    "regulator_ignore_unused",
    "clk_ignore_unused",
}
DEFAULT_LSM_TAIL = [
    "landlock",
    "lockdown",
    "yama",
    "loadpin",
    "safesetid",
    "ipe",
    "bpf",
]


def _normalize(text: str) -> list[str]:
    if text.startswith("\ufeff"):
        text = text[1:]
    return text.replace("\r\n", "\n").replace("\r", "\n").splitlines()


def _line_key(line: str) -> tuple[str, str] | None:
    match = ASSIGNMENT.match(line)
    if match:
        return match.group(1), match.group(2)
    match = UNSET.match(line)
    if match:
        return match.group(1), "n"
    return None


def _parse(text: str) -> tuple[list[str], dict[str, str]]:
    lines = _normalize(text)
    values: dict[str, str] = {}
    for number, line in enumerate(lines, 1):
        item = _line_key(line)
        if item is None:
            continue
        key, value = item
        if key in values:
            raise ValueError(f"duplicate CONFIG entry {key} on line {number}")
        values[key] = value
    return lines, values


def _unquote(value: str) -> str:
    if len(value) >= 2 and value[0] == value[-1] == '"':
        return value[1:-1]
    return value


def _quoted(value: str) -> str:
    if any(character in value for character in ('"', "\n", "\r")):
        raise ValueError("CONFIG_LSM contains an unsupported character")
    return f'"{value}"'


def _format(key: str, value: str) -> str:
    return f"# {key} is not set" if value == "n" else f"{key}={value}"


def _fragment_values() -> dict[str, str]:
    _, values = _parse(FRAGMENT.read_text(encoding="utf-8"))
    required = {
        "CONFIG_AUDIT",
        "CONFIG_AUDITSYSCALL",
        "CONFIG_SECURITY",
        "CONFIG_SECURITYFS",
        "CONFIG_SECURITY_NETWORK",
        "CONFIG_NETWORK_SECMARK",
        "CONFIG_SECURITY_SELINUX",
        "CONFIG_SECURITY_SELINUX_BOOTPARAM",
        "CONFIG_SECURITY_SELINUX_DEVELOP",
        "CONFIG_SECURITY_SELINUX_AVC_STATS",
        "CONFIG_DEFAULT_SECURITY_SELINUX",
        "CONFIG_DEFAULT_SECURITY_DAC",
        "CONFIG_LSM",
    }
    missing = required.difference(values)
    if missing:
        raise ValueError(
            "SELinux fragment is incomplete: " + ", ".join(sorted(missing))
        )
    return values


def _check_boot_policy(values: dict[str, str]) -> None:
    if values.get("CONFIG_CMDLINE_FROM_BOOTLOADER") == "y":
        raise ValueError(
            "CONFIG_CMDLINE_FROM_BOOTLOADER=y allows an external enforcing argument"
        )
    if values.get("CONFIG_CMDLINE_FORCE") != "y":
        raise ValueError(
            "CONFIG_CMDLINE_FORCE=y is required so the bootloader cannot inject enforcing"
        )
    raw = values.get("CONFIG_CMDLINE")
    if raw is None:
        raise ValueError("CONFIG_CMDLINE is missing")
    command_line = _unquote(raw)
    tokens = command_line.split()
    missing = BOOT_STABILIZERS.difference(tokens)
    if missing:
        raise ValueError(
            "CONFIG_CMDLINE lost NX302J boot stabilizers: "
            + ", ".join(sorted(missing))
        )
    for token in tokens:
        if token == "enforcing" or (
            token.startswith("enforcing=") and token != "enforcing=0"
        ):
            raise ValueError(f"enforcing boot argument is forbidden: {token}")
        if token.startswith("androidboot.selinux=") and token != (
            "androidboot.selinux=permissive"
        ):
            raise ValueError(f"unsafe Android SELinux boot argument: {token}")


def _validate_base(values: dict[str, str]) -> None:
    for key, expected in REQUIRED_BASE.items():
        if values.get(key) != expected:
            raise ValueError(
                f"unsupported NX302J baseline: {key} must be {expected}, "
                f"got {values.get(key, '<missing>')}"
            )
    for key in EXCLUSIVE:
        if values.get(key) == "y":
            raise ValueError(
                f"refusing to enable a second exclusive major LSM: {key}=y"
            )
    for key in OTHER_MAJOR_DEFAULT_SECURITY:
        if values.get(key) == "y":
            raise ValueError(
                f"refusing to keep another legacy default LSM: {key}=y"
            )
    _check_boot_policy(values)


def _merge_lsm(raw: str | None) -> str:
    if raw is None:
        tokens = list(DEFAULT_LSM_TAIL)
    else:
        value = _unquote(raw)
        if not value:
            tokens = list(DEFAULT_LSM_TAIL)
        else:
            tokens = [token.strip() for token in value.split(",")]
            if any(not token for token in tokens):
                raise ValueError("CONFIG_LSM contains an empty entry")
            if len(tokens) != len(set(tokens)):
                raise ValueError("CONFIG_LSM contains a duplicate entry")
            if any(not re.fullmatch(r"[a-z0-9_]+", token) for token in tokens):
                raise ValueError("CONFIG_LSM contains an invalid entry")
    tokens = [token for token in tokens if token != "selinux"]
    trailing = {"smack", "tomoyo", "apparmor", "ipe", "bpf"}
    insert_at = next(
        (index for index, token in enumerate(tokens) if token in trailing),
        len(tokens),
    )
    tokens.insert(insert_at, "selinux")
    return ",".join(tokens)


def apply_config(text: str) -> str:
    """Return a second-generation NX302J config with SELinux built in."""
    lines, values = _parse(text)
    _validate_base(values)
    targets = _fragment_values()
    targets["CONFIG_LSM"] = _quoted(_merge_lsm(values.get("CONFIG_LSM")))

    output: list[str] = []
    seen: set[str] = set()
    for line in lines:
        item = _line_key(line)
        if item is None:
            output.append(line)
            continue
        key, _ = item
        if key in targets:
            if key in seen:
                raise ValueError(f"duplicate managed CONFIG entry {key}")
            output.append(_format(key, targets[key]))
            seen.add(key)
        else:
            output.append(line)
    for key in sorted(set(targets).difference(seen)):
        output.append(_format(key, targets[key]))
    result = "\n".join(output) + "\n"
    validate_config(result)
    return result


def validate_config(text: str) -> dict[str, str]:
    """Validate an applied config or a post-olddefconfig build .config."""
    _, values = _parse(text)
    _validate_base(values)
    targets = _fragment_values()
    errors: list[str] = []
    for key, expected in targets.items():
        if key == "CONFIG_LSM":
            continue
        # Unselected members of Kconfig's legacy default-LSM choice are
        # omitted by `make olddefconfig`, so absence is valid for them.
        if key == "CONFIG_DEFAULT_SECURITY_DAC" and values.get(key) != "y":
            continue
        if values.get(key) != expected:
            errors.append(
                f"{key}: expected {expected}, got {values.get(key, '<missing>')}"
            )
    for key in NON_SELINUX_DEFAULT_SECURITY:
        if values.get(key) == "y":
            errors.append(
                f"{key}: another legacy default LSM is selected"
            )
    lsm_raw = values.get("CONFIG_LSM")
    if lsm_raw is None:
        errors.append("CONFIG_LSM: missing")
        lsm_tokens: list[str] = []
    else:
        lsm_tokens = [token.strip() for token in _unquote(lsm_raw).split(",")]
        if "selinux" not in lsm_tokens:
            errors.append("CONFIG_LSM: selinux is absent")
        elif any(
            token in OTHER_MAJOR_LSM_TOKENS
            for token in lsm_tokens[: lsm_tokens.index("selinux")]
        ):
            errors.append(
                "CONFIG_LSM: selinux must precede other major LSMs"
            )
    for key in EXCLUSIVE:
        if values.get(key) == "y":
            errors.append(f"{key}: another exclusive LSM is enabled")
    if errors:
        raise ValueError("invalid SELinux compatibility config: " + "; ".join(errors))
    return {
        "selinux": "built-in",
        "default_mode_without_enforcing_arg": "permissive",
        "enforcing_boot_argument": "absent",
        "lsm": ",".join(lsm_tokens),
    }


def _write_atomic(path: Path, content: str, overwrite: bool) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.exists() and not overwrite:
        raise ValueError(f"output already exists: {path}; use --overwrite explicitly")
    handle = tempfile.NamedTemporaryFile(
        "w",
        encoding="utf-8",
        newline="\n",
        delete=False,
        dir=path.parent,
        prefix=path.name + ".",
        suffix=".tmp",
    )
    temporary = Path(handle.name)
    try:
        with handle:
            handle.write(content)
        _replace_file(temporary, path)
    finally:
        temporary.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, help="full NX302J baseline .config")
    parser.add_argument("--output", type=Path, help="new path for the patched .config")
    parser.add_argument("--overwrite", action="store_true", help="replace an existing output")
    parser.add_argument(
        "--verify",
        type=Path,
        help="verify an applied or post-olddefconfig .config without modifying it",
    )
    args = parser.parse_args(argv)
    try:
        if args.verify is not None:
            if args.input is not None or args.output is not None or args.overwrite:
                parser.error("--verify cannot be combined with --input/--output")
            summary = validate_config(args.verify.read_text(encoding="utf-8"))
            print("verified:", " ".join(f"{key}={value}" for key, value in summary.items()))
            return 0
        if args.input is None or args.output is None:
            parser.error("provide --input and --output, or --verify")
        if args.input.resolve() == args.output.resolve():
            parser.error("refusing in-place edit; keep the tested baseline unchanged")
        result = apply_config(args.input.read_text(encoding="utf-8"))
        _write_atomic(args.output, result, args.overwrite)
        summary = validate_config(result)
        print("applied:", args.output)
        print(summary)
        return 0
    except (OSError, ValueError) as error:
        parser.exit(2, f"error: {error}\n")


if __name__ == "__main__":
    raise SystemExit(main())
