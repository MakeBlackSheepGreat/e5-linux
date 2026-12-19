#!/usr/bin/env python3
"""Offline regression tests for patch-mu300dash.py."""

from __future__ import annotations

import contextlib
import hashlib
import importlib.util
import io
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from unittest import mock


HERE = Path(__file__).resolve().parent
MODULE_PATH = HERE / 'patch-mu300dash.py'
HARNESS = HERE / 'ucode_logic_harness.cjs'
WORKSPACE = HERE.parents[3]
OLD_SOURCE = (
    WORKSPACE
    / 'mu300-linux/openwrt/luci-app-mu300/root/usr/libexec/rpcd/mu300dash'
)
V1_ARCHIVE = (
    WORKSPACE
    / 'artifacts/logs/c13v3-session6-1217/dash-card-a.tgz'
)
V1_MEMBER = 'usr/libexec/rpcd/mu300dash'

OLD_SOURCE_SHA256 = (
    'a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c'
)
DEPLOYED_V1_SHA256 = (
    'd52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60'
)
V2_FROM_OLD_SHA256 = (
    '24780e9995c529326a34b6c2d05778188a08324b32de5b5f92fb1553191fd9f1'
)
V2_FROM_V1_SHA256 = (
    'a86b5cbcc1ddfdc12e4c06d4174c2b40611942b65631e0f04d4b5d93b5d865d2'
)

TOKEN_ALPHABET = '0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz'

SPEC = importlib.util.spec_from_file_location('patch_mu300dash', MODULE_PATH)
if SPEC is None or SPEC.loader is None:
    raise RuntimeError('cannot load patch-mu300dash.py')
patch = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = patch
SPEC.loader.exec_module(patch)

NODE = shutil.which('node')


def legacy_token(value: str) -> str:
    encoded = ''.join(
        format(TOKEN_ALPHABET.index(character), '02x')
        for character in value
    )
    return encoded + '000000000000'


def v0_fixture(
    *,
    wifi_present: bool = False,
    early_rates: bool = True,
) -> str:
    """Build the relevant shell layout of the pinned mu300-linux source."""
    wifi_declarations = ''.join(patch.WIFI_SLEEP_DECLS) if wifi_present else ''
    wifi_dispatch = patch.WIFI_SLEEP_DISPATCH if wifi_present else ''
    early = patch.OLD_RATES_EARLY if early_rates else ''
    return (
        '#!/bin/sh\n'
        'DASH=${MU300_DASH_BIN:-/usr/libexec/unisoc-modem}\n'
        + early
        + 'INPUT=$(cat 2>/dev/null)\n'
        + patch.OLD_SCOPE_BLOCK
        + '\n'
        + patch.SMS_POOL_ANCHOR
        + 'export MU300_SMS_POOL=$(mu300_sms_pool adapter)\n'
        + 'm_sms_list() {\n'
        + patch.OLD_SMS_LIST_LOCAL
        + '    page=1\n'
        + patch.OLD_AWK_CALL
        + '        BEGIN { print "" }\n'
        + '        { print "" }\n'
        + patch.OLD_SMS_ROW_PRINTF
        + '        END { print "]}" }\'\n'
        + '}\n'
        + 'm_sms_send() { :; }\n'
        + 'm_sms_sync() { :; }\n'
        + 'do_list() {\n'
        + '    cat <<EOF\n'
        + '{\n'
        + patch.SIM_GET_DECL
        + patch.TRAFFIC_IMPORT_DECL
        + wifi_declarations
        + patch.DATA_SIM_GET_DECL
        + patch.DATA_SIM_SET_DECL
        + patch.DATA_SIM_STATUS_DECL
        + patch.OLD_RATES_DECL
        + patch.OLD_SMS_SEND_DECL
        + patch.BUTTON_SET_DECL
        + '}\n'
        + 'EOF\n'
        + '}\n'
        + 'case "${1:-}" in\n'
        + 'sms-job) : ;;\n'
        + 'call) case "${2:-}" in\n'
        + '        sms_list) m_sms_list ;;\n'
        + '        sim_get) : ;;\n'
        + '        data_sim_get) "$DASH/data-sim" get ;;\n'
        + '        data_sim_set) "$DASH/data-sim" start "$(inp \'@.target\')" ;;\n'
        + '        data_sim_status) "$DASH/data-sim" status "$(inp \'@.id\')" ;;\n'
        + patch.OLD_RATES_DISPATCH
        + '        traffic_export|traffic_import)\n'
        + patch.TRAFFIC_DISPATCH_ANCHOR
        + wifi_dispatch
        + '        button_set) printf \'%s\' "$INPUT" | "$DASH/buttons" set ;;\n'
        + '    esac ;;\n'
        + 'esac\n'
    )


def v1_fixture() -> str:
    """Build a complete V1 compatibility source before the V2 increment."""
    text = v0_fixture(wifi_present=True, early_rates=True)
    replacements = (
        (patch.OLD_SCOPE_BLOCK, patch.NEW_SCOPE_BLOCK),
        (patch.OLD_SMS_LIST_LOCAL, patch.NEW_SMS_LIST_LOCAL),
        (patch.OLD_AWK_CALL, patch.NEW_AWK_CALL),
        (patch.OLD_SMS_ROW_PRINTF, patch.NEW_SMS_ROW_PRINTF),
        (patch.OLD_SMS_SEND_DECL, patch.NEW_SMS_SEND_DECL),
    )
    for old, new in replacements:
        if text.count(old) != 1:
            raise AssertionError('invalid synthetic V1 fixture: ' + old)
        text = text.replace(old, new, 1)
    return text


def run_ucode_program(
    source_name: str,
    input_text: str,
    *,
    env: dict[str, str] | None = None,
    files: dict[str, str] | None = None,
    dirs: list[str] | None = None,
    uci: dict[str, str] | None = None,
) -> tuple[int, str]:
    if not NODE:
        raise RuntimeError('Node.js is unavailable')
    request = {
        'source': getattr(patch, source_name),
        'input': input_text,
        'env': env or {},
        'files': files or {},
        'dirs': dirs or [],
        'uci': uci or {},
    }
    result = subprocess.run(
        [NODE, str(HARNESS)],
        input=json.dumps(request, ensure_ascii=False),
        text=True,
        encoding='utf-8',
        capture_output=True,
        check=True,
    )
    response = json.loads(result.stdout)
    if response['error'] is not None:
        raise AssertionError('ucode harness runtime error: ' + response['error'])
    return response['code'], response['stdout']


def find_posix_shell() -> str | None:
    if os.name == 'nt':
        git = shutil.which('git')
        candidates: list[Path] = []
        if git:
            git_root = Path(git).resolve().parent.parent
            candidates.extend([
                git_root / 'bin/sh.exe',
                git_root / 'usr/bin/sh.exe',
                git_root / 'bin/bash.exe',
            ])
        candidates.extend([
            Path(r'C:\Program Files\Git\bin\sh.exe'),
            Path(r'C:\Program Files\Git\usr\bin\sh.exe'),
        ])
        for candidate in candidates:
            if candidate.is_file():
                return str(candidate)
        return None
    return shutil.which('sh')


POSIX_SHELL = find_posix_shell()


def msys_path(value: Path) -> str:
    text = value.resolve().as_posix()
    if os.name == 'nt' and len(text) >= 3 and text[1] == ':':
        return '/' + text[0].lower() + text[2:]
    return text


