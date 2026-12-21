"""Stage the upstream e5-charge RPC with the NX302J board dispatch.

The upstream rpcd shim is installed byte-for-byte. Its Python module is based
on the upstream implementation and receives only the minimal NX302J dispatch
that forwards to ``/usr/libexec/e5-charge-cli.uc`` and the shared board policy
in ``/usr/libexec/e5-charge-core.uc``.
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent
NX_DIR = HERE.parent
E5_ROOT = NX_DIR.parents[1]
UPSTREAM_ROOT = E5_ROOT / "openwrt/luci-app-t551m"
UPSTREAM_RPCD = UPSTREAM_ROOT / "root/usr/libexec/rpcd/e5-charge"
UPSTREAM_E5_CHARGE = UPSTREAM_ROOT / "root/usr/lib/e5/e5_charge.py"
CLI_SOURCE = HERE / "nx-charge-main.uc"

CORE_PATH = "usr/libexec/e5-charge-core.uc"
CLI_PATH = "usr/libexec/e5-charge-cli.uc"
COMPAT_POLICY_PATH = "opt/nx-e5/nx-charge.uc"
E5_CHARGE_PATH = "usr/lib/e5/e5_charge.py"
RPCD_PATH = "usr/libexec/rpcd/e5-charge"

NX_EXTENSION = """# NX302J board dispatch extension. The upstream implementation above is
# retained unchanged for every other device profile.
import json

NX_PROFILE = Path('/etc/e5/device-profile')
NX_UCODE = '/usr/bin/ucode'
NX_CLI = '/usr/libexec/e5-charge-cli.uc'
NX_FLOCK = '/usr/bin/flock'
NX_LOCK = '/run/e5-charge.lock'
NX_SERVICE = '/etc/init.d/e5-charge'
NX302J = read(NX_PROFILE) == 'nx302j'
_upstream_dispatch = dispatch


def _nx_call(argv, locked):
    try:
        result = run(argv)
    except BlockingIOError:
        return {'ok': False, 'error': 'charge_busy'}
    except (OSError, subprocess.SubprocessError):
        return {'ok': False, 'error': 'charge_unavailable'}
    output = result.stdout
    if not output:
        if locked and result.returncode == 1:
            return {'ok': False, 'error': 'charge_busy'}
        return {'ok': False, 'error': 'charge_unavailable'}
    try:
        parsed = json.loads(output)
    except (TypeError, ValueError):
        return {'ok': False, 'error': 'charge_unavailable'}
    if not isinstance(parsed, dict):
        return {'ok': False, 'error': 'charge_unavailable'}
    return parsed


def _nx_configure(data):
    if not isinstance(data, dict):
        raise ValueError('charge_invalid')
    enabled = integer(data.get('enabled'), 0, 1)
    start = integer(data.get('start'), 20, 95)
    stop = integer(data.get('stop'), 50, 100)
    if start >= stop:
        raise ValueError('charge_threshold_order')
    arguments = ['configure', str(enabled), str(start), str(stop)]
    power_on = data.get('power_on')
    if power_on is not None and power_on != '':
        arguments.append(str(integer(power_on, 0, 1)))
    return arguments


def _nx_reload():
    try:
        result = run([NX_SERVICE, 'reload'])
    except (OSError, subprocess.TimeoutExpired):
        return {'ok': False, 'saved': True, 'error': 'charge_reload_failed'}
    if result.returncode:
        return {'ok': False, 'saved': True, 'error': 'charge_reload_failed'}
    return None


def _nx_dispatch(method, data):
    if method == 'get':
        return _nx_call([NX_UCODE, NX_CLI, 'get'], locked=False)
    if method == 'configure':
        arguments = _nx_configure(data)
    elif method == 'full_once':
        arguments = ['full_once']
    elif method == 'pause':
        arguments = ['pause']
    elif method == 'resume':
        arguments = ['resume']
    else:
        raise ValueError('charge_invalid')
    result = _nx_call(
        [NX_FLOCK, '-n', NX_LOCK, NX_UCODE, NX_CLI, *arguments],
        locked=True,
    )
    if result.get('ok') is not True:
        return result
    # The resident controller owns a cached UCI cursor. Restart it through the
    # upstream service hook after a successful write so the next tick applies
    # the committed policy instead of reverting to its pre-write snapshot.
    failure = _nx_reload()
    if failure is not None:
        return failure
    return result


