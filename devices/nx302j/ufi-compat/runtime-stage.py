#!/usr/bin/env python3
"""Stage the pinned UFI-TOOLS runtime into an offline NX302J OpenWrt root.

This helper uses only the Python standard library. It reads the fixed overlay
sources in this checkout, validates their pinned hashes and regular-file types,
then installs the runtime into an explicit offline root without invoking WSL,
a Linux shell, a network service, or a device.
"""
from __future__ import annotations

import argparse
import getpass
import hashlib
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import stat
import sys
import tempfile


def _replace_file(source, target):
    """Atomic replace on POSIX, copy fallback for Windows offline tests."""
    if os.name == "nt":
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass
        return
    os.replace(source, target)


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
SOURCE_OVERLAY = E5_ROOT / "rootfs" / "overlay"

PROFILE = "nx302j"
PROFILE_PATH = "etc/e5/device-profile"

PACKAGE_TREE = "usr/lib/ufi-tools/ufitools"
WWW_TREE = "usr/share/ufi-tools/www"
SHIM_TREE = "usr/share/ufi-tools/www-linux"
LAUNCHER = "usr/bin/ufi-tools"
SOURCE_CONFIG = "var/lib/ufi-tools/config.json"
SOURCE_TREES = (PACKAGE_TREE, WWW_TREE, SHIM_TREE)
SOURCE_SINGLES = (LAUNCHER, SOURCE_CONFIG)

TARGET_PYTHONPATH = "/usr/lib/ufi-tools"
TARGET_DATA_DIR = "/etc/ufi-tools"
TARGET_WWW = "/usr/share/ufi-tools/www"
TARGET_SHIM = "/usr/share/ufi-tools/www-linux"
TARGET_CONFIG_DIR = "etc/ufi-tools"
TARGET_CONFIG = TARGET_CONFIG_DIR + "/config.json"
TARGET_INIT = "etc/init.d/ufi-tools"
TARGET_LAUNCHER = "usr/libexec/nx302j/ufi-tools-launch.py"
TARGET_LAUNCHER_ABS = "/" + TARGET_LAUNCHER

TOKEN_ENV = "UFI_TOOLS_TOKEN_SHA256"
DEFAULT_WEAK_TOKEN_SHA256 = (
    "8c6976e5b5410415bde908bd4dee15dfb167a9c873fc4bb8a81f6f2ab448a918"
)

BINARY_SUFFIXES = frozenset(
    {".webp", ".jpg", ".jpeg", ".png", ".gif", ".ico", ".woff", ".woff2", ".ttf", ".otf"}
)
_HEX64 = re.compile(r"^[0-9a-f]{64}$", re.ASCII)

