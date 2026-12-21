"""Self-contained NX302J charge policy, CLI and boot-gate assembly inputs."""

from __future__ import annotations

from pathlib import Path


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]


def _normalized(path: Path) -> bytes:
    data = path.read_bytes().replace(b"\r\n", b"\n")
    return data if data.endswith(b"\n") else data + b"\n"


def charge_policy() -> bytes:
    """Return the NX302J native e5-charge controller module."""
    core = _normalized(HERE / "nx-charge.uc")
    if b"export function controller(" not in core or b"PKG = 'e5-charge'" not in core:
        raise ValueError("nx-charge.uc is not the native e5-charge controller")
    if b"/etc/config/mu300-charge" in core or b"PKG = 'mu300-charge'" in core:
        raise ValueError("nx-charge.uc still owns the legacy mu300-charge backend")
    return core


def charge_cli() -> bytes:
    """Return the thin CLI adapter importing e5-charge-core.uc."""
    cli = _normalized(HERE / "nx-charge-main.uc")
    if b"import { controller } from '/usr/libexec/e5-charge-core.uc';" not in cli:
        raise ValueError("nx-charge-main.uc must import e5-charge-core.uc")
    if b"export " in cli or b"function applyCharge(" in cli or b"PKG = 'e5-charge'" in cli:
        raise ValueError("nx-charge-main.uc must be a thin CLI adapter")
    return cli


def charger_gate() -> bytes:
    """Compose the shared power-key helpers with the NX302J 25 s boot gate."""
    source = (E5_ROOT / "devices/t551m/charge-mode.py").read_text(
        encoding="utf-8"
    ).replace("\r\n", "\n")
    helpers = (
        source[: source.index("def power_on_supply")]
        + source[source.index("def bitmap_has") : source.index("def open_display")]
        + source[source.index("def wait_for_power") : source.index("def shutdown_step")]
    )
    local = (HERE / "nx-charge-mode.py").read_text(encoding="utf-8").replace(
        "\r\n", "\n"
    )
    return (helpers + local).encode("utf-8")


def init_script() -> bytes:
    return (HERE / "nx-charge-mode.init").read_bytes()
