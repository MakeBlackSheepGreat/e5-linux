from __future__ import annotations

import contextlib
import hashlib
import importlib
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import stat
import sys
import tempfile
import types
import unittest
from unittest import mock


sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
SOURCE_OVERLAY = E5_ROOT / "rootfs/overlay"
SCRIPT = HERE / "runtime-stage.py"

_SPEC = importlib.util.spec_from_file_location("nx302j_runtime_stage", SCRIPT)
runtime_stage = importlib.util.module_from_spec(_SPEC)
sys.modules[_SPEC.name] = runtime_stage
_SPEC.loader.exec_module(runtime_stage)

TEST_PASSPHRASE = "FixtureOnly-UfiRuntime9x!"
TEST_TOKEN_HASH = hashlib.sha256(TEST_PASSPHRASE.encode("utf-8")).hexdigest()


def make_root(parent: Path) -> Path:
    root = parent / "root"
    (root / "etc/e5").mkdir(parents=True)
    (root / "etc/e5/device-profile").write_text("nx302j\n", encoding="ascii")
    return root


def snapshot(root: Path) -> dict[str, tuple[object, ...]]:
    state: dict[str, tuple[object, ...]] = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            state[relative] = ("link", os.readlink(path))
        elif path.is_dir():
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != "nt" else None
            state[relative] = ("dir", mode)
        elif path.is_file():
            mode = stat.S_IMODE(path.stat().st_mode) if os.name != "nt" else None
            state[relative] = ("file", path.read_bytes(), mode)
        else:
            state[relative] = ("other",)
    return state


def copy_source_subset(destination: Path) -> None:
    for tree in runtime_stage.SOURCE_TREES:
        shutil.copytree(SOURCE_OVERLAY / tree, destination / tree)
    for relative in runtime_stage.SOURCE_SINGLES:
        target = destination / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(SOURCE_OVERLAY / relative, target)


@contextlib.contextmanager
def without_token_env():
    with mock.patch.dict(os.environ, {}, clear=False):
        os.environ.pop(runtime_stage.TOKEN_ENV, None)
        yield


def load_staged_ui_compat(root: Path):
    package_names = ("staged_ufitools", "staged_ufitools.api")
    saved_modules = {
        name: module
        for name, module in list(sys.modules.items())
        if name in package_names or name.startswith("staged_ufitools.")
    }
    for name in saved_modules:
        sys.modules.pop(name, None)

    package = types.ModuleType("staged_ufitools")
    package.__path__ = []
    api_package = types.ModuleType("staged_ufitools.api")
    api_package.__path__ = []
    control_module = types.ModuleType("staged_ufitools.control")
    traffic_module = types.ModuleType("staged_ufitools.traffic")
    httpd_module = types.ModuleType("staged_ufitools.httpd")
    uifields_module = types.ModuleType("staged_ufitools.uifields")

    class FakeControlError(Exception):
        pass

    class FakeApiError(Exception):
        pass

    class FakeResponse:
        def __init__(self, status, body, content_type):
            self.status = status
            self.body = body
            self.content_type = content_type

    class FakeUiFields:
        def __init__(self, app):
            self.app = app

    control_module.ControlError = FakeControlError
    httpd_module.ApiError = FakeApiError
    httpd_module.Response = FakeResponse
    httpd_module.json_response = lambda payload: (payload, 200)
    uifields_module.UiFields = FakeUiFields
    uifields_module.qr_placeholder_svg = lambda: "<svg/>"

    modules = {
        "staged_ufitools": package,
        "staged_ufitools.api": api_package,
        "staged_ufitools.control": control_module,
        "staged_ufitools.traffic": traffic_module,
        "staged_ufitools.httpd": httpd_module,
        "staged_ufitools.uifields": uifields_module,
    }
    sys.modules.update(modules)
    try:
        spec = importlib.util.spec_from_file_location(
            "staged_ufitools.api.ui_compat",
            root / runtime_stage.PACKAGE_TREE / "api/ui_compat.py",
        )
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        return module
    finally:
        for name in list(sys.modules):
            if name in package_names or name.startswith("staged_ufitools."):
                sys.modules.pop(name, None)
        sys.modules.update(saved_modules)