# LF-normalized SHA-256 of every fixed source file in the checkout.
SOURCE_SHA256 = {
    "usr/bin/ufi-tools": "163ecd3a54af58c49c86714d6fb3d155969d51ad33467a59a117b5b17c74cc1a",
    "usr/lib/ufi-tools/ufitools/__init__.py": "514b8fc3e7899f8f529ae101ae09af33d53398cfdbc74ee4970c55546bdf7062",
    "usr/lib/ufi-tools/ufitools/__main__.py": "803a11bd1a4b3a000c99301f552c28638f72a22ae2bb1673f9e87024fb57b58f",
    "usr/lib/ufi-tools/ufitools/api/__init__.py": "a60c5d68eecec76369e50c1b5a50bbd1625d11d66edd7d4f9506dc5012ac9ce7",
    "usr/lib/ufi-tools/ufitools/api/at_api.py": "14eb481bcf504b432d422bd8bac99d89620d8c300d86024cea6c8b6cb24882b1",
    "usr/lib/ufi-tools/ufitools/api/base.py": "8c6778ecd0666a000df23e15bab6df98b6c9d0f2eb22aa2bec676a13a943c770",
    "usr/lib/ufi-tools/ufitools/api/config_api.py": "cd903c36ef62faf0507e136f9e5d6423b6ad7997e9b5c644460daf382834aa43",
    "usr/lib/ufi-tools/ufitools/api/control_api.py": "3c2b857fb8dd27fbffe2ef2284cf990e1d09079145cfaf435d7cf671f5555562",
    "usr/lib/ufi-tools/ufitools/api/media_api.py": "1d9e9816afbe4a97156814884808f287e41d62dacea751a76e52a15fd9bdfe10",
    "usr/lib/ufi-tools/ufitools/api/misc_api.py": "0cab293d11ebe191882ad8d194fa6657095c17571d80b4f64378df0438c74f38",
    "usr/lib/ufi-tools/ufitools/api/proxy_api.py": "977159714f6b71dcf4ca455fb5929bc556145375646e149dfb40cf527d855f93",
    "usr/lib/ufi-tools/ufitools/api/shell_api.py": "a910b571c3fe94891100f713713cc4c9b6213d9fa1e94b0d2ed5e198d9f23f18",
    "usr/lib/ufi-tools/ufitools/api/task_api.py": "6de963dad172917e8b60ae74d62a81f2e14d82cf177e5287471250b21d7aed56",
    "usr/lib/ufi-tools/ufitools/api/ui_compat.py": "5dcd4f92c77111e7155fc87dbd7657ec3fcc61dafb963ec96876d2769a0c77d5",
    "usr/lib/ufi-tools/ufitools/app.py": "436e2d1b3774b51a634b11db0b1a4ea87522f9e9d5ffc9454f7846cd79365a17",
    "usr/lib/ufi-tools/ufitools/at.py": "c8abeaa3388a7367e2c2aab0f8657b2ef82dffec4a0a5d723ae3abd791ca7fa9",
    "usr/lib/ufi-tools/ufitools/auth.py": "faf27845f66d9646f4486258cbf691fc140a9d1a826d76f3977dfd7f9804ef95",
    "usr/lib/ufi-tools/ufitools/cli.py": "abce5399ed1bd8b3d9838f9ba024947b501efc9b794eb4473ffc0e5b1b1115a3",
    "usr/lib/ufi-tools/ufitools/config.py": "9828a92965132bbc7bc94e5fe41fad5bc5b5054654809a5d5aeba0d3917c531f",
    "usr/lib/ufi-tools/ufitools/control.py": "62341cb44f2d2d8ba5b50aaf177e82b94bceb2b3e6172db1645b23d5906ea62b",
    "usr/lib/ufi-tools/ufitools/forward.py": "f4bdb6bbc809e12e7afbafd853644d264db185cff6685e990db65c91788368b9",
    "usr/lib/ufi-tools/ufitools/httpd.py": "53136f8495d683159ef99af0f6c021a9a146c4d31fd0a29211622c1d4de3d129",
    "usr/lib/ufi-tools/ufitools/modem.py": "035e4cf5c2b22d379573c3f84a97ec32a1210755b3d22f49a2217ccb4b41551f",
    "usr/lib/ufi-tools/ufitools/req.py": "5c9c42302f316e6eb0f2bec6986ec4f376196e7a1490f83861cf38a9df266491",
    "usr/lib/ufi-tools/ufitools/shell.py": "185266448972620faa0aca0767552791caec9bfa4efd0e98fdf0707f54cb0527",
    "usr/lib/ufi-tools/ufitools/store.py": "fb43693601486b8fcc2aa5231c16a86a8a3148c664d00b5945777a3cd191feac",
    "usr/lib/ufi-tools/ufitools/sysinfo.py": "da88ff54b098b0e257d91efdce7dc90f05ced20aa807e84093014ecfae14dc96",
    "usr/lib/ufi-tools/ufitools/tasks.py": "af72cdd3b43dec159b61036b37d83913974ba321692aa32490293a81d12ccf5a",
    "usr/lib/ufi-tools/ufitools/traffic.py": "075abd1e278ccd0c7fb5b1e7167670f8b04a358aaf834ece0630a22833fe46b9",
    "usr/lib/ufi-tools/ufitools/uifields.py": "bccd6a302bfd27725fac6aef5a1b489d452a17c406390df057fef15e3f11aa15",
    "usr/share/ufi-tools/www-linux/ufi-linux-shim.js": "99e20da62c94d1fc82ba94f4e276040f6c2cc4a572a513a6155cb57934a79d90",
    "usr/share/ufi-tools/www/favicon.webp": "f50d36d311237aa1775e11686091c522cc150a3fa21d9aaff451e5c27ed9ee52",
    "usr/share/ufi-tools/www/icons/icon-192.webp": "9769c3a6621b448b69d8c88a0c6b0a5a2f15446db691da791bf6f75308070011",
    "usr/share/ufi-tools/www/icons/icon-512.webp": "f50d36d311237aa1775e11686091c522cc150a3fa21d9aaff451e5c27ed9ee52",
    "usr/share/ufi-tools/www/img/donate.jpg": "ff3dfcfdee1735c2a345e1287077c1859bd7ce49f3abda1b5b08b6528b80022b",
    "usr/share/ufi-tools/www/index.html": "4cb63064f1d9990a23b4b08eda072bbd51b675bc122412754d9f077b2cc3937b",
    "usr/share/ufi-tools/www/lang/en.json": "60b5bc26599e87de3f5851f95772e5d4c095baeec5db003f0f23e4d80422f903",
    "usr/share/ufi-tools/www/lang/ja.json": "ac8aca5ae5aa05ec213c7c4bf6a0f4501278094a547deee956f33501feaafc89",
    "usr/share/ufi-tools/www/lang/vi.json": "6987cef0952512a27b7a5994d59c0df3d251eb53d48845562d84fc674cae11d4",
    "usr/share/ufi-tools/www/lang/zh.json": "1a50c7a37ba7aeaa85aefaafcd96e120b3cdcc8230de1f6fac8e6fafe6e00616",
    "usr/share/ufi-tools/www/manifest.json": "b2d42ea5bed5a80b326d3db213a76933f0b22f2ece0feee8591df1e3634a3743",
    "usr/share/ufi-tools/www/robots.txt": "633b9a99b105e86a49242f916b070566f4a4448139d8accf0e613b3b8b3bc4c9",
    "usr/share/ufi-tools/www/script/charts.js": "502837f93e8108824769d78da1cc1456e2b2698897e8d1bd237199322a00a081",
    "usr/share/ufi-tools/www/script/draglist.js": "5017ab0324c45d0e202735a0d43cf3cca0ff740b134ba1e043bbcdde469118d2",
    "usr/share/ufi-tools/www/script/i18n.js": "45b6fbd93ffe29c5f3098e3d27412c6300ab632e43753e86896733b88faa187e",
    "usr/share/ufi-tools/www/script/lib/chart.js": "bce154080959c574be0bb6b1a924ff32f08ebc6ff460c159171f51c53802c844",
    "usr/share/ufi-tools/www/script/lib/crypto.js": "eb95161654a150000bf4dc760d7a9cfc8dfe32d475efcbd9fb079b9cac40574f",
    "usr/share/ufi-tools/www/script/lib/filesaver.js": "2a27a4490c4f22467d6564404ad524fa828869b5304d461da8ec5e7a1ca7f8e2",
    "usr/share/ufi-tools/www/script/lib/sortable.js": "6a6fb8da98991d18c15f36b93058037e71486ffb4bb38f4857607fbf92218f07",
    "usr/share/ufi-tools/www/script/main.js": "f17bfd6b3946e4e2e97e0ba03eb7d8008f4eb8ad168faafdd017f3b6d33b8fbe",
    "usr/share/ufi-tools/www/script/polyfill.min.js": "d36e5d7328268d21c6941039a7b6a15c7ed7414f60dbee72d2231d11ac9bdaf3",
    "usr/share/ufi-tools/www/script/requests.js": "15a762a03857d47df777538743494d556c6f888441134fff0f2fda562a394ec4",
    "usr/share/ufi-tools/www/script/theme.js": "e15484e3dae30961329dbc63d806848ccfb40e75095cf9b1463030ce9aa6a7d2",
    "usr/share/ufi-tools/www/script/utils.js": "f403da0e5d9c4d08e2b6f0e9188eb1eed0950667ff7008f8e3dbde774aa32a33",
    "usr/share/ufi-tools/www/service-worker.js": "c5f01b696016ae9044cdf400f6d66649b3163801aef7008c4a89ba28c47deb8f",
    "usr/share/ufi-tools/www/style/style.css": "590a8fa039753addf433b848eaa8b064563160b74fc44b995433b9d01825002a",
    "var/lib/ufi-tools/config.json": "16893255209a34e334de4ab7649bbe2c6263c8fa9e37627a70f23144021821bc",
}