class FixtureInspectionTests(unittest.TestCase):
    def test_recognizes_mu300_linux_fixture(self) -> None:
        result = patch.inspect_bytes(v0_fixture().encode(), 'fixture')
        self.assertEqual(result.implementation, 'mu300-linux')
        self.assertEqual(result.state, 'patchable')
        self.assertEqual(result.compatibility_version, 0)
        self.assertEqual(result.wifi_sleep, 'absent')
        self.assertEqual(result.sms_card_declaration, 'absent')
        self.assertEqual(result.sms_list_card_projection, 'absent')
        self.assertEqual(result.early_rates, 'present')
        self.assertEqual(result.standard_sim, 'absent')
        self.assertEqual(result.rates_slot, 'absent')
        self.assertEqual(result.rates_dispatch, 'absent')
        self.assertEqual(result.button_set_six_params, 'present')
        self.assertEqual(result.legacy_data_sim, 'present')

    def test_recognizes_complete_v1_fixture(self) -> None:
        result = patch.inspect_bytes(v1_fixture().encode(), 'v1-fixture')
        self.assertEqual(result.implementation, 'mu300-linux')
        self.assertEqual(result.state, 'patched')
        self.assertEqual(result.compatibility_version, 1)
        self.assertEqual(result.wifi_sleep, 'present')
        self.assertEqual(result.sms_card_declaration, 'present')
        self.assertEqual(result.sms_list_card_projection, 'present')
        self.assertEqual(result.early_rates, 'present')
        self.assertEqual(result.standard_sim, 'absent')
        self.assertEqual(result.rates_slot, 'absent')
        self.assertEqual(result.rates_dispatch, 'absent')

    def test_rejects_other_sms_backends_and_unknown_sources(self) -> None:
        with self.assertRaisesRegex(patch.PatchError, 'e5-linux/changxing60'):
            e5 = (
                v0_fixture().replace(patch.MU300_LINUX_MARKERS[-1], 'other)', 1)
                + '"$DASH/t551m-sms" list\n'
            )
            patch.inspect_bytes(e5.encode(), 'e5')
        with self.assertRaisesRegex(patch.PatchError, 'mixed mu300-linux'):
            patch.inspect_bytes(
                (v0_fixture() + '"$DASH/t551m-sms" list\n').encode(), 'mixed'
            )
        with self.assertRaisesRegex(patch.PatchError, 'not a recognized'):
            patch.inspect_bytes(b'#!/bin/sh\necho no\n', 'partial')
        with self.assertRaisesRegex(patch.PatchError, 'NUL'):
            patch.inspect_bytes(b'#!/bin/sh\x00', 'nul')
        with self.assertRaisesRegex(patch.PatchError, 'UTF-8'):
            patch.inspect_bytes(b'#!/bin/sh\n\xff', 'bad-utf8')

    def test_rejects_partial_or_duplicate_markers(self) -> None:
        patched, _ = patch.patch_bytes(v0_fixture().encode())
        with self.assertRaisesRegex(patch.PatchError, 'duplicate compatibility marker'):
            patch.inspect_bytes(patched.replace(patch.MARKER.encode(), patch.MARKER.encode() * 2, 1))
        with self.assertRaisesRegex(patch.PatchError, 'without the V1 compatibility base'):
            patch.inspect_bytes(patched.replace(patch.MARKER_V1.encode(), b'', 1))
        with self.assertRaisesRegex(patch.PatchError, 'partial NX302J_MU300DASH_COMPAT_V2'):
            patch.inspect_bytes(patched.replace(patch.MARKER.encode(), b'', 1))
        with self.assertRaisesRegex(patch.PatchError, 'V2 marker present but early dashboard-rates'):
            broken = patched.replace(
                b'INPUT=$(cat 2>/dev/null)\n',
                patch.OLD_RATES_EARLY.encode() + b'INPUT=$(cat 2>/dev/null)\n',
                1,
            )
            patch.inspect_bytes(broken)

    def test_rejects_partial_v1_or_v2_additions(self) -> None:
        v1 = v1_fixture()
        with self.assertRaisesRegex(patch.PatchError, 'partial or duplicate wifi'):
            patch.inspect_bytes(v1.replace(patch.WIFI_SLEEP_DISPATCH, '', 1).encode())
        with self.assertRaisesRegex(patch.PatchError, 'sms_send.card=absent|compatibility additions are incomplete'):
            patch.inspect_bytes(
                v1.replace(patch.NEW_SMS_SEND_DECL, patch.OLD_SMS_SEND_DECL, 1).encode()
            )
        patched, _ = patch.patch_bytes(v1.encode())
        broken = patched.replace(b'\t"sim_status": { "id": "String" },\n', b'', 1)
        with self.assertRaisesRegex(patch.PatchError, 'standard SIM declarations'):
            patch.inspect_bytes(broken)
        broken = patched.replace(patch.NEW_RATES_DISPATCH.encode(), patch.OLD_RATES_DISPATCH.encode(), 1)
        with self.assertRaisesRegex(patch.PatchError, 'standard SIM/rates additions are incomplete|rates dispatch'):
            patch.inspect_bytes(broken)
        broken = patched.replace(b'm_nx_sim_status() {', b'm_nx_sim_status_renamed() {', 1)
        with self.assertRaisesRegex(patch.PatchError, 'helper block'):
            patch.inspect_bytes(broken)
        broken = patched.replace(b'    call:rates) m_nx_rates ;;\n', b'', 1)
        with self.assertRaisesRegex(patch.PatchError, 'helper block|standard'):
            patch.inspect_bytes(broken)

    def test_rejects_missing_or_changed_legacy_button_and_data_sim_contracts(self) -> None:
        for text, pattern in (
            (
                v0_fixture().replace(patch.BUTTON_SET_DECL, patch.BUTTON_SET_DECL.replace('"double":', '"bad":'), 1),
                'button_set declaration',
            ),
            (
                v0_fixture().replace(
                    '        button_set) printf \'%s\' "$INPUT" | "$DASH/buttons" set ;;\n',
                    '',
                    1,
                ),
                'button_set dispatch',
            ),
            (
                v0_fixture().replace(
                    '        data_sim_get) "$DASH/data-sim" get ;;\n',
                    '',
                    1,
                ),
                'data_sim_get dispatch',
            ),
            (
                v0_fixture().replace(
                    '        data_sim_set) "$DASH/data-sim" start "$(inp \'@.target\')" ;;\n',
                    '        data_sim_set) false ;;\n',
                    1,
                ),
                'data_sim_set dispatch',
            ),
        ):
            with self.subTest(pattern=pattern):
                with self.assertRaisesRegex(patch.PatchError, pattern):
                    patch.inspect_bytes(text.encode())

    def test_does_not_treat_unrelated_data_sim_mentions_as_duplicate_declarations(self) -> None:
        source = v0_fixture().replace(
            'm_sms_sync() { :; }\n',
            'm_sms_sync() { :; }\n# data_sim comment is not a declaration\n',
            1,
        )
        result = patch.inspect_bytes(source.encode())
        self.assertEqual(result.legacy_data_sim, 'present')


