#!/usr/bin/env python3
"""Offline tests for the NX302J LuCI screen-control form delta."""

from __future__ import annotations

import json
import os
from pathlib import Path
import runpy
import shutil
import subprocess
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
NX_ROOT = HERE.parent
MODULE_PATH = HERE / "generate.py"
BASE_MODULE_PATH = NX_ROOT / "luci-screen.py"
FORM_PATH = "www/luci-static/resources/view/e5-infoscreen/settings.js"


def load_module():
    return runpy.run_path(str(MODULE_PATH))


def stage_base(root: Path) -> dict[str, bytes]:
    base = runpy.run_path(str(BASE_MODULE_PATH))
    return base["stage_empty"](root)


def put(root: Path, name: str, data: bytes) -> Path:
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


def snapshot(root: Path):
    result = {}
    for path in sorted(root.rglob("*")):
        relative = path.relative_to(root).as_posix()
        if path.is_symlink():
            result[relative] = ("link", os.readlink(path))
        elif path.is_file():
            result[relative] = ("file", path.read_bytes())
    return result


class StageTests(unittest.TestCase):
    def test_stage_restores_safe_upstream_fields_and_nx_controls(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            base = stage_base(root)
            before = snapshot(root)

            changed = module["stage"](root)
            self.assertEqual(changed, (FORM_PATH,))
            form = (root / FORM_PATH).read_text(encoding="utf-8")

            self.assertIn(module["MARKER"], form)
            self.assertIn("method: 'usb_reset'", form)
            self.assertIn("method: 'network_check'", form)
            self.assertIn("form.Flag, 'enabled'", form)
            self.assertIn("form.Value, 'brightness'", form)
            self.assertIn("form.Value, 'idle'", form)
            self.assertIn("form.Flag, 'touch'", form)
            self.assertIn("form.ListValue, 'lang'", form)
            self.assertIn("form.Value, 'update_url'", form)
            self.assertIn("form.Value, 'store_url'", form)
            self.assertIn("form.Button, '_usb_reset'", form)
            self.assertIn("form.Button, '_network_check'", form)
            self.assertIn("range(13,255)", form)
            self.assertIn("range(0,600)", form)
            self.assertIn("最多 30 秒", form)
            self.assertIn("o.default = '1'", form)
            self.assertIn("o.default = '102'", form)
            self.assertIn("o.default = '60'", form)

            for name, data in base.items():
                if name == FORM_PATH:
                    continue
                self.assertEqual((root / name).read_bytes(), data, name)
            self.assertEqual(
                (root / "etc/e5/device-profile").read_text(
                    encoding="utf-8").strip(),
                "nx302j",
            )
            self.assertFalse((root / "etc/config/e5-infoscreen").exists())

            after = snapshot(root)
            changed_paths = {
                name for name in after
                if after.get(name) != before.get(name)
            }
            self.assertEqual(changed_paths, {FORM_PATH})

    def test_stage_is_idempotent(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            module["stage_empty"](root)
            first = snapshot(root)
            self.assertEqual(module["stage"](root), ())
            self.assertEqual(module["check"](root), ())
            self.assertEqual(snapshot(root), first)

    def test_user_config_and_unowned_files_are_untouched(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            module["stage_empty"](root)
            protected = {
                "etc/config/e5-infoscreen":
                    b"config infoscreen 'main'\n\toption custom_keep '1'\n",
                "etc/e5-infoscreen/wallpapers/desktop.png":
                    b"user wallpaper\n",
                "usr/share/e5-infoscreen/www/index.html":
                    b"user screen ui\n",
            }
            for name, data in protected.items():
                put(root, name, data)

            self.assertEqual(module["stage"](root), ())
            for name, data in protected.items():
                self.assertEqual((root / name).read_bytes(), data, name)

    def test_unknown_form_is_rejected_before_write(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            stage_base(root)
            form = root / FORM_PATH
            form.write_text(
                form.read_text(encoding="utf-8").replace(
                    "\t\ts.addremove = false;\n",
                    "\t\ts.addremove = true;\n",
                    1,
                ),
                encoding="utf-8",
            )
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "screen section"):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

    def test_wrong_profile_or_missing_output_is_rejected(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            stage_base(root)
            (root / "etc/e5/device-profile").write_text(
                "changxing60\n", encoding="utf-8",
            )
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "profile"):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            stage_base(root)
            (root / FORM_PATH).unlink()
            before = snapshot(root)
            with self.assertRaisesRegex(ValueError, "luci-screen.py"):
                module["stage"](root)
            self.assertEqual(snapshot(root), before)

    def test_legacy_named_section_type_still_patches(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            stage_base(root)
            form = root / FORM_PATH
            text = form.read_text(encoding="utf-8").replace(
                "form.NamedSection, 'main', 'infoscreen'",
                "form.NamedSection, 'main', 'main'",
                1,
            )
            form.write_text(text, encoding="utf-8")
            self.assertEqual(module["stage"](root), (FORM_PATH,))
            patched = form.read_text(encoding="utf-8")
            self.assertIn(
                "form.NamedSection, 'main', 'main'", patched,
            )
            self.assertIn("form.Flag, 'enabled'", patched)
            self.assertIn("form.Value, 'brightness'", patched)
            self.assertIn("form.Flag, 'touch'", patched)
            self.assertIn("form.Button, '_network_check'", patched)

    def test_form_does_not_add_runtime_or_device_coupling(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            module["stage_empty"](root)
            form = (root / FORM_PATH).read_text(encoding="utf-8")
            for forbidden in (
                "nx-screen-controls",
                "/opt/nx-e5",
                "/sys/class/backlight",
                "t551m-screen-power",
            ):
                self.assertNotIn(forbidden, form)


@unittest.skipUnless(shutil.which("node"), "Node.js is required")
class FormHarnessTests(unittest.TestCase):
    HARNESS = r"""
'use strict';
const fs = require('node:fs');
const source = fs.readFileSync(process.argv[2], 'utf8');

function Option(kind, name, label, description) {
    this.kind = kind;
    this.name = name;
    this.label = label;
    this.description = description;
}
Option.prototype.value = function() { return this; };
Option.prototype.cfgvalue = function() { return null; };
Option.prototype.validate = function() { return true; };

function Value() { Option.apply(this, ['value'].concat([...arguments])); }
function Flag() { Option.apply(this, ['flag'].concat([...arguments])); }
function ListValue() { Option.apply(this, ['list'].concat([...arguments])); }
function DummyValue() { Option.apply(this, ['dummy'].concat([...arguments])); }
function Button() { Option.apply(this, ['button'].concat([...arguments])); }
for (const ctor of [Value, Flag, ListValue, DummyValue, Button])
    ctor.prototype = Object.create(Option.prototype);
ListValue.prototype.cfgvalue = function() { return null; };

function Section(kind, name, type) {
    this.kind = kind;
    this.name = name;
    this.type = type;
    this.options = [];
}
Section.prototype.option = function(Constructor) {
    const option = new Constructor(...Array.prototype.slice.call(arguments, 1));
    this.options.push(option);
    return option;
};

function Map(config, title, description) {
    this.config = config;
    this.title = title;
    this.description = description;
    this.sections = [];
}
Map.prototype.section = function(Constructor) {
    const section = new Constructor(...Array.prototype.slice.call(arguments, 1));
    this.sections.push(section);
    return section;
};
Map.prototype.render = function() { return this; };

const form = {
    Map,
    NamedSection: function(name, type) {
        Section.call(this, 'named', name, type);
    },
    Value,
    Flag,
    ListValue,
    DummyValue,
    Button
};
form.NamedSection.prototype = Object.create(Section.prototype);
const view = {extend: value => value};
const rpcCalls = [];
const rpc = {declare: declaration => { rpcCalls.push(declaration); return function() {}; }};
const ui = {};
const M = {translate: value => value};
const L = {url: () => '/luci-static/test'};

const rendered = new Function(
    'view', 'form', 'rpc', 'ui', 'M', 'L', source
)(view, form, rpc, ui, M, L).render();
const section = rendered.sections[0];
const options = section.options.map(option => ({
    kind: option.kind,
    name: option.name,
    datatype: option.datatype,
    default: option.default,
    description: option.description,
    zero: option.validate ? option.validate(null, '0') : null,
    fifteen: option.validate ? option.validate(null, '15') : null,
    sixteen: option.validate ? option.validate(null, '16') : null,
    six_hundred: option.validate ? option.validate(null, '600') : null
}));
console.log(JSON.stringify({
    config: rendered.config,
    section: section.name,
    type: section.type,
    rpc: rpcCalls,
    options
}));
"""

    def test_form_map_contract(self):
        module = load_module()
        with tempfile.TemporaryDirectory() as temporary:
            root = Path(temporary) / "root"
            module["stage_empty"](root)
            form = root / FORM_PATH
            result = subprocess.run(
                [shutil.which("node"), "-", str(form)],
                input=self.HARNESS,
                text=True,
                encoding="utf-8",
                capture_output=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(
                result.returncode, 0, result.stderr or result.stdout,
            )
            data = json.loads(result.stdout)

        self.assertEqual(data["config"], "e5-infoscreen")
        self.assertEqual(data["section"], "main")
        self.assertEqual(data["type"], "infoscreen")
        self.assertEqual(
            [(entry["object"], entry["method"]) for entry in data["rpc"]],
            [("e5-infoscreen", "usb_reset"), ("e5-infoscreen", "network_check")],
        )
        options = {option["name"]: option for option in data["options"]}
        self.assertEqual(options["enabled"]["kind"], "flag")
        self.assertEqual(options["enabled"]["default"], "1")
        self.assertEqual(
            options["brightness"]["datatype"],
            "and(uinteger,range(13,255))",
        )
        self.assertEqual(options["brightness"]["default"], "102")
        self.assertEqual(
            options["idle"]["datatype"],
            "and(uinteger,range(0,600))",
        )
        self.assertEqual(options["idle"]["default"], "60")
        self.assertIs(options["idle"]["zero"], True)
        self.assertIs(options["idle"]["fifteen"], True)
        self.assertEqual(options["idle"]["sixteen"], "必须是 15 秒的倍数")
        self.assertIs(options["idle"]["six_hundred"], True)
        self.assertEqual(options["touch"]["default"], "1")
        self.assertIn("最多 30 秒", options["touch"]["description"])
        self.assertEqual(options["lang"]["kind"], "list")
        self.assertEqual(options["update_url"]["kind"], "value")
        self.assertEqual(options["store_url"]["kind"], "value")
        self.assertEqual(options["_usb_reset"]["kind"], "button")
        self.assertEqual(options["_network_check"]["kind"], "button")


if __name__ == "__main__":
    unittest.main()