INIT_SCRIPT = f"""#!/bin/sh /etc/rc.common
# NX302J OpenWrt procd launcher for the staged UFI-TOOLS runtime.
START=95
STOP=15
USE_PROCD=1

start_service() {{
    procd_open_instance
    procd_set_param command /usr/bin/python3 {TARGET_LAUNCHER_ABS}
    procd_set_param env PYTHONPATH={TARGET_PYTHONPATH} UFI_TOOLS_DATA={TARGET_DATA_DIR} UFI_TOOLS_WWW={TARGET_WWW} UFI_TOOLS_SHIM={TARGET_SHIM} PYTHONDONTWRITEBYTECODE=1
    procd_set_param term_timeout 5
    procd_set_param respawn 3600 5 0
    procd_set_param stdout 1
    procd_set_param stderr 1
    procd_close_instance
}}
"""

LAUNCH_SCRIPT = f"""#!/usr/bin/python3
\"\"\"Fail-closed OpenWrt entry point for the NX302J UFI-TOOLS service.\"\"\"
from __future__ import annotations

import json
import os
import re
import stat
import sys

CONFIG_PATH = "/{TARGET_CONFIG}"
DEFAULT_WEAK_TOKEN_SHA256 = (
    "{DEFAULT_WEAK_TOKEN_SHA256}"
)
HEX64 = re.compile(r"^[0-9a-f]{{64}}$", re.ASCII)
MAX_CONFIG_BYTES = 1024 * 1024


def config_problem(path=CONFIG_PATH, *, enforce_mode=True):
    try:
        info = os.lstat(path)
    except OSError:
        return "configuration is missing or unreadable"
    if stat.S_ISLNK(info.st_mode) or not stat.S_ISREG(info.st_mode):
        return "configuration is not a regular file"
    if enforce_mode and stat.S_IMODE(info.st_mode) != 0o600:
        return "configuration permissions must be 0600"
    try:
        with open(path, "rb") as stream:
            raw = stream.read(MAX_CONFIG_BYTES + 1)
    except OSError:
        return "configuration is unreadable"
    if len(raw) > MAX_CONFIG_BYTES:
        return "configuration is too large"
    try:
        parsed = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        return "configuration is not valid UTF-8 JSON"
    if not isinstance(parsed, dict):
        return "configuration must contain a JSON object"
    if parsed.get("login_token_enabled") is not True:
        return "login_token_enabled must be true"
    token = parsed.get("login_token")
    if not isinstance(token, str):
        return "login_token must be a 64-character SHA-256 hash"
    normalized = token.strip().lower()
    if HEX64.fullmatch(normalized) is None:
        return "login_token must be a 64-character SHA-256 hash"
    if normalized == DEFAULT_WEAK_TOKEN_SHA256:
        return "upstream default weak login_token is forbidden"
    if parsed.get("kano_weak_token") is True:
        return "kano_weak_token must not be true"
    return None


def main(argv=None):
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) > 1:
        print("nx302j-ufi-tools: refusing to start: invalid arguments", file=sys.stderr)
        return 2
    config_path = args[0] if args else CONFIG_PATH
    problem = config_problem(config_path)
    if problem is not None:
        print("nx302j-ufi-tools: refusing to start: " + problem, file=sys.stderr)
        return 2
    os.umask(0o077)
    os.execv(
        "/usr/bin/python3",
        ["/usr/bin/python3", "-m", "ufitools", "serve"],
    )
    return 127


if __name__ == "__main__":
    raise SystemExit(main())
"""


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _mode_enforced() -> bool:
    return os.name != "nt"