class PatchingTests(unittest.TestCase):
    def test_patch_maps_verified_card_semantics_and_v2_rpc(self) -> None:
        data, result = patch.patch_bytes(v0_fixture().encode(), 'fixture')
        text = data.decode()
        self.assertEqual(result.state, 'patched')
        self.assertEqual(result.compatibility_version, 2)
        self.assertEqual(result.wifi_sleep, 'present')
        self.assertEqual(result.sms_card_declaration, 'present')
        self.assertEqual(result.sms_list_card_projection, 'present')
        self.assertEqual(result.early_rates, 'absent')
        self.assertEqual(result.standard_sim, 'present')
        self.assertEqual(result.rates_slot, 'present')
        self.assertEqual(result.rates_dispatch, 'present')
        self.assertEqual(result.button_set_six_params, 'present')
        self.assertEqual(result.legacy_data_sim, 'present')
        self.assertEqual(text.count(patch.MARKER), 1)
        self.assertEqual(text.count(patch.MARKER_V1), 1)
        self.assertNotIn(patch.OLD_SCOPE_BLOCK, text)
        self.assertNotIn(patch.OLD_RATES_EARLY, text)
        self.assertNotIn('dashboard-rates', text)

        scope_position = text.index(patch.NEW_SCOPE_BLOCK)
        block_position = text.index(patch.V2_STANDARD_BLOCK)
        pool_position = text.index(patch.SMS_POOL_ANCHOR)
        self.assertLess(scope_position, block_position)
        self.assertLess(block_position, pool_position)

        self.assertIn('"slot": "String", "card": "String"', text)
        self.assertIn('requested_slot=$requested_card', text)
        self.assertIn('Conflicting SIM slot and card', text)
        self.assertIn('Invalid SIM card', text)
        self.assertIn('sms_card=${MU300_SIM_SLOT:-0}', text)
        self.assertIn('0) sms_sim=SIM1 ;;', text)
        self.assertIn('1) sms_sim=SIM2 ;;', text)
        self.assertIn('invalid SMS pool scope', text)
        self.assertIn('        data_sim_get) "$DASH/data-sim" get ;;', text)
        self.assertIn('        data_sim_set) "$DASH/data-sim" start', text)
        self.assertIn('        data_sim_status) "$DASH/data-sim" status', text)
        self.assertIn('"sim_get": { },', text)
        self.assertIn('"data_sim_get": { },', text)
        self.assertIn('"data_sim_set": { "target": "String" },', text)
        self.assertIn('"data_sim_status": { "id": "String" },', text)
        self.assertIn('"sim_set": { "slot": "String", "current": "String", "confirm": false },', text)
        self.assertIn('"sim_status": { "id": "String" },', text)
        self.assertIn('"rates": { "slot": "String" },', text)
        self.assertIn('call:sim_set) m_nx_sim_set ;;', text)
        self.assertIn('call:sim_status) m_nx_sim_status ;;', text)
        self.assertIn('call:rates) m_nx_rates ;;', text)
        self.assertNotIn('"$DASH/data-sim" set', text)
        self.assertIn('m_nx_rates() {', text)
        self.assertIn('m_nx_sim_set() {', text)
        self.assertIn('m_nx_sim_status() {', text)
        self.assertTrue(text.endswith('\n'))

    def test_preserves_six_parameter_button_set_and_old_features(self) -> None:
        data, _ = patch.patch_bytes(v0_fixture().encode())
        text = data.decode()
        self.assertEqual(text.count(patch.BUTTON_SET_DECL), 1)
        self.assertIn(patch.BUTTON_SET_DECL, text)
        self.assertIn(
            '        button_set) printf \'%s\' "$INPUT" | "$DASH/buttons" set ;;\n',
            text,
        )
        self.assertIn('        wifi_sleep_get) ucode "$DASH/wifi-sleep" get ;;\n', text)
        self.assertIn('        wifi_sleep_set) ucode "$DASH/wifi-sleep" set', text)
        self.assertIn('        sms_list) m_sms_list ;;\n', text)
        self.assertIn(patch.NEW_SMS_SEND_DECL, text)
        self.assertIn('m_sms_send() { :; }', text)
        self.assertIn('sms-job) : ;;', text)
        self.assertIn(patch.TRAFFIC_IMPORT_DECL, text)

    def test_patch_is_idempotent_and_normalizes_crlf(self) -> None:
        once, _ = patch.patch_bytes(v0_fixture().encode())
        twice, result = patch.patch_bytes(once)
        self.assertEqual(twice, once)
        self.assertEqual(result.state, 'patched')
        self.assertEqual(result.compatibility_version, 2)

        normalized = patch.patch_text(v0_fixture().replace('\n', '\r\n'))
        self.assertNotIn('\r\n', normalized)
        self.assertIn(patch.MARKER, normalized)
        crlf_v2 = once.replace(b'\n', b'\r\n')
        normalized_v2, crlf_result = patch.patch_bytes(crlf_v2)
        self.assertEqual(normalized_v2, once)
        self.assertEqual(crlf_result.compatibility_version, 2)

    def test_upgrades_v1_without_duplicating_v1_wiring(self) -> None:
        data, result = patch.patch_bytes(v1_fixture().encode(), 'v1')
        text = data.decode()
        self.assertEqual(result.compatibility_version, 2)
        self.assertEqual(text.count(patch.MARKER_V1), 1)
        self.assertEqual(text.count(patch.MARKER), 1)
        self.assertEqual(text.count('"wifi_sleep_get": { },\n'), 1)
        self.assertEqual(text.count('wifi_sleep_get) ucode'), 1)
        self.assertEqual(text.count('"sim_set":'), 1)
        self.assertEqual(text.count('m_nx_rates() {'), 1)
        second, _ = patch.patch_bytes(data)
        self.assertEqual(second, data)

    def test_present_wifi_wiring_is_not_duplicated(self) -> None:
        source = v0_fixture(wifi_present=True).encode()
        data, _ = patch.patch_bytes(source)
        text = data.decode()
        self.assertEqual(text.count('"wifi_sleep_get": { },\n'), 1)
        self.assertEqual(text.count('wifi_sleep_get) ucode'), 1)
        self.assertEqual(text.count(patch.WIFI_SLEEP_DECLS[0]), 1)

    def test_rejects_unknown_or_incomplete_layouts(self) -> None:
        with self.assertRaisesRegex(patch.PatchError, 'SIM scope block'):
            patch.patch_bytes(v0_fixture().replace(patch.OLD_SCOPE_BLOCK, '', 1).encode())
        patched, _ = patch.patch_bytes(v0_fixture().encode())
        broken = patched.replace(b'Conflicting SIM slot and card', b'changed')
        with self.assertRaisesRegex(patch.PatchError, 'patched SIM scope block'):
            patch.inspect_bytes(broken)


