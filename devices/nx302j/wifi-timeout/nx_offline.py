"""Filesystem primitives for strictly offline NX302J repair tools.

This module only reads and writes explicitly selected regular files below a
caller-supplied directory.  It never starts a process or opens a socket.
"""

from __future__ import annotations

import hashlib
import os
from pathlib import Path, PurePosixPath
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



class OfflineError(Exception):
    """A source or destination failed an offline safety check."""


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def resolve_root(root: Path | str) -> Path:
    """Return a canonical, real directory and reject roots such as ``/``."""

    supplied = Path(root)
    try:
        info = supplied.lstat()
    except FileNotFoundError as error:
        raise OfflineError(f"missing directory: {supplied}") from error
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISDIR(info.st_mode):
        raise OfflineError(f"expected a real directory: {supplied}")
    if getattr(os.path, "isjunction", lambda _: False)(supplied):
        raise OfflineError(f"junction root is not allowed: {supplied}")
    resolved = supplied.resolve(strict=True)
    if resolved.parent == resolved:
        raise OfflineError("filesystem root cannot be used as an offline tree")
    return resolved


def safe_path(
    root: Path,
    relative: str | PurePosixPath,
    *,
    create_parents: bool = False,
) -> Path:
    """Join a repository-relative POSIX path without traversing links."""

    if "\\" in str(relative) or "\x00" in str(relative):
        raise OfflineError(f"unsafe relative path: {relative}")
    rel = PurePosixPath(relative)
    if rel.is_absolute() or any(part in ("", ".", "..") for part in rel.parts):
        raise OfflineError(f"unsafe relative path: {relative}")
    if not rel.parts:
        raise OfflineError("empty relative path")
    current = root
    for index, part in enumerate(rel.parts):
        current = current / part
        if os.path.lexists(current):
            info = current.lstat()
            if stat.S_ISLNK(info.st_mode) or (
                getattr(os.path, "isjunction", lambda _: False)(current)
            ):
                raise OfflineError(f"link path component is not allowed: {current}")
            if index < len(rel.parts) - 1 and not stat.S_ISDIR(info.st_mode):
                raise OfflineError(f"path component is not a directory: {current}")
        elif create_parents and index < len(rel.parts) - 1:
            current.mkdir()
        else:
            raise OfflineError(f"missing path component: {current}")
    try:
        current.resolve(strict=False).relative_to(root)
    except ValueError as error:
        raise OfflineError(f"path escapes offline root: {relative}") from error
    return current


def read_regular(path: Path, limit: int = 16 * 1024 * 1024) -> bytes:
    """Read a non-linked regular file and detect replacement during open."""

    try:
        before = path.lstat()
    except FileNotFoundError as error:
        raise OfflineError(f"missing file: {path}") from error
    if stat.S_ISLNK(before.st_mode) or not stat.S_ISREG(before.st_mode):
        raise OfflineError(f"not a regular file: {path}")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    try:
        after = os.fstat(descriptor)
        if (after.st_dev, after.st_ino) != (before.st_dev, before.st_ino):
            raise OfflineError(f"file changed while opening: {path}")
        with os.fdopen(descriptor, "rb", closefd=False) as stream:
            data = stream.read(limit + 1)
    finally:
        os.close(descriptor)
    if len(data) > limit:
        raise OfflineError(f"file exceeds safety limit: {path}")
    return data


def file_mode(path: Path) -> int:
    info = path.lstat()
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        raise OfflineError(f"not a regular file: {path}")
    return stat.S_IMODE(info.st_mode)


def _sync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    try:
        descriptor = os.open(path, os.O_RDONLY)
    except OSError:
        return
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def write_exclusive(path: Path, data: bytes, mode: int = 0o600) -> None:
    flags = (
        os.O_WRONLY
        | os.O_CREAT
        | os.O_EXCL
        | getattr(os, "O_BINARY", 0)
        | getattr(os, "O_NOFOLLOW", 0)
    )
    descriptor = os.open(path, flags, mode)
    try:
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(descriptor)
    finally:
        os.close(descriptor)
    try:
        path.chmod(mode)
    except OSError:
        if os.name != "nt":
            raise


def replace_atomic(path: Path, data: bytes, mode: int) -> None:
    """Replace one regular file with a fully written sibling and ``os.replace``."""

    if stat.S_ISLNK(path.lstat().st_mode):
        raise OfflineError(f"refusing to replace link: {path}")
    descriptor, temporary_name = tempfile.mkstemp(
        prefix=f".{path.name}.nx-tmp-", dir=path.parent
    )
    temporary = Path(temporary_name)
    try:
        try:
            os.fchmod(descriptor, mode)
        except AttributeError:
            pass
        with os.fdopen(descriptor, "wb", closefd=False) as stream:
            stream.write(data)
            stream.flush()
            os.fsync(descriptor)
        os.close(descriptor)
        descriptor = -1
        _replace_file(temporary, path)
        if os.name != "nt":
            path.chmod(mode)
        _sync_directory(path.parent)
    finally:
        if descriptor >= 0:
            os.close(descriptor)
        temporary.unlink(missing_ok=True)


def cli_main(main) -> int:
    """Run a CLI callback without ever enabling bytecode writes."""

    try:
        return int(main() or 0)
    except OfflineError as error:
        print(f"error: {error}", file=sys.stderr)
        return 2