def _is_link(path: Path) -> bool:
    try:
        info = os.lstat(path)
    except FileNotFoundError:
        return False
    if stat.S_ISLNK(info.st_mode):
        return True
    attributes = getattr(info, "st_file_attributes", 0)
    reparse = getattr(stat, "FILE_ATTRIBUTE_REPARSE_POINT", 0)
    return bool(reparse and attributes & reparse)


def _reject_link_components(path: Path, label: str) -> None:
    candidate = path.expanduser()
    if not candidate.is_absolute():
        candidate = Path.cwd() / candidate
    current = Path(candidate.anchor)
    for part in candidate.parts[1:]:
        current = current / part
        if _is_link(current):
            raise ValueError("refusing symlink in " + label + ": " + str(path))
        if not current.exists():
            break


def _relative_parts(relative: str) -> tuple[str, ...]:
    if not isinstance(relative, str) or not relative or "\\" in relative:
        raise ValueError("unsafe relative path: " + repr(relative))
    parsed = PurePosixPath(relative)
    if parsed.is_absolute() or any(part in ("", ".", "..") for part in parsed.parts):
        raise ValueError("unsafe relative path: " + relative)
    return parsed.parts


def _checked_path(base: Path, relative: str) -> Path:
    parts = _relative_parts(relative)
    current = base
    for index, part in enumerate(parts):
        current = current / part
        if _is_link(current):
            raise ValueError("refusing symlink in path: " + relative)
        if index < len(parts) - 1 and current.exists() and not current.is_dir():
            raise ValueError("path component is not a directory: " + relative)
    return current


def _overlaps(first: Path, second: Path) -> bool:
    return first == second or first in second.parents or second in first.parents


