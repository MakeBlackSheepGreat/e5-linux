from __future__ import annotations

import hashlib
import importlib.util
import json
import os
from pathlib import Path
import runpy
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
import zlib


HERE = Path(__file__).resolve().parent
E5_ROOT = HERE.parents[2]
HELPER = HERE / "root/usr/libexec/nx-boot-compat/nx-next-boot"
RPC_UC = HERE / "root/usr/libexec/nx-boot-compat/nxboot.uc"
AUTO_UC = E5_ROOT / "openwrt/overlay/usr/libexec/unisoc-boot-default"
AUTO_DELAY_UC = E5_ROOT / "openwrt/overlay/usr/share/ucode/unisoc/boot-default.uc"
BOOT_TEMPORARY_UC = (
    E5_ROOT
    / "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/boot-temporary.uc"
)
RPCD = HERE / "root/usr/libexec/rpcd/nxboot"
MENU_JSON = HERE / "root/usr/share/luci/menu.d/luci-app-nxboot.json"
ACL_JSON = HERE / "root/usr/share/rpcd/acl.d/luci-app-nxboot.json"
LUCI_VIEW = HERE / "root/www/luci-static/resources/view/nxboot/switch.js"
RPC_HARNESS = HERE / "ucode_rpc_harness.cjs"
WORKSPACE = HERE.parents[3]
POLICY_PATH = WORKSPACE / "tools/nx-display/nxbootpolicy.py"
SERVICE_FILE = HERE / "root/etc/init.d/e5-boot-ok"
STAGE_PATH = HERE.parent / "stage.py"
NODE = shutil.which("node")

LINUX_HEX = "5f61000042434142010200002f009e00000000000000000000000000fea6e768"
LINUX_CONSUMED_HEX = "5f61000042434142010200001f009e000000000000000000000000001de3ff99"
LINUX_LEGACY_HEX = "5f61000042434142010200002f001e000000000000000000000000001c4994eb"
LINUX_LEGACY_CONSUMED_HEX = "5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a"
ANDROID_HEX = "5f62000042434142010200001e009f0000000000000000000000000039be0c19"
ANDROID_CONSUMED_HEX = "5f62000042434142010200001e008f000000000000000000000000005582be7f"
ANDROID_LEGACY_HEX = "5f62000042434142010200009e009f00000000000000000000000000cd53f145"

LINUX_BLOCK = bytes.fromhex(LINUX_HEX)
LINUX_CONSUMED_BLOCK = bytes.fromhex(LINUX_CONSUMED_HEX)
LINUX_LEGACY_BLOCK = bytes.fromhex(LINUX_LEGACY_HEX)
LINUX_LEGACY_CONSUMED_BLOCK = bytes.fromhex(LINUX_LEGACY_CONSUMED_HEX)
ANDROID_BLOCK = bytes.fromhex(ANDROID_HEX)
ANDROID_CONSUMED_BLOCK = bytes.fromhex(ANDROID_CONSUMED_HEX)
ANDROID_LEGACY_BLOCK = bytes.fromhex(ANDROID_LEGACY_HEX)

FILL = bytes((index * 37 + 11) & 0xFF for index in range(4096))

VIEW_POLICY_HARNESS = r"""
'use strict';
const vm = require('vm');
const scenario = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const view = { extend: function(definition) { return definition; } };
const rpc = { declare: function() { return function() { return Promise.resolve({}); }; } };
const ui = {};
const exported = vm.runInNewContext(
  '(function() {\n' + scenario.source + '\n})()',
  { view: view, rpc: rpc, ui: ui, Promise: Promise },
  { filename: 'nxboot-switch.js' }
);
const problem = exported.statusProblem(scenario.state);
const allowed = {};
for (const op of ['default_openwrt', 'android_once', 'android_switch'])
  allowed[op] = exported.writeAllowed(op, scenario.state, problem);
const actionProblems = {};
for (const op of Object.keys(scenario.actions || {}))
  actionProblems[op] = exported.actionProblem(op, scenario.actions[op]);
process.stdout.write(JSON.stringify({
  problem: problem,
  allowed: allowed,
  action_problems: actionProblems,
  labels: {
    linux: exported.labelDefault('linux'),
    openwrt: exported.labelDefault('openwrt'),
    android: exported.labelDefault('android'),
    unknown: exported.labelDefault('other')
  }
}));
"""

VIEW_RENDER_HARNESS = r"""
'use strict';
const vm = require('vm');
const scenario = JSON.parse(require('fs').readFileSync(0, 'utf8'));
const view = { extend: function(definition) { return definition; } };
const ui = {};
const window = { confirm: function() { return true; } };
let statusResolve = null;
const rpc = {
  declare: function(config) {
    if (config.method === 'status')
      return function() {
        return new Promise(function(resolve) { statusResolve = resolve; });
      };
    return function() { return Promise.resolve(scenario.actionReply || {}); };
  }
};

function collect(node, output) {
  if (!node || typeof node !== 'object')
    return output;
  output.push(node);
  if (Array.isArray(node.children))
    for (const child of node.children)
      collect(child, output);
  return output;
}

function makeElement(tag, attrs, children) {
  const node = {
    tag: tag,
    attrs: Object.assign({}, attrs || {}),
    children: [],
    hidden: !!(attrs && attrs.hidden),
    disabled: false,
    textContent: '',
    listeners: {},
    setAttribute: function(key, value) { this.attrs[key] = String(value); },
    addEventListener: function(name, callback) { this.listeners[name] = callback; },
    querySelector: function(selector) {
      const id = selector.charAt(0) === '#' ? selector.slice(1) : selector;
      return collect(this, []).find(function(node) {
        return node.attrs && node.attrs.id === id;
      }) || null;
    }
  };
  if (typeof children === 'string')
    node.textContent = children;
  else if (Array.isArray(children))
    node.children = children;
  return node;
}

function snapshot(root) {
  function element(id) { return root.querySelector('#nxboot-' + id); }
  return {
    state: element('state').textContent,
    stateKind: element('state').attrs['data-state'],
    alertHidden: element('alert').hidden,
    alertState: element('alert').attrs['data-state'] || null,
    alertText: element('alert').textContent,
    defaultDisabled: element('default-btn').disabled,
    onceDisabled: element('once-btn').disabled,
    switchDisabled: element('switch-btn').disabled,
    refreshDisabled: element('refresh-btn').disabled
  };
}

const definition = vm.runInNewContext(
  '(function() {\n' + scenario.source + '\n})()',
  {
    view: view, rpc: rpc, ui: ui, window: window, E: makeElement,
    Promise: Promise
  },
  { filename: 'nxboot-switch.js' }
);
const root = definition.render.call(definition);
const initial = snapshot(root);
statusResolve(scenario.state);
setImmediate(function() {
  setImmediate(function() {
    process.stdout.write(JSON.stringify({
      initial: initial,
      final: snapshot(root)
    }));
  });
});
"""


def find_shell() -> str | None:
    candidates = [
        r"C:\Program Files\Git\usr\bin\sh.exe",
        r"C:\Program Files\Git\bin\bash.exe",
        "/bin/sh",
        "/usr/bin/sh",
        shutil.which("sh"),
        shutil.which("bash"),
    ]
    for candidate in candidates:
        if candidate and Path(candidate).is_file():
            return candidate
    return None


SHELL = find_shell()
GIT_USR_BIN = Path(r"C:\Program Files\Git\usr\bin")
CYGPATH = GIT_USR_BIN / "cygpath.exe"