class SourceAndRootTests(unittest.TestCase):
    def test_manifest_covers_fixed_overlay_sources_only(self):
        sources = runtime_stage._load_sources()
        self.assertEqual(len(sources), 57)
        self.assertEqual(set(sources), set(runtime_stage.SOURCE_SHA256))
        self.assertEqual(
            sum(key.startswith(runtime_stage.PACKAGE_TREE + "/") for key in sources),
            29,
        )
        self.assertEqual(
            sum(key.startswith(runtime_stage.WWW_TREE + "/") for key in sources),
            25,
        )
        self.assertEqual(
            sum(key.startswith(runtime_stage.SHIM_TREE + "/") for key in sources),
            1,
        )
        for forbidden in (
            "etc/systemd/",
            "etc/NetworkManager/",
            "usr/lib/NetworkManager/",
            "usr/lib/ModemManager/",
            "var/lib/dpkg/",
            "usr/share/doc/ufi-tools/",
            "usr/bin/ufi_req",
        ):
            self.assertFalse(
                any(key.startswith(forbidden) for key in sources),
                forbidden,
            )
        self.assertTrue((SOURCE_OVERLAY / "etc/systemd/system/ufi-tools.service").is_file())
        self.assertTrue(
            (SOURCE_OVERLAY / "usr/lib/NetworkManager/system-connections/Hotspot.nmconnection").is_file()
        )

    def test_unknown_source_hash_extra_and_missing_files_are_rejected(self):
        cases = (
            ("unknown source sha256", "tamper"),
            ("unknown source file", "extra"),
            ("missing source file", "missing"),
        )
        for expected, mode in cases:
            with self.subTest(expected=expected), tempfile.TemporaryDirectory() as directory:
                base = Path(directory)
                root = make_root(base)
                overlay = base / "overlay"
                copy_source_subset(overlay)
                if mode == "tamper":
                    target = overlay / runtime_stage.PACKAGE_TREE / "cli.py"
                    target.write_bytes(target.read_bytes() + b"\n# modified\n")
                elif mode == "extra":
                    target = overlay / runtime_stage.PACKAGE_TREE / "unknown_extra.py"
                    target.write_text("VALUE = 1\n", encoding="utf-8")
                else:
                    (overlay / runtime_stage.PACKAGE_TREE / "api/ui_compat.py").unlink()
                before = snapshot(root)
                with self.assertRaisesRegex(ValueError, expected):
                    runtime_stage.stage(
                        root,
                        token_hash=TEST_TOKEN_HASH,
                        source_root=overlay,
                    )
                self.assertEqual(snapshot(root), before)

    def test_source_symlink_is_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            overlay = base / "overlay"
            copy_source_subset(overlay)
            victim = overlay / runtime_stage.PACKAGE_TREE / "cli.py"
            victim.unlink()
            try:
                os.symlink(
                    overlay / runtime_stage.PACKAGE_TREE / "__init__.py",
                    victim,
                )
            except (OSError, NotImplementedError) as exc:
                self.skipTest("symlinks unavailable: " + str(exc))
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "symlink"):
                runtime_stage.stage(
                    root,
                    token_hash=TEST_TOKEN_HASH,
                    source_root=overlay,
                )
            self.assertEqual(snapshot(root), before)

    def test_wrong_profile_and_unsafe_roots_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            missing = base / "missing"
            with self.assertRaisesRegex(ValueError, "not a directory"):
                runtime_stage.stage(missing, token_hash=TEST_TOKEN_HASH)

            file_root = base / "file"
            file_root.write_text("x", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "not a directory"):
                runtime_stage.stage(file_root, token_hash=TEST_TOKEN_HASH)

            no_profile = base / "no-profile"
            no_profile.mkdir()
            with self.assertRaisesRegex(ValueError, "missing offline NX302J profile"):
                runtime_stage.stage(no_profile, token_hash=TEST_TOKEN_HASH)

            wrong = make_root(base / "wrong")
            (wrong / "etc/e5/device-profile").write_text("changxing60\n", encoding="ascii")
            with self.assertRaisesRegex(ValueError, "expected nx302j"):
                runtime_stage.stage(wrong, token_hash=TEST_TOKEN_HASH)

            for unsafe in (runtime_stage.E5_ROOT, runtime_stage.HERE):
                with self.subTest(unsafe=str(unsafe)):
                    with self.assertRaises(ValueError):
                        runtime_stage.stage(unsafe, token_hash=TEST_TOKEN_HASH)

            allow_output = runtime_stage.E5_ROOT / "out" / "runtime-stage-test-root"
            try:
                allow_output.mkdir(parents=True)
                (allow_output / "etc/e5").mkdir(parents=True)
                (allow_output / "etc/e5/device-profile").write_text(
                    "nx302j\n",
                    encoding="ascii",
                )
                self.assertNotEqual(
                    runtime_stage._validate_root(allow_output),
                    runtime_stage.E5_ROOT,
                )
            finally:
                shutil.rmtree(allow_output, ignore_errors=True)
                parent = allow_output.parent
                while parent != runtime_stage.E5_ROOT:
                    try:
                        parent.rmdir()
                    except OSError:
                        break
                    parent = parent.parent