def _validate_root(path: Path) -> Path:
    candidate = Path(path)
    _reject_link_components(candidate, "offline root")
    if not candidate.is_dir():
        raise ValueError("offline root is not a directory: " + str(path))
    root = candidate.resolve()
    if root == Path(root.anchor):
        raise ValueError("refusing filesystem root as offline root")
    if root == E5_ROOT or root in E5_ROOT.parents:
        raise ValueError("refusing E5 source tree or its ancestor as offline root")
    for protected in (SOURCE_OVERLAY, HERE):
        if _overlaps(root, protected):
            raise ValueError("refusing offline root overlapping " + str(protected))
    marker = _checked_path(root, PROFILE_PATH)
    if not marker.is_file():
        raise ValueError("missing offline NX302J profile: " + PROFILE_PATH)
    try:
        profile = marker.read_text(encoding="utf-8").strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError("cannot read offline NX302J profile: " + str(exc)) from exc
    if profile != PROFILE:
        raise ValueError(
            "offline root profile is " + (profile or "<empty>") + ", expected " + PROFILE
        )
    return root


def _canonical_source_bytes(relative: str, raw: bytes) -> bytes:
    if PurePosixPath(relative).suffix.lower() in BINARY_SUFFIXES:
        return raw
    if not raw or b"\x00" in raw:
        raise ValueError("source text is empty or contains NUL bytes: " + relative)
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise ValueError("source is not valid UTF-8: " + relative) from exc
    return text.replace("\r\n", "\n").replace("\r", "\n").encode("utf-8")


def _walk_source_tree(source_root: Path, tree_relative: str) -> dict[str, Path]:
    tree = _checked_path(source_root, tree_relative)
    if not tree.is_dir():
        raise ValueError("missing source directory: " + tree_relative)
    found: dict[str, Path] = {}
    pending = [tree]
    while pending:
        directory = pending.pop()
        with os.scandir(directory) as entries:
            for entry in entries:
                path = Path(entry.path)
                relative = path.relative_to(source_root).as_posix()
                if _is_link(path):
                    raise ValueError("refusing symlink in source tree: " + relative)
                if entry.is_dir(follow_symlinks=False):
                    pending.append(path)
                elif entry.is_file(follow_symlinks=False):
                    found[relative] = path
                else:
                    raise ValueError("unsupported source entry: " + relative)
    return found


def _load_sources(source_root: Path | None = None) -> dict[str, bytes]:
    base = Path(source_root) if source_root is not None else SOURCE_OVERLAY
    _reject_link_components(base, "source overlay")
    if not base.is_dir():
        raise ValueError("missing UFI source overlay directory: " + str(base))
    found: dict[str, Path] = {}
    for tree in SOURCE_TREES:
        found.update(_walk_source_tree(base, tree))
    for relative in SOURCE_SINGLES:
        path = _checked_path(base, relative)
        if not path.is_file():
            raise ValueError("missing source file: " + relative)
        found[relative] = path

    expected = set(SOURCE_SHA256)
    actual = set(found)
    missing = sorted(expected - actual)
    if missing:
        raise ValueError("missing source file: " + missing[0])
    extra = sorted(actual - expected)
    if extra:
        raise ValueError("unknown source file: " + extra[0])

    verified: dict[str, bytes] = {}
    for relative in sorted(expected):
        raw = found[relative].read_bytes()
        canonical = _canonical_source_bytes(relative, raw)
        digest = _sha256(canonical)
        if digest != SOURCE_SHA256[relative]:
            raise ValueError(
                "unknown source sha256 for " + relative + ": " + digest
            )
        verified[relative] = canonical
    return verified


def _static_outputs(sources: dict[str, bytes]) -> dict[str, tuple[bytes, int]]:
    outputs: dict[str, tuple[bytes, int]] = {}
    for relative, data in sources.items():
        if relative == SOURCE_CONFIG:
            continue
        mode = 0o755 if relative == LAUNCHER else 0o644
        outputs[relative] = (data, mode)
    outputs[TARGET_LAUNCHER] = (LAUNCH_SCRIPT.encode("utf-8"), 0o644)
    outputs[TARGET_INIT] = (INIT_SCRIPT.encode("utf-8"), 0o755)
    return outputs


def token_hash_from_plaintext(token: str) -> str:
    """Derive a UFI-TOOLS login digest without storing or returning the token."""
    if not isinstance(token, str):
        raise ValueError("token must be text")
    if not 8 <= len(token) <= 128:
        raise ValueError("token must be 8-128 characters")
    if re.search(r"[A-Za-z]", token) is None or re.search(r"[0-9]", token) is None:
        raise ValueError("token must include a letter and a digit")
    digest = _sha256(token.encode("utf-8"))
    if digest == DEFAULT_WEAK_TOKEN_SHA256:
        raise ValueError("upstream default weak token is forbidden")
    return digest


