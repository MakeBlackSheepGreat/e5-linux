#!/usr/bin/env python3
"""Build the pinned ufi-vroot helper from third_party/ufi-tools-openwrt."""
from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess

TOP = Path(__file__).resolve().parents[1]
PLUGIN = TOP / 'third_party/ufi-tools-openwrt'
TARGET = 'aarch64-unknown-linux-musl'
OUT = TOP / 'out/ufi-vroot'


def digest(path: Path) -> str:
    h = hashlib.sha256()
    with path.open('rb') as stream:
        while chunk := stream.read(1024 * 1024):
            h.update(chunk)
    return h.hexdigest()


def source_digest(root: Path) -> str:
    h = hashlib.sha256()
    files = sorted(
        path for path in root.rglob('*')
        if path.is_file() and 'target' not in path.relative_to(root).parts
    )
    for path in files:
        h.update(path.relative_to(root).as_posix().encode('utf-8'))
        h.update(b'\0')
        h.update(hashlib.sha256(path.read_bytes()).digest())
    return h.hexdigest()


def validate_elf(path: Path) -> None:
    data = path.read_bytes()
    if (len(data) < 64 or data[:4] != b'\x7fELF' or data[4] != 2
            or data[5] != 1 or struct.unpack_from('<H', data, 18)[0] != 183):
        raise ValueError('ufi-vroot is not an executable aarch64 ELF')


def cargo_command() -> str:
    for candidate in (
        os.environ.get('CARGO'),
        shutil.which('cargo'),
        str(Path.home() / '.cargo/bin/cargo'),
    ):
        if candidate and Path(candidate).is_file():
            return candidate
    raise RuntimeError('cargo is required to build ufi-vroot (set CARGO)')


def build(cargo: str | None = None) -> Path:
    source = PLUGIN / 'vroot'
    if not (source / 'Cargo.toml').is_file():
        raise ValueError('Pinned UFI-TOOLS plugin submodule is not initialized')
    source_hash = source_digest(source)
    output = OUT / 'ufi-vroot'
    metadata_path = OUT / 'ufi-vroot.build.json'
    if output.is_file() and metadata_path.is_file():
        try:
            saved = json.loads(metadata_path.read_text(encoding='utf-8'))
            validate_elf(output)
            if (saved.get('source_sha256') == source_hash
                    and saved.get('binary_sha256') == digest(output)
                    and saved.get('target') == TARGET):
                return output
        except (OSError, ValueError, json.JSONDecodeError):
            pass
    cargo = cargo or cargo_command()
    env = os.environ.copy()
    # Let the plugin's .cargo/config.toml choose rust-lld and static musl.
    env.pop('RUSTFLAGS', None)
    env.pop('CARGO_TARGET_AARCH64_UNKNOWN_LINUX_MUSL_LINKER', None)
    result = subprocess.run(
        [cargo, 'build', '--release', '--offline', '--target', TARGET],
        cwd=source, env=env, capture_output=True, text=True,
    )
    if result.returncode:
        raise RuntimeError(
            'Could not build aarch64 UFI vroot (install rust target '
            + TARGET + '):\n' + result.stderr[-4000:]
        )
    built = source / 'target' / TARGET / 'release/ufi-vroot'
    validate_elf(built)
    OUT.mkdir(parents=True, exist_ok=True)
    temporary = output.with_name(output.name + '.tmp')
    shutil.copyfile(built, temporary)
    temporary.chmod(0o755)
    temporary.replace(output)
    metadata = {
        'schema': 1,
        'target': TARGET,
        'source_sha256': source_hash,
        'binary_sha256': digest(output),
    }
    metadata_path.write_text(
        json.dumps(metadata, separators=(',', ':')) + '\n',
        encoding='utf-8',
    )
    return output


if __name__ == '__main__':
    print(build())