if NX302J:
    METHODS = {**METHODS, 'pause': {}, 'resume': {}}


def dispatch(method, data):
    if NX302J:
        return _nx_dispatch(method, data)
    return _upstream_dispatch(method, data)
"""


def render_policy(policy: bytes) -> bytes:
    """Validate and return the native controller without a second policy patch."""
    if not isinstance(policy, bytes):
        raise TypeError("policy must be bytes")
    text = policy.decode("utf-8")
    if "export function controller(" not in text:
        raise ValueError("charge policy lacks the native e5-charge controller")
    if "PKG = 'e5-charge'" not in text:
        raise ValueError("charge policy must use UCI e5-charge")
    if "MU300_CHARGE_" in text or "/run/mu300/" in text:
        raise ValueError("charge policy still contains legacy MU300 paths")
    return policy


def _native_init() -> bytes:
    source = E5_ROOT / "openwrt/overlay/etc/init.d/e5-charge"
    if not source.is_file():
        raise ValueError("native e5-charge init script is unavailable")
    return source.read_bytes().replace(b"\r\n", b"\n")


def _native_wrapper() -> bytes:
    source = E5_ROOT / "openwrt/overlay/usr/libexec/e5-charge"
    if not source.is_file():
        raise ValueError("native e5-charge daemon wrapper is unavailable")
    return source.read_bytes().replace(b"\r\n", b"\n")


def _render_cli() -> bytes:
    """Return the thin standalone adapter that imports the native controller."""
    if not CLI_SOURCE.is_file():
        raise ValueError("native e5-charge CLI adapter source is unavailable")
    cli = CLI_SOURCE.read_bytes().replace(b"\r\n", b"\n")
    if not cli.endswith(b"\n"):
        cli += b"\n"
    if b"import { controller } from '/usr/libexec/e5-charge-core.uc';" not in cli:
        raise ValueError("CLI adapter does not import e5-charge-core.uc")
    if b"export " in cli or b"function applyCharge(" in cli or b"PKG = 'e5-charge'" in cli:
        raise ValueError("CLI adapter must not contain a second charge policy")
    return cli


def _upstream_rpcd() -> bytes:
    """Return the upstream rpcd shim without rewriting a single byte."""
    if not UPSTREAM_RPCD.is_file():
        raise ValueError("upstream e5-charge rpcd shim is unavailable")
    data = UPSTREAM_RPCD.read_bytes().replace(b"\r\n", b"\n")
    if not data:
        raise ValueError("upstream e5-charge rpcd shim is empty")
    return data


def _render_e5_charge() -> bytes:
    """Append the minimal NX302J dispatch to the upstream Python module."""
    if not UPSTREAM_E5_CHARGE.is_file():
        raise ValueError("upstream e5_charge.py is unavailable")
    baseline = UPSTREAM_E5_CHARGE.read_bytes().replace(b"\r\n", b"\n")
    if b"METHODS = " not in baseline or b"def dispatch(" not in baseline:
        raise ValueError("upstream e5_charge.py lacks METHODS/dispatch")
    if not baseline.endswith((b"\n", b"\r")):
        baseline += b"\n"
    newline = b"\r\n" if b"\r\n" in baseline else b"\n"
    extension = NX_EXTENSION.encode("utf-8")
    if newline == b"\r\n":
        extension = extension.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
    return baseline + newline + extension


def files(policy: bytes) -> dict[str, tuple[bytes, int]]:
    """Return the upstream e5-charge RPC plus the NX302J board policy."""
    policy = render_policy(policy)
    cli = _render_cli()
    items = {
        CORE_PATH: (policy, 0o644),
        CLI_PATH: (cli, 0o644),
        COMPAT_POLICY_PATH: (cli, 0o644),
        E5_CHARGE_PATH: (_render_e5_charge(), 0o644),
        "usr/libexec/e5-charge": (_native_wrapper(), 0o755),
        "etc/init.d/e5-charge": (_native_init(), 0o755),
        RPCD_PATH: (_upstream_rpcd(), 0o755),
    }
    return items