def shell_path(path: Path | str) -> str:
    text = str(path)
    if os.name == "nt" and CYGPATH.is_file():
        result = subprocess.run(
            [str(CYGPATH), "-u", text],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        if result.returncode == 0 and result.stdout.strip():
            return result.stdout.strip()
    return text


def page_with(block: bytes, fill: bytes = FILL) -> bytes:
    page = bytearray(fill)
    page[0x800:0x820] = block
    return bytes(page)


def slot_byte(priority: int, tries: int, successful: bool) -> int:
    return (priority & 0x0F) | ((tries & 0x07) << 4) | (0x80 if successful else 0)


def decode_block(block: bytes) -> dict:
    return {
        "suffix": block[:4],
        "magic": block[4:8],
        "version": block[8],
        "slot_count": block[9] & 0x07,
        "a_raw": block[12],
        "b_raw": block[14],
        "a": {
            "priority": block[12] & 0x0F,
            "tries": (block[12] >> 4) & 0x07,
            "successful": bool(block[12] & 0x80),
        },
        "b": {
            "priority": block[14] & 0x0F,
            "tries": (block[14] >> 4) & 0x07,
            "successful": bool(block[14] & 0x80),
        },
        "crc_ok": struct.unpack_from("<I", block, 28)[0] == zlib.crc32(block[:28]) & 0xFFFFFFFF,
    }


class Fixture:
    def __init__(self, root: Path, shell: str, fake_bin: Path) -> None:
        self.root = root
        self.shell = shell
        self.fake_bin = fake_bin
        self.conf = root / "etc/e5linux/default-boot"
        self.runtime = root / "run/e5linux"
        self.lock = root / "run/openwrt-default-boot.lock"
        self.manual = root / "run/openwrt-boot-manual"
        self.once_marker = self.runtime / "android-once"
        self.misc = root / "misc.bin"
        self.cmdline = root / "cmdline"
        self.bootargs = root / "bootargs"
        self.failsafe = root / "failsafe"
        self.profile = root / "etc/e5/device-profile"
        self.slot_file = root / "etc/e5/linux-slot"
        self.log_dir = root / "log"

        self.profile.parent.mkdir(parents=True)
        self.profile.write_text("nx302j\n", encoding="ascii", newline="\n")
        self.slot_file.write_text("a\n", encoding="ascii", newline="\n")
        self.conf.parent.mkdir(parents=True)
        self.runtime.mkdir(parents=True)
        self.fake_bin.mkdir(parents=True)
        self.log_dir.mkdir(parents=True)
        self.cmdline.write_text("console=ttyS0 normal boot\n", encoding="ascii")
        self.install_tool_shim("flock", '#!/bin/sh\n[ "${NX_TEST_LOCK_BUSY:-0}" != 1 ]\n')

    @staticmethod
    def _write_executable(path: Path, content: str) -> None:
        path.write_text(content.replace("\r\n", "\n"), encoding="utf-8", newline="\n")
        try:
            path.chmod(0o755)
        except OSError:
            pass

    def install_tool_shim(self, name: str, content: str) -> None:
        self._write_executable(self.fake_bin / name, content)

    def seed(self, control: bytes, *, intent: str | None = "linux", fill: bytes = FILL) -> None:
        self.misc.write_bytes(page_with(control, fill))
        if intent is None:
            self.conf.unlink(missing_ok=True)
        else:
            self.conf.write_text(intent + "\n", encoding="ascii", newline="\n")

    def env(self, **extra: object) -> dict[str, str]:
        path_parts = [str(self.fake_bin)]
        if GIT_USR_BIN.is_dir():
            path_parts.append(str(GIT_USR_BIN))
        path_parts.append(os.environ.get("PATH", ""))
        env = dict(os.environ)
        env.update(
            {
                "PATH": os.pathsep.join(path_parts),
                "TMPDIR": "/tmp",
                "NX_BOOT_CONF": shell_path(self.conf),
                "NX_BOOT_RUNTIME_DIR": shell_path(self.runtime),
                "NX_BOOT_LOCK": shell_path(self.lock),
                "NX_BOOT_MANUAL": shell_path(self.manual),
                "NX_BOOT_MISC": shell_path(self.misc),
                "NX_BOOT_MISC_FILE": shell_path(self.root / "missing-misc-dev"),
                "NX_BOOT_ONCE_MARKER": shell_path(self.once_marker),
                "NX_BOOT_CMDLINE": shell_path(self.cmdline),
                "NX_BOOT_BOOTARGS": shell_path(self.bootargs),
                "NX_BOOT_FAILSAFE": shell_path(self.failsafe),
                "NX_BOOT_PROFILE_FILE": shell_path(self.profile),
                "NX_BOOT_SLOT_FILE": shell_path(self.slot_file),
            }
        )
        env.update({key: str(value) for key, value in extra.items()})
        return env

    def run(self, *args: str, **extra: object) -> subprocess.CompletedProcess[str]:
        assert self.shell is not None
        return subprocess.run(
            [self.shell, str(HELPER), *args],
            cwd=self.root,
            env=self.env(**extra),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
        )

    def status(self) -> dict:
        result = self.run("status", "--json")
        if result.returncode != 0:
            raise AssertionError((result.returncode, result.stdout, result.stderr))
        return json.loads(result.stdout)


def run_rpc(
    argv: list[str],
    *,
    payload: object | None = None,
    raw_input: str | None = None,
    helper_output: str = "",
    helper_code: int = 0,
    popen_null: bool = False,
) -> dict:
    if NODE is None:
        raise unittest.SkipTest("requires node for the ucode RPC harness")
    if raw_input is not None:
        stdin = raw_input
    elif payload is None:
        stdin = ""
    else:
        stdin = json.dumps(payload, ensure_ascii=False)
    scenario = {
        "source": RPC_UC.read_text(encoding="utf-8"),
        "argv": argv,
        "input": stdin,
        "output": helper_output,
        "code": helper_code,
        "popen_null": popen_null,
        "env": {
            "NX_BOOT_HELPER": "/opt/e5/e5-next-boot",
        },
    }
    result = subprocess.run(
        [NODE, str(RPC_HARNESS)],
        input=json.dumps(scenario, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    wrapper = json.loads(result.stdout)
    if wrapper.get("error"):
        raise AssertionError(wrapper["error"])
    response = None
    if wrapper["stdout"]:
        response = json.loads(wrapper["stdout"])
    return {
        "code": wrapper["code"],
        "response": response,
        "commands": wrapper["commands"],
    }


def run_view_policy(state: object, actions: dict | None = None) -> dict:
    if NODE is None:
        raise unittest.SkipTest("requires node for the LuCI policy harness")
    scenario = {
        "source": LUCI_VIEW.read_text(encoding="utf-8"),
        "state": state,
        "actions": actions or {},
    }
    result = subprocess.run(
        [NODE, "-e", VIEW_POLICY_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


def run_view_render(state: object) -> dict:
    if NODE is None:
        raise unittest.SkipTest("requires node for the LuCI render harness")
    scenario = {
        "source": LUCI_VIEW.read_text(encoding="utf-8"),
        "state": state,
    }
    result = subprocess.run(
        [NODE, "-e", VIEW_RENDER_HARNESS],
        input=json.dumps(scenario, ensure_ascii=False),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if result.returncode != 0:
        raise AssertionError((result.returncode, result.stdout, result.stderr))
    return json.loads(result.stdout)


@unittest.skipIf(SHELL is None, "requires a POSIX shell for runtime transaction tests")
class RuntimeTransactionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nx-boot-compat-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fixture = Fixture(self.root, SHELL, self.root / "fakebin")

    def test_fixed_templates_roles_crc_and_snapshot_hashes(self) -> None:
        expected = {
            LINUX_BLOCK: {
                "sha256": "4c650f02ad8f03d9d1e0c66394e9c4cbfa446dbe149839e0df3de875e454cb57",
                "suffix": b"_a\0\0",
                "a": (15, 2, False),
                "b": (14, 1, True),
            },
            ANDROID_BLOCK: {
                "sha256": "cf29ebec91771bb24f6acc83f76535dced2eb3c6e80370b7083eee32525ba30e",
                "suffix": b"_b\0\0",
                "a": (14, 1, False),
                "b": (15, 1, True),
            },
        }
        for block, want in expected.items():
            with self.subTest(suffix=want["suffix"]):
                decoded = decode_block(block)
                self.assertTrue(decoded["crc_ok"])
                self.assertEqual(decoded["magic"], b"BCAB")
                self.assertEqual(decoded["version"], 1)
                self.assertEqual(decoded["slot_count"], 2)
                self.assertEqual(decoded["suffix"], want["suffix"])
                a = decoded["a"]
                b = decoded["b"]
                self.assertEqual((a["priority"], a["tries"], a["successful"]), want["a"])
                self.assertEqual((b["priority"], b["tries"], b["successful"]), want["b"])
                self.assertFalse(a["successful"], "Linux A must never carry successful=1")
                self.assertEqual(hashlib.sha256(block).hexdigest(), want["sha256"])

        self.assertEqual(decode_block(LINUX_BLOCK)["a_raw"], slot_byte(15, 2, False))
        self.assertEqual(decode_block(LINUX_BLOCK)["b_raw"], slot_byte(14, 1, True))
        self.assertEqual(decode_block(ANDROID_BLOCK)["a_raw"], slot_byte(14, 1, False))
        self.assertEqual(decode_block(ANDROID_BLOCK)["b_raw"], slot_byte(15, 1, True))
        self.assertEqual(LINUX_CONSUMED_BLOCK[12], slot_byte(15, 1, False))
        self.assertEqual(LINUX_CONSUMED_BLOCK[14], slot_byte(14, 1, True))
        self.assertEqual(ANDROID_CONSUMED_BLOCK[14], slot_byte(15, 0, True))
        self.assertTrue(decode_block(LINUX_CONSUMED_BLOCK)["crc_ok"])
        self.assertTrue(decode_block(LINUX_LEGACY_BLOCK)["crc_ok"])
        self.assertTrue(decode_block(LINUX_LEGACY_CONSUMED_BLOCK)["crc_ok"])
        self.assertTrue(decode_block(ANDROID_CONSUMED_BLOCK)["crc_ok"])
        self.assertTrue(decode_block(ANDROID_LEGACY_BLOCK)["crc_ok"])

    def test_initial_snapshot_status_and_legacy_warning(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="linux")
        state = fixture.status()
        self.assertEqual(state["helper_schema"], "nx302j-boot-helper-v1")
        self.assertEqual(state["default"], "openwrt")
        self.assertEqual(state["next_boot"], "android")
        self.assertEqual(state["control_hex"], ANDROID_HEX)
        self.assertTrue(state["reboot_required"])
        self.assertFalse(state["automatic_return"])
        self.assertFalse(state["reboot_scheduled"])
        self.assertFalse(
            state["capabilities"]["android_once_automatic_return"],
        )
        self.assertFalse(
            state["capabilities"]["linux_success_marking"],
        )

        fixture.seed(LINUX_CONSUMED_BLOCK, intent="linux")
        state = fixture.status()
        self.assertEqual(state["next_boot"], "android")
        self.assertEqual(state["warning"], "linux_trial_consumed")

        fixture.seed(ANDROID_LEGACY_BLOCK, intent="android")
        state = fixture.status()
        self.assertEqual(state["next_boot"], "android")
        self.assertEqual(state["warning"], "legacy_android_a_success_bit")
        self.assertFalse(state["linux_successful"])

        fixture.seed(b"\0" * 32, intent="android")
        failed = fixture.run("status", "--json")
        self.assertNotEqual(failed.returncode, 0)
        payload = json.loads(failed.stdout)
        self.assertEqual(payload["ok"], 0)
        self.assertEqual(payload["error"], "unexpected_control")
        self.assertEqual(payload["next_boot"], "unknown")
        self.assertEqual(payload["warning"], "unexpected_control")
        self.assertFalse(payload["android_b_preserved"])
        self.assertFalse(payload["pending_android_once"])
        self.assertFalse(payload["reboot_required"])
        self.assertTrue(
            all(
                value is False
                for key, value in payload["capabilities"].items()
                if key != "linux_success_marking"
            )
        )
        self.assertFalse(payload["capabilities"]["linux_success_marking"])

        plain = fixture.run("status")
        self.assertNotEqual(plain.returncode, 0)
        self.assertIn("warning: unexpected_control", plain.stdout)

    def test_status_and_next_survive_broken_path_od(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_LEGACY_BLOCK, intent="linux")
        fixture.install_tool_shim("od", "#!/bin/sh\nexit 127\n")
        busybox = fixture.fake_bin / "e5-busybox"
        fixture.install_tool_shim(
            "e5-busybox",
            "#!/bin/sh\n"
            '[ "${1:-}" = od ] || exit 127\n'
            "shift\n"
            'exec /usr/bin/od "$@"\n',
        )

        result = fixture.run(
            "status",
            "--json",
            NX_BOOT_BUSYBOX=shell_path(busybox),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["control_hex"], ANDROID_LEGACY_HEX)
        self.assertEqual(state["warning"], "legacy_android_a_success_bit")

        next_boot = fixture.run("next", NX_BOOT_BUSYBOX=shell_path(busybox))
        self.assertEqual(next_boot.returncode, 0, next_boot.stderr)
        self.assertEqual(next_boot.stdout.strip(), "android")

    def test_status_cli_defaults_and_rejects_extra_arguments(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        defaulted = fixture.run()
        self.assertEqual(defaulted.returncode, 0, defaulted.stderr)
        self.assertIn("default boot: openwrt", defaulted.stdout)
        self.assertIn("next boot: openwrt", defaulted.stdout)

        before_misc = fixture.misc.read_bytes()
        for args in (("status", "bogus"), ("next", "extra"), ("android-switch", "extra")):
            with self.subTest(args=args):
                result = fixture.run(*args)
                self.assertEqual(result.returncode, 2)
                self.assertIn("usage:", result.stderr)
                self.assertEqual(fixture.misc.read_bytes(), before_misc)
                self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")

    def test_next_prints_upstream_vocabulary_for_info_screen(self) -> None:
        """settings.uc next_boot() accepts only linux|android from e5-next-boot next."""
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        result = fixture.run("next")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "linux")
        # status --json keeps the NX302J field vocabulary used by nxboot/UI.
        state = fixture.status()
        self.assertEqual(state["next_boot"], "openwrt")
        self.assertEqual(state["default"], "openwrt")

    def test_read_only_status_and_next_do_not_create_intent_directory(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        shutil.rmtree(fixture.conf.parent)
        self.assertFalse(fixture.conf.parent.exists())

        state = fixture.status()
        self.assertEqual(state["default"], "android")
        self.assertEqual(state["next_boot"], "android")
        self.assertFalse(fixture.conf.parent.exists())

        result = fixture.run("next")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stdout.strip(), "android")
        self.assertFalse(fixture.conf.parent.exists())

    def test_misc_resolver_reads_e5linux_runtime_path(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent=None)
        source = fixture.runtime / "misc-dev"
        source.write_text(shell_path(fixture.misc) + "\n", encoding="utf-8")
        result = fixture.run(
            "status", "--json",
            NX_BOOT_MISC="",
            NX_BOOT_MISC_FILE=shell_path(source),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        state = json.loads(result.stdout)
        self.assertEqual(state["next_boot"], "android")
        self.assertEqual(state["control_hex"], ANDROID_HEX)

    def test_wrong_profile_or_linux_slot_is_rejected_without_writes(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="linux")
        before = fixture.misc.read_bytes()
        fixture.profile.write_text("changxing60\n", encoding="ascii", newline="\n")
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("device profile is not nx302j", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)

        fixture.profile.write_text("nx302j\n", encoding="ascii", newline="\n")
        fixture.slot_file.write_text("b\n", encoding="ascii", newline="\n")
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("Linux slot is not A", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)

    def test_missing_or_non_file_misc_target_is_rejected_without_writes(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        missing = self.root / "missing-misc-device"
        directory = self.root / "directory-misc-device"
        directory.mkdir()

        for label, target in (("missing", missing), ("directory", directory)):
            with self.subTest(label=label, action="status"):
                result = fixture.run(
                    "status", "--json",
                    NX_BOOT_MISC=shell_path(target),
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "misc target unavailable; boot control unchanged",
                    result.stderr,
                )
                self.assertFalse(missing.exists())

            with self.subTest(label=label, action="default-openwrt"):
                result = fixture.run(
                    "default-openwrt",
                    NX_BOOT_MISC=shell_path(target),
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "misc target unavailable; boot control unchanged",
                    result.stderr,
                )
                self.assertEqual(fixture.misc.read_bytes(), before)
                self.assertEqual(
                    fixture.conf.read_text(encoding="ascii").strip(),
                    "android",
                )
                self.assertFalse(fixture.manual.exists())
                self.assertFalse(missing.exists())

    def test_manual_selection_marker_failure_blocks_all_writes(self) -> None:
        base = self.root / "manual-gate"
        base.mkdir()
        cases = (
            ("default_openwrt", "default-openwrt", ANDROID_BLOCK, "android"),
            ("android_switch", "android-switch", ANDROID_BLOCK, "android"),
            ("android_once", "android-once", LINUX_BLOCK, "linux"),
        )
        for index, (name, command, control, intent) in enumerate(cases):
            with self.subTest(name=name):
                case_root = base / str(index)
                fixture = Fixture(case_root, SHELL, case_root / "fakebin")
                fixture.seed(control, intent=intent)
                before_misc = fixture.misc.read_bytes()
                before_conf = fixture.conf.read_bytes()
                blocker = case_root / "not-a-directory"
                blocker.write_text("block\n", encoding="ascii")
                manual = blocker / "openwrt-boot-manual"
                result = fixture.run(
                    command,
                    NX_BOOT_MANUAL=shell_path(manual),
                )
                self.assertNotEqual(result.returncode, 0)
                self.assertIn(
                    "manual selection marker unavailable; boot control unchanged",
                    result.stderr,
                )
                self.assertEqual(fixture.misc.read_bytes(), before_misc)
                self.assertEqual(fixture.conf.read_bytes(), before_conf)
                self.assertFalse(fixture.once_marker.exists())
                self.assertFalse(manual.exists())

    def test_default_openwrt_and_android_switch_preserve_other_page_bytes(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["helper_schema"], "nx302j-boot-helper-v1")
        self.assertEqual(payload["upstream_operation"], "linux")
        self.assertEqual(payload["persistent_default"], "openwrt")
        self.assertFalse(payload["linux_successful"])
        self.assertFalse(payload["reboot_required"])
        after = fixture.misc.read_bytes()
        self.assertEqual(after[:0x800], before[:0x800])
        self.assertEqual(after[0x820:], before[0x820:])
        self.assertEqual(after[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "linux")
        self.assertEqual(fixture.status()["next_boot"], "openwrt")
        self.assertFalse(fixture.status()["reboot_required"])

        result = fixture.run("android-switch")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["helper_schema"], "nx302j-boot-helper-v1")
        self.assertEqual(payload["upstream_operation"], "android")
        self.assertTrue(payload["reboot_required"])
        self.assertFalse(payload["reboot_scheduled"])
        after_switch = fixture.misc.read_bytes()
        self.assertEqual(after_switch[:0x800], before[:0x800])
        self.assertEqual(after_switch[0x820:], before[0x820:])
        self.assertEqual(after_switch[0x800:0x820], ANDROID_BLOCK)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")
        state = fixture.status()
        self.assertEqual(state["default"], "android")
        self.assertEqual(state["next_boot"], "android")
        self.assertFalse(state["reboot_required"])

    def test_upstream_next_boot_linux_and_android_aliases(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        linux_alias = fixture.run("linux")
        self.assertEqual(linux_alias.returncode, 0, linux_alias.stderr)
        linux_payload = json.loads(linux_alias.stdout)
        self.assertEqual(linux_payload["op"], "default_openwrt")
        self.assertEqual(linux_payload["next_boot"], "openwrt")
        self.assertFalse(linux_payload["reboot_scheduled"])

        android_alias = fixture.run("android")
        self.assertEqual(android_alias.returncode, 0, android_alias.stderr)
        android_payload = json.loads(android_alias.stdout)
        self.assertEqual(android_payload["op"], "android_switch")
        self.assertEqual(android_payload["next_boot"], "android")
        self.assertTrue(android_payload["reboot_required"])
        self.assertFalse(android_payload["reboot_scheduled"])

    def test_android_once_keeps_openwrt_default_and_requires_handoff(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        result = fixture.run("android-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(payload["helper_schema"], "nx302j-boot-helper-v1")
        self.assertEqual(payload["upstream_equivalent"], "android_switch")
        self.assertTrue(payload["one_shot"])
        self.assertEqual(payload["persistent_default"], "openwrt")
        self.assertEqual(payload["next_boot"], "android")
        self.assertFalse(payload["automatic_return"])
        self.assertEqual(payload["return_contract"], "android_handoff_required")
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "linux")
        self.assertTrue(fixture.once_marker.is_file())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)

        state = fixture.status()
        self.assertEqual(state["default"], "openwrt")
        self.assertEqual(state["next_boot"], "android")
        self.assertTrue(state["pending_android_once"])
        self.assertFalse(state["automatic_return"])
        self.assertEqual(state["return_contract"], "android_handoff_required")

        # The OpenWrt boot-success hook must not cancel a pending request.
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        self.assertFalse(json.loads(rearm.stdout)["changed"])
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)

        # A later OpenWrt handoff is observed on rearm, then the trial is rearmed.
        page = bytearray(fixture.misc.read_bytes())
        page[0x800:0x820] = LINUX_BLOCK
        fixture.misc.write_bytes(page)
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        payload = json.loads(rearm.stdout)
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["reason"], "android_once_handoff_observed")
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "linux")

    def test_duplicate_android_once_is_rejected_without_mutating_pending_state(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        first = fixture.run("android-once")
        self.assertEqual(first.returncode, 0, first.stderr)
        marker_before = fixture.once_marker.read_bytes()
        misc_before = fixture.misc.read_bytes()
        conf_before = fixture.conf.read_bytes()

        duplicate = fixture.run("android-once")
        self.assertNotEqual(duplicate.returncode, 0)
        self.assertIn("android once is already pending", duplicate.stderr)
        self.assertEqual(fixture.once_marker.read_bytes(), marker_before)
        self.assertEqual(fixture.misc.read_bytes(), misc_before)
        self.assertEqual(fixture.conf.read_bytes(), conf_before)

    def test_offline_boot_state_machine_preserves_bounded_fallback(self) -> None:
        fixture = self.fixture

        # Initial Android default: no pending handoff and no reboot required.
        fixture.seed(ANDROID_BLOCK, intent="android")
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"], state["reboot_required"],
             state["pending_android_once"]),
            ("android", "android", False, False),
        )

        # Explicit OpenWrt default arms only the bounded Linux A template.
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")
        self.assertTrue(fixture.manual.is_file())
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"], state["control_hex"],
             state["warning"], state["linux_successful"],
             state["pending_android_once"]),
            ("openwrt", "openwrt", LINUX_HEX, "none", False, False),
        )

        # Simulate LK consuming a Linux try. The next target is Android until
        # the S99 rearm runs again, and Linux successful remains zero.
        page = bytearray(fixture.misc.read_bytes())
        page[0x800:0x820] = LINUX_CONSUMED_BLOCK
        fixture.misc.write_bytes(page)
        state = fixture.status()
        self.assertEqual(state["next_boot"], "android")
        self.assertEqual(state["warning"], "linux_trial_consumed")
        self.assertTrue(state["reboot_required"])
        self.assertFalse(state["linux_successful"])
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        self.assertEqual(
            json.loads(rearm.stdout)["reason"], "default_is_openwrt")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertFalse(fixture.status()["linux_successful"])

        # A one-shot Android request leaves OpenWrt as persistent default,
        # keeps its handoff marker across rearm, and is superseded cleanly by
        # an explicit persistent Android switch.
        result = fixture.run("android-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["automatic_return"],
             state["return_contract"]),
            ("openwrt", "android", True, False, "android_handoff_required"),
        )
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        self.assertEqual(
            json.loads(rearm.stdout)["reason"], "android_once_pending")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)
        self.assertTrue(fixture.once_marker.is_file())

        # An explicit OpenWrt choice supersedes a pending one-shot request,
        # clears its marker, and restores the bounded Linux fallback page.
        cancelled = fixture.run("default-openwrt")
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertFalse(fixture.once_marker.exists())
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["return_contract"],
             state["reboot_required"]),
            ("openwrt", "openwrt", False, "not_applicable", False),
        )
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

        # Request one-shot Android again before checking rearm and explicit
        # persistent Android selection.
        result = fixture.run("android-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        switched = fixture.run("android-switch")
        self.assertEqual(switched.returncode, 0, switched.stderr)
        self.assertFalse(fixture.once_marker.exists())
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["reboot_required"]),
            ("android", "android", False, False),
        )

        # Explicit Android selection gates automatic promotion for this boot.
        auto = fixture.run("--auto-default")
        self.assertEqual(auto.returncode, 0, auto.stderr)
        self.assertEqual(
            json.loads(auto.stdout)["reason"], "manual_selection")
        fixture.manual.unlink()
        auto = fixture.run("--auto-default")
        self.assertEqual(auto.returncode, 0, auto.stderr)
        payload = json.loads(auto.stdout)
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["reason"], "promoted_after_normal_boot")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertFalse(payload["linux_successful"])

        # A later Android handoff back to Linux is observed by rearm, which
        # consumes the one-shot marker and rearms a bounded Linux trial.
        result = fixture.run("android-once")
        self.assertEqual(result.returncode, 0, result.stderr)
        page = bytearray(fixture.misc.read_bytes())
        page[0x800:0x820] = LINUX_BLOCK
        fixture.misc.write_bytes(page)
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        payload = json.loads(rearm.stdout)
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["reason"], "android_once_handoff_observed")
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertFalse(fixture.status()["linux_successful"])

    def test_rearm_only_runs_for_openwrt_intent(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        result = fixture.run("--rearm")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertFalse(payload["changed"])
        self.assertEqual(payload["reason"], "default_is_not_openwrt")
        self.assertEqual(payload["next_boot"], "unchanged")
        self.assertEqual(fixture.misc.read_bytes(), before)

        fixture.seed(ANDROID_BLOCK, intent="linux")
        result = fixture.run("--rearm")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertTrue(json.loads(result.stdout)["changed"])
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertFalse(fixture.status()["linux_successful"])

    def test_rearm_extends_each_bounded_boot_without_linux_success(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_CONSUMED_BLOCK, intent="linux")
        for boot in range(2):
            with self.subTest(boot=boot):
                result = fixture.run("--rearm")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertTrue(payload["changed"])
                self.assertFalse(payload["linux_successful"])
                self.assertEqual(
                    fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
                # The next LK attempt consumes one of the two trial tries.
                page = bytearray(fixture.misc.read_bytes())
                page[0x800:0x820] = LINUX_CONSUMED_BLOCK
                fixture.misc.write_bytes(page)

    def test_auto_default_gates_and_promotion(self) -> None:
        base = self.root / "gates"
        base.mkdir()
        cases = [
            ("manual", {"manual": True}, "manual_selection"),
            ("failsafe", {"failsafe": True}, "failsafe"),
            ("charging", {"cmdline": "console=ttyS0 androidboot.mode=charger"}, "charging_boot"),
            ("trial", {"cmdline": "console=ttyS0 e5.openwrt=1"}, "trial_image"),
            ("unknown", {"intent": "mystery"}, "unknown_intent"),
        ]
        for index, (name, setup, reason) in enumerate(cases):
            with self.subTest(name=name):
                case_root = base / str(index)
                fixture = Fixture(case_root, SHELL, case_root / "fakebin")
                fixture.seed(ANDROID_BLOCK, intent=setup.get("intent", "android"))
                if setup.get("manual"):
                    fixture.manual.write_bytes(b"manual\n")
                if setup.get("failsafe"):
                    fixture.failsafe.write_bytes(b"failsafe\n")
                if setup.get("cmdline"):
                    fixture.cmdline.write_text(setup["cmdline"] + "\n", encoding="ascii")
                before_page = fixture.misc.read_bytes()
                result = fixture.run("--auto-default")
                self.assertEqual(result.returncode, 0, result.stderr)
                payload = json.loads(result.stdout)
                self.assertFalse(payload["changed"])
                self.assertEqual(payload["reason"], reason)
                self.assertEqual(fixture.misc.read_bytes(), before_page)

        fixture = Fixture(base / "promote", SHELL, base / "promote/fakebin")
        fixture.seed(ANDROID_BLOCK, intent="android")
        result = fixture.run("--auto-default")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["reason"], "promoted_after_normal_boot")
        self.assertEqual(payload["persistent_default"], "openwrt")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "linux")

        stale = Fixture(base / "stale-marker", SHELL, base / "stale-marker/fakebin")
        stale.seed(ANDROID_BLOCK, intent="android")
        stale.once_marker.write_text("pending\n", encoding="ascii", newline="\n")
        promoted = stale.run("--auto-default")
        self.assertEqual(promoted.returncode, 0, promoted.stderr)
        self.assertTrue(json.loads(promoted.stdout)["changed"])
        self.assertFalse(stale.once_marker.exists())
        self.assertEqual(stale.conf.read_text(encoding="ascii"), "linux\n")
        self.assertEqual(stale.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

    def test_lock_contention_changes_nothing(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        result = fixture.run("default-openwrt", NX_TEST_LOCK_BUSY=1)
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot control busy", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")

    def _install_dd_shim(self, mode: str) -> Path:
        once = self.root / ("dd-once-" + mode)
        fixture = self.fixture
        script = f"""#!/bin/sh
set -u
mode={mode}
once={shell_path(once)}
case "$mode" in
    partition-write-all)
        case "$*" in *"of=$NX_BOOT_MISC"*"bs=4096"*) : > "$once"; exit 1 ;; esac
        ;;
esac
if [ ! -e "$once" ]; then
    case "$mode" in
        partition-write)
            case "$*" in *"of=$NX_BOOT_MISC"*"bs=4096"*) : > "$once"; exit 1 ;; esac
            ;;
        readback)
            case "$*" in *"readback.bin"*) : > "$once"; exit 1 ;; esac
            ;;
    esac
fi
exec /usr/bin/dd "$@"
"""
        fixture.install_tool_shim("dd", script)
        return once

    def _install_marker_rm_failure(self) -> Path:
        once = self.root / "rm-marker-once"
        script = f"""#!/bin/sh
once={shell_path(once)}
marker={shell_path(self.fixture.once_marker)}
for arg in "$@"; do
    if [ ! -e "$once" ] && [ "$arg" = "$marker" ]; then
        : > "$once"
        exit 1
    fi
done
exec /usr/bin/rm "$@"
"""
        self.fixture.install_tool_shim("rm", script)
        return once

    def test_partition_write_failure_rolls_back_page_and_intent(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        self._install_dd_shim("partition-write")
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc write failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")
        self.assertFalse(fixture.lock.read_bytes())

    def test_readback_failure_rolls_back_and_releases_lock(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        self._install_dd_shim("readback")
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc verify failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")

        (fixture.fake_bin / "dd").unlink()
        retry = fixture.run("default-openwrt")
        self.assertEqual(retry.returncode, 0, retry.stderr)
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

    def _install_mv_shim(self, destination: Path) -> Path:
        once = self.root / "mv-once"
        script = f"""#!/bin/sh
once={shell_path(once)}
destination={shell_path(destination)}
last=
for arg in "$@"; do last=$arg; done
if [ ! -e "$once" ] && [ "$last" = "$destination" ]; then
    : > "$once"
    exit 1
fi
exec /usr/bin/mv "$@"
"""
        self.fixture.install_tool_shim("mv", script)
        return once

    def _intent_temp_leftovers(self) -> list[Path]:
        prefix = self.fixture.conf.name + "."
        return sorted(
            path
            for path in self.fixture.conf.parent.iterdir()
            if path.name.startswith(prefix)
        )

    def test_intent_temp_files_are_created_in_target_directory(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        log = fixture.log_dir / "mktemp.log"
        script = f"""#!/bin/sh
printf '%s\\n' "$*" >> {shell_path(log)}
exec /usr/bin/mktemp "$@"
"""
        fixture.install_tool_shim("mktemp", script)
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        templates = [call for call in calls if not call.startswith("-d ")]
        self.assertGreaterEqual(len(templates), 2, calls)
        target_prefix = shell_path(fixture.conf) + "."
        for template in templates:
            with self.subTest(template=template):
                self.assertTrue(template.startswith(target_prefix), calls)
        self.assertTrue(any(".tmp." in template for template in templates), calls)
        self.assertTrue(any(".backup." in template for template in templates), calls)
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_intent_write_rejects_cross_filesystem_legacy_move(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        log = fixture.log_dir / "mv.log"
        script = f"""#!/bin/sh
log={shell_path(log)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
if [ -n "$dst" ]; then
    src_dir=${{src%/*}}
    dst_dir=${{dst%/*}}
    if [ "$src_dir" != "$dst_dir" ]; then
        printf 'CROSS_FS_REJECTED\\t%s\\t%s\\n' "$src" "$dst" >> "$log"
        exit 1
    fi
    printf 'RENAME\\t%s\\t%s\\n' "$src" "$dst" >> "$log"
fi
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)

        probe = self.root / "other-fs/default-boot.candidate"
        probe.parent.mkdir(parents=True)
        probe.write_text("linux\n", encoding="ascii")
        rejected = subprocess.run(
            [
                SHELL,
                str(fixture.fake_bin / "mv"),
                "-f",
                shell_path(probe),
                shell_path(fixture.conf),
            ],
            cwd=self.root,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        self.assertNotEqual(rejected.returncode, 0)
        self.assertIn("CROSS_FS_REJECTED", log.read_text(encoding="utf-8"))
        log.unlink()

        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(line.startswith("RENAME\t") for line in calls), calls)
        self.assertFalse(
            any(line.startswith("CROSS_FS_REJECTED") for line in calls),
            calls,
        )
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")

    def test_intent_save_failure_rolls_back_misc_and_old_intent(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        original_intent = fixture.conf.read_bytes()
        self._install_mv_shim(fixture.conf)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent persistence failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_bytes(), original_intent)
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_intent_failure_without_existing_target_keeps_target_absent(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent=None)
        before = fixture.misc.read_bytes()
        self._install_mv_shim(fixture.conf)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent persistence failed", result.stderr)
        self.assertFalse(fixture.conf.exists())
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_intent_post_rename_verification_failure_restores_original(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        original_intent = fixture.conf.read_bytes()
        before = fixture.misc.read_bytes()
        log = fixture.log_dir / "mv-restore.log"
        script = f"""#!/bin/sh
log={shell_path(log)}
conf={shell_path(fixture.conf)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
if [ "$dst" = "$conf" ]; then
    printf 'MOVE\\t%s\\t%s\\n' "$src" "$dst" >> "$log"
    case "$src" in
        "$conf".tmp.*)
            /usr/bin/mv "$@" || exit $?
            printf 'corrupt\\n' > "$conf"
            exit 0
            ;;
    esac
fi
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent persistence failed", result.stderr)
        self.assertNotIn("boot intent rollback failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_bytes(), original_intent)
        self.assertEqual(self._intent_temp_leftovers(), [])
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(calls), 2, calls)
        self.assertTrue(any(".backup." in line for line in calls), calls)
        for line in calls:
            _kind, src, dst = line.split("\t")
            with self.subTest(line=line):
                self.assertEqual(src.rsplit("/", 1)[0], dst.rsplit("/", 1)[0])

    def test_intent_rollback_failure_preserves_backup_and_restores_page(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        original_intent = fixture.conf.read_bytes()
        before = fixture.misc.read_bytes()
        script = f"""#!/bin/sh
conf={shell_path(fixture.conf)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
if [ "$dst" = "$conf" ]; then
    case "$src" in
        "$conf".tmp.*)
            /usr/bin/mv "$@" || exit $?
            printf 'corrupt\\n' > "$conf"
            exit 0
            ;;
        "$conf".backup.*)
            exit 1
            ;;
    esac
fi
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent persistence failed", result.stderr)
        self.assertIn("boot intent rollback failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(
            fixture.conf.read_text(encoding="ascii"),
            "corrupt\n",
        )
        backups = list(fixture.conf.parent.glob("default-boot.backup.*"))
        self.assertEqual(len(backups), 1, backups)
        self.assertEqual(backups[0].read_bytes(), original_intent)

    def test_intent_success_reads_back_target_and_leaves_no_temps(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fixture.conf.read_bytes(), b"linux\n")
        self.assertEqual(self._intent_temp_leftovers(), [])
        state = fixture.status()
        self.assertEqual(state["default"], "openwrt")
        self.assertEqual(state["default_intent"], "linux")
        self.assertEqual(state["next_boot"], "openwrt")

        result = fixture.run("android-switch")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(fixture.conf.read_bytes(), b"android\n")
        self.assertEqual(self._intent_temp_leftovers(), [])
        state = fixture.status()
        self.assertEqual(state["default"], "android")
        self.assertEqual(state["default_intent"], "android")
        self.assertEqual(state["next_boot"], "android")

    def test_intent_sync_prefers_fsync_when_available(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        log = fixture.log_dir / "fsync.log"
        script = f"""#!/bin/sh
printf '%s\\n' "$1" >> {shell_path(log)}
exit 0
"""
        fixture.install_tool_shim("fsync", script)
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(any(".tmp." in call for call in calls), calls)
        self.assertTrue(any(".backup." in call for call in calls), calls)
        self.assertTrue(
            any(call == shell_path(fixture.conf.parent) for call in calls),
            calls,
        )

    def test_intent_sync_uses_file_system_sync_without_fsync(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        log = fixture.log_dir / "sync.log"
        script = f"""#!/bin/sh
printf '%s\\n' "$*" >> {shell_path(log)}
exec /usr/bin/sync "$@"
"""
        fixture.install_tool_shim("sync", script)
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(call.startswith("-f ") and ".tmp." in call for call in calls),
            calls,
        )
        self.assertIn(
            "-f " + shell_path(fixture.conf.parent),
            calls,
        )

    def test_intent_fsync_failure_keeps_old_intent_and_misc(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()
        once = self.root / "fsync-candidate-failure"
        log = fixture.log_dir / "fsync-candidate-failure.log"
        script = f"""#!/bin/sh
target=$1
once={shell_path(once)}
printf '%s\\n' "$target" >> {shell_path(log)}
case "$target" in
    {shell_path(fixture.conf)}.tmp.*)
        if [ ! -e "$once" ]; then
            : > "$once"
            exit 1
        fi
        ;;
esac
exit 0
"""
        fixture.install_tool_shim("fsync", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent preparation failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(self._intent_temp_leftovers(), [])
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(".tmp." in call for call in calls),
            calls,
        )

    def test_intent_parent_fsync_failure_restores_old_intent_and_misc(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()
        once = self.root / "fsync-parent-failure"
        log = fixture.log_dir / "fsync-parent-failure.log"
        parent = shell_path(fixture.conf.parent)
        script = f"""#!/bin/sh
target=$1
once={shell_path(once)}
printf '%s\\n' "$target" >> {shell_path(log)}
if [ "$target" = {parent} ] && [ ! -e "$once" ]; then
    : > "$once"
    exit 1
fi
exit 0
"""
        fixture.install_tool_shim("fsync", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("boot intent persistence failed", result.stderr)
        self.assertNotIn("boot intent rollback failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(self._intent_temp_leftovers(), [])
        calls = log.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(calls.count(parent), 2, calls)

    def test_signal_during_page_write_rolls_back_page_and_cleans_intent_temps(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()
        once = self.root / "signal-after-page-write"
        script = f"""#!/bin/sh
once={shell_path(once)}
if [ ! -e "$once" ]; then
    case "$*" in
        *"of=$NX_BOOT_MISC"*"bs=4096"*)
            : > "$once"
            /usr/bin/dd "$@" || exit $?
            kill -TERM "$PPID"
            exit 0
            ;;
    esac
fi
exec /usr/bin/dd "$@"
"""
        fixture.install_tool_shim("dd", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(result.returncode, (143, -15))
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_signal_after_intent_rename_restores_intent_and_page(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()
        once = self.root / "signal-after-intent-rename"
        conf = shell_path(fixture.conf)
        script = f"""#!/bin/sh
once={shell_path(once)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
case "$src:$dst" in
    {conf}.tmp.*:{conf})
        if [ ! -e "$once" ]; then
            : > "$once"
            /usr/bin/mv "$@" || exit $?
            kill -TERM "$PPID"
            exit 0
        fi
        ;;
esac
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(result.returncode, (143, -15))
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_signal_after_once_marker_rename_removes_marker_and_manual(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        before_misc = fixture.misc.read_bytes()
        once = self.root / "signal-after-marker-rename"
        marker = shell_path(fixture.once_marker)
        script = f"""#!/bin/sh
once={shell_path(once)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
case "$src:$dst" in
    {marker}.tmp.*:{marker})
        if [ ! -e "$once" ]; then
            : > "$once"
            /usr/bin/mv "$@" || exit $?
            kill -TERM "$PPID"
            exit 0
        fi
        ;;
esac
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(result.returncode, (143, -15))
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertFalse(fixture.once_marker.exists())
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")

    def test_signal_after_commit_keeps_new_state_and_manual_marker(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        once = self.root / "signal-after-commit"
        script = f"""#!/bin/sh
once={shell_path(once)}
if [ "$1" = "-rf" ] && [ ! -e "$once" ]; then
    case "$2" in
        */nx-boot-compat.*)
            : > "$once"
            /usr/bin/rm "$@" || exit $?
            kill -TERM "$PPID"
            exit 0
            ;;
    esac
fi
exec /usr/bin/rm "$@"
"""
        fixture.install_tool_shim("rm", script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(result.returncode, (143, -15))
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")
        self.assertTrue(fixture.manual.is_file())
        self.assertEqual(self._intent_temp_leftovers(), [])

    def test_android_once_marker_uses_target_directory_atomic_rename(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        alt_tmp = self.root / "other-fs-tmp"
        alt_tmp.mkdir()
        log = fixture.log_dir / "marker-mv.log"
        mktemp_log = fixture.log_dir / "marker-mktemp.log"
        fsync_log = fixture.log_dir / "marker-fsync.log"

        mv_script = f"""#!/bin/sh
log={shell_path(log)}
src=
dst=
for arg in "$@"; do
    src=$dst
    dst=$arg
done
if [ -n "$dst" ]; then
    src_dir=${{src%/*}}
    dst_dir=${{dst%/*}}
    if [ "$src_dir" != "$dst_dir" ]; then
        printf 'CROSS_FS_REJECTED\\t%s\\t%s\\n' "$src" "$dst" >> "$log"
        exit 1
    fi
    printf 'RENAME\\t%s\\t%s\\n' "$src" "$dst" >> "$log"
fi
exec /usr/bin/mv "$@"
"""
        mktemp_script = f"""#!/bin/sh
printf '%s\\n' "$*" >> {shell_path(mktemp_log)}
exec /usr/bin/mktemp "$@"
"""
        fsync_script = f"""#!/bin/sh
printf '%s\\n' "$1" >> {shell_path(fsync_log)}
exit 0
"""
        fixture.install_tool_shim("mv", mv_script)
        fixture.install_tool_shim("mktemp", mktemp_script)
        fixture.install_tool_shim("fsync", fsync_script)

        result = fixture.run(
            "android-once",
            TMPDIR=shell_path(alt_tmp),
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        moves = log.read_text(encoding="utf-8").splitlines()
        marker = shell_path(fixture.once_marker)
        runtime = shell_path(fixture.runtime)
        self.assertTrue(
            any(
                line.startswith("RENAME\t" + marker + ".tmp.")
                and line.endswith("\t" + marker)
                for line in moves
            ),
            moves,
        )
        self.assertFalse(
            any(line.startswith("CROSS_FS_REJECTED") for line in moves),
            moves,
        )
        mktemps = mktemp_log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(call.startswith(marker + ".tmp.") for call in mktemps),
            mktemps,
        )
        syncs = fsync_log.read_text(encoding="utf-8").splitlines()
        self.assertTrue(
            any(call.startswith(marker + ".tmp.") for call in syncs),
            syncs,
        )
        self.assertIn(runtime, syncs)
        self.assertEqual(
            sorted(path.name for path in fixture.runtime.glob("android-once.tmp.*")),
            [],
        )
        self.assertEqual(
            list(alt_tmp.glob("android-once*")),
            [],
        )

    def test_android_once_marker_failure_happens_before_misc_write(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        before = fixture.misc.read_bytes()
        dd_log = fixture.log_dir / "dd-marker-failure.log"
        dd_script = f"""#!/bin/sh
case "$*" in
    *"of=$NX_BOOT_MISC"*) printf '%s\\n' "$*" >> {shell_path(dd_log)} ;;
esac
exec /usr/bin/dd "$@"
"""
        fixture.install_tool_shim("dd", dd_script)
        # A portable mv shim that fails when its final argument is the marker.
        once = self.root / "mv-marker-once"
        script = f"""#!/bin/sh
once={shell_path(once)}
marker={shell_path(fixture.once_marker)}
last=
for arg in "$@"; do last=$arg; done
if [ ! -e "$once" ] && [ "$last" = "$marker" ]; then
    : > "$once"
    exit 1
fi
exec /usr/bin/mv "$@"
"""
        fixture.install_tool_shim("mv", script)
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("android once persistence failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "linux")
        self.assertFalse(fixture.once_marker.exists())
        self.assertFalse(fixture.manual.exists())
        self.assertFalse(dd_log.exists())
        self.assertEqual(
            list(fixture.runtime.glob("android-once.tmp.*")),
            [],
        )

    def test_android_once_page_failure_rolls_back_page_marker_and_manual(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        before = fixture.misc.read_bytes()
        self._install_dd_shim("partition-write")
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc write failed", result.stderr)
        self.assertNotIn("android once persistence failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertFalse(fixture.once_marker.exists())
        self.assertFalse(fixture.manual.exists())
        self.assertEqual(
            list(fixture.runtime.glob("android-once.tmp.*")),
            [],
        )

    def test_android_once_failed_rollback_keeps_marker_for_rearm_recovery(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        before = fixture.misc.read_bytes()
        self._install_dd_shim("partition-write-all")
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc write failed", result.stderr)
        self.assertIn("boot control rollback failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertTrue(fixture.once_marker.is_file())
        self.assertTrue(fixture.manual.is_file())

        (fixture.fake_bin / "dd").unlink()
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        payload = json.loads(rearm.stdout)
        self.assertTrue(payload["changed"])
        self.assertEqual(payload["reason"], "android_once_handoff_observed")
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.misc.read_bytes()[:0x800], before[:0x800])
        self.assertEqual(fixture.misc.read_bytes()[0x820:], before[0x820:])
        state = fixture.status()
        self.assertFalse(state["pending_android_once"])
        self.assertFalse(state["linux_successful"])

    def test_android_once_cleanup_failure_after_rollback_is_recoverable(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        before = fixture.misc.read_bytes()
        self._install_dd_shim("partition-write")
        self._install_marker_rm_failure()
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc write failed", result.stderr)
        self.assertIn("android once recovery cleanup failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertTrue(fixture.once_marker.is_file())
        self.assertFalse(fixture.manual.exists())
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["reboot_required"]),
            ("openwrt", "openwrt", False, False),
        )

        (fixture.fake_bin / "rm").unlink()
        retried = fixture.run("android-once")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertTrue(fixture.once_marker.is_file())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)

        # The fresh request still honors a later Android handoff on rearm.
        page = bytearray(fixture.misc.read_bytes())
        page[0x800:0x820] = LINUX_BLOCK
        fixture.misc.write_bytes(page)
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

    def test_default_openwrt_cancels_pending_android_once_atomically(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        started = fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)
        self.assertTrue(fixture.once_marker.is_file())

        # A failed OpenWrt transaction restores the Android control page and
        # keeps the pending marker intact.
        fixture.misc.write_bytes(page_with(ANDROID_BLOCK, FILL))
        android_page = fixture.misc.read_bytes()
        self._install_dd_shim("partition-write")
        failed = fixture.run("default-openwrt")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("misc write failed", failed.stderr)
        self.assertEqual(fixture.misc.read_bytes(), android_page)
        self.assertTrue(fixture.once_marker.is_file())
        self.assertTrue(fixture.status()["pending_android_once"])

        # The durable page and intent commit before marker cleanup. A cleanup
        # failure reports that OpenWrt was saved and leaves a retryable marker.
        self._install_marker_rm_failure()
        partial = fixture.run("default-openwrt")
        self.assertNotEqual(partial.returncode, 0)
        self.assertIn(
            "android once cleanup failed; persistent default is OpenWrt",
            partial.stderr,
        )
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertTrue(fixture.once_marker.is_file())
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["return_contract"],
             state["reboot_required"]),
            ("openwrt", "openwrt", False, "not_applicable", False),
        )

        (fixture.fake_bin / "rm").unlink()
        retried = fixture.run("default-openwrt")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertEqual(fixture.misc.read_bytes()[:0x800], android_page[:0x800])
        self.assertEqual(fixture.misc.read_bytes()[0x820:], android_page[0x820:])

    def test_android_switch_reports_pending_marker_cleanup_failure_and_retries(self) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        started = fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertTrue(fixture.once_marker.is_file())
        self._install_marker_rm_failure()

        failed = fixture.run("android-switch")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn(
            "android once cleanup failed; persistent default is Android",
            failed.stderr,
        )
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "android\n")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)
        self.assertTrue(fixture.once_marker.is_file())
        state = fixture.status()
        self.assertEqual(state["default"], "android")
        self.assertFalse(state["pending_android_once"])

        (fixture.fake_bin / "rm").unlink()
        retried = fixture.run("android-switch")
        self.assertEqual(retried.returncode, 0, retried.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.status()["default"], "android")

    def test_stale_marker_under_android_default_is_cleared_by_default_openwrt(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        fixture.once_marker.write_text(
            "destination=android\npersistent_default=linux\n"
            "automatic_return=false\n",
            encoding="ascii",
            newline="\n",
        )
        state = fixture.status()
        self.assertFalse(state["pending_android_once"])
        self.assertEqual(state["default"], "android")
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "linux\n")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

    def test_android_once_rejected_when_default_not_openwrt(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("persistent default is not OpenWrt", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertFalse(fixture.once_marker.exists())

    def test_corrupt_once_marker_is_ignored_replaced_and_returns_to_openwrt(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="linux")
        fixture.once_marker.write_text("corrupt marker\n", encoding="ascii")
        before_misc = fixture.misc.read_bytes()

        state = fixture.status()
        self.assertEqual(state["default"], "openwrt")
        self.assertEqual(state["next_boot"], "android")
        self.assertFalse(state["pending_android_once"])
        self.assertEqual(state["return_contract"], "not_applicable")
        self.assertTrue(state["reboot_required"])
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(
            fixture.once_marker.read_text(encoding="ascii"),
            "corrupt marker\n",
        )

        started = fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        self.assertEqual(
            fixture.once_marker.read_text(encoding="ascii"),
            "destination=android\npersistent_default=linux\n"
            "automatic_return=false\n",
        )
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)
        pending = fixture.status()
        self.assertTrue(pending["pending_android_once"])
        self.assertEqual(pending["return_contract"], "android_handoff_required")

        returned = fixture.run("default-openwrt")
        self.assertEqual(returned.returncode, 0, returned.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        state = fixture.status()
        self.assertEqual(
            (state["default"], state["next_boot"],
             state["pending_android_once"], state["reboot_required"]),
            ("openwrt", "openwrt", False, False),
        )

    def test_unremovable_invalid_once_marker_blocks_new_request_without_writes(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(LINUX_BLOCK, intent="linux")
        fixture.once_marker.mkdir()
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()

        state = fixture.status()
        self.assertFalse(state["pending_android_once"])
        result = fixture.run("android-once")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn(
            "android once cleanup failed; invalid marker; boot control unchanged",
            result.stderr,
        )
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertTrue(fixture.once_marker.is_dir())

    def test_corrupt_once_marker_on_android_page_is_recovered_by_rearm(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="linux")
        fixture.once_marker.write_text("corrupt marker\n", encoding="ascii")

        result = fixture.run("--rearm")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            (payload["changed"], payload["reason"], payload["next_boot"]),
            (True, "invalid_android_once_marker_recovered", "openwrt"),
        )
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)
        self.assertFalse(fixture.once_marker.exists())
        state = fixture.status()
        self.assertEqual(
            (state["next_boot"], state["pending_android_once"]),
            ("openwrt", False),
        )

        fixture.seed(ANDROID_BLOCK, intent="linux")
        fixture.once_marker.mkdir()
        before = fixture.misc.read_bytes()
        blocked = fixture.run("--rearm")
        self.assertNotEqual(blocked.returncode, 0)
        self.assertIn(
            "android once cleanup failed; invalid marker; boot control unchanged",
            blocked.stderr,
        )
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertTrue(fixture.once_marker.is_dir())

    def test_bad_or_truncated_control_file_is_rejected_without_writes(self) -> None:
        fixture = self.fixture
        bad_crc = bytearray(ANDROID_BLOCK)
        bad_crc[31] ^= 0xFF
        cases = (
            ("bad-crc", page_with(bytes(bad_crc))),
            ("truncated", bytes(FILL[:2048])),
            ("zero-length", b""),
        )
        for name, contents in cases:
            with self.subTest(name=name, action="status"):
                fixture.seed(ANDROID_BLOCK, intent="linux")
                fixture.misc.write_bytes(contents)
                fixture.once_marker.unlink(missing_ok=True)
                before = fixture.misc.read_bytes()
                before_conf = fixture.conf.read_bytes()
                status = fixture.run("status", "--json")
                self.assertNotEqual(status.returncode, 0)
                if len(contents) == 4096:
                    payload = json.loads(status.stdout)
                    self.assertEqual(payload["ok"], 0)
                    self.assertEqual(payload["warning"], "unexpected_control")
                else:
                    self.assertIn("misc read failed", status.stderr)
                self.assertEqual(fixture.misc.read_bytes(), before)
                self.assertEqual(fixture.conf.read_bytes(), before_conf)

            for action in (
                "default-openwrt",
                "android-switch",
                "android-once",
                "--rearm",
            ):
                with self.subTest(name=name, action=action):
                    fixture.seed(ANDROID_BLOCK, intent="linux")
                    fixture.misc.write_bytes(contents)
                    fixture.once_marker.unlink(missing_ok=True)
                    fixture.manual.unlink(missing_ok=True)
                    before = fixture.misc.read_bytes()
                    before_conf = fixture.conf.read_bytes()
                    result = fixture.run(action)
                    self.assertNotEqual(result.returncode, 0)
                    self.assertEqual(fixture.misc.read_bytes(), before)
                    self.assertEqual(fixture.conf.read_bytes(), before_conf)
                    self.assertFalse(fixture.once_marker.exists())
                    self.assertFalse(fixture.manual.exists())

    def test_corrupt_and_non_file_intents_are_never_treated_as_valid(
        self,
    ) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        fixture.conf.write_bytes(b"linux\ncorrupt\n")
        before = fixture.misc.read_bytes()

        state = fixture.status()
        self.assertEqual(state["default"], "unknown")
        self.assertEqual(state["default_intent"], "unknown")
        self.assertFalse(state["pending_android_once"])
        rearm = fixture.run("--rearm")
        self.assertEqual(rearm.returncode, 0, rearm.stderr)
        self.assertFalse(json.loads(rearm.stdout)["changed"])
        once = fixture.run("android-once")
        self.assertNotEqual(once.returncode, 0)
        auto = fixture.run("--auto-default")
        self.assertEqual(auto.returncode, 0, auto.stderr)
        self.assertEqual(
            json.loads(auto.stdout)["reason"], "unknown_intent")
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_bytes(), b"linux\ncorrupt\n")

        repaired = fixture.run("default-openwrt")
        self.assertEqual(repaired.returncode, 0, repaired.stderr)
        self.assertEqual(fixture.conf.read_bytes(), b"linux\n")
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

        fixture.seed(ANDROID_BLOCK, intent="android")
        fixture.manual.unlink(missing_ok=True)
        fixture.conf.unlink()
        fixture.conf.mkdir()
        before = fixture.misc.read_bytes()
        state = fixture.status()
        self.assertEqual(state["default_intent"], "unknown")
        failed = fixture.run("default-openwrt")
        self.assertNotEqual(failed.returncode, 0)
        self.assertIn("boot intent backup failed", failed.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertTrue(fixture.conf.is_dir())
        self.assertFalse(fixture.manual.exists())

    def test_unknown_or_role_swapped_current_control_is_rejected(self) -> None:
        fixture = self.fixture
        swapped = bytearray(LINUX_BLOCK)
        swapped[0:4] = b"_b\0\0"
        swapped[28:32] = struct.pack("<I", zlib.crc32(swapped[:28]) & 0xFFFFFFFF)
        fixture.seed(bytes(swapped), intent="android")
        before = fixture.misc.read_bytes()
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("unexpected NX302J boot control", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")

        # A pending marker must not turn an unknown control page into a
        # successful "still pending Android" rearm reply.
        fixture.once_marker.write_text("pending\n", encoding="ascii")
        fixture.conf.write_text("linux\n", encoding="ascii", newline="\n")
        rearm = fixture.run("--rearm")
        self.assertNotEqual(rearm.returncode, 0)
        self.assertIn("unexpected NX302J boot control", rearm.stderr)
        self.assertEqual(rearm.stdout, "")
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertTrue(fixture.once_marker.is_file())

    def test_misc_sync_failure_reports_error_and_restores_previous_state(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        before = fixture.misc.read_bytes()
        once = self.root / "sync-once"
        fsync_log = fixture.log_dir / "fsync-during-sync-failure.log"
        fsync_script = f"""#!/bin/sh
printf '%s\\n' "$1" >> {shell_path(fsync_log)}
exit 0
"""
        sync_script = f"""#!/bin/sh
once={shell_path(once)}
if [ "$#" -eq 0 ] && [ ! -e "$once" ]; then
    : > "$once"
    exit 1
fi
exec /usr/bin/sync "$@"
"""
        fixture.install_tool_shim("fsync", fsync_script)
        fixture.install_tool_shim("sync", sync_script)
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("misc sync failed", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii"), "android\n")
        self.assertFalse(fixture.manual.exists())

    def test_every_real_misc_dd_call_uses_4096_byte_blocks(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        log = fixture.log_dir / "dd.log"
        script = f"""#!/bin/sh
case "$*" in
    *"$NX_BOOT_MISC"*) printf '%s\\n' "$*" >> {shell_path(log)} ;;
esac
exec /usr/bin/dd "$@"
"""
        fixture.install_tool_shim("dd", script)
        result = fixture.run("default-openwrt")
        self.assertEqual(result.returncode, 0, result.stderr)
        lines = log.read_text(encoding="utf-8").splitlines()
        self.assertGreaterEqual(len(lines), 3)
        self.assertTrue(any(" of=" in line for line in lines), lines)
        self.assertTrue(any(line.startswith("if=") or " if=" in line for line in lines), lines)
        for line in lines:
            with self.subTest(line=line):
                self.assertIn("bs=4096", line)
                self.assertNotIn("bs=1 ", line)

    def test_trial_image_is_never_accepted_as_default(self) -> None:
        fixture = self.fixture
        fixture.seed(ANDROID_BLOCK, intent="android")
        fixture.cmdline.write_text("console=ttyS0 e5.openwrt=1\n", encoding="ascii")
        before = fixture.misc.read_bytes()
        result = fixture.run("default-openwrt")
        self.assertNotEqual(result.returncode, 0)
        self.assertIn("never the default boot", result.stderr)
        self.assertEqual(fixture.misc.read_bytes(), before)
        self.assertEqual(fixture.conf.read_text(encoding="ascii").strip(), "android")

    def test_trial_image_guard_contract_blocks_premature_rearm(self) -> None:
        fixture = self.fixture
        fixture.cmdline.write_text(
            "console=ttyS0 e5.openwrt=180\n", encoding="ascii")
        fixture.seed(LINUX_CONSUMED_BLOCK, intent="linux")
        fixture.once_marker.write_text(
            "destination=android\npersistent_default=linux\n"
            "automatic_return=false\n",
            encoding="ascii",
            newline="\n",
        )
        before_misc = fixture.misc.read_bytes()
        before_conf = fixture.conf.read_bytes()
        result = fixture.run("--rearm")
        self.assertEqual(result.returncode, 0, result.stderr)
        payload = json.loads(result.stdout)
        self.assertEqual(
            (payload["changed"], payload["reason"]),
            (False, "trial_image"),
        )
        self.assertFalse(payload["linux_successful"])
        self.assertEqual(fixture.misc.read_bytes(), before_misc)
        self.assertEqual(fixture.conf.read_bytes(), before_conf)
        self.assertTrue(fixture.once_marker.is_file())
        state = fixture.status()
        self.assertEqual(
            (state["next_boot"], state["warning"], state["reboot_required"]),
            ("android", "linux_trial_consumed", True),
        )
        self.assertFalse(state["linux_successful"])
        self.assertTrue(state["android_b_preserved"])
        self.assertFalse(state["automatic_return"])

    def test_no_reboot_state_machine_matrix_never_marks_linux_success(self) -> None:
        fixture = self.fixture
        android_templates = {
            ANDROID_BLOCK: (ANDROID_HEX, "android", "none"),
            ANDROID_CONSUMED_BLOCK: (ANDROID_CONSUMED_HEX, "android", "none"),
            ANDROID_LEGACY_BLOCK: (
                ANDROID_LEGACY_HEX, "android", "legacy_android_a_success_bit"),
        }
        templates = {
            LINUX_BLOCK: (LINUX_HEX, "openwrt", "none"),
            LINUX_CONSUMED_BLOCK: (
                LINUX_CONSUMED_HEX, "android", "linux_trial_consumed"),
            LINUX_LEGACY_BLOCK: (LINUX_LEGACY_HEX, "openwrt", "none"),
            LINUX_LEGACY_CONSUMED_BLOCK: (
                LINUX_LEGACY_CONSUMED_HEX, "android", "linux_trial_consumed"),
            **android_templates,
        }
        for intent in ("linux", "android"):
            for block, (raw_hex, next_boot, warning) in templates.items():
                marker_present = True
                with self.subTest(intent=intent, block=raw_hex):
                    fixture.cmdline.write_text(
                        "console=ttyS0 normal boot\n", encoding="ascii")
                    fixture.seed(block, intent=intent)
                    fixture.once_marker.write_text(
                        "destination=android\npersistent_default=linux\n"
                        "automatic_return=false\n",
                        encoding="ascii",
                        newline="\n",
                    )
                    before = (
                        fixture.misc.read_bytes(),
                        fixture.conf.read_bytes(),
                        fixture.once_marker.read_bytes(),
                    )
                    state = fixture.status()
                    pending = (
                        intent == "linux"
                        and marker_present
                        and block in android_templates
                    )
                    expected_reboot = (
                        pending
                        or (next_boot == "openwrt" and intent == "android")
                        or (next_boot == "android" and intent == "linux")
                    )
                    self.assertEqual(state["default_intent"], intent)
                    self.assertEqual(state["control_hex"], raw_hex)
                    self.assertEqual(state["next_boot"], next_boot)
                    self.assertEqual(state["warning"], warning)
                    self.assertEqual(state["pending_android_once"], pending)
                    self.assertEqual(state["reboot_required"], expected_reboot)
                    self.assertFalse(state["linux_successful"])
                    self.assertTrue(state["android_b_preserved"])
                    self.assertFalse(state["automatic_return"])
                    self.assertFalse(state["reboot_scheduled"])
                    self.assertEqual(
                        state["capabilities"]["reboot_scheduling"], False)
                    self.assertEqual(
                        state["capabilities"]["linux_success_marking"], False)
                    self.assertEqual(
                        (
                            fixture.misc.read_bytes(),
                            fixture.conf.read_bytes(),
                            fixture.once_marker.read_bytes(),
                        ),
                        before,
                    )

    def test_all_fixed_controls_complete_safe_no_reboot_transition_cycle(self) -> None:
        fixture = self.fixture
        for index, block in enumerate((
            LINUX_BLOCK,
            LINUX_CONSUMED_BLOCK,
            LINUX_LEGACY_BLOCK,
            LINUX_LEGACY_CONSUMED_BLOCK,
            ANDROID_BLOCK,
            ANDROID_CONSUMED_BLOCK,
            ANDROID_LEGACY_BLOCK,
        )):
            with self.subTest(control=block.hex()):
                fixture.seed(block, intent="linux")
                fixture.once_marker.unlink(missing_ok=True)
                fixture.manual.unlink(missing_ok=True)

                def run_ok(action: str) -> dict:
                    result = fixture.run(action)
                    self.assertEqual(result.returncode, 0, result.stderr)
                    payload = json.loads(result.stdout)
                    if "linux_successful" in payload:
                        self.assertIs(payload["linux_successful"], False)
                    if "reboot_scheduled" in payload:
                        self.assertIs(payload["reboot_scheduled"], False)
                    return payload

                rearm = run_ok("--rearm")
                self.assertEqual(
                    (rearm["changed"], rearm["next_boot"]),
                    (True, "openwrt"),
                )
                self.assertEqual(
                    fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

                once = run_ok("android-once")
                self.assertEqual(
                    (once["persistent_default"], once["next_boot"],
                     once["one_shot"], once["automatic_return"]),
                    ("openwrt", "android", True, False),
                )
                self.assertTrue(fixture.once_marker.is_file())
                pending = fixture.status()
                self.assertTrue(pending["pending_android_once"])

                cancelled = run_ok("default-openwrt")
                self.assertEqual(
                    (cancelled["persistent_default"],
                     cancelled["next_boot"]),
                    ("openwrt", "openwrt"),
                )
                self.assertFalse(fixture.once_marker.exists())
                self.assertEqual(
                    fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

                switched = run_ok("android-switch")
                self.assertEqual(
                    (switched["persistent_default"], switched["next_boot"]),
                    ("android", "android"),
                )
                self.assertEqual(fixture.conf.read_text(encoding="ascii"),
                                 "android\n")
                self.assertTrue(fixture.manual.is_file())
                self.assertEqual(
                    fixture.misc.read_bytes()[0x800:0x820], ANDROID_BLOCK)

                # /run is tmpfs; simulate the next normal boot clearing only
                # the session-scoped manual marker before auto-default runs.
                fixture.manual.unlink()
                promoted = run_ok("--auto-default")
                self.assertEqual(
                    (promoted["changed"], promoted["persistent_default"],
                     promoted["next_boot"]),
                    (True, "openwrt", "openwrt"),
                )
                self.assertEqual(fixture.conf.read_text(encoding="ascii"),
                                 "linux\n")
                self.assertEqual(
                    fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

                state = fixture.status()
                self.assertEqual(
                    (state["default"], state["default_intent"],
                     state["next_boot"], state["warning"]),
                    ("openwrt", "linux", "openwrt", "none"),
                )
                self.assertFalse(state["linux_successful"])
                self.assertTrue(state["android_b_preserved"])
                self.assertFalse(state["automatic_return"])
                self.assertFalse(state["reboot_scheduled"])
                decoded = decode_block(LINUX_BLOCK)
                self.assertEqual(decoded["a"]["tries"], 2, index)
                self.assertFalse(decoded["a"]["successful"])
                self.assertTrue(decoded["b"]["successful"])


@unittest.skipIf(NODE is None or SHELL is None,
                 "requires node and a POSIX shell for RPC contract tests")
class RpcContractTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(prefix="nx-boot-rpc-")
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.fixture = Fixture(self.root, SHELL, self.root / "fakebin")
        self.fixture.seed(LINUX_BLOCK, intent="linux")
        self.status = self.fixture.status()

    def helper_reply(self, op: str) -> dict:
        fixture = self.fixture
        fixture.once_marker.unlink(missing_ok=True)
        if op == "default_openwrt":
            fixture.seed(ANDROID_BLOCK, intent="android")
            result = fixture.run("default-openwrt")
        elif op == "android_switch":
            fixture.seed(LINUX_BLOCK, intent="linux")
            result = fixture.run("android-switch")
        elif op == "android_once":
            fixture.seed(LINUX_BLOCK, intent="linux")
            result = fixture.run("android-once")
        else:
            raise AssertionError(op)
        self.assertEqual(result.returncode, 0, result.stderr)
        return json.loads(result.stdout)

    def status_with(self, mutator) -> dict:
        value = json.loads(json.dumps(self.status))
        mutator(value)
        return value

    def assert_status_rejected(self, state: dict) -> None:
        result = run_rpc(
            ["call", "status"],
            helper_output=json.dumps(state, ensure_ascii=False),
        )
        self.assertEqual(result["code"], 0, result)
        response = result["response"]
        self.assertEqual(response["ok"], 0, response)
        self.assertEqual(response["error"], "invalid boot helper reply", response)
        self.assertFalse(response["reboot_scheduled"])
        self.assertTrue(response["detail"])

    def test_rpc_list_and_status_contracts(self) -> None:
        listed = run_rpc(["list"])
        self.assertEqual(listed["code"], 0, listed)
        self.assertEqual(listed["response"], {
            "status": {},
            "act": {"op": "String", "confirm": False},
        })
        self.assertEqual(listed["commands"], [])

        normal = run_rpc(
            ["call", "status"],
            helper_output=json.dumps(self.status, ensure_ascii=False),
        )
        self.assertEqual(normal["code"], 0, normal)
        self.assertEqual(normal["response"], self.status)
        self.assertEqual(len(normal["commands"]), 1)
        self.assertTrue(normal["commands"][0].endswith(" status --json 2>&1"))
        self.assertIn("/opt/e5/e5-next-boot", normal["commands"][0])

        started = self.fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        pending_state = self.fixture.status()
        self.assertTrue(pending_state["pending_android_once"])
        pending = run_rpc(
            ["call", "status"],
            helper_output=json.dumps(pending_state, ensure_ascii=False),
        )
        self.assertEqual(pending["response"], pending_state)
        self.assertEqual(
            pending["response"]["return_contract"],
            "android_handoff_required",
        )

    def test_rpc_act_requires_json_boolean_and_allowlisted_op(self) -> None:
        invalid_payloads = [
            {"op": "default_openwrt"},
            {"op": "default_openwrt", "confirm": False},
            {"op": "default_openwrt", "confirm": "true"},
            {"op": "default_openwrt", "confirm": 1},
            {"op": "default_openwrt", "confirm": None},
        ]
        for payload in invalid_payloads:
            with self.subTest(payload=payload):
                result = run_rpc(
                    ["call", "act"],
                    payload=payload,
                    helper_output="{}",
                )
                self.assertEqual(result["response"]["ok"], 0)
                self.assertEqual(
                    result["response"]["error"], "confirmation required")
                self.assertEqual(result["commands"], [])

        for op in ("reboot", "poweroff", "default-openwrt", 1, None):
            with self.subTest(op=op):
                result = run_rpc(
                    ["call", "act"],
                    payload={"op": op, "confirm": True},
                    helper_output="{}",
                )
                self.assertEqual(result["response"]["ok"], 0)
                self.assertEqual(
                    result["response"]["error"], "unknown operation")
                self.assertEqual(result["commands"], [])

        malformed = run_rpc(["call", "act"], raw_input="{")
        self.assertEqual(malformed["response"]["ok"], 0)
        self.assertEqual(malformed["response"]["error"], "invalid request")
        self.assertEqual(malformed["commands"], [])

        reply = self.helper_reply("default_openwrt")
        accepted = run_rpc(
            ["call", "act"],
            payload={"op": "default_openwrt", "confirm": True},
            helper_output=json.dumps(reply, ensure_ascii=False),
        )
        self.assertEqual(accepted["response"], reply)
        self.assertEqual(len(accepted["commands"]), 1)
        self.assertTrue(
            accepted["commands"][0].endswith(" default-openwrt 2>&1"))

        extras = run_rpc(
            ["call", "act"],
            payload={
                "op": "default_openwrt",
                "confirm": True,
                "reboot": True,
                "misc": "/dev/block/by-name/misc",
                "slot": "a",
            },
            helper_output=json.dumps(reply, ensure_ascii=False),
        )
        self.assertEqual(extras["response"], reply)
        self.assertEqual(len(extras["commands"]), 1)
        self.assertTrue(
            extras["commands"][0].endswith(" default-openwrt 2>&1"))

    def test_rpc_maps_helper_failures_to_actionable_detail(self) -> None:
        cases = [
            ("rollback failed", "回退失败"),
            ("boot control busy", "正忙"),
            ("misc verify failed", "回读校验"),
            ("misc sync failed", "同步失败"),
            ("misc read failed", "读取启动控制失败"),
            ("misc control read failed", "读取启动控制记录失败"),
            ("misc target unavailable", "misc 目标"),
            ("manual selection marker unavailable", "手动选择"),
            ("boot intent persistence failed", "默认启动意图保存"),
            ("boot intent backup failed", "备份默认启动意图"),
            ("boot intent preparation failed", "准备默认启动意图"),
            ("boot control preparation failed", "启动控制记录准备"),
            ("transaction setup failed", "临时文件不可用"),
            ("boot control lock unavailable", "锁不可用"),
            ("runtime directory unavailable", "运行时目录不可用"),
            ("android once cleanup failed", "清理 Android 单次请求标记"),
            (
                "android once cleanup failed; invalid marker; boot control unchanged",
                "清理 Android 单次请求标记",
            ),
            (
                "android once cleanup failed; persistent default is Android",
                "默认 Android 已保存",
            ),
            (
                "android once cleanup failed; persistent default is OpenWrt",
                "默认 OpenWrt 已保存",
            ),
            ("android once persistence failed", "保存 Android 单次请求"),
            ("android once is already pending", "Android 单次请求"),
            ("android once is pending", "Android 单次请求"),
            ("persistent default is not OpenWrt", "持久默认"),
            ("never the default boot", "试运行镜像"),
            ("unexpected NX302J boot control", "安全模板"),
            ("invalid fixed NX302J boot control template", "模板校验"),
            ("misc write failed", "写入失败"),
            ("unrecognized failure", "请重试"),
        ]
        for helper_text, expected in cases:
            with self.subTest(helper_text=helper_text):
                result = run_rpc(
                    ["call", "act"],
                    payload={"op": "android_once", "confirm": True},
                    helper_output=helper_text + "\n",
                    helper_code=1,
                )
                response = result["response"]
                self.assertEqual(response["ok"], 0)
                self.assertEqual(response["op"], "android_once")
                self.assertEqual(response["error"], "boot control failed")
                self.assertFalse(response["reboot_scheduled"])
                self.assertIn(expected, response["detail"])

    def test_rpc_maps_failed_json_status_to_unexpected_control_detail(self) -> None:
        fixture = self.fixture
        fixture.seed(b"\0" * 32, intent="android")
        failed = fixture.run("status", "--json")
        self.assertNotEqual(failed.returncode, 0)
        result = run_rpc(
            ["call", "status"],
            helper_output=failed.stdout,
            helper_code=failed.returncode,
        )
        self.assertEqual(result["code"], 0, result)
        response = result["response"]
        self.assertEqual(response["ok"], 0, response)
        self.assertEqual(response["error"], "boot control failed", response)
        self.assertIn("安全模板", response["detail"])
        self.assertFalse(response["reboot_scheduled"])

    def test_rpc_duplicate_android_once_detail_describes_cancel_path(self) -> None:
        fixture = self.fixture
        started = fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        duplicate = fixture.run("android-once")
        self.assertNotEqual(duplicate.returncode, 0)
        result = run_rpc(
            ["call", "act"],
            payload={"op": "android_once", "confirm": True},
            helper_output=duplicate.stderr,
            helper_code=duplicate.returncode,
        )
        response = result["response"]
        self.assertEqual(response["ok"], 0)
        self.assertEqual(response["error"], "boot control failed")
        self.assertIn("取消", response["detail"])
        self.assertIn("默认启动 OpenWrt", response["detail"])
        self.assertNotIn("不能同时设为默认 OpenWrt", response["detail"])
        cancelled = fixture.run("default-openwrt")
        self.assertEqual(cancelled.returncode, 0, cancelled.stderr)
        self.assertFalse(fixture.once_marker.exists())
        self.assertEqual(fixture.misc.read_bytes()[0x800:0x820], LINUX_BLOCK)

    def test_rpc_rejects_invalid_helper_output(self) -> None:
        for output in (
            "not-json",
            "[]",
            "null",
            '"ok"',
            '{"ok":1}\nwarning: helper wrote to stderr\n',
        ):
            with self.subTest(output=output):
                result = run_rpc(
                    ["call", "status"],
                    helper_output=output,
                )
                self.assertEqual(result["response"]["ok"], 0)
                self.assertEqual(
                    result["response"]["error"],
                    "invalid boot helper reply",
                )
                self.assertIn("detail", result["response"])

        missing = run_rpc(["call", "status"], popen_null=True)
        self.assertEqual(missing["response"]["ok"], 0)
        self.assertEqual(
            missing["response"]["error"], "boot control failed")

        success_with_error_text = run_rpc(
            ["call", "act"],
            payload={"op": "default_openwrt", "confirm": True},
            helper_output=(
                json.dumps(self.helper_reply("default_openwrt"), ensure_ascii=False)
                + "\nmisc verify failed\n"
            ),
            helper_code=1,
        )
        self.assertEqual(success_with_error_text["response"]["ok"], 0)
        self.assertEqual(
            success_with_error_text["response"]["error"],
            "boot control failed",
        )
        self.assertIn("回读校验", success_with_error_text["response"]["detail"])

    def test_rpc_status_contract_rejects_unsafe_or_inconsistent_state(self) -> None:
        def set_path(path: tuple[str, ...], value: object):
            def mutate(state: dict) -> None:
                target = state
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
            return mutate

        variants = [
            ("profile", set_path(("profile",), "other")),
            ("schema", set_path(("helper_schema",), "old")),
            ("linux slot", set_path(("linux_slot",), "b")),
            ("android slot", set_path(("android_slot",), "a")),
            ("linux success", set_path(("linux_successful",), True)),
            ("bounded trial", set_path(("bounded_trial_required",), False)),
            ("automatic return", set_path(("automatic_return",), True)),
            ("reboot scheduled", set_path(("reboot_scheduled",), True)),
            ("android fallback", set_path(("android_b_preserved",), False)),
            ("intent mismatch", set_path(("default_intent",), "android")),
            ("next invalid", set_path(("next_boot",), "unknown")),
            ("control unknown", set_path(("control_hex",), "00" * 32)),
            ("control mismatch", lambda state: state.update({
                "control_hex": LINUX_HEX,
                "next_boot": "android",
                "warning": "none",
                "reboot_required": True,
            })),
            ("warning mismatch", lambda state: state.update({
                "control_hex": ANDROID_HEX,
                "next_boot": "android",
                "warning": "legacy_android_a_success_bit",
                "reboot_required": True,
            })),
            ("pending type", set_path(("pending_android_once",), "true")),
            ("pending contract", lambda state: state.update({
                "pending_android_once": True,
                "return_contract": "not_applicable",
                "reboot_required": True,
            })),
            ("pending on linux page", lambda state: state.update({
                "pending_android_once": True,
                "return_contract": "android_handoff_required",
                "reboot_required": True,
            })),
            ("pending on consumed linux", lambda state: state.update({
                "control_hex": LINUX_CONSUMED_HEX,
                "next_boot": "android",
                "warning": "linux_trial_consumed",
                "pending_android_once": True,
                "return_contract": "android_handoff_required",
                "reboot_required": True,
            })),
            ("pending under android default", lambda state: state.update({
                "default": "android",
                "default_intent": "android",
                "control_hex": ANDROID_HEX,
                "next_boot": "android",
                "warning": "none",
                "pending_android_once": True,
                "return_contract": "android_handoff_required",
                "reboot_required": True,
            })),
            ("idle contract", lambda state: state.update({
                "pending_android_once": False,
                "return_contract": "android_handoff_required",
            })),
            ("upstream equivalent", set_path(
                ("android_once_upstream_equivalent",), "linux")),
            ("auto return capability", set_path(
                ("capabilities", "android_once_automatic_return"), True)),
            ("reboot capability", set_path(
                ("capabilities", "reboot_scheduling"), True)),
            ("success capability", set_path(
                ("capabilities", "linux_success_marking"), True)),
            ("reboot requirement", set_path(("reboot_required",), True)),
        ]
        for name, mutate in variants:
            with self.subTest(name=name):
                self.assert_status_rejected(self.status_with(mutate))

    def test_rpc_act_accepts_exact_contract_for_three_operations(self) -> None:
        for op, helper_op in (
            ("default_openwrt", "default-openwrt"),
            ("android_once", "android-once"),
            ("android_switch", "android-switch"),
        ):
            with self.subTest(op=op):
                reply = self.helper_reply(op)
                self.assertIs(reply["android_b_preserved"], True)
                self.assertIs(reply["linux_successful"], False)
                self.assertIs(reply["automatic_return"], False)
                self.assertIs(reply["reboot_scheduled"], False)
                result = run_rpc(
                    ["call", "act"],
                    payload={"op": op, "confirm": True},
                    helper_output=json.dumps(reply, ensure_ascii=False),
                )
                self.assertEqual(result["response"], reply)
                self.assertEqual(len(result["commands"]), 1)
                self.assertTrue(
                    result["commands"][0].endswith(
                        " " + helper_op + " 2>&1"))
                post = self.fixture.status()
                post_rpc = run_rpc(
                    ["call", "status"],
                    helper_output=json.dumps(post, ensure_ascii=False),
                )
                self.assertEqual(post_rpc["response"], post)
                self.assertIs(post["linux_successful"], False)
                self.assertIs(post["android_b_preserved"], True)
                self.assertIs(post["automatic_return"], False)
                self.assertIs(post["reboot_scheduled"], False)

    def test_rpc_act_rejects_unsafe_or_mismatched_helper_replies(self) -> None:
        switch = self.helper_reply("android_switch")
        switch_variants = [
            ("wrong op", {"op": "android_once"}),
            ("default", {"persistent_default": "openwrt"}),
            ("next", {"next_boot": "openwrt"}),
            ("reboot required", {"reboot_required": False}),
            ("automatic return", {"automatic_return": True}),
            ("reboot scheduled", {"reboot_scheduled": True}),
            ("linux success", {"linux_successful": True}),
            ("android fallback", {"android_b_preserved": False}),
            ("bounded trial", {"bounded_trial_required": False}),
            ("schema", {"helper_schema": "wrong"}),
        ]
        for name, update in switch_variants:
            with self.subTest(name=name):
                reply = dict(switch, **update)
                result = run_rpc(
                    ["call", "act"],
                    payload={"op": "android_switch", "confirm": True},
                    helper_output=json.dumps(reply, ensure_ascii=False),
                )
                self.assertEqual(result["response"]["ok"], 0, name)
                self.assertEqual(
                    result["response"]["error"],
                    "invalid boot helper reply",
                )

        once = self.helper_reply("android_once")
        once_variants = [
            ("one shot", {"one_shot": False}),
            ("handoff", {"return_contract": "not_applicable"}),
            ("equivalent", {"upstream_equivalent": "linux"}),
            ("default", {"persistent_default": "android"}),
        ]
        for name, update in once_variants:
            with self.subTest(name=name):
                reply = dict(once, **update)
                result = run_rpc(
                    ["call", "act"],
                    payload={"op": "android_once", "confirm": True},
                    helper_output=json.dumps(reply, ensure_ascii=False),
                )
                self.assertEqual(result["response"]["ok"], 0, name)

    def test_luci_policy_allows_safe_actions_and_blocks_unsafe_state(self) -> None:
        normal = run_view_policy(self.status)
        self.assertIsNone(normal["problem"])
        self.assertEqual(normal["labels"], {
            "linux": "OpenWrt",
            "openwrt": "OpenWrt",
            "android": "Android",
            "unknown": "未知",
        })
        self.assertEqual(normal["allowed"], {
            "default_openwrt": True,
            "android_once": True,
            "android_switch": True,
        })

        started = self.fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        pending = run_view_policy(self.fixture.status())
        self.assertIsNone(pending["problem"])
        self.assertEqual(pending["allowed"], {
            "default_openwrt": True,
            "android_once": False,
            "android_switch": True,
        })

        android_default = run_view_policy(self.status_with(
            lambda state: state.update({
                "default": "android",
                "default_intent": "android",
                "next_boot": "android",
                "control_hex": ANDROID_HEX,
                "warning": "none",
                "reboot_required": False,
            })))
        self.assertIsNone(android_default["problem"])
        self.assertEqual(android_default["allowed"], {
            "default_openwrt": True,
            "android_once": False,
            "android_switch": True,
        })

        consumed = run_view_policy(self.status_with(
            lambda state: state.update({
                "control_hex": LINUX_CONSUMED_HEX,
                "next_boot": "android",
                "warning": "linux_trial_consumed",
                "reboot_required": True,
            })))
        self.assertIsNone(consumed["problem"])
        self.assertTrue(consumed["allowed"]["default_openwrt"])
        self.assertTrue(consumed["allowed"]["android_once"])

        invalid = run_view_policy(self.status_with(
            lambda state: state.update({"linux_successful": True})))
        self.assertIsInstance(invalid["problem"], str)
        self.assertEqual(invalid["allowed"], {
            "default_openwrt": False,
            "android_once": False,
            "android_switch": False,
        })

        invalid_pending = run_view_policy(self.status_with(
            lambda state: state.update({
                "pending_android_once": True,
                "return_contract": "android_handoff_required",
                "reboot_required": True,
            })))
        self.assertIsInstance(invalid_pending["problem"], str)
        self.assertEqual(invalid_pending["allowed"], {
            "default_openwrt": False,
            "android_once": False,
            "android_switch": False,
        })

    def test_luci_render_starts_as_loading_then_applies_contract(self) -> None:
        normal = run_view_render(self.status)
        self.assertEqual(normal["initial"], {
            "state": "正在读取状态",
            "stateKind": "warning",
            "alertHidden": True,
            "alertState": "warning",
            "alertText": "",
            "defaultDisabled": True,
            "onceDisabled": True,
            "switchDisabled": True,
            "refreshDisabled": True,
        })
        self.assertEqual(normal["final"]["state"], "状态安全")
        self.assertEqual(normal["final"]["stateKind"], "ok")
        self.assertTrue(normal["final"]["alertHidden"])
        self.assertFalse(normal["final"]["defaultDisabled"])
        self.assertFalse(normal["final"]["onceDisabled"])
        self.assertFalse(normal["final"]["switchDisabled"])
        self.assertFalse(normal["final"]["refreshDisabled"])

        started = self.fixture.run("android-once")
        self.assertEqual(started.returncode, 0, started.stderr)
        pending = run_view_render(self.fixture.status())
        self.assertEqual(pending["final"]["state"], "等待 Android 交接")
        self.assertEqual(pending["final"]["stateKind"], "warning")
        self.assertFalse(pending["final"]["alertHidden"])
        self.assertIn("取消本次单次请求", pending["final"]["alertText"])
        self.assertFalse(pending["final"]["defaultDisabled"])
        self.assertTrue(pending["final"]["onceDisabled"])
        self.assertFalse(pending["final"]["switchDisabled"])

    def test_luci_action_policy_rejects_unsafe_or_mismatched_replies(self) -> None:
        def reply(op: str) -> dict:
            value = {
                "ok": 1,
                "helper_schema": "nx302j-boot-helper-v1",
                "op": op,
                "linux_slot": "a",
                "android_slot": "b",
                "linux_successful": False,
                "android_b_preserved": True,
                "bounded_trial_required": True,
                "automatic_return": False,
                "reboot_required": False,
                "reboot_scheduled": False,
            }
            if op == "default_openwrt":
                value.update({
                    "upstream_operation": "linux",
                    "persistent_default": "openwrt",
                    "next_boot": "openwrt",
                })
            elif op == "android_switch":
                value.update({
                    "upstream_operation": "android",
                    "persistent_default": "android",
                    "next_boot": "android",
                    "reboot_required": True,
                })
            else:
                value.update({
                    "upstream_operation": "android",
                    "persistent_default": "openwrt",
                    "next_boot": "android",
                    "one_shot": True,
                    "return_contract": "android_handoff_required",
                    "upstream_equivalent": "android_switch",
                    "reboot_required": True,
                })
            return value

        valid = {op: reply(op) for op in (
            "default_openwrt", "android_once", "android_switch")}
        checked = run_view_policy(self.status, valid)
        self.assertEqual(checked["action_problems"], {
            "default_openwrt": None,
            "android_once": None,
            "android_switch": None,
        })

        variants = [
            ("ok failure", "default_openwrt", {
                "ok": 0, "error": "boot control failed", "detail": "写入失败"}),
            ("schema", "default_openwrt", {
                "helper_schema": "old"}),
            ("slots", "android_switch", {
                "linux_slot": "b"}),
            ("linux success", "default_openwrt", {
                "linux_successful": True}),
            ("android fallback", "android_switch", {
                "android_b_preserved": False}),
            ("bounded trial", "android_once", {
                "bounded_trial_required": False}),
            ("automatic return", "android_once", {
                "automatic_return": True}),
            ("reboot scheduling", "android_switch", {
                "reboot_scheduled": True}),
            ("operation", "default_openwrt", {
                "op": "android_switch"}),
            ("default mismatch", "default_openwrt", {
                "persistent_default": "android"}),
            ("switch reboot", "android_switch", {
                "reboot_required": False}),
            ("once shape", "android_once", {
                "one_shot": False}),
            ("once return", "android_once", {
                "return_contract": "not_applicable"}),
        ]
        for name, op, update in variants:
            with self.subTest(name=name):
                candidate = dict(valid[op], **update)
                result = run_view_policy(self.status, {op: candidate})
                problem = result["action_problems"][op]
                self.assertIsInstance(problem, str)
                self.assertTrue(problem)
                if name == "ok failure":
                    self.assertIn("写入失败", problem)


class PolicyAndStaticContractTests(unittest.TestCase):
    def test_ucode_uses_length_builtin_for_array_bounds(self):
        source = (
            HERE
            / "root"
            / "usr"
            / "libexec"
            / "nx-boot-compat"
            / "nxboot.uc"
        ).read_text(encoding="utf-8")
        self.assertNotRegex(source, r"\b(?:values|result|capabilities)\.length\b")
        self.assertIn("return length(values) == 2", source)

    @classmethod
    def setUpClass(cls) -> None:
        spec = importlib.util.spec_from_file_location("nxbootpolicy", POLICY_PATH)
        if spec is None or spec.loader is None:
            raise RuntimeError(f"cannot load {POLICY_PATH}")
        module = importlib.util.module_from_spec(spec)
        sys.modules[spec.name] = module
        spec.loader.exec_module(module)
        cls.policy = module

    def test_templates_agree_with_existing_read_only_nx_policy(self) -> None:
        trial = self.policy.preflight_trial_boot(LINUX_BLOCK, board="nx302j")
        self.assertTrue(trial["ready"], trial["reasons"])
        self.assertEqual(trial["status"], "trial_ready")
        self.assertEqual(trial["slots"]["a"]["raw_hex"], "2f")
        self.assertEqual(trial["slots"]["b"]["raw_hex"], "9e")
        self.assertFalse(trial["slots"]["a"]["successful"])
        self.assertTrue(trial["slots"]["b"]["successful"])

        android = self.policy.preflight_android_template(ANDROID_BLOCK, board="nx302j")
        self.assertTrue(android["ready"], android["reasons"])
        self.assertEqual(android["status"], "android_template_ready")
        self.assertEqual(android["warnings"], [])
        self.assertTrue(android["slots"]["b"]["successful"])

        legacy = self.policy.preflight_android_template(ANDROID_LEGACY_BLOCK, board="nx302j")
        self.assertTrue(legacy["ready"], legacy["reasons"])
        self.assertEqual(legacy["warnings"], ["android_other_slot_successful"])

        once = self.policy.android_once_semantics()
        self.assertTrue(once["one_shot"])
        self.assertFalse(once["persistent"])
        self.assertFalse(once["sets_default_boot"])
        self.assertFalse(once["changes_persistent_setting"])

    def test_shell_uses_4096_for_every_misc_dd(self) -> None:
        lines = HELPER.read_text(encoding="utf-8").splitlines()
        matches = [line.strip() for line in lines if "dd " in line and "$MISC" in line and not line.lstrip().startswith("#")]
        self.assertGreaterEqual(len(matches), 3)
        for line in matches:
            with self.subTest(line=line):
                self.assertIn("bs=4096", line)
                self.assertNotIn("bs=1", line)
                self.assertNotIn("seek=2048", line)

    def test_runtime_shell_syntax(self) -> None:
        if SHELL is None:
            self.skipTest("requires a POSIX shell")
        syntax_env = dict(os.environ)
        if GIT_USR_BIN.is_dir():
            syntax_env["PATH"] = str(GIT_USR_BIN) + os.pathsep + syntax_env.get("PATH", "")
        for path in (HELPER, RPCD, SERVICE_FILE):
            result = subprocess.run(
                [SHELL, "-n", str(path)],
                env=syntax_env,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            self.assertEqual(result.returncode, 0, f"{path}: {result.stderr}")

    def test_intent_write_uses_same_directory_atomic_rename(self) -> None:
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn('mktemp "${CONF}.tmp.XXXXXX"', text)
        self.assertIn('mktemp "${CONF}.backup.XXXXXX"', text)
        self.assertIn('mv -f "$INTENT_CANDIDATE" "$CONF"', text)
        self.assertIn('mv -f "$INTENT_BACKUP" "$CONF"', text)
        self.assertNotIn('mv -f "$work/default-boot.candidate" "$CONF"', text)
        self.assertNotIn('mv -f "$work/default-boot.backup" "$CONF"', text)
        self.assertNotIn('cp -p "$work/default-boot.backup" "$CONF"', text)
        self.assertLess(
            text.index('sync_path "$INTENT_CANDIDATE"'),
            text.index('mv -f "$INTENT_CANDIDATE" "$CONF"'),
        )
        self.assertLess(
            text.index('mv -f "$INTENT_CANDIDATE" "$CONF"'),
            text.index('sync_path "$(target_parent "$CONF")"'),
        )

    def test_signal_traps_exit_and_rollback_before_temp_cleanup(self) -> None:
        text = HELPER.read_text(encoding="utf-8")
        for line in (
            "trap 'cleanup_final' EXIT",
            "trap 'exit 129' HUP",
            "trap 'exit 130' INT",
            "trap 'exit 143' TERM",
        ):
            with self.subTest(line=line):
                self.assertIn(line, text)
        self.assertNotIn("trap 'cleanup_final' EXIT HUP INT TERM", text)
        cleanup = text[text.index("cleanup_final()"):text.index("intent_file_matches()")]
        self.assertIn('restore_intent || true', cleanup)
        self.assertIn('restore_page "$WORK/original-page.bin"', cleanup)
        self.assertIn("remove_once_marker ||", cleanup)
        self.assertLess(
            cleanup.index('restore_page "$WORK/original-page.bin"'),
            cleanup.index("cleanup_work"),
        )

    def test_once_marker_uses_same_directory_atomic_rename_and_parent_sync(self) -> None:
        text = HELPER.read_text(encoding="utf-8")
        self.assertIn('mktemp "${ONCE_MARKER}.tmp.XXXXXX"', text)
        self.assertIn(
            'sync_path "$ONCE_CANDIDATE" || return 1',
            text,
        )
        self.assertIn(
            'mv -f "$ONCE_CANDIDATE" "$ONCE_MARKER" || return 1',
            text,
        )
        self.assertIn('sync_path "$marker_parent" || return 1', text)
        self.assertIn(
            'sync_path "$(target_parent "$ONCE_MARKER")" || return 1',
            text,
        )
        self.assertNotIn('candidate="$work/android-once.candidate"', text)
        self.assertNotIn('mv -f "$candidate" "$ONCE_MARKER"', text)
        self.assertNotIn('mkdir_parent "$MANUAL"\n    : > "$MANUAL" 2>/dev/null || true', text)
        once_start = text.index('cmd_android_once()')
        self.assertLess(
            text.index('write_once_marker', once_start),
            text.index('write_page_and_verify "$work/new-page.bin"', once_start),
        )
        self.assertIn(
            'say_err "manual selection marker unavailable; boot control unchanged"',
            text,
        )

    def test_runtime_sources_never_invoke_real_power_or_slot_commands(self) -> None:
        sources = [
            HELPER,
            RPC_UC,
            AUTO_UC,
            AUTO_DELAY_UC,
            BOOT_TEMPORARY_UC,
            RPCD,
            SERVICE_FILE,
        ]
        forbidden_patterns = [
            "/dev/block",
            "/sbin/reboot",
            "/usr/sbin/reboot",
            "systemctl reboot",
            "poweroff",
            "fastboot",
            "set_active",
            "bootctl",
        ]
        command_patterns = [
            r"(?m)(?:^|[;&|]\s*)(?:exec\s+)?reboot(?:\s|$)",
            r"(?m)(?:^|[;&|]\s*)(?:exec\s+)?poweroff(?:\s|$)",
        ]
        import re

        for source in sources:
            text = source.read_text(encoding="utf-8")
            code = "\n".join(
                line for line in text.splitlines()
                if not line.lstrip().startswith(("#", "//"))
            )
            with self.subTest(source=source.name):
                for value in forbidden_patterns:
                    self.assertNotIn(value, code)
                for pattern in command_patterns:
                    self.assertIsNone(re.search(pattern, code), pattern)

    def test_rpc_is_fixed_allowlist_and_requires_confirmation(self) -> None:
        text = RPC_UC.read_text(encoding="utf-8")
        for op in ("default_openwrt", "android_once", "android_switch"):
            self.assertIn(op, text)
        self.assertIn("input.confirm !== true", text)
        self.assertIn("confirmation required", text)
        self.assertIn("reboot_scheduled: false", text)
        self.assertIn("boot helper linux success claim rejected", text)
        self.assertIn("boot helper Android fallback claim rejected", text)
        self.assertIn("boot helper automatic return claim rejected", text)
        self.assertIn("boot helper Android once contract mismatch", text)
        self.assertIn("unexpected_control", text)
        self.assertIn("misc target unavailable", text)
        self.assertIn("android once cleanup failed", text)
        self.assertNotIn("sprintf(command", text)
        self.assertNotIn("system(", text)
        self.assertIn("'/opt/e5/e5-next-boot'", text)
        self.assertNotIn("/usr/libexec/nx-boot-compat/nx-next-boot", text)

        rpc_text = RPCD.read_text(encoding="utf-8")
        self.assertIn("exec ucode /usr/libexec/nx-boot-compat/nxboot.uc", rpc_text)

    def test_upstream_boot_files_match_pinned_e12e6b0_blobs(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        expected = {
            "usr/libexec/unisoc-boot-default": (
                "openwrt/overlay/usr/libexec/unisoc-boot-default",
                "91cf875b5cd7f7cffb9a2e67b839bd6f0e9407fc0cfed8248328f947c63e03e8",
                0o644,
                AUTO_UC,
            ),
            "usr/share/ucode/unisoc/boot-default.uc": (
                "openwrt/overlay/usr/share/ucode/unisoc/boot-default.uc",
                "f35469b18bd9e60c05c3c66018177fca66b86f4d956903f8932c86b70461b339",
                0o644,
                AUTO_DELAY_UC,
            ),
            "usr/libexec/unisoc-modem/boot-temporary.uc": (
                "openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/boot-temporary.uc",
                "2a186dc683a0e164573c2590546062de60b901ac4044ff35166637eb9a16a6b0",
                0o644,
                BOOT_TEMPORARY_UC,
            ),
        }
        for target, (source, digest, mode, path) in expected.items():
            with self.subTest(target=target):
                self.assertEqual(
                    module["UPSTREAM_E5_FILES"][target],
                    (source, mode, None),
                )
                source_data = path.read_bytes().replace(b"\r\n", b"\n")
                self.assertEqual(hashlib.sha256(source_data).hexdigest(), digest)
                with tempfile.TemporaryDirectory(prefix="nx-upstream-boot-") as tmp:
                    root = Path(tmp)
                    module["_stage_upstream_file"](root, target, source, mode)
                    staged = (root / target).read_bytes()
                    baseline = subprocess.check_output(
                        [
                            "git",
                            "-C",
                            str(E5_ROOT),
                            "show",
                            "e12e6b0:" + source,
                        ]
                    )
                    self.assertEqual(staged, baseline)

    def test_luci_menu_and_acl_expose_only_nxboot_contract(self) -> None:
        menu = json.loads(MENU_JSON.read_text(encoding="utf-8"))
        entry = menu["admin/system/nxboot"]
        self.assertEqual(entry["title"], "启动切换")
        self.assertEqual(entry["action"], {
            "type": "view",
            "path": "nxboot/switch",
        })
        self.assertEqual(entry["depends"]["acl"], ["luci-app-nxboot"])
        self.assertTrue(LUCI_VIEW.is_file())

        acl = json.loads(ACL_JSON.read_text(encoding="utf-8"))
        self.assertEqual(set(acl), {"luci-app-nxboot"})
        scope = acl["luci-app-nxboot"]
        self.assertEqual(scope["read"]["ubus"], {"nxboot": ["status"]})
        self.assertEqual(scope["write"]["ubus"], {"nxboot": ["act"]})
        self.assertNotIn("file", scope.get("read", {}))
        self.assertNotIn("file", scope.get("write", {}))
        self.assertNotIn("uci", scope.get("read", {}))
        self.assertNotIn("uci", scope.get("write", {}))

    def test_luci_view_shows_constraints_and_calls_three_confirmed_operations(self) -> None:
        text = LUCI_VIEW.read_text(encoding="utf-8")
        self.assertIn("'require view'", text)
        self.assertIn("'require rpc'", text)
        self.assertIn("object: 'nxboot'", text)
        self.assertIn("method: 'status'", text)
        self.assertIn("method: 'act'", text)
        self.assertIn("params: [ 'op', 'confirm' ]", text)
        self.assertIn("callAct(op, true)", text)
        for op in ("default_openwrt", "android_once", "android_switch"):
            self.assertIn("'" + op + "'", text)
        for required in (
            "默认 OpenWrt",
            "下次启动目标",
            "Android B 保留",
            "有界试启动",
            "successful=0",
            "不支持自动返回",
            "Android 侧交接",
            "不会自动重启",
            "请由你决定是否以及何时重启",
        ):
            with self.subTest(required=required):
                self.assertIn(required, text)
        self.assertIn("reply.reboot_scheduled === false", text)
        self.assertIn("界面没有安排自动重启", text)
        self.assertIn("linux_successful === false", text)
        self.assertIn("android_b_preserved === true", text)
        self.assertIn("bounded_trial_required === true", text)
        self.assertNotIn("data.pending_android_once !== true", text)
        self.assertIn("data.pending_android_once === false", text)
        self.assertIn("取消待执行的 Android 单次请求", text)
        self.assertIn(
            "需 Android 侧交接，不会自动返回 OpenWrt", text)
        self.assertIn("window.confirm", text)
        self.assertIn("function actionProblem(op, reply)", text)
        self.assertIn("actionProblem(op, reply)", text)
        self.assertIn("重新读取状态失败", text)
        self.assertIn("已重新读取当前启动状态", text)
        self.assertLess(
            text.index("setAlert('启动状态合同异常"),
            text.index("setAlert('存在待执行的 Android 单次请求"),
        )

    def test_luci_view_never_calls_reboot_or_misc_tools(self) -> None:
        text = LUCI_VIEW.read_text(encoding="utf-8")
        code = "\n".join(
            line for line in text.splitlines()
            if not line.lstrip().startswith(("//", "*", "/*"))
        )
        for forbidden in (
            "callReboot",
            "ui.awaitReconnect",
            "/sbin/reboot",
            "/usr/sbin/reboot",
            "systemctl",
            "poweroff",
            "fastboot",
            "set_active",
            "/dev/block",
            "location.reload",
            "fs.exec",
        ):
            with self.subTest(forbidden=forbidden):
                self.assertNotIn(forbidden, code)
        self.assertEqual(code.count("rpc.declare({"), 2)
        self.assertEqual(code.count("object: 'nxboot'"), 2)
        self.assertNotRegex(code, r"object:\s*'(?!nxboot')")

    def test_luci_view_javascript_syntax(self) -> None:
        node = shutil.which("node")
        if node is None:
            self.skipTest("requires node for JavaScript syntax check")
        result = subprocess.run(
            [node, "--check", str(LUCI_VIEW)],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=10,
        )
        self.assertEqual(result.returncode, 0, result.stderr)


class BootServiceAndGuardContractTests(unittest.TestCase):
    def test_boot_control_core_does_not_own_health_marker_or_reboot(self) -> None:
        # The dedicated nx-trial-guard owns the 180-second gate; the helper,
        # RPC, upstream auto-default files and e5-boot-ok must stay passive.
        import re

        sources = [
            HELPER,
            RPC_UC,
            AUTO_UC,
            AUTO_DELAY_UC,
            BOOT_TEMPORARY_UC,
            RPCD,
            SERVICE_FILE,
        ]
        for source in sources:
            text = source.read_text(encoding="utf-8")
            code = "\n".join(
                line for line in text.splitlines()
                if not line.lstrip().startswith(("#", "//"))
            )
            with self.subTest(source=source.name):
                for marker in (
                    "/run/stay",
                    ".trial-guard",
                    "health-ok",
                ):
                    self.assertNotIn(marker, code)
                self.assertIsNone(re.search(
                    r"(?m)(?:^|[;&|]\s*)(?:exec\s+)?(?:reboot|poweroff)(?:\s|$)",
                    code,
                ))


class StageIntegrationTests(unittest.TestCase):
    EXPECTED_FILES = {
        "usr/libexec/nx-boot-compat/nx-next-boot": 0o755,
        "usr/libexec/nx-boot-compat/nxboot.uc": 0o644,
        "etc/init.d/e5-boot-ok": 0o755,
        "usr/libexec/rpcd/nxboot": 0o755,
        "usr/share/luci/menu.d/luci-app-nxboot.json": 0o644,
        "usr/share/rpcd/acl.d/luci-app-nxboot.json": 0o644,
        "www/luci-static/resources/view/nxboot/switch.js": 0o644,
        "usr/libexec/nx-boot-compat/nx-trial-guard": 0o755,
        "etc/init.d/nx-trial-guard": 0o755,
        "usr/libexec/nx-boot-compat/nx-handoff-sync": 0o755,
        "etc/init.d/nx-handoff-sync": 0o755,
        "usr/share/nx302j/android-return/module.prop": 0o644,
        "usr/share/nx302j/android-return/customize.sh": 0o755,
        "usr/share/nx302j/android-return/service.sh": 0o755,
        "usr/share/nx302j/android-return/nx-android-return.sh": 0o755,
    }

    @staticmethod
    def source_path(relative: str) -> Path:
        prefix = "usr/share/nx302j/android-return/"
        if relative.startswith(prefix):
            return HERE / "android-return" / relative[len(prefix):]
        return HERE / "root" / relative

    @classmethod
    def current_manifest(cls, module) -> dict:
        entries = {}
        for relative, (_pinned_hash, mode) in module["BOOT_COMPAT_FILES"].items():
            source = StageIntegrationTests.source_path(relative)
            data = source.read_bytes().replace(b"\r\n", b"\n")
            entries[relative] = (hashlib.sha256(data).hexdigest(), mode)
        return entries

    def test_stage_manifest_includes_all_luci_and_runtime_files(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        manifest = module["BOOT_COMPAT_FILES"]
        self.assertEqual(set(manifest), set(self.EXPECTED_FILES))
        for relative, mode in self.EXPECTED_FILES.items():
            with self.subTest(relative=relative):
                self.assertEqual(manifest[relative][1], mode)
                self.assertRegex(manifest[relative][0], r"^[0-9a-f]{64}$")
                self.assertTrue(self.source_path(relative).is_file())

    def test_stage_enables_safe_boot_integration(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        with tempfile.TemporaryDirectory(prefix="nx-boot-stage-") as tmp:
            root = Path(tmp)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii")
            result = module["stage_boot_compat"](root)
            self.assertEqual(result["status"], "integrated")
            self.assertTrue(result["enabled"])
            self.assertEqual(result["service_mode"], "auto_default")
            self.assertEqual(result["misc_source"], "/run/e5linux/misc-dev")
            self.assertNotIn("misc_fallback", result)
            link = root / "etc/rc.d/S99e5-boot-ok"
            self.assertTrue(link.is_symlink())
            self.assertEqual(
                Path(os.readlink(link)).as_posix(),
                "../init.d/e5-boot-ok",
            )
            for name, target in (
                ("S20nx-trial-guard", "../init.d/nx-trial-guard"),
                ("S21nx-handoff-sync", "../init.d/nx-handoff-sync"),
            ):
                rc = root / "etc/rc.d" / name
                self.assertTrue(rc.is_symlink())
                self.assertEqual(Path(os.readlink(rc)).as_posix(), target)
            self.assertTrue((root / "usr/libexec/nx-boot-compat/nx-trial-guard").is_file())
            self.assertTrue((root / "usr/libexec/nx-boot-compat/nx-handoff-sync").is_file())
            self.assertTrue((root / "usr/share/nx302j/android-return/nx-android-return.sh").is_file())
            service = (root / "etc/init.d/e5-boot-ok").read_text(
                encoding="utf-8")
            self.assertIn("/usr/lib/e5/storage.sh", service)
            self.assertIn("e5_storage_part misc", service)
            self.assertNotIn("/run/mu300/misc-dev", service)
            self.assertIn('export NX_BOOT_MISC="$target"', service)
            self.assertIn("/opt/e5/e5-next-boot status --json", service)
            self.assertIn(
                "/usr/bin/ucode /usr/libexec/unisoc-boot-default "
                "/opt/e5/e5-next-boot /etc/e5linux/default-boot",
                service,
            )
            self.assertIn(
                "[ -r /usr/share/ucode/unisoc/boot-default.uc ]", service
            )
            self.assertNotIn("boot-default.uc", service.replace(
                "/usr/share/ucode/unisoc/boot-default.uc", ""))
            self.assertIn("procd_open_instance auto-default", service)
            self.assertNotIn("--auto-default", service)
            self.assertNotIn("--rearm", service)
            self.assertNotIn("successful=1", service)
            self.assertNotIn("reboot", service)
            self.assertFalse(os.path.lexists(
                root / "etc/rc.d/S99nx-boot-default"))
            self.assertFalse(os.path.lexists(
                root / "etc/init.d/nx-boot-default"))
            self.assertFalse(os.path.lexists(
                root / "usr/libexec/nx-boot-compat/boot-default.uc"))
            self.assertTrue(
                (root / "usr/share/luci/menu.d/luci-app-nxboot.json").is_file())
            self.assertTrue(
                (root / "usr/share/rpcd/acl.d/luci-app-nxboot.json").is_file())
            self.assertTrue(
                (root / "www/luci-static/resources/view/nxboot/switch.js").is_file())

    def test_retired_private_boot_sources_are_absent(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        self.assertNotIn("BOOT_DEFAULT_SERVICE", module)
        self.assertFalse((HERE / "root/etc/init.d/nx-boot-default").exists())
        self.assertFalse(
            (HERE / "root/usr/libexec/nx-boot-compat/boot-default.uc").exists()
        )
        self.assertFalse((HERE / "ucode_boot_default_harness.cjs").exists())
        source = SERVICE_FILE.read_text(encoding="utf-8").replace("\r\n", "\n")
        self.assertNotIn("--rearm", source)
        self.assertNotIn("/run/stay", source)
        self.assertNotIn(".trial-guard", source)

    def test_stage_boot_compat_cleans_only_known_legacy_artifacts(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        source_base = "devices/nx302j/boot-compat/root/"
        old_service = subprocess.check_output(
            [
                "git",
                "-C",
                str(E5_ROOT),
                "show",
                "7236fd1:" + source_base + "etc/init.d/nx-boot-default",
            ]
        ).replace(b"\r\n", b"\n")
        old_default = subprocess.check_output(
            [
                "git",
                "-C",
                str(E5_ROOT),
                "show",
                "0243b72:"
                + source_base
                + "usr/libexec/nx-boot-compat/boot-default.uc",
            ]
        ).replace(b"\r\n", b"\n")
        with tempfile.TemporaryDirectory(prefix="nx-boot-legacy-") as tmp:
            root = Path(tmp)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii")
            old_service_path = root / "etc/init.d/nx-boot-default"
            old_service_path.parent.mkdir(parents=True, exist_ok=True)
            old_service_path.write_bytes(old_service)
            old_default_path = (
                root / "usr/libexec/nx-boot-compat/boot-default.uc"
            )
            old_default_path.parent.mkdir(parents=True, exist_ok=True)
            old_default_path.write_bytes(old_default)
            old_link = root / "etc/rc.d/S99nx-boot-default"
            old_link.parent.mkdir(parents=True, exist_ok=True)
            os.symlink("../init.d/nx-boot-default", old_link)

            result = module["stage_boot_compat"](root)
            self.assertEqual(
                set(result["legacy_removed"]),
                {
                    "etc/init.d/nx-boot-default",
                    "usr/libexec/nx-boot-compat/boot-default.uc",
                    "etc/rc.d/S99nx-boot-default",
                },
            )
            self.assertFalse(os.path.lexists(old_service_path))
            self.assertFalse(os.path.lexists(old_default_path))
            self.assertFalse(os.path.lexists(old_link))
            self.assertTrue((root / "etc/init.d/e5-boot-ok").is_file())
            self.assertTrue(
                (root / "etc/rc.d/S99e5-boot-ok").is_symlink()
            )
            second = module["stage_boot_compat"](root)
            self.assertEqual(second["changed"], [])

    def test_stage_boot_compat_rejects_unknown_legacy_occupancy(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        for relative in (
            "etc/init.d/nx-boot-default",
            "usr/libexec/nx-boot-compat/boot-default.uc",
        ):
            with self.subTest(relative=relative):
                with tempfile.TemporaryDirectory(
                    prefix="nx-boot-legacy-unknown-"
                ) as tmp:
                    root = Path(tmp)
                    (root / "etc/e5").mkdir(parents=True)
                    (root / "etc/e5/device-profile").write_text(
                        "nx302j\n", encoding="ascii")
                    target = root / relative
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(b"site-specific-modified\n")
                    with self.assertRaisesRegex(
                        ValueError,
                        "Unexpected NX302J legacy boot compatibility content",
                    ):
                        module["stage_boot_compat"](root)
                    self.assertEqual(
                        target.read_bytes(), b"site-specific-modified\n"
                    )
                    self.assertFalse(
                        (root / "etc/init.d/e5-boot-ok").exists()
                    )
                    self.assertFalse(
                        (root / "etc/rc.d/S99e5-boot-ok").is_symlink()
                    )

        with tempfile.TemporaryDirectory(
            prefix="nx-boot-legacy-occupied-link-"
        ) as tmp:
            root = Path(tmp)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii")
            occupied = root / "etc/rc.d/S99nx-boot-default"
            occupied.parent.mkdir(parents=True, exist_ok=True)
            occupied.write_bytes(b"not-a-link\n")
            with self.assertRaisesRegex(
                ValueError, "legacy boot service link occupied"
            ):
                module["stage_boot_compat"](root)
            self.assertEqual(occupied.read_bytes(), b"not-a-link\n")
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())

    def test_stage_boot_compat_rejects_duplicate_auto_default_links(self) -> None:
        module = runpy.run_path(str(STAGE_PATH))
        with tempfile.TemporaryDirectory(prefix="nx-boot-duplicate-") as tmp:
            root = Path(tmp)
            (root / "etc/e5").mkdir(parents=True)
            (root / "etc/e5/device-profile").write_text(
                "nx302j\n", encoding="ascii")
            duplicate = root / "etc/rc.d/S98e5-boot-ok"
            duplicate.parent.mkdir(parents=True, exist_ok=True)
            os.symlink("../init.d/e5-boot-ok", duplicate)
            with self.assertRaisesRegex(
                ValueError, "Duplicate NX302J auto-default service"
            ):
                module["stage_boot_compat"](root)
            self.assertTrue(duplicate.is_symlink())
            self.assertFalse((root / "etc/init.d/e5-boot-ok").exists())

    def test_boot_service_fails_closed_without_storage_resolver(self) -> None:
        if SHELL is None:
            self.skipTest("requires a POSIX shell")
        with tempfile.TemporaryDirectory(prefix="nx-boot-service-") as tmp:
            root = Path(tmp)
            runtime = root / "run/e5linux"
            service = SERVICE_FILE.read_text(encoding="utf-8")
            service = service.replace(
                "/usr/lib/e5/storage.sh", shell_path(root / "missing-storage.sh"))
            service = service.replace(
                "/run/e5linux", shell_path(runtime))
            service = service.replace(
                "/dev/*", shell_path(root / "dev") + "/*")
            service = service.replace(
                'target="/dev/$node"', 'target="' + shell_path(root / "dev") + '/$node"')
            service += (
                "\nresolve_misc_dev || exit 41\n"
                "printf '%s\\n' \"$NX_BOOT_MISC\"\n"
            )
            script = root / "service.sh"
            script.write_text(service.replace("\r\n", "\n"),
                              encoding="utf-8", newline="\n")
            environment = dict(os.environ)
            if GIT_USR_BIN.is_dir():
                environment["PATH"] = (
                    str(GIT_USR_BIN) + os.pathsep
                    + environment.get("PATH", ""))
            result = subprocess.run(
                [SHELL, str(script)],
                cwd=root,
                env=environment,
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=10,
            )
            self.assertEqual(result.returncode, 41, result.stderr)
            self.assertEqual(result.stdout, "")
            self.assertFalse(runtime.exists())


if __name__ == "__main__":
    unittest.main()