@unittest.skipUnless(NODE, 'Node.js is required for ucode logic tests')
class RatesUcodeTests(unittest.TestCase):
    @staticmethod
    def rate_files() -> tuple[dict[str, str], list[str]]:
        files: dict[str, str] = {
            '/proc/uptime': '123.5 10.0\n',
            '/proc/sys/kernel/random/boot_id': 'boot-0001\n',
            '/sys/module/sipc_wwan/parameters/card': '0\n',
        }
        dirs: list[str] = []
        for slot in (0, 1):
            base = slot * 8
            for offset in range(8):
                if slot == 0 and offset == 3:
                    continue
                path = f'/sys/class/net/sipa_eth{base + offset}'
                dirs.append(path)
                files[path + '/statistics/rx_bytes'] = str(
                    (slot + 1) * 1000 + offset
                ) + '\n'
                files[path + '/statistics/tx_bytes'] = str(
                    (slot + 1) * 2000 + offset
                ) + '\n'
            files[f'/sys/class/net/sipa_eth{base}/ifindex'] = str(10 + slot) + '\n'
        return files, dirs

    def run_rates(
        self,
        payload: object,
        *,
        files: dict[str, str] | None = None,
        dirs: list[str] | None = None,
        uci: dict[str, str] | None = None,
    ) -> tuple[int, dict]:
        code, stdout = run_ucode_program(
            'RATES_UCODE',
            json.dumps(payload),
            files=files,
            dirs=dirs,
            uci=uci,
        )
        self.assertEqual(code, 0)
        return code, json.loads(stdout)

    def test_explicit_slot_aggregates_only_its_eight_interfaces(self) -> None:
        files, dirs = self.rate_files()
        _, slot0 = self.run_rates({'slot': '0'}, files=files, dirs=dirs)
        self.assertEqual(slot0['card'], 0)
        self.assertEqual(slot0['device'], 'sipa_eth0')
        self.assertEqual(slot0['ts'], 123.5)
        self.assertEqual(slot0['ifindex'], 10)
        self.assertEqual(slot0['boot_id'], 'boot-0001')
        self.assertEqual(slot0['net'], {
            'rx': sum(1000 + i for i in range(8) if i != 3),
            'tx': sum(2000 + i for i in range(8) if i != 3),
        })
        self.assertTrue(slot0['available'])
        self.assertEqual(slot0['rx'], slot0['net']['rx'])
        self.assertEqual(slot0['tx'], slot0['net']['tx'])

        _, slot1 = self.run_rates({'slot': '1'}, files=files, dirs=dirs)
        self.assertEqual(slot1['card'], 1)
        self.assertEqual(slot1['device'], 'sipa_eth8')
        self.assertEqual(slot1['ifindex'], 11)
        self.assertEqual(slot1['net'], {
            'rx': sum(2000 + i for i in range(8)),
            'tx': sum(4000 + i for i in range(8)),
        })
        self.assertTrue(slot1['available'])
        self.assertEqual(slot1['rx'], slot1['net']['rx'])

    def test_explicit_slot_never_falls_back_to_peer(self) -> None:
        files, dirs = self.rate_files()
        only_slot1 = {
            key: value for key, value in files.items()
            if re.match(r'^/sys/class/net/sipa_eth(?:[89]|1[0-5])/', key)
            or key.startswith('/proc/')
            or key.startswith('/sys/module/')
        }
        only_slot1_dirs = [
            item for item in dirs
            if re.match(r'^/sys/class/net/sipa_eth(?:[89]|1[0-5])$', item)
        ]
        _, reply = self.run_rates(
            {'slot': '0'}, files=only_slot1, dirs=only_slot1_dirs
        )
        self.assertEqual(reply['device'], 'sipa_eth0')
        self.assertEqual(reply['card'], 0)
        self.assertIsNone(reply['net'])
        self.assertIsNone(reply['ifindex'])
        self.assertFalse(reply['available'])
        self.assertIsNone(reply['rx'])

    def test_missing_secondary_counter_keeps_unavailable_reply(self) -> None:
        files = {
            '/proc/uptime': '9.0 1.0\n',
            '/proc/sys/kernel/random/boot_id': 'b\n',
            '/sys/class/net/sipa_eth8/ifindex': '18\n',
            '/sys/class/net/sipa_eth8/statistics/rx_bytes': '10\n',
            '/sys/class/net/sipa_eth8/statistics/tx_bytes': '20\n',
            '/sys/class/net/sipa_eth9/statistics/rx_bytes': '30\n',
        }
        dirs = [
            '/sys/class/net/sipa_eth8',
            '/sys/class/net/sipa_eth9',
        ]
        _, reply = self.run_rates({'slot': '1'}, files=files, dirs=dirs)
        self.assertEqual(reply['card'], 1)
        self.assertIsNone(reply['net'])
        self.assertFalse(reply['available'])
        self.assertIsNone(reply['rx'])

    def test_negative_counter_returns_error_not_zero(self) -> None:
        files, dirs = self.rate_files()
        files['/sys/class/net/sipa_eth1/statistics/rx_bytes'] = '-1\n'
        _, reply = self.run_rates({'slot': '0'}, files=files, dirs=dirs)
        self.assertEqual(reply, {'error': 'Counters unavailable'})

    def test_missing_clock_returns_error(self) -> None:
        files, dirs = self.rate_files()
        del files['/proc/uptime']
        _, reply = self.run_rates({'slot': '0'}, files=files, dirs=dirs)
        self.assertEqual(reply, {'error': 'Clock unavailable'})
        files['/proc/uptime'] = 'not-a-number x\n'
        _, reply = self.run_rates({'slot': '0'}, files=files, dirs=dirs)
        self.assertEqual(reply, {'error': 'Clock unavailable'})

    def test_default_slot_resolution_uses_real_state_before_uci(self) -> None:
        files, dirs = self.rate_files()
        files['/run/mu300-data-sim-actual'] = '1\n'
        _, reply = self.run_rates({}, files=files, dirs=dirs, uci={
            'unisoc_modem.main.data_sim': '0',
        })
        self.assertEqual(reply['card'], 1)
        self.assertEqual(reply['device'], 'sipa_eth8')

        del files['/run/mu300-data-sim-actual']
        _, reply = self.run_rates(
            {'slot': ''}, files=files, dirs=dirs, uci={}
        )
        self.assertEqual(reply['card'], 0)

        files['/run/mu300-data-sim-actual'] = 'invalid\n'
        files['/sys/module/sipc_wwan/parameters/card'] = '1\n'
        _, reply = self.run_rates(
            {'slot': ''}, files=files, dirs=dirs, uci={}
        )
        self.assertEqual(reply['card'], 1)

        del files['/run/mu300-data-sim-actual']
        del files['/sys/module/sipc_wwan/parameters/card']
        _, reply = self.run_rates(
            {}, files=files, dirs=dirs, uci={'unisoc_modem.main.data_sim': '1'}
        )
        self.assertEqual(reply['card'], 1)

    def test_unknown_active_slot_and_invalid_input_are_rejected(self) -> None:
        files, dirs = self.rate_files()
        files['/run/mu300/sim-active-unknown'] = ''
        _, reply = self.run_rates({}, files=files, dirs=dirs)
        self.assertEqual(reply, {'error': 'Invalid SIM slot'})

        for payload in (
            {'slot': '2'},
            {'slot': 0},
            {'slot': 1},
            {'slot': True},
            {'slot': '01'},
            {'slot': ' 0'},
        ):
            with self.subTest(payload=payload):
                _, reply = self.run_rates(payload, files=files, dirs=dirs)
                self.assertEqual(reply, {'error': 'Invalid SIM slot'})

        code, stdout = run_ucode_program('RATES_UCODE', 'not-json', files=files)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(stdout), {'error': 'Invalid SIM slot'})


@unittest.skipUnless(NODE, 'Node.js is required for ucode logic tests')
class SimValidationUcodeTests(unittest.TestCase):
    def test_accepts_only_string_slots_and_json_true_confirmation(self) -> None:
        for slot in ('0', '1'):
            for current in ('0', '1'):
                payload = {
                    'slot': slot,
                    'current': current,
                    'confirm': True,
                }
                code, stdout = run_ucode_program(
                    'SIM_VALIDATE_UCODE', json.dumps(payload)
                )
                self.assertEqual(code, 0)
                self.assertEqual(stdout, f'{slot} {current}\n')

    def test_rejects_non_string_slots_and_non_true_confirmation(self) -> None:
        valid = {'slot': '1', 'current': '0', 'confirm': True}
        cases = (
            ({**valid, 'slot': 1}, 'Select a valid SIM slot'),
            ({**valid, 'slot': True}, 'Select a valid SIM slot'),
            ({**valid, 'slot': '2'}, 'Select a valid SIM slot'),
            ({**valid, 'slot': ' 1'}, 'Select a valid SIM slot'),
            ({**valid, 'slot': None}, 'Select a valid SIM slot'),
            ({**valid, 'current': 0}, 'Select a valid SIM slot'),
            ({**valid, 'current': '2'}, 'Select a valid SIM slot'),
            ({**valid, 'current': False}, 'Select a valid SIM slot'),
            ({**valid, 'confirm': False}, 'Confirm the data SIM switch'),
            ({**valid, 'confirm': 'true'}, 'Confirm the data SIM switch'),
            ({**valid, 'confirm': 1}, 'Confirm the data SIM switch'),
            ({**valid, 'confirm': None}, 'Confirm the data SIM switch'),
            ({'slot': '1', 'current': '0'}, 'Confirm the data SIM switch'),
        )
        for payload, message in cases:
            with self.subTest(payload=payload):
                code, stdout = run_ucode_program(
                    'SIM_VALIDATE_UCODE', json.dumps(payload)
                )
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(stdout), {
                    'ok': False,
                    'state': 'error',
                    'error': message,
                })

        for raw in ('', 'not-json', '[]', 'null', '42'):
            with self.subTest(raw=raw):
                code, stdout = run_ucode_program('SIM_VALIDATE_UCODE', raw)
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(stdout), {
                    'ok': False,
                    'state': 'error',
                    'error': 'Invalid SIM switch request',
                })


