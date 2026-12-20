#!/usr/bin/env python3
"""Shared validation and UCI helpers for the NX302J charge boot gate."""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
from typing import Any


PROFILE = "nx302j"
SCHEMA = "nx302j-charge-boot-gate-candidate-v1"
UCI_PACKAGE = "e5-charge"
UCI_SECTION = "main"
UCI_OPTION = "nx_gate"
UCI_VALUE = "1"
REQUIRED_PATHS = frozenset(
    {
        "etc/init.d/nx-charge-mode",
        "etc/rc.d/S08nx-charge-mode",
        "opt/nx-e5/nx-charge-mode.py",
        "opt/nx-e5/nx-charge.uc",
        "usr/libexec/e5-charge-core.uc",
    }
)
PRESERVED_OPTIONS = ("enabled", "start", "stop", "paused", "full_once", "power_on")


class CandidateError(ValueError):
    """Candidate content or UCI state does not satisfy the fixed contract."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path) -> str:
    return sha256_bytes(path.read_bytes())


def safe_relative(value: str) -> PurePosixPath:
    path = PurePosixPath(value)
    if not value or path.is_absolute() or path.as_posix() != value:
        raise CandidateError(f"unsafe candidate path: {value!r}")
    if any(part in ("", ".", "..") for part in path.parts):
        raise CandidateError(f"unsafe candidate path: {value!r}")
    if "\\" in value or "\x00" in value:
        raise CandidateError(f"unsafe candidate path: {value!r}")
    return path


def _section_re():
    return re.compile(
        r"^\s*config\s+charge\s+['\"]?main['\"]?\s*(?:#.*)?$"
    )


def _next_section_re():
    return re.compile(r"^\s*config\s+\S+")


def _option_re():
    return re.compile(
        r"^\s*option\s+([A-Za-z0-9_]+)\s+"
        r"(?:'([^']*)'|\"([^\"]*)\"|([^\s#]+))"
        r"\s*(?:#.*)?$"
    )


def _line_body(line: str) -> str:
    return line.rstrip("\r\n")


def _newline_ending(line: str) -> str:
    if line.endswith("\r\n"):
        return "\r\n"
    if line.endswith("\n"):
        return "\n"
    return ""


def _main_section_bounds(lines: list[str]) -> tuple[int, int]:
    matcher = _section_re()
    next_section = _next_section_re()
    starts = [
        index
        for index, line in enumerate(lines)
        if matcher.fullmatch(_line_body(line))
    ]
    if len(starts) != 1:
        raise CandidateError(
            f"expected one config charge 'main' section, found {len(starts)}"
        )
    start = starts[0]
    end = len(lines)
    for index in range(start + 1, len(lines)):
        if next_section.match(_line_body(lines[index])):
            end = index
            break
    return start, end


def parse_uci_main(text: str) -> dict[str, str]:
    lines = text.splitlines(keepends=True)
    start, end = _main_section_bounds(lines)
    matcher = _option_re()
    options: dict[str, str] = {}
    for line in lines[start + 1 : end]:
        match = matcher.match(_line_body(line))
        if not match:
            continue
        key = match.group(1)
        value = next(
            group for group in match.groups()[1:] if group is not None
        )
        if key in options:
            raise CandidateError(f"duplicate e5-charge.main.{key}")
        options[key] = value
    return options


def validate_baseline_options(options: dict[str, str]) -> None:
    for key in ("enabled", "start", "stop", "power_on"):
        if key not in options:
            raise CandidateError(f"e5-charge.main.{key} is missing")
    for key in ("enabled", "paused", "full_once", "power_on", UCI_OPTION):
        if key in options and options[key] not in ("0", "1"):
            raise CandidateError(f"e5-charge.main.{key} is not 0 or 1")
    if options["enabled"] not in ("0", "1"):
        raise CandidateError("e5-charge.main.enabled is not 0 or 1")
    try:
        start = int(options["start"])
        stop = int(options["stop"])
    except ValueError as error:
        raise CandidateError("charge thresholds must be integers") from error
    if not 20 <= start <= 95:
        raise CandidateError("start threshold is outside 20..95")
    if not 50 <= stop <= 100:
        raise CandidateError("stop threshold is outside 50..100")
    if start >= stop:
        raise CandidateError("start threshold must be below stop threshold")


def render_uci_activation(text: str, value: str = UCI_VALUE) -> str:
    if value not in ("0", "1"):
        raise CandidateError("nx_gate activation value must be 0 or 1")
    before = parse_uci_main(text)
    validate_baseline_options(before)
    lines = text.splitlines(keepends=True)
    start, end = _main_section_bounds(lines)
    newline = "\r\n" if "\r\n" in text else "\n"
    if lines and not _newline_ending(lines[-1]):
        lines[-1] += newline
    existing_index = None
    indent = "\t"
    for index in range(start + 1, end):
        match = _option_re().match(_line_body(lines[index]))
        if not match:
            continue
        raw = lines[index]
        raw_indent = raw[: len(raw) - len(raw.lstrip(" \t"))]
        if raw_indent:
            indent = raw_indent
        if match.group(1) == UCI_OPTION:
            existing_index = index
            break
    if existing_index is None:
        end_line = lines[end - 1] if end > start + 1 else lines[start]
        if not _newline_ending(end_line):
            lines[end - 1] += newline
        insert_at = end
        while insert_at > start + 1 and not lines[insert_at - 1].strip():
            insert_at -= 1
        lines.insert(insert_at, f"{indent}option {UCI_OPTION} '{value}'{newline}")
    else:
        old_line = lines[existing_index]
        old_body = _line_body(old_line)
        match = re.match(
            r"^(?P<prefix>\s*option\s+nx_gate\s+)"
            r"(?P<quote>['\"]?)(?P<value>[^'\"\s#]+)(?P=quote)"
            r"(?P<tail>.*)$",
            old_body,
        )
        if not match:
            raise CandidateError("existing nx_gate option cannot be edited safely")
        quote = match.group("quote") or "'"
        lines[existing_index] = (
            match.group("prefix")
            + quote
            + value
            + quote
            + match.group("tail")
            + _newline_ending(old_line)
        )
    rendered = "".join(lines)
    after = parse_uci_main(rendered)
    if after.get(UCI_OPTION) != value:
        raise CandidateError("nx_gate readback mismatch after render")
    preserved_before = {
        key: option for key, option in before.items() if key != UCI_OPTION
    }
    preserved_after = {
        key: option for key, option in after.items() if key != UCI_OPTION
    }
    if preserved_after != preserved_before:
        raise CandidateError("UCI render changed unrelated charge options")
    return rendered


def load_manifest(candidate_dir: Path) -> dict[str, Any]:
    manifest_path = candidate_dir / "manifest.json"
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise CandidateError(f"candidate manifest is unreadable: {error}") from error
    if not isinstance(manifest, dict):
        raise CandidateError("candidate manifest must be an object")
    if manifest.get("schema") != SCHEMA or manifest.get("profile") != PROFILE:
        raise CandidateError("candidate schema or profile mismatch")
    files = manifest.get("files")
    if not isinstance(files, list):
        raise CandidateError("candidate manifest files must be a list")
    names = []
    for item in files:
        if not isinstance(item, dict):
            raise CandidateError("candidate file entry must be an object")
        relative = safe_relative(item.get("path", "")).as_posix()
        names.append(relative)
    if len(names) != len(set(names)):
        raise CandidateError("candidate manifest has duplicate paths")
    if set(names) != REQUIRED_PATHS:
        raise CandidateError(
            "candidate file set mismatch: "
            + ", ".join(sorted(set(names) ^ REQUIRED_PATHS))
        )
    uci = manifest.get("uci")
    if not isinstance(uci, dict):
        raise CandidateError("candidate manifest uci metadata is missing")
    if (
        uci.get("package") != UCI_PACKAGE
        or uci.get("section") != UCI_SECTION
        or uci.get("option") != UCI_OPTION
        or uci.get("value") != UCI_VALUE
    ):
        raise CandidateError("candidate UCI metadata does not match the contract")
    return manifest


def verify_candidate(candidate_dir: Path) -> tuple[dict[str, Any], dict[str, Any]]:
    candidate_dir = candidate_dir.resolve()
    manifest = load_manifest(candidate_dir)
    files: dict[str, Any] = {}
    root = candidate_dir / "root"
    for item in manifest["files"]:
        relative = safe_relative(item["path"])
        path = root.joinpath(*relative.parts)
        item_type = item.get("type")
        if item_type == "file":
            if path.is_symlink() or not path.is_file():
                raise CandidateError(f"candidate file missing: {relative}")
            data = path.read_bytes()
            if len(data) != item.get("size"):
                raise CandidateError(f"candidate size mismatch: {relative}")
            if sha256_bytes(data) != item.get("sha256"):
                raise CandidateError(f"candidate digest mismatch: {relative}")
            mode_text = item.get("mode")
            if not isinstance(mode_text, str) or not re.fullmatch(
                r"0[0-7]{3}", mode_text
            ):
                raise CandidateError(f"candidate mode invalid: {relative}")
            mode = int(mode_text, 8)
            if mode & 0o022 or not mode & 0o444:
                raise CandidateError(f"candidate mode unsafe: {relative}")
        elif item_type == "symlink":
            if not path.is_symlink():
                raise CandidateError(f"candidate symlink missing: {relative}")
            target = item.get("target")
            if not isinstance(target, str) or os.readlink(path) != target:
                raise CandidateError(f"candidate symlink target mismatch: {relative}")
            link = PurePosixPath(target)
            if link.is_absolute():
                raise CandidateError(f"absolute candidate symlink: {relative}")
            resolved = PurePosixPath(
                os.path.normpath(str(relative.parent / link))
            )
            if resolved.as_posix() == ".." or resolved.as_posix().startswith("../"):
                raise CandidateError(f"escaping candidate symlink: {relative}")
        else:
            raise CandidateError(f"unsupported candidate entry type: {relative}")
        files[relative.as_posix()] = item
    return manifest, files


def mode_of(path: Path) -> int:
    return stat.S_IMODE(path.stat().st_mode)


def entry_matches(path: Path, item: dict[str, Any]) -> bool:
    if item["type"] == "symlink":
        return path.is_symlink() and os.readlink(path) == item["target"]
    if path.is_symlink() or not path.is_file():
        return False
    if os.name != "nt" and mode_of(path) != int(item["mode"], 8):
        return False
    return sha256_file(path) == item["sha256"]

