#!/usr/bin/env python3
"""Build the reproducible NX302J charge boot gate deployment candidate."""

from __future__ import annotations

import argparse
import gzip
import hashlib
import io
import json
import os
from pathlib import Path
import runpy
import shutil
import sys
import tarfile


HERE = Path(__file__).resolve().parent
WORKSPACE = HERE.parents[3]
NX_DIR = HERE.parent
NATIVE_DIR = WORKSPACE / "tools" / "nx-display"
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
if str(NATIVE_DIR) not in sys.path:
    sys.path.insert(0, str(NATIVE_DIR))

from candidate_lib import (  # noqa: E402
    PROFILE,
    SCHEMA,
    UCI_OPTION,
    UCI_PACKAGE,
    UCI_SECTION,
    UCI_VALUE,
    render_uci_activation,
    sha256_bytes,
    sha256_file,
)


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


PINNED = {
    "gate": "951553fd55ff2997594e815de5097ddc0e3bdc971005ca32386f7186201bbde0",
    "init": "9b3f88e6b8563191fe41461437ae639a6e1c2f3d7d668824271b87349b9dc11b",
    "raw_policy": "5f8ace40b4f54425f703c9b4da9b553aa6dd1fb24c834d83fd9ebdb59b9cd229",
    "patched_policy": "5f8ace40b4f54425f703c9b4da9b553aa6dd1fb24c834d83fd9ebdb59b9cd229",
    "cli": "a15a76fa6b3c79232b5fd51349ca369a1572167ad9913fed75126cefa25cd86c",
    "uci_baseline": "49348890c90e05b5ecc4d0695ba3b44eaaa83cca6b7e419c9aaff6082ffed112",
}

OBSERVED_UCI = (
    "config charge 'main'\n"
    "\toption power_on '0'\n"
    "\toption enabled '1'\n"
    "\toption stop '80'\n"
    "\toption start '70'\n"
    "\toption full_once '0'\n"
    "\toption paused '0'\n"
)