@unittest.skipUnless(NODE, 'Node.js is required for ucode logic tests')
class SimGetCheckUcodeTests(unittest.TestCase):
    ENV = {
        'MU300_REQUEST_TARGET': '1',
        'MU300_REQUEST_CURRENT': '1',
    }

    def run_check(
        self,
        reply: object | str,
        *,
        env: dict[str, str] | None = None,
    ) -> tuple[int, str]:
        raw = reply if isinstance(reply, str) else json.dumps(reply)
        return run_ucode_program(
            'SIM_GET_CHECK_UCODE',
            raw,
            env=self.ENV if env is None else env,
        )

    def test_done_only_when_actual_saved_ready_all_match(self) -> None:
        for ok in (True, 1):
            with self.subTest(ok=ok):
                code, stdout = self.run_check({
                    'ok': ok,
                    'ready': True,
                    'actual_sim': 1,
                    'saved_sim': 1,
                })
                self.assertEqual((code, stdout), (0, 'DONE\n'))

    def test_submits_for_unready_or_differently_saved_card(self) -> None:
        for reply in (
            {'ok': True, 'ready': False, 'actual_sim': 1, 'saved_sim': 1},
            {'ok': True, 'ready': 1, 'actual_sim': 1, 'saved_sim': 1},
            {'ok': True, 'ready': True, 'actual_sim': 1, 'saved_sim': 0},
            {'ok': True, 'ready': True, 'actual_sim': 1, 'saved_sim': '1'},
            {'ok': True, 'ready': True, 'actual_sim': 1, 'saved_sim': None},
        ):
            with self.subTest(reply=reply):
                code, stdout = self.run_check(reply)
                self.assertEqual((code, stdout), (0, 'SUBMIT\n'))
        code, stdout = self.run_check(
            {'ok': True, 'ready': True, 'actual_sim': 0, 'saved_sim': 1},
            env={
                'MU300_REQUEST_TARGET': '1',
                'MU300_REQUEST_CURRENT': '0',
            },
        )
        self.assertEqual((code, stdout), (0, 'SUBMIT\n'))

    def test_rejects_stale_or_unreadable_current_card(self) -> None:
        code, stdout = self.run_check(
            {
                'ok': True,
                'ready': True,
                'actual_sim': 1,
                'saved_sim': 1,
            },
            env={
                'MU300_REQUEST_TARGET': '1',
                'MU300_REQUEST_CURRENT': '0',
            },
        )
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout), {
            'ok': False,
            'state': 'error',
            'error': 'Data SIM changed; refresh before switching',
        })

        for reply in (
            {'ok': True, 'ready': True, 'actual_sim': None, 'saved_sim': 0},
            {'ok': True, 'ready': True, 'actual_sim': '0', 'saved_sim': 0},
            {'ok': True, 'ready': True, 'actual_sim': 2, 'saved_sim': 0},
            {'ok': False, 'error': 'dual_sim_unavailable'},
            {'ok': 0, 'error': 'adapter unavailable'},
            'not-json',
            '[]',
        ):
            with self.subTest(reply=reply):
                code, stdout = self.run_check(reply)
                self.assertEqual(code, 1)
                data = json.loads(stdout)
                self.assertFalse(data['ok'])
                self.assertEqual(data['state'], 'error')
                self.assertTrue(data['error'])

    def test_backend_error_text_is_preserved(self) -> None:
        code, stdout = self.run_check({'ok': False, 'error': 'adapter said no'})
        self.assertEqual(code, 1)
        self.assertEqual(json.loads(stdout)['error'], 'adapter said no')


@unittest.skipUnless(NODE, 'Node.js is required for ucode logic tests')
class SimStartAndStatusUcodeTests(unittest.TestCase):
    ENV = {'MU300_REQUEST_TARGET': '1'}

    def run_start(self, reply: object | str) -> tuple[int, dict]:
        raw = reply if isinstance(reply, str) else json.dumps(reply)
        code, stdout = run_ucode_program('SIM_START_UCODE', raw, env=self.ENV)
        self.assertEqual(code, 0)
        return code, json.loads(stdout)

    def test_start_maps_legacy_job_id_to_reversible_32hex_token(self) -> None:
        legacy = 'abcDEF0123'
        for reply in (
            {'ok': 1, 'started': 1, 'id': legacy, 'kind': 'data'},
            {'ok': True, 'state': 'queued', 'id': legacy},
            {'ok': True, 'state': 'running', 'id': legacy},
        ):
            with self.subTest(reply=reply):
                _, result = self.run_start(reply)
                token = legacy_token(legacy)
                self.assertRegex(token, r'^[a-f0-9]{32}$')
                self.assertTrue(token.endswith('0' * 12))
                self.assertEqual(result, {
                    'ok': True,
                    'state': 'running',
                    'id': token,
                    'target': '1',
                })

    def test_start_preserves_done_and_error_states(self) -> None:
        _, done = self.run_start({'ok': True, 'state': 'done'})
        self.assertEqual(done, {
            'ok': True,
            'state': 'done',
            'target': '1',
        })
        _, unchanged = self.run_start({
            'ok': True,
            'state': 'done',
            'unchanged': True,
        })
        self.assertTrue(unchanged['unchanged'])

        _, error = self.run_start({'ok': 0, 'error': 'data_disconnect_failed'})
        self.assertEqual(error, {
            'ok': False,
            'state': 'error',
            'error': 'data_disconnect_failed',
        })
        _, default_error = self.run_start({'ok': False})
        self.assertEqual(default_error['error'], 'Data SIM switch failed')

    def test_start_rejects_invalid_job_or_backend_reply(self) -> None:
        for reply in (
            {'ok': True, 'state': 'running', 'id': 'short'},
            {'ok': True, 'state': 'running', 'id': 'abc-def-01'},
            {'ok': True, 'state': 'running', 'id': 'abcDEF012!'},
            {'ok': True, 'state': 'failed', 'id': 'abcDEF0123'},
            {'ok': True, 'state': 'running'},
            'not-json',
            '[]',
        ):
            with self.subTest(reply=reply):
                _, result = self.run_start(reply)
                self.assertFalse(result['ok'])
                self.assertEqual(result['state'], 'error')
                self.assertNotIn('id', result)

    def test_status_id_accepts_legacy_and_encoded_tokens(self) -> None:
        for legacy in (
            'abcDEF0123',
            '0000000000',
            'ZZZZZZZZZZ',
            'aZ09bY18cX',
        ):
            token = legacy_token(legacy)
            with self.subTest(legacy=legacy, form='legacy'):
                code, stdout = run_ucode_program(
                    'SIM_STATUS_ID_UCODE', json.dumps({'id': legacy})
                )
                self.assertEqual(code, 0)
                self.assertEqual(stdout, f'{legacy} {legacy}\n')
            with self.subTest(legacy=legacy, form='token'):
                code, stdout = run_ucode_program(
                    'SIM_STATUS_ID_UCODE', json.dumps({'id': token})
                )
                self.assertEqual(code, 0)
                self.assertEqual(stdout, f'{legacy} {token}\n')

    def test_status_id_rejects_malformed_tokens(self) -> None:
        valid = legacy_token('abcDEF0123')
        invalid_values: list[object] = [
            'abcDEF012', 'abcDEF01234', 'abcDEF012!', 'abcDEF0123' + 'x',
            valid.upper(), 'f' * 32, valid[:-1] + '1',
            valid[:18] + '3e' + valid[20:],
            'g' * 32, 1, None, ['abcDEF0123'],
        ]
        for value in invalid_values:
            with self.subTest(value=value):
                code, stdout = run_ucode_program(
                    'SIM_STATUS_ID_UCODE', json.dumps({'id': value})
                )
                self.assertEqual(code, 1)
                self.assertEqual(json.loads(stdout), {
                    'ok': False,
                    'state': 'error',
                    'error': 'Invalid SIM switch job',
                })

    def test_status_propagates_backend_state_ok_and_error(self) -> None:
        legacy = 'abcDEF0123'
        token = legacy_token(legacy)
        env = {'MU300_LEGACY_ID': legacy, 'MU300_PUBLIC_ID': token}

        def status(reply: object | str) -> tuple[int, dict]:
            raw = reply if isinstance(reply, str) else json.dumps(reply)
            code, stdout = run_ucode_program(
                'SIM_STATUS_UCODE', raw, env=env
            )
            return code, json.loads(stdout)

        code, running = status({'id': legacy, 'state': 'queued', 'ok': 1})
        self.assertEqual(code, 0)
        self.assertEqual(running, {
            'ok': True,
            'state': 'running',
            'id': token,
        })
        code, running = status({'id': legacy, 'state': 'running', 'ok': True})
        self.assertEqual((code, running['ok'], running['state']), (0, True, 'running'))

        code, done = status({'id': legacy, 'state': 'done', 'ok': 1, 'error': ''})
        self.assertEqual(code, 0)
        self.assertEqual(done, {
            'ok': True,
            'state': 'done',
            'id': token,
            'error': '',
        })

        code, failed = status({
            'id': legacy,
            'state': 'done',
            'ok': 0,
            'error': 'not applied',
        })
        self.assertEqual(code, 0)
        self.assertFalse(failed['ok'])
        self.assertEqual(failed['state'], 'done')
        self.assertEqual(failed['error'], 'not applied')

        code, error = status({
            'id': legacy,
            'state': 'error',
            'ok': 0,
            'error': 'sim_not_ready',
        })
        self.assertEqual(code, 0)
        self.assertEqual(error['error'], 'sim_not_ready')
        self.assertFalse(error['ok'])

        code, default_error = status({'state': 'error', 'ok': 0})
        self.assertEqual(code, 0)
        self.assertEqual(default_error, {
            'ok': False,
            'state': 'error',
            'error': 'SIM switch failed',
        })
        self.assertNotIn('id', default_error)

    def test_status_reports_invalid_or_mismatched_backend_reply(self) -> None:
        legacy = 'abcDEF0123'
        token = legacy_token(legacy)
        env = {'MU300_LEGACY_ID': legacy, 'MU300_PUBLIC_ID': token}
        for raw in (
            'not-json',
            '[]',
            '{}',
            json.dumps({'state': 1}),
            json.dumps({'state': 'failed'}),
            json.dumps({'id': 'different01', 'state': 'running', 'ok': 1}),
        ):
            with self.subTest(raw=raw):
                code, stdout = run_ucode_program(
                    'SIM_STATUS_UCODE', raw, env=env
                )
                self.assertEqual(code, 1)
                result = json.loads(stdout)
                self.assertFalse(result['ok'])
                self.assertEqual(result['state'], 'error')
                self.assertIn('error', result)