def _prompt_token_hash() -> str:
    first = getpass.getpass("UFI-TOOLS strong token: ")
    second = getpass.getpass("Repeat token: ")
    if not hmac.compare_digest(first.encode("utf-8"), second.encode("utf-8")):
        raise ValueError("token confirmation does not match")
    return token_hash_from_plaintext(first)


def _normalize_token_hash(value: object, label: str) -> str:
    if not isinstance(value, str):
        raise ValueError(label + " must be a SHA-256 hex digest")
    normalized = value.strip().lower()
    if _HEX64.fullmatch(normalized) is None:
        raise ValueError(label + " must be a 64-character SHA-256 hex digest")
    if normalized == DEFAULT_WEAK_TOKEN_SHA256:
        raise ValueError(label + " is the upstream default weak token")
    return normalized


def _requested_token_hash(token_hash: str | None) -> str | None:
    if token_hash is not None:
        return _normalize_token_hash(token_hash, "token_hash")
    environment_value = os.environ.get(TOKEN_ENV)
    if environment_value is not None:
        return _normalize_token_hash(environment_value, TOKEN_ENV)
    return None


def _inspect_config(raw: bytes) -> tuple[dict[str, object] | None, str | None]:
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return None, "utf8"
    try:
        parsed = json.loads(text)
    except ValueError:
        return None, "json"
    if not isinstance(parsed, dict):
        return None, "object"
    if parsed.get("login_token_enabled") is not True:
        return parsed, "login_token_enabled"
    token = parsed.get("login_token")
    if not isinstance(token, str):
        return parsed, "login_token"
    normalized = token.strip().lower()
    if _HEX64.fullmatch(normalized) is None:
        return parsed, "login_token"
    if normalized == DEFAULT_WEAK_TOKEN_SHA256:
        return parsed, "weak_login_token"
    if parsed.get("kano_weak_token") is True:
        return parsed, "kano_weak_token"
    return parsed, None


def _config_problem_message(code: str) -> str:
    messages = {
        "utf8": "config.json is not valid UTF-8",
        "json": "config.json is not valid JSON",
        "object": "config.json must contain a JSON object",
        "login_token_enabled": "login_token_enabled must be true",
        "login_token": "login_token must be a 64-character SHA-256 hash",
        "weak_login_token": "upstream default weak login_token is forbidden",
        "kano_weak_token": "kano_weak_token must not be true",
    }
    return messages.get(code, "invalid authentication configuration: " + code)


def _read_target_config(root: Path) -> bytes | None:
    path = _checked_path(root, TARGET_CONFIG)
    if not os.path.lexists(path):
        return None
    if not path.is_file():
        raise ValueError("offline root path is not a regular file: " + TARGET_CONFIG)
    return path.read_bytes()


def _stage_outputs(
    root: Path,
    sources: dict[str, bytes],
    token_hash: str | None,
) -> dict[str, tuple[bytes, int]]:
    outputs = _static_outputs(sources)
    existing_raw = _read_target_config(root)
    if existing_raw is not None:
        _config, problem = _inspect_config(existing_raw)
        if problem is not None:
            raise ValueError(
                "unsafe existing " + TARGET_CONFIG + ": " + _config_problem_message(problem)
            )
        config_bytes = existing_raw
    else:
        strong_token = _requested_token_hash(token_hash)
        if strong_token is None:
            raise ValueError(
                "missing strong login_token: set "
                + TOKEN_ENV
                + " to a non-default SHA-256 digest or provide a valid existing "
                + TARGET_CONFIG
            )
        source_config, problem = _inspect_config(sources[SOURCE_CONFIG])
        if problem in ("utf8", "json", "object"):
            raise ValueError(_config_problem_message(problem))
        if source_config is None:
            raise ValueError("source config.json is unusable")
        generated = dict(source_config)
        generated["login_token_enabled"] = True
        generated["kano_weak_token"] = False
        generated["login_token"] = strong_token
        config_bytes = (
            json.dumps(generated, ensure_ascii=False, indent=2, sort_keys=True) + "\n"
        ).encode("utf-8")
    outputs[TARGET_CONFIG] = (config_bytes, 0o600)
    return outputs