class StageAndCheckTests(unittest.TestCase):
    def test_stage_copies_complete_runtime_and_generates_safe_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            report = runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            sources = runtime_stage._load_sources()
            self.assertEqual(len(report["files"]), 59)
            self.assertEqual(set(report["changed"]), set(report["files"]))

            for relative, data in sources.items():
                if relative == runtime_stage.SOURCE_CONFIG:
                    continue
                target = root / relative
                self.assertTrue(target.is_file(), relative)
                self.assertEqual(target.read_bytes(), data, relative)
                if os.name != "nt":
                    mode = 0o755 if relative == runtime_stage.LAUNCHER else 0o644
                    self.assertEqual(stat.S_IMODE(target.stat().st_mode), mode, relative)

            config_path = root / runtime_stage.TARGET_CONFIG
            raw_config = config_path.read_bytes()
            config = json.loads(raw_config.decode("utf-8"))
            source_config = json.loads(
                sources[runtime_stage.SOURCE_CONFIG].decode("utf-8")
            )
            self.assertIs(config["login_token_enabled"], True)
            self.assertIs(config["kano_weak_token"], False)
            self.assertEqual(config["login_token"], TEST_TOKEN_HASH)
            self.assertNotEqual(
                config["login_token"],
                runtime_stage.DEFAULT_WEAK_TOKEN_SHA256,
            )
            self.assertNotIn(TEST_PASSPHRASE.encode("utf-8"), raw_config)
            for key in ("bind", "port", "at_command", "hotspot_connection", "mobile_connection"):
                self.assertEqual(config[key], source_config[key], key)
            if os.name != "nt":
                self.assertEqual(stat.S_IMODE(config_path.stat().st_mode), 0o600)
                self.assertEqual(
                    stat.S_IMODE((root / runtime_stage.TARGET_CONFIG_DIR).stat().st_mode),
                    0o700,
                )
                self.assertEqual(
                    stat.S_IMODE(
                        (root / runtime_stage.TARGET_LAUNCHER).stat().st_mode
                    ),
                    0o644,
                )

            for absent in (
                "etc/systemd",
                "etc/NetworkManager",
                "etc/systemd/system/ufi-tools.service",
                "usr/lib/NetworkManager",
                "usr/lib/ModemManager",
                "usr/lib/ufi-tools/www",
                "var/lib/ufi-tools",
                "var/lib/dpkg",
            ):
                self.assertFalse((root / absent).exists(), absent)

            checked = runtime_stage.check(root)
            self.assertEqual(checked["issues"], ())

    def test_init_script_is_procd_only_with_explicit_runtime_environment(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            text = (root / runtime_stage.TARGET_INIT).read_text(encoding="utf-8")
            self.assertTrue(text.startswith("#!/bin/sh /etc/rc.common\n"))
            self.assertIn("START=95", text)
            self.assertIn("STOP=15", text)
            self.assertIn("USE_PROCD=1", text)
            self.assertIn("procd_open_instance", text)
            self.assertIn("procd_close_instance", text)
            self.assertIn(
                "procd_set_param command /usr/bin/python3 /usr/libexec/nx302j/ufi-tools-launch.py",
                text,
            )
            self.assertIn("PYTHONPATH=/usr/lib/ufi-tools", text)
            self.assertIn("UFI_TOOLS_DATA=/etc/ufi-tools", text)
            self.assertIn("UFI_TOOLS_WWW=/usr/share/ufi-tools/www", text)
            self.assertIn("UFI_TOOLS_SHIM=/usr/share/ufi-tools/www-linux", text)
            self.assertIn("procd_set_param term_timeout 5", text)
            self.assertIn("procd_set_param respawn 3600 5 0", text)
            self.assertFalse((root / "etc/rc.d/S95ufi-tools").exists())
            launcher = (root / runtime_stage.TARGET_LAUNCHER).read_text(
                encoding="utf-8"
            )
            self.assertIn("os.umask(0o077)", launcher)
            self.assertIn(
                '["/usr/bin/python3", "-m", "ufitools", "serve"]',
                launcher,
            )
            lowered = text.lower()
            for forbidden in (
                "reboot",
                "systemctl",
                "systemd",
                "networkmanager",
                "nmcli",
                "modemmanager",
            ):
                self.assertNotIn(forbidden, lowered, forbidden)
            if os.name != "nt":
                self.assertEqual(
                    stat.S_IMODE((root / runtime_stage.TARGET_INIT).stat().st_mode),
                    0o755,
                )

    def test_hash_token_prompts_without_emitting_plaintext(self):
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            runtime_stage.getpass,
            "getpass",
            side_effect=[TEST_PASSPHRASE, TEST_PASSPHRASE],
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runtime_stage.main(["--hash-token"])
        self.assertEqual(code, 0)
        self.assertEqual(stdout.getvalue(), TEST_TOKEN_HASH + "\n")
        self.assertEqual(stderr.getvalue(), "")
        self.assertNotIn(TEST_PASSPHRASE, stdout.getvalue())
        self.assertNotIn(TEST_PASSPHRASE, stderr.getvalue())

        other = TEST_PASSPHRASE + "x"
        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            runtime_stage.getpass,
            "getpass",
            side_effect=[TEST_PASSPHRASE, other],
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runtime_stage.main(["--hash-token"])
        self.assertEqual(code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("confirmation does not match", stderr.getvalue())
        self.assertNotIn(TEST_PASSPHRASE, stderr.getvalue())
        self.assertNotIn(other, stderr.getvalue())

        for token, expected in (
            ("", "8-128"),
            ("short1a", "8-128"),
            ("OnlyLetters", "letter and a digit"),
            ("12345678", "letter and a digit"),
        ):
            with self.subTest(token=token):
                with self.assertRaisesRegex(ValueError, expected) as caught:
                    runtime_stage.token_hash_from_plaintext(token)
                if token:
                    self.assertNotIn(token, str(caught.exception))

        stdout = io.StringIO()
        stderr = io.StringIO()
        with mock.patch.object(
            runtime_stage.getpass,
            "getpass",
            side_effect=["OnlyLetters", "OnlyLetters"],
        ), contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
            code = runtime_stage.main(["--hash-token"])
        self.assertEqual(code, 2)
        self.assertEqual(stdout.getvalue(), "")
        self.assertIn("letter and a digit", stderr.getvalue())
        self.assertNotIn("OnlyLetters", stderr.getvalue())

    def test_startup_launcher_fails_closed_and_execs_pinned_service(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            launcher_path = root / runtime_stage.TARGET_LAUNCHER
            namespace = {
                "__name__": "nx302j_ufi_launch_test",
                "__file__": str(launcher_path),
            }
            exec(
                compile(
                    launcher_path.read_text(encoding="utf-8"),
                    str(launcher_path),
                    "exec",
                ),
                namespace,
            )
            problem = namespace["config_problem"]
            main = namespace["main"]
            config_path = root / runtime_stage.TARGET_CONFIG
            self.assertIsNone(problem(str(config_path), enforce_mode=False))

            cases = (
                ("disabled", {"login_token_enabled": False, "login_token": "a" * 64}, "enabled"),
                ("weak", {"login_token_enabled": True, "login_token": runtime_stage.DEFAULT_WEAK_TOKEN_SHA256}, "weak"),
                ("short", {"login_token_enabled": True, "login_token": "abc"}, "64-character"),
                ("weak-flag", {"login_token_enabled": True, "login_token": "a" * 64, "kano_weak_token": True}, "kano_weak_token"),
                ("list", [], "JSON object"),
                ("broken", "{", "valid UTF-8 JSON"),
            )
            for label, value, expected in cases:
                with self.subTest(label=label):
                    bad = base / (label + ".json")
                    if isinstance(value, str):
                        bad.write_text(value, encoding="utf-8")
                    else:
                        bad.write_text(json.dumps(value), encoding="utf-8")
                    message = problem(str(bad), enforce_mode=False)
                    self.assertIsInstance(message, str)
                    self.assertIn(expected, message)
                    self.assertNotIn("a" * 64, message)

            missing = problem(str(base / "missing.json"), enforce_mode=False)
            self.assertIn("missing or unreadable", missing)
            with mock.patch.object(namespace["stat"], "S_ISREG", return_value=False):
                self.assertIn("not a regular file", problem(str(config_path)))
            with mock.patch.object(namespace["stat"], "S_IMODE", return_value=0o644):
                self.assertIn("permissions must be 0600", problem(str(config_path)))

            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.object(
                namespace["stat"], "S_IMODE", return_value=0o600
            ), mock.patch.object(
                namespace["os"], "umask", return_value=0o022
            ) as umask, mock.patch.object(
                namespace["os"], "execv"
            ) as execv, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = main([str(config_path)])
            self.assertEqual(code, 127)
            umask.assert_called_once_with(0o077)
            execv.assert_called_once_with(
                "/usr/bin/python3",
                ["/usr/bin/python3", "-m", "ufitools", "serve"],
            )
            self.assertEqual(stdout.getvalue(), "")
            self.assertEqual(stderr.getvalue(), "")

            bad = base / "disabled.json"
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.object(
                namespace["stat"], "S_IMODE", return_value=0o600
            ), mock.patch.object(
                namespace["os"], "execv"
            ) as execv, contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(
                stderr
            ):
                code = main([str(bad)])
            self.assertEqual(code, 2)
            execv.assert_not_called()
            self.assertEqual(stdout.getvalue(), "")
            self.assertIn("refusing to start", stderr.getvalue())
            self.assertNotIn(TEST_TOKEN_HASH, stderr.getvalue())

    def test_posix_mode_intent_and_config_mode_drift_repair(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            outputs = runtime_stage._stage_outputs(
                root,
                runtime_stage._load_sources(),
                TEST_TOKEN_HASH,
            )
            self.assertEqual(outputs[runtime_stage.TARGET_CONFIG][1], 0o600)
            self.assertEqual(outputs[runtime_stage.TARGET_INIT][1], 0o755)
            self.assertEqual(outputs[runtime_stage.TARGET_LAUNCHER][1], 0o644)

            recorded_modes: list[tuple[str, int]] = []
            real_write_temp = runtime_stage._write_temp

            def record_write(parent, name, data, mode):
                recorded_modes.append((name, mode))
                return real_write_temp(parent, name, data, mode)

            with mock.patch.object(
                runtime_stage, "_mode_enforced", return_value=True
            ), mock.patch.object(
                runtime_stage,
                "_write_temp",
                side_effect=record_write,
            ), mock.patch.object(runtime_stage.os, "chmod"):
                runtime_stage._write_outputs(root, outputs)
            self.assertIn(("config.json", 0o600), recorded_modes)
            self.assertIn(("ufi-tools-launch.py", 0o644), recorded_modes)
            self.assertEqual(
                [mode for name, mode in recorded_modes if name == "ufi-tools"],
                [0o755, 0o755],
            )

            config_path = root / runtime_stage.TARGET_CONFIG
            current = {runtime_stage.TARGET_CONFIG: (config_path.read_bytes(), 0o600)}
            replace_calls = []
            real_replace = os.replace
            chmod_modes = []

            def record_replace(source, destination):
                replace_calls.append(destination)
                if os.name == "nt":
                    Path(destination).write_bytes(Path(source).read_bytes())
                    Path(source).unlink(missing_ok=True)
                    return
                return real_replace(source, destination)

            def record_chmod(_path, mode):
                chmod_modes.append(mode)

            if os.name == "nt":
                replacer = mock.patch.object(
                    runtime_stage, "_replace_file", side_effect=record_replace
                )
            else:
                replacer = mock.patch.object(
                    runtime_stage.os, "replace", side_effect=record_replace
                )
            with mock.patch.object(
                runtime_stage, "_mode_enforced", return_value=True
            ), mock.patch.object(
                runtime_stage.stat, "S_IMODE", return_value=0o644
            ), mock.patch.object(
                runtime_stage.os, "chmod", side_effect=record_chmod
            ), replacer:
                changed = runtime_stage._write_outputs(root, current)
            self.assertEqual(
                changed,
                (runtime_stage.TARGET_CONFIG, runtime_stage.TARGET_CONFIG_DIR),
            )
            self.assertEqual(len(replace_calls), 1)
            self.assertIn(0o600, chmod_modes)

    def test_repeat_stage_is_idempotent_and_preserves_valid_user_config(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            with without_token_env():
                second = runtime_stage.stage(root)
            self.assertEqual(second["changed"], ())

            config_path = root / runtime_stage.TARGET_CONFIG
            config = json.loads(config_path.read_text(encoding="utf-8"))
            config["port"] = 2444
            config["user_marker"] = "keep-me"
            config_path.write_bytes(
                (json.dumps(config, ensure_ascii=False, indent=2, sort_keys=True) + "\n").encode(
                    "utf-8"
                )
            )
            if os.name != "nt":
                config_path.chmod(0o600)
            before = snapshot(root)
            with without_token_env():
                third = runtime_stage.stage(root)
                checked = runtime_stage.check(root)
            self.assertEqual(third["changed"], ())
            self.assertEqual(snapshot(root), before)
            self.assertEqual(checked["issues"], ())
            preserved = json.loads(config_path.read_text(encoding="utf-8"))
            self.assertEqual(preserved["port"], 2444)
            self.assertEqual(preserved["user_marker"], "keep-me")
            self.assertEqual(preserved["login_token"], TEST_TOKEN_HASH)

    @unittest.skipIf(os.name == "nt", "POSIX directory modes required")
    def test_existing_config_dir_mode_drift_is_repaired_and_idempotent(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            config_dir = root / runtime_stage.TARGET_CONFIG_DIR
            config_dir.mkdir(parents=True)
            config_dir.chmod(0o755)
            first = runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            self.assertEqual(stat.S_IMODE(config_dir.stat().st_mode), 0o700)
            self.assertIn(runtime_stage.TARGET_CONFIG_DIR, first["changed"])
            second = runtime_stage.stage(root)
            self.assertEqual(second["changed"], ())

    def test_fresh_stage_requires_a_strong_non_default_token(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = snapshot(root)
            with without_token_env():
                with self.assertRaisesRegex(ValueError, "missing strong login_token"):
                    runtime_stage.stage(root)
            self.assertEqual(snapshot(root), before)

            for token_hash, expected in (
                ("not-a-hash", "SHA-256"),
                ("a" * 63, "64-character"),
                (runtime_stage.DEFAULT_WEAK_TOKEN_SHA256, "weak"),
            ):
                with self.subTest(token=token_hash[:12]):
                    with self.assertRaisesRegex(ValueError, expected):
                        runtime_stage.stage(root, token_hash=token_hash)
                    self.assertEqual(snapshot(root), before)

            with mock.patch.dict(
                os.environ,
                {runtime_stage.TOKEN_ENV: runtime_stage.DEFAULT_WEAK_TOKEN_SHA256},
                clear=False,
            ):
                with self.assertRaisesRegex(ValueError, "weak"):
                    runtime_stage.stage(root)
            self.assertEqual(snapshot(root), before)

            with mock.patch.dict(
                os.environ,
                {runtime_stage.TOKEN_ENV: TEST_TOKEN_HASH},
                clear=False,
            ):
                runtime_stage.stage(root)
            config = json.loads(
                (root / runtime_stage.TARGET_CONFIG).read_text(encoding="utf-8")
            )
            self.assertEqual(config["login_token"], TEST_TOKEN_HASH)
            self.assertIs(config["login_token_enabled"], True)

    def test_existing_weak_or_disabled_config_is_rejected_without_changes(self):
        cases = (
            ("disabled", {"login_token_enabled": False, "login_token": TEST_TOKEN_HASH}),
            (
                "weak",
                {
                    "login_token_enabled": True,
                    "login_token": runtime_stage.DEFAULT_WEAK_TOKEN_SHA256,
                },
            ),
            (
                "kano_weak",
                {
                    "login_token_enabled": True,
                    "login_token": TEST_TOKEN_HASH,
                    "kano_weak_token": True,
                },
            ),
            ("malformed", "not valid json"),
        )
        for label, value in cases:
            with self.subTest(label=label), tempfile.TemporaryDirectory() as directory:
                root = make_root(Path(directory))
                config_path = root / runtime_stage.TARGET_CONFIG
                config_path.parent.mkdir(parents=True)
                if isinstance(value, str):
                    config_path.write_text(value, encoding="utf-8")
                else:
                    config_path.write_text(json.dumps(value), encoding="utf-8")
                if os.name != "nt":
                    config_path.chmod(0o600)
                before = snapshot(root)
                with self.assertRaisesRegex(ValueError, "unsafe existing"):
                    runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
                self.assertEqual(snapshot(root), before)
                checked = runtime_stage.check(root)
                self.assertTrue(checked["issues"])
                self.assertTrue(
                    any(issue.startswith("invalid:" + runtime_stage.TARGET_CONFIG) for issue in checked["issues"])
                )
                self.assertEqual(snapshot(root), before)

    def test_check_mode_is_read_only_and_reports_missing_and_drift(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            before = snapshot(root)

            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = runtime_stage.main(["--root", str(root), "--check"])
            self.assertEqual(code, 2)
            self.assertIn("missing:", stderr.getvalue())
            self.assertEqual(snapshot(root), before)

            runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            before_check = snapshot(root)
            stdout = io.StringIO()
            stderr = io.StringIO()
            with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                code = runtime_stage.main(["--root", str(root), "--check"])
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertIn("check passed", stdout.getvalue())
            self.assertEqual(snapshot(root), before_check)

            (root / runtime_stage.TARGET_INIT).write_bytes(
                (root / runtime_stage.TARGET_INIT).read_bytes() + b"\n# drift\n"
            )
            missing_static = root / runtime_stage.WWW_TREE / "index.html"
            missing_static.unlink()
            drifted = snapshot(root)
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = runtime_stage.main(["--root", str(root), "--check"])
            self.assertEqual(code, 2)
            self.assertIn("mismatch:" + runtime_stage.TARGET_INIT, stderr.getvalue())
            self.assertIn("missing:" + runtime_stage.WWW_TREE + "/index.html", stderr.getvalue())
            self.assertEqual(snapshot(root), drifted)

    def test_commit_failure_rolls_back_new_and_overwritten_files(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            old_launcher = root / runtime_stage.LAUNCHER
            old_launcher.parent.mkdir(parents=True)
            old_launcher.write_bytes(b"old-launcher\n")
            sentinel = root / "etc/e5/keep-me"
            sentinel.write_bytes(b"keep\n")
            before = snapshot(root)

            real_replace = os.replace
            calls = {"count": 0}

            def fail_fourth_replace(source, destination):
                calls["count"] += 1
                if calls["count"] == 4:
                    raise OSError("injected commit failure")
                if os.name == "nt":
                    Path(destination).write_bytes(Path(source).read_bytes())
                    Path(source).unlink(missing_ok=True)
                    return
                return real_replace(source, destination)

            patcher = mock.patch.object(
                runtime_stage,
                "_replace_file",
                side_effect=fail_fourth_replace,
            ) if os.name == "nt" else mock.patch(
                "os.replace", side_effect=fail_fourth_replace
            )
            with patcher:
                with self.assertRaisesRegex(OSError, "injected commit failure"):
                    runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)

            self.assertEqual(snapshot(root), before)
            self.assertEqual(list(root.rglob("*.ufi-runtime.tmp")), [])

    def test_write_failure_leaves_offline_root_unchanged(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            old_launcher = root / runtime_stage.LAUNCHER
            old_launcher.parent.mkdir(parents=True)
            old_launcher.write_bytes(b"old-launcher\n")
            before = snapshot(root)
            real_write_temp = runtime_stage._write_temp
            calls = {"count": 0}

            def fail_second_write(parent, name, data, mode):
                calls["count"] += 1
                if calls["count"] == 2:
                    raise OSError("injected write failure")
                return real_write_temp(parent, name, data, mode)

            with mock.patch.object(
                runtime_stage,
                "_write_temp",
                side_effect=fail_second_write,
            ):
                with self.assertRaisesRegex(OSError, "injected write failure"):
                    runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)

            self.assertEqual(snapshot(root), before)
            self.assertEqual(list(root.rglob("*.ufi-runtime.tmp")), [])

    def test_target_and_root_symlinks_are_rejected(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            root = make_root(base)
            target = root / runtime_stage.LAUNCHER
            target.parent.mkdir(parents=True)
            try:
                os.symlink(root / "etc/e5/device-profile", target)
            except (OSError, NotImplementedError) as exc:
                self.skipTest("symlinks unavailable: " + str(exc))
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "symlink"):
                runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            self.assertEqual(snapshot(root), before)

            root_link = base / "root-link"
            os.symlink(root, root_link)
            with self.assertRaisesRegex(ValueError, "symlink.*offline root"):
                runtime_stage.stage(root_link, token_hash=TEST_TOKEN_HASH)

            parent_link = base / "parent-link"
            os.symlink(base, parent_link)
            with self.assertRaisesRegex(ValueError, "symlink.*offline root"):
                runtime_stage.stage(parent_link / "root", token_hash=TEST_TOKEN_HASH)

    def test_staged_api_keeps_explicit_unsupported_errors(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            runtime_stage.stage(root, token_hash=TEST_TOKEN_HASH)
            ui_compat = load_staged_ui_compat(root)

            class DummyConfig:
                def get_bool(self, key, default=False):
                    return True

            app = types.SimpleNamespace(
                config=DummyConfig(),
                control=types.SimpleNamespace(),
            )

            class DummyRouter:
                def __init__(self):
                    self.routes = {}

                def add(self, method, path, handler):
                    self.routes[(method, path)] = handler

            router = DummyRouter()
            ui_compat.register(router, app)
            handler = router.routes[("POST", "/api/ui/action")]

            for action, expected in (
                ("LTE_BAND_LOCK", "锁频"),
                ("UNKNOWN_ACTION", "本机不支持该操作"),
            ):
                with self.subTest(action=action):
                    request = types.SimpleNamespace(
                        query={},
                        body=("action=" + action).encode("ascii"),
                    )
                    with self.assertRaises(ui_compat.ApiError) as caught:
                        handler(request)
                    self.assertIn(expected, str(caught.exception))

            self.assertEqual(
                list((root / "usr/lib/ufi-tools").rglob("__pycache__")),
                [],
            )

    def test_cli_stages_with_env_token_then_checks_without_env(self):
        with tempfile.TemporaryDirectory() as directory:
            root = make_root(Path(directory))
            stdout = io.StringIO()
            stderr = io.StringIO()
            with mock.patch.dict(
                os.environ,
                {runtime_stage.TOKEN_ENV: TEST_TOKEN_HASH},
                clear=False,
            ):
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = runtime_stage.main(["--root", str(root)])
            self.assertEqual(code, 0, stderr.getvalue())
            self.assertIn("NX302J UFI runtime staged", stdout.getvalue())

            with without_token_env():
                stdout = io.StringIO()
                stderr = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = runtime_stage.main(["--root", str(root)])
                self.assertEqual(code, 0, stderr.getvalue())
                self.assertIn("changed=0", stdout.getvalue())

                stdout = io.StringIO()
                stderr = io.StringIO()
                with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(stderr):
                    code = runtime_stage.main(["--root", str(root), "--check"])
                self.assertEqual(code, 0, stderr.getvalue())
                self.assertIn("check passed", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