@unittest.skipUnless(POSIX_SHELL, 'POSIX shell is required for wiring tests')
@unittest.skipUnless(NODE, 'Node.js is required for wiring tests')
class ShellWiringTests(unittest.TestCase):
    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory(dir=HERE)
        self.root = Path(self.temp.name)
        self.log = self.root / 'calls.log'
        self.config = self.root / 'harness.json'
        self.script = self.root / 'mu300dash'
        self.script.write_bytes(patch.patch_bytes(v0_fixture().encode())[0])
        self.script_posix = msys_path(self.script)
        self.dash_posix = msys_path(self.root)
        self.log_posix = msys_path(self.log)

        node_exec = msys_path(Path(NODE or 'node'))
        faketool = self.root / 'fake_ucode.cjs'
        faketool.write_text(
            "const cp=require('child_process'),fs=require('fs');\n"
            "const args=process.argv.slice(2);let source;\n"
            "if(args[0]==='-e') source=args[1];\n"
            "else if(args[0]) source=fs.readFileSync(args[0],'utf8');\n"
            "else source=fs.readFileSync(0,'utf8');\n"
            "let cfg={};if(process.env.FAKE_UCODE_CONFIG)"
            "cfg=JSON.parse(fs.readFileSync(process.env.FAKE_UCODE_CONFIG,'utf8'));\n"
            "const req={source,input:fs.readFileSync(0,'utf8'),env:process.env,"
            "files:cfg.files||{},dirs:cfg.dirs||[],uci:cfg.uci||{}};\n"
            "const out=cp.spawnSync(process.execPath,[process.env.UCODE_HARNESS],"
            "{input:JSON.stringify(req),encoding:'utf8'});\n"
            "if(out.status!==0){process.stderr.write(out.stderr||'harness failed');"
            "process.exit(1);}\n"
            "const result=JSON.parse(out.stdout);"
            "if(result.error){process.stderr.write(result.error+'\\n');process.exit(1);}\n"
            "process.stdout.write(result.stdout);process.exit(result.code);\n",
            encoding='utf-8',
            newline='\n',
        )
        ucode = self.root / 'ucode'
        ucode.write_text(
            '#!/bin/sh\n'
            f'exec "{node_exec}" "$(dirname "$0")/fake_ucode.cjs" "$@"\n',
            encoding='utf-8',
            newline='\n',
        )
        data_sim = self.root / 'data-sim'
        data_sim.write_text(
            '#!/bin/sh\n'
            'if [ -n "${STUB_LOG:-}" ]; then printf \'%s\\n\' "$*" >> "$STUB_LOG"; fi\n'
            'case "${1:-}" in\n'
            '  get) printf \'%s\\n\' "$STUB_GET" ;;\n'
            '  start) printf \'%s\\n\' "$STUB_START" ;;\n'
            '  status) printf \'%s\\n\' "$STUB_STATUS" ;;\n'
            '  *) exit 3 ;;\n'
            'esac\n',
            encoding='utf-8',
            newline='\n',
        )
        for path in (ucode, data_sim):
            try:
                os.chmod(path, 0o755)
            except OSError:
                pass

    def tearDown(self) -> None:
        self.temp.cleanup()

    def invoke(
        self,
        method: str,
        payload: object | str | None = None,
        *,
        get: str = '{}',
        start: str = '{}',
        status: str = '{}',
        files: dict[str, str] | None = None,
        dirs: list[str] | None = None,
        uci: dict[str, str] | None = None,
    ) -> tuple[subprocess.CompletedProcess[str], dict]:
        if self.log.exists():
            self.log.unlink()
        self.config.write_text(
            json.dumps({
                'files': files or {},
                'dirs': dirs or [],
                'uci': uci or {},
            }),
            encoding='utf-8',
        )
        environ = os.environ.copy()
        for key in list(environ):
            if key.startswith('MU300_REQUEST_') or key in (
                'MU300_LEGACY_ID',
                'MU300_PUBLIC_ID',
            ):
                environ.pop(key, None)
        environ.update({
            'MU300_DASH_BIN': self.dash_posix,
            'PATH': self.dash_posix + ':' + environ.get('PATH', ''),
            'UCODE_HARNESS': HARNESS.as_posix(),
            'FAKE_UCODE_CONFIG': self.config.as_posix(),
            'STUB_LOG': self.log_posix,
            'STUB_GET': get,
            'STUB_START': start,
            'STUB_STATUS': status,
        })
        raw = payload if isinstance(payload, str) else json.dumps(payload or {})
        result = subprocess.run(
            [POSIX_SHELL, self.script_posix, 'call', method],
            input=raw,
            text=True,
            encoding='utf-8',
            capture_output=True,
            env=environ,
        )
        self.assertEqual(result.stderr, '', result.stderr)
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        return result, json.loads(result.stdout)

    def calls(self) -> list[str]:
        if not self.log.exists():
            return []
        return self.log.read_text(encoding='utf-8').splitlines()

    def test_sim_set_validation_runs_before_legacy_backend(self) -> None:
        invalid = (
            {'slot': '1', 'current': '0', 'confirm': False},
            {'slot': '1', 'current': '0', 'confirm': 'true'},
            {'slot': 1, 'current': '0', 'confirm': True},
            {'slot': '1', 'current': 0, 'confirm': True},
            {'slot': '2', 'current': '0', 'confirm': True},
            {'slot': '1', 'current': '0'},
        )
        for payload in invalid:
            with self.subTest(payload=payload):
                _, reply = self.invoke('sim_set', payload)
                self.assertFalse(reply['ok'])
                self.assertEqual(reply['state'], 'error')
                self.assertIn('error', reply)
                self.assertEqual(self.calls(), [])

        _, reply = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='not-json',
        )
        self.assertEqual(reply['error'], 'Cannot read the current data SIM')
        self.assertEqual(self.calls(), ['get'])

    def test_sim_set_same_card_reports_done_without_starting_job(self) -> None:
        _, reply = self.invoke(
            'sim_set',
            {'slot': '0', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":0,"saved_sim":0}',
        )
        self.assertEqual(reply, {
            'ok': True,
            'state': 'done',
            'target': '0',
            'unchanged': True,
        })
        self.assertEqual(self.calls(), ['get'])

        _, reply = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '1', 'confirm': True},
            get='{"ok":1,"ready":false,"actual_sim":1,"saved_sim":1}',
            start='{"ok":1,"started":1,"id":"abcDEF0123","kind":"data"}',
        )
        self.assertEqual(reply['state'], 'running')
        self.assertEqual(reply['id'], legacy_token('abcDEF0123'))
        self.assertEqual(self.calls(), ['get', 'start 1'])

    def test_sim_set_submits_start_and_sim_status_decodes_token(self) -> None:
        legacy = 'abcDEF0123'
        token = legacy_token(legacy)
        _, started = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":0,"saved_sim":0}',
            start=json.dumps({
                'ok': 1,
                'started': 1,
                'id': legacy,
                'kind': 'data',
            }),
        )
        self.assertEqual(started, {
            'ok': True,
            'state': 'running',
            'id': token,
            'target': '1',
        })
        self.assertEqual(self.calls(), ['get', 'start 1'])
        self.assertNotIn('set', ' '.join(self.calls()))

        _, done = self.invoke(
            'sim_status',
            {'id': token},
            status=json.dumps({
                'id': legacy,
                'state': 'done',
                'ok': 1,
                'error': '',
            }),
        )
        self.assertEqual(done, {
            'ok': True,
            'state': 'done',
            'id': token,
            'error': '',
        })
        self.assertEqual(self.calls(), ['status ' + legacy])

    def test_sim_set_and_status_preserve_failures(self) -> None:
        _, stale = self.invoke(
            'sim_set',
            {'slot': '0', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":1,"saved_sim":1}',
        )
        self.assertEqual(stale['error'], 'Data SIM changed; refresh before switching')
        self.assertEqual(self.calls(), ['get'])

        _, get_error = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='{"ok":0,"error":"dual_sim_unavailable"}',
        )
        self.assertEqual(get_error['error'], 'dual_sim_unavailable')
        self.assertEqual(self.calls(), ['get'])

        _, start_error = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":0,"saved_sim":0}',
            start='{"ok":0,"error":"data_disconnect_failed"}',
        )
        self.assertEqual(start_error, {
            'ok': False,
            'state': 'error',
            'error': 'data_disconnect_failed',
        })
        self.assertEqual(self.calls(), ['get', 'start 1'])

        _, malformed = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":0,"saved_sim":0}',
            start='not-json',
        )
        self.assertEqual(malformed['error'], 'SIM backend unavailable')
        self.assertEqual(self.calls(), ['get', 'start 1'])

        _, queued = self.invoke(
            'sim_set',
            {'slot': '1', 'current': '0', 'confirm': True},
            get='{"ok":1,"ready":true,"actual_sim":0,"saved_sim":0}',
            start='{"ok":1,"state":"queued","id":"abcDEF0123"}',
        )
        self.assertEqual(queued['state'], 'running')
        self.assertRegex(queued['id'], r'^[a-f0-9]{32}$')

        _, backend_error = self.invoke(
            'sim_status',
            {'id': 'abcDEF0123'},
            status='{"id":"abcDEF0123","state":"error","ok":0,"error":"sim_not_ready"}',
        )
        self.assertEqual(backend_error, {
            'ok': False,
            'state': 'error',
            'id': 'abcDEF0123',
            'error': 'sim_not_ready',
        })
        self.assertEqual(self.calls(), ['status abcDEF0123'])

        _, invalid_id = self.invoke('sim_status', {'id': 'bad'})
        self.assertEqual(invalid_id['error'], 'Invalid SIM switch job')
        self.assertEqual(self.calls(), [])

    def test_rates_dispatch_uses_requested_slot_and_never_touches_data_sim(self) -> None:
        files: dict[str, str] = {
            '/proc/uptime': '321.25 50\n',
            '/proc/sys/kernel/random/boot_id': 'boot-x\n',
            '/sys/class/net/sipa_eth0/ifindex': '7\n',
            '/sys/class/net/sipa_eth8/ifindex': '9\n',
        }
        dirs: list[str] = []
        for offset in range(8):
            slot0 = f'/sys/class/net/sipa_eth{offset}'
            slot1 = f'/sys/class/net/sipa_eth{8 + offset}'
            dirs.extend([slot0, slot1])
            files[slot0 + '/statistics/rx_bytes'] = str(offset + 1) + '\n'
            files[slot0 + '/statistics/tx_bytes'] = str(offset + 11) + '\n'
            files[slot1 + '/statistics/rx_bytes'] = str(offset + 101) + '\n'
            files[slot1 + '/statistics/tx_bytes'] = str(offset + 201) + '\n'

        _, reply0 = self.invoke(
            'rates', {'slot': '0'}, files=files, dirs=dirs
        )
        self.assertEqual(reply0['card'], 0)
        self.assertEqual(reply0['device'], 'sipa_eth0')
        self.assertEqual(reply0['ifindex'], 7)
        self.assertEqual(reply0['ts'], 321.25)
        self.assertEqual(reply0['net'], {'rx': 36, 'tx': 116})
        self.assertEqual(reply0['rx'], 36)
        self.assertEqual(reply0['tx'], 116)
        self.assertTrue(reply0['available'])
        self.assertEqual(self.calls(), [])

        _, reply1 = self.invoke(
            'rates', {'slot': '1'}, files=files, dirs=dirs
        )
        self.assertEqual(reply1['card'], 1)
        self.assertEqual(reply1['device'], 'sipa_eth8')
        self.assertEqual(reply1['ifindex'], 9)
        self.assertEqual(reply1['net'], {'rx': 836, 'tx': 1636})
        self.assertEqual(self.calls(), [])

        _, invalid = self.invoke(
            'rates', {'slot': '2'}, files=files, dirs=dirs
        )
        self.assertEqual(invalid, {'error': 'Invalid SIM slot'})
        self.assertEqual(self.calls(), [])