def _ensure_parent(root: Path, relative: str, created_dirs: list[Path]) -> Path:
    parts = _relative_parts(relative)[:-1]
    current = root
    relative_so_far: list[str] = []
    for part in parts:
        current = current / part
        relative_so_far.append(part)
        if _is_link(current):
            raise ValueError("refusing symlink in target path: " + relative)
        if current.exists():
            if not current.is_dir():
                raise ValueError("target path component is not a directory: " + relative)
            continue
        current.mkdir()
        created = "/".join(relative_so_far)
        if _mode_enforced():
            os.chmod(current, 0o700 if created == TARGET_CONFIG_DIR else 0o755)
        created_dirs.append(current)
    return current


def _fsync_directory(path: Path) -> None:
    if os.name == "nt":
        return
    flags = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)
    descriptor = os.open(path, flags)
    try:
        os.fsync(descriptor)
    finally:
        os.close(descriptor)


def _write_temp(parent: Path, name: str, data: bytes, mode: int) -> Path:
    descriptor, temporary_name = tempfile.mkstemp(
        prefix="." + name + ".",
        suffix=".ufi-runtime.tmp",
        dir=str(parent),
    )
    temporary = Path(temporary_name)
    opened = False
    try:
        with os.fdopen(descriptor, "wb") as stream:
            opened = True
            stream.write(data)
            stream.flush()
            if _mode_enforced():
                os.chmod(temporary, mode)
            os.fsync(stream.fileno())
        return temporary
    except BaseException:
        if not opened:
            try:
                os.close(descriptor)
            except OSError:
                pass
        try:
            if os.path.lexists(temporary):
                os.unlink(temporary)
        except OSError:
            pass
        raise


def _restore_original(target: Path, raw: bytes, mode: int) -> None:
    restore: Path | None = None
    try:
        try:
            restore = _write_temp(target.parent, target.name + ".restore", raw, mode)
            _replace_file(restore, target)
            _fsync_directory(target.parent)
            restore = None
        except OSError:
            with open(target, "wb") as stream:
                stream.write(raw)
                stream.flush()
                os.fsync(stream.fileno())
            if _mode_enforced():
                os.chmod(target, mode)
            _fsync_directory(target.parent)
    finally:
        if restore is not None:
            try:
                if os.path.lexists(restore):
                    os.unlink(restore)
            except OSError:
                pass


def _rollback(installed: list[tuple[Path, tuple[bytes, int] | None]]) -> None:
    for target, original in reversed(installed):
        try:
            if original is None:
                if os.path.lexists(target):
                    os.unlink(target)
                    _fsync_directory(target.parent)
            else:
                _restore_original(target, original[0], original[1])
        except OSError:
            pass


def _write_outputs(
    root: Path,
    outputs: dict[str, tuple[bytes, int]],
) -> tuple[str, ...]:
    pending: list[tuple[str, Path, bytes, int, tuple[bytes, int] | None]] = []
    for relative in sorted(outputs):
        data, mode = outputs[relative]
        target = _checked_path(root, relative)
        if os.path.lexists(target):
            if not target.is_file():
                raise ValueError(
                    "refusing to replace non-file in offline root: " + relative
                )
            raw = target.read_bytes()
            current_mode = stat.S_IMODE(target.stat().st_mode)
            if raw == data and (not _mode_enforced() or current_mode == mode):
                continue
            original: tuple[bytes, int] | None = (raw, current_mode)
        else:
            original = None
        pending.append((relative, target, data, mode, original))
    config_dir = root.joinpath(*TARGET_CONFIG_DIR.split("/"))
    config_dir_original = None
    if os.path.lexists(config_dir):
        if _is_link(config_dir) or not config_dir.is_dir():
            raise ValueError(
                "target configuration path is not a directory: "
                + TARGET_CONFIG_DIR
            )
        if _mode_enforced():
            current_mode = stat.S_IMODE(config_dir.stat().st_mode)
            if current_mode != 0o700:
                config_dir_original = current_mode
    if not pending and config_dir_original is None:
        return ()

    created_dirs: list[Path] = []
    staged: list[tuple[str, Path, Path, tuple[bytes, int] | None]] = []
    installed: list[tuple[Path, tuple[bytes, int] | None]] = []
    success = False
    try:
        for relative, target, data, mode, original in pending:
            parent = _ensure_parent(root, relative, created_dirs)
            temporary = _write_temp(parent, target.name, data, mode)
            staged.append((relative, target, temporary, original))
        try:
            for _relative, target, temporary, original in staged:
                _replace_file(temporary, target)
                installed.append((target, original))
            if config_dir_original is not None:
                os.chmod(config_dir, 0o700)
                _fsync_directory(config_dir)
            for directory in sorted(
                {target.parent for target, _original in installed},
                key=str,
            ):
                _fsync_directory(directory)
        except BaseException:
            _rollback(installed)
            if config_dir_original is not None and config_dir.is_dir():
                try:
                    os.chmod(config_dir, config_dir_original)
                except OSError:
                    pass
            raise
        success = True
        changed = [
            relative for relative, _target, _temporary, _original in staged
        ]
        if config_dir_original is not None:
            changed.append(TARGET_CONFIG_DIR)
        return tuple(changed)
    finally:
        for _relative, _target, temporary, _original in staged:
            try:
                if os.path.lexists(temporary):
                    os.unlink(temporary)
            except OSError:
                pass
        if not success:
            for directory in reversed(created_dirs):
                try:
                    directory.rmdir()
                except OSError:
                    pass