def _atomic_write(path: Path, data: bytes, mode: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_name(f".{path.name}.tmp-{os.getpid()}")
    with temporary.open("wb") as stream:
        stream.write(data)
        stream.flush()
        os.fsync(stream.fileno())
    os.chmod(temporary, mode)
    _replace_file(temporary, path)


def _write_if_changed(path: Path, data: bytes, mode: int) -> None:
    if path.is_file() and not path.is_symlink():
        if path.read_bytes() == data and (os.name == "nt" or int(path.stat().st_mode & 0o777) == mode):
            return
    _atomic_write(path, data, mode)


def _write_symlink(path: Path, target: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_symlink() and os.readlink(path) == target:
        return
    if os.path.lexists(path):
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        else:
            path.unlink()
    os.symlink(target, path)


def build(candidate_dir: Path) -> dict:
    candidate_dir = candidate_dir.resolve()
    native = runpy.run_path(str(NATIVE_DIR / "build_native_ui.py"))
    charge_rpc = runpy.run_path(str(NX_DIR / "charge-rpc" / "stage.py"))
    gate = native["charger_gate"]()
    init = (NATIVE_DIR / "nx-charge-mode.init").read_bytes()
    raw_policy = native["charge_policy"]()
    patched_policy = charge_rpc["render_policy"](raw_policy)
    if (b"MU300_CHARGE_" in patched_policy
            or b"/run/mu300/device" in patched_policy):
        raise ValueError(
            "candidate e5-charge-core.uc still contains legacy MU300 paths"
        )
    cli = native["charge_cli"]()
    inputs = {
        "gate": sha256_bytes(gate),
        "init": sha256_bytes(init),
        "raw_policy": sha256_bytes(raw_policy),
        "patched_policy": sha256_bytes(patched_policy),
        "cli": sha256_bytes(cli),
        "uci_baseline": sha256_bytes(OBSERVED_UCI.encode("utf-8")),
    }
    for name in ("gate", "init", "raw_policy", "patched_policy", "cli", "uci_baseline"):
        if inputs[name] != PINNED[name]:
            raise ValueError(
                f"pinned input changed for {name}: expected {PINNED[name]}, "
                f"got {inputs[name]}"
            )
    root = candidate_dir / "root"
    if candidate_dir.exists():
        if candidate_dir == HERE:
            raise ValueError("refusing to use the source directory as candidate output")
        shutil.rmtree(candidate_dir)
    root.mkdir(parents=True)
    entries = [
        ("opt/nx-e5/nx-charge-mode.py", "file", gate, 0o755),
        ("opt/nx-e5/nx-charge.uc", "file", cli, 0o644),
        ("usr/libexec/e5-charge-core.uc", "file", patched_policy, 0o644),
        ("etc/init.d/nx-charge-mode", "file", init, 0o755),
    ]
    files = []
    for relative, kind, data, mode in entries:
        if kind != "file":
            continue
        path = root.joinpath(*relative.split("/"))
        _write_if_changed(path, data, mode)
        files.append(
            {
                "path": relative,
                "type": "file",
                "mode": f"0{mode:o}"[-4:],
                "size": len(data),
                "sha256": sha256_bytes(data),
            }
        )
    link_relative = "etc/rc.d/S08nx-charge-mode"
    link_target = "../init.d/nx-charge-mode"
    _write_symlink(root.joinpath(*link_relative.split("/")), link_target)
    files.append(
        {
            "path": link_relative,
            "type": "symlink",
            "target": link_target,
        }
    )
    files.sort(key=lambda item: item["path"])
    baseline_text = OBSERVED_UCI
    activation_text = render_uci_activation(baseline_text, UCI_VALUE)
    uci_dir = candidate_dir / "uci"
    uci_dir.mkdir(parents=True)
    (uci_dir / "e5-charge.baseline").write_bytes(baseline_text.encode("utf-8"))
    (uci_dir / "e5-charge.activation").write_bytes(
        activation_text.encode("utf-8")
    )
    manifest = {
        "schema": SCHEMA,
        "profile": PROFILE,
        "inputs": {
            "gate_composed_from": [
                "tools/nx-display/nx-charge-mode.py",
                "e5-linux/devices/t551m/charge-mode.py",
            ],
            "policy_patched_from": [
                "tools/nx-display/build_native_ui.py:charge_policy",
                "e5-linux/devices/nx302j/charge-rpc/stage.py:render_policy",
            ],
            "cli_adapter_from": [
                "tools/nx-display/nx-charge-main.uc",
                "e5-linux/devices/nx302j/charge-rpc/stage.py:_render_cli",
            ],
            "sha256": inputs,
        },
        "files": files,
        "uci": {
            "package": UCI_PACKAGE,
            "section": UCI_SECTION,
            "option": UCI_OPTION,
            "value": UCI_VALUE,
            "observed_baseline": str(
                Path("uci") / "e5-charge.baseline"
            ).replace("\\", "/"),
            "activation_preview": str(
                Path("uci") / "e5-charge.activation"
            ).replace("\\", "/"),
            "preserve": [
                "enabled",
                "start",
                "stop",
                "paused",
                "full_once",
                "power_on",
            ],
        },
    }
    manifest_bytes = (
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
    ).encode("utf-8")
    (candidate_dir / "manifest.json").write_bytes(manifest_bytes)
    sums = []
    for item in files:
        if item["type"] == "file":
            sums.append(
                f"{item['sha256']}  root/{item['path']}\n"
            )
        else:
            sums.append(
                f"symlink -> {item['target']}  root/{item['path']}\n"
            )
    sums.append(f"{sha256_bytes(manifest_bytes)}  manifest.json\n")
    (candidate_dir / "SHA256SUMS").write_text(
        "".join(sorted(sums)), encoding="utf-8", newline="\n"
    )
    archive_path = candidate_dir / "nx302j-charge-boot-gate-candidate.tgz"
    archive_members = [
        ("manifest.json", "file", manifest_bytes, 0o644)
    ]
    for relative, _kind, data, mode in entries:
        archive_members.append((f"root/{relative}", "file", data, mode))
    archive_members.append(
        (
            f"root/{link_relative}",
            "symlink",
            link_target.encode("utf-8"),
            0o777,
        )
    )
    _write_tar_gz(archive_path, archive_members)
    archive_digest = sha256_file(archive_path)
    (candidate_dir / "package.sha256").write_text(
        f"{archive_digest}  {archive_path.name}\n", encoding="ascii", newline="\n"
    )
    return {
        "candidate": str(candidate_dir),
        "archive": str(archive_path),
        "archive_sha256": archive_digest,
        "manifest_sha256": sha256_bytes(manifest_bytes),
        "inputs": inputs,
    }


def _write_tar_gz(
    path: Path, members: list[tuple[str, str, bytes, int]]
) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as archive:
        for name, kind, data, mode in sorted(members):
            info = tarfile.TarInfo(name)
            info.mode = mode
            info.uid = 0
            info.gid = 0
            info.uname = "root"
            info.gname = "root"
            info.mtime = 0
            if kind == "symlink":
                info.type = tarfile.SYMTYPE
                info.linkname = data.decode("utf-8")
                info.size = 0
                archive.addfile(info)
            elif kind == "file":
                info.type = tarfile.REGTYPE
                info.size = len(data)
                archive.addfile(info, io.BytesIO(data))
            else:
                raise ValueError(f"unsupported archive member kind: {kind}")
    with path.open("wb") as raw:
        with gzip.GzipFile(fileobj=raw, mode="wb", mtime=0, filename="") as gz:
            gz.write(buffer.getvalue())


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--out",
        type=Path,
        default=HERE / "candidate",
        help="candidate output directory",
    )
    args = parser.parse_args()
    result = build(args.out)
    print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