class FileAndCliTests(unittest.TestCase):
    @unittest.skipUnless(POSIX_SHELL, 'POSIX shell is required')
    def test_generated_shell_syntax_for_fixture_v0_v1_and_v2(self) -> None:
        sources = [
            patch.patch_bytes(v0_fixture().encode())[0],
            patch.patch_bytes(v1_fixture().encode())[0],
        ]
        v2 = patch.patch_bytes(v0_fixture().encode())[0]
        sources.append(v2)
        for data in sources:
            with self.subTest(size=len(data)):
                result = subprocess.run(
                    [POSIX_SHELL, '-n'],
                    input=data,
                    capture_output=True,
                )
                self.assertEqual(
                    result.returncode,
                    0,
                    result.stderr.decode('utf-8', errors='replace'),
                )

    def test_atomic_write_refuses_dangling_output_symlink(self) -> None:
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            root = Path(directory)
            output = root / 'mu300dash'
            try:
                output.symlink_to(root / 'missing')
            except OSError as error:
                self.skipTest('symlink creation is unavailable: ' + str(error))
            with self.assertRaisesRegex(patch.PatchError, 'output symlink'):
                patch._atomic_write(output, b'data', 0o755, True)
            self.assertTrue(output.is_symlink())

    def test_atomic_write_preserves_existing_file_without_force(self) -> None:
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            output = Path(directory) / 'mu300dash'
            output.write_bytes(b'old')
            with self.assertRaisesRegex(patch.PatchError, 'pass --force'):
                patch._atomic_write(output, b'new', 0o755, False)
            self.assertEqual(output.read_bytes(), b'old')
            patch._atomic_write(output, b'new', 0o755, True)
            self.assertEqual(output.read_bytes(), b'new')
            if os.name != 'nt':
                self.assertTrue(stat.S_IMODE(output.stat().st_mode) & stat.S_IXUSR)

    def test_cli_dependencies_require_no_input_and_report_backend(self) -> None:
        stdout = io.StringIO()
        with contextlib.redirect_stdout(stdout):
            code = patch.main(['--dependencies'])
        self.assertEqual(code, 0)
        dependencies = json.loads(stdout.getvalue())
        components = {row['component']: row['provides'] for row in dependencies}
        self.assertIn('jsonfilter', components['shell'])
        self.assertIn('mu300-atd', components['sms'])
        self.assertIn('mu300-smsd', components['sms'])
        self.assertIn('wifi-sleep.uc', components['ucode'])
        self.assertIn('data-sim', components)

    def test_cli_check_does_not_write(self) -> None:
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            root = Path(directory)
            source = root / 'mu300dash'
            source.write_text(v0_fixture(), encoding='utf-8')
            before = {item.name for item in root.iterdir()}
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = patch.main(['--check', str(source)])
            self.assertEqual(code, 0)
            self.assertEqual(before, {item.name for item in root.iterdir()})
            report = json.loads(stdout.getvalue())
            self.assertEqual(report['state'], 'patchable')
            self.assertEqual(report['input'], str(source))
            self.assertEqual(report['compatibility_version'], 0)

    def test_cli_generates_then_is_idempotent_with_force(self) -> None:
        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            root = Path(directory)
            source = root / 'mu300dash.in'
            output = root / 'mu300dash.out'
            source.write_text(v0_fixture(), encoding='utf-8')
            stdout = io.StringIO()
            with contextlib.redirect_stdout(stdout):
                code = patch.main([str(source), '-o', str(output)])
            self.assertEqual(code, 0)
            summary = json.loads(stdout.getvalue())
            self.assertEqual(summary['compatibility_version_after'], 2)
            self.assertEqual(summary['standard_sim'], 'present')
            first = output.read_bytes()
            with contextlib.redirect_stdout(io.StringIO()):
                code = patch.main([str(source), '-o', str(output), '--force'])
            self.assertEqual(code, 0)
            self.assertEqual(output.read_bytes(), first)
            with contextlib.redirect_stderr(io.StringIO()):
                code = patch.main([str(source), '-o', str(output)])
            self.assertEqual(code, 2)

    def test_cli_reports_expected_errors_on_stderr(self) -> None:
        stderr = io.StringIO()
        with contextlib.redirect_stderr(stderr):
            with mock.patch.object(sys, 'argv', ['patch-mu300dash.py']):
                with self.assertRaises(SystemExit) as missing_input:
                    patch.main([])
        self.assertEqual(missing_input.exception.code, 2)
        self.assertIn('input mu300dash is required', stderr.getvalue())

        with tempfile.TemporaryDirectory(dir=HERE) as directory:
            source = Path(directory) / 'mu300dash'
            source.write_text(v0_fixture(), encoding='utf-8')
            stderr = io.StringIO()
            with contextlib.redirect_stderr(stderr):
                code = patch.main([str(source), '-o', str(source), '--force'])
            self.assertEqual(code, 2)
            self.assertIn('refusing to overwrite the input', stderr.getvalue())