def stage(
    root: Path,
    *,
    token_hash: str | None = None,
    source_root: Path | None = None,
) -> dict[str, object]:
    """Install the complete pinned UFI-TOOLS runtime into an offline root."""
    target_root = _validate_root(root)
    sources = _load_sources(source_root)
    outputs = _stage_outputs(target_root, sources, token_hash)
    changed = _write_outputs(target_root, outputs)
    return {
        "root": str(target_root),
        "files": tuple(sorted(outputs)),
        "changed": changed,
    }


def check(root: Path, *, source_root: Path | None = None) -> dict[str, object]:
    """Verify staged runtime files without modifying the offline root."""
    target_root = _validate_root(root)
    sources = _load_sources(source_root)
    outputs = _static_outputs(sources)
    issues: list[str] = []
    for relative in sorted(outputs):
        data, mode = outputs[relative]
        target = _checked_path(target_root, relative)
        if not target.is_file():
            issues.append("missing:" + relative)
            continue
        try:
            current = target.read_bytes()
        except OSError as exc:
            issues.append("unreadable:" + relative + ":" + str(exc))
            continue
        if current != data:
            issues.append("mismatch:" + relative)
        elif _mode_enforced() and stat.S_IMODE(target.stat().st_mode) != mode:
            issues.append("mode:" + relative)

    config_path = _checked_path(target_root, TARGET_CONFIG)
    if not os.path.lexists(config_path):
        issues.append("missing:" + TARGET_CONFIG)
    elif not config_path.is_file():
        raise ValueError("offline root path is not a regular file: " + TARGET_CONFIG)
    else:
        config_raw = config_path.read_bytes()
        _config, problem = _inspect_config(config_raw)
        if problem is not None:
            issues.append("invalid:" + TARGET_CONFIG + ":" + problem)
        elif (
            _mode_enforced()
            and stat.S_IMODE(config_path.stat().st_mode) != 0o600
        ):
            issues.append("mode:" + TARGET_CONFIG)

    return {
        "root": str(target_root),
        "files": tuple(sorted((*outputs, TARGET_CONFIG))),
        "issues": tuple(issues),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--root",
        type=Path,
        help="existing NX302J OpenWrt offline root (required for staging/check)",
    )
    parser.add_argument(
        "--check",
        action="store_true",
        help="verify staged files without writing",
    )
    parser.add_argument(
        "--hash-token",
        action="store_true",
        help="prompt without echo, then print only the SHA-256 token digest",
    )
    args = parser.parse_args(argv)
    if args.hash_token:
        if args.root is not None or args.check:
            parser.error("--hash-token cannot be combined with --root or --check")
        try:
            digest = _prompt_token_hash()
        except (EOFError, OSError, ValueError) as exc:
            print("nx302j-ufi-runtime-stage: " + str(exc), file=sys.stderr)
            return 2
        print(digest)
        return 0
    if args.root is None:
        parser.error("--root is required unless --hash-token is used")
    try:
        report = check(args.root) if args.check else stage(args.root)
    except (OSError, UnicodeError, ValueError) as exc:
        print("nx302j-ufi-runtime-stage: " + str(exc), file=sys.stderr)
        return 2
    if args.check:
        issues = report["issues"]
        if issues:
            print(
                "NX302J UFI runtime check failed: " + ",".join(issues),
                file=sys.stderr,
            )
            return 2
        print("NX302J UFI runtime check passed: files=" + str(len(report["files"])))
        return 0
    changed = report["changed"]
    print(
        "NX302J UFI runtime staged: files="
        + str(len(report["files"]))
        + " changed="
        + str(len(changed))
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