class PinnedSourceTests(unittest.TestCase):
    @unittest.skipUnless(POSIX_SHELL, 'POSIX shell is required')
    def test_repository_mu300_source_matches_pinned_v2(self) -> None:
        if not OLD_SOURCE.is_file():
            self.skipTest('repository mu300-linux source is unavailable')
        raw = OLD_SOURCE.read_bytes()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), OLD_SOURCE_SHA256)
        inspection = patch.inspect_bytes(raw, str(OLD_SOURCE))
        self.assertEqual(inspection.implementation, 'mu300-linux')
        self.assertEqual(
            inspection.known_revision,
            'mu300-linux-981ae59a53cfd1a8b2f9b60502170ec30dcff35f',
        )
        data, patched = patch.patch_bytes(raw, str(OLD_SOURCE))
        self.assertEqual(patched.compatibility_version, 2)
        self.assertEqual(hashlib.sha256(data).hexdigest(), V2_FROM_OLD_SHA256)
        second, repeated = patch.patch_bytes(data, str(OLD_SOURCE))
        self.assertEqual(second, data)
        self.assertEqual(repeated.compatibility_version, 2)
        syntax = subprocess.run(
            [POSIX_SHELL, '-n'],
            input=data,
            capture_output=True,
        )
        self.assertEqual(
            syntax.returncode,
            0,
            syntax.stderr.decode('utf-8', errors='replace'),
        )

    @unittest.skipUnless(POSIX_SHELL, 'POSIX shell is required')
    def test_deployed_v1_archive_upgrades_to_pinned_v2(self) -> None:
        if not V1_ARCHIVE.is_file():
            self.skipTest('deployed V1 archive is unavailable')
        with tarfile.open(V1_ARCHIVE, 'r:gz') as archive:
            raw = archive.extractfile(V1_MEMBER).read()
        self.assertEqual(hashlib.sha256(raw).hexdigest(), DEPLOYED_V1_SHA256)
        before = patch.inspect_bytes(raw, V1_ARCHIVE.as_posix())
        self.assertEqual(before.compatibility_version, 1)
        self.assertEqual(before.state, 'patched')
        data, after = patch.patch_bytes(raw, V1_ARCHIVE.as_posix())
        self.assertEqual(after.compatibility_version, 2)
        self.assertEqual(hashlib.sha256(data).hexdigest(), V2_FROM_V1_SHA256)
        self.assertEqual(patch.patch_bytes(data)[0], data)
        syntax = subprocess.run(
            [POSIX_SHELL, '-n'],
            input=data,
            capture_output=True,
        )
        self.assertEqual(
            syntax.returncode,
            0,
            syntax.stderr.decode('utf-8', errors='replace'),
        )


if __name__ == '__main__':
    unittest.main(verbosity=2)
