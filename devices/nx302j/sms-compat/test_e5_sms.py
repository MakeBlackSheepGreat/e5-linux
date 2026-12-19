#!/usr/bin/env python3
"""Offline contract and safety tests for the NX302J e5-sms compatibility layer.

The tests execute the repository's real e5-sms.uc source through
ucode_harness.cjs with mocked fs, ubus, and uloop modules. No device, rpcd,
network, or real SMS data is touched.
"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

import stage


HERE = Path(__file__).resolve().parent
REPO = HERE.parents[3]
RPC_SOURCE = HERE / 'e5-sms.uc'
ACL_SOURCE = HERE / 'acl.json'
HARNESS = HERE / 'ucode_harness.cjs'
STAGE_SCRIPT = HERE / 'stage.py'

UPSTREAM_RPC = (
    REPO / 'e5-linux/openwrt/overlay/usr/share/rpcd/ucode/e5-sms.uc'
)
UPSTREAM_ACL = (
    REPO / 'e5-linux/openwrt/overlay/usr/share/rpcd/acl.d/luci-app-e5-sms.json'
)

RPC_TEXT = RPC_SOURCE.read_text(encoding='utf-8')
NODE = shutil.which('node')
MISSING = object()

POOL0 = '/etc/mu300/sms/msg'
POOL1 = '/etc/mu300/sms/sim1/msg'


def pool_record(
    *,
    raw_id: str,
    direction: str,
    status: str,
    peer: str,
    scts: str,
    text: str,
    extra: str = '',
) -> str:
    peer_line = f'from: {peer}' if direction == 'mt' else f'to: {peer}'
    return (
        f'id: {raw_id}\n'
        f'dir: {direction}\n'
        f'status: {status}\n'
        f'{peer_line}\n'
        f'scts: {scts}\n'
        'received: 1790000000\n'
        'source: sim\n'
        'sim_index: 0\n'
        'coding: ucs2\n'
        'fingerprint: 0123456789abcdef0123456789abcdef\n'
        f'{extra}'
        '\n'
        f'{text}\n'
    )


class HarnessMixin:
    maxDiff = None

    @classmethod
    def require_node(cls) -> None:
        if not NODE:
            raise unittest.SkipTest('node is required for the offline ucode harness')

    def invoke(
        self,
        action: str,
        method: str | None = None,
        *,
        args=MISSING,
        req=MISSING,
        source: str | None = None,
        **scenario,
    ) -> dict:
        self.require_node()
        payload = {
            'source': RPC_TEXT if source is None else source,
            'action': action,
        }
        if method is not None:
            payload['method'] = method
        if req is not MISSING:
            payload['req'] = req
        elif args is not MISSING:
            payload['args'] = args
        payload.update(scenario)
        completed = subprocess.run(
            [NODE, str(HARNESS)],
            cwd=str(REPO),
            input=json.dumps(payload, ensure_ascii=False),
            text=True,
            encoding='utf-8',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            timeout=20,
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        try:
            result = json.loads(completed.stdout)
        except json.JSONDecodeError as error:
            self.fail(f'harness emitted invalid JSON: {completed.stdout!r}')
        self.assertTrue(
            result.get('ok'),
            'harness execution failed: ' + json.dumps(result, ensure_ascii=False),
        )
        return result

    def call(self, method: str, args=MISSING, **scenario) -> tuple[dict, dict]:
        result = self.invoke('call', method, args=args, **scenario)
        return result['result'], result['calls']

    def assert_no_shell_logs_or_body_leak(
        self,
        calls: dict,
        secret: str,
        response: dict,
    ) -> None:
        serialized_response = json.dumps(response, ensure_ascii=False)
        self.assertNotIn(secret, serialized_response)
        for key in ('uloopProcess', 'system', 'popen', 'print', 'warn'):
            serialized = json.dumps(calls.get(key, []), ensure_ascii=False)
            self.assertNotIn(secret, serialized, f'secret leaked through {key}')
        self.assertEqual(calls.get('system'), [])
        self.assertEqual(calls.get('popen'), [])


class TestUpstreamContract(HarnessMixin, unittest.TestCase):
    def test_method_schema_matches_upstream_seven_methods(self) -> None:
        result = self.invoke('inspect')
        schema = result['schema']
        self.assertEqual(
            [item['name'] for item in schema],
            [
                'list',
                'sim',
                'switch_card',
                'send',
                'delete',
                'forward_test',
                'forward_log',
            ],
        )
        by_name = {item['name']: item for item in schema}
        for item in schema:
            self.assertTrue(item['hasCall'], item['name'])
        self.assertFalse(by_name['list']['hasArgs'])
        self.assertFalse(by_name['sim']['hasArgs'])
        self.assertFalse(by_name['forward_log']['hasArgs'])
        self.assertEqual(by_name['switch_card']['args'], {'card': 0})
        self.assertEqual(by_name['switch_card']['argKeys'], ['card'])
        self.assertEqual(
            by_name['send']['args'],
            {'number': '', 'text': '', 'card': ''},
        )
        self.assertEqual(
            by_name['send']['argKeys'], ['number', 'text', 'card']
        )
        self.assertEqual(by_name['delete']['args'], {'id': 0})
        self.assertEqual(by_name['delete']['argKeys'], ['id'])
        self.assertEqual(by_name['forward_test']['args'], {'card': 0})
        self.assertEqual(by_name['forward_test']['argKeys'], ['card'])

    def test_acl_is_byte_and_semantics_identical_to_upstream(self) -> None:
        expected = json.loads(UPSTREAM_ACL.read_text(encoding='utf-8'))
        actual = json.loads(ACL_SOURCE.read_text(encoding='utf-8'))
        self.assertEqual(actual, expected)
        self.assertEqual(
            ACL_SOURCE.read_bytes().replace(b'\r\n', b'\n'),
            UPSTREAM_ACL.read_bytes().replace(b'\r\n', b'\n'),
        )
        group = actual['luci-app-e5-sms']
        self.assertEqual(
            group['read'],
            {
                'ubus': {'e5-sms': ['list', 'sim', 'forward_log']},
                'uci': ['e5-notify'],
            },
        )
        self.assertEqual(
            group['write'],
            {
                'ubus': {
                    'e5-sms': ['send', 'delete', 'switch_card', 'forward_test']
                },
                'uci': ['e5-notify'],
            },
        )

    def test_source_avoids_shell_and_dangerous_backend_methods(self) -> None:
        for forbidden in (
            'system(',
            'popen(',
            'writefile(',
            'unlink(',
            'sms_list',
            'sms_show',
            'sms_sync',
            'forward_get',
            'forward_set',
            'forward_log_clear',
            '/usr/libexec/e5-sms',
            '/usr/libexec/rpcd/e5-sms',
        ):
            self.assertNotIn(forbidden, RPC_TEXT)
        self.assertEqual(RPC_TEXT.count('// NX302J_E5_SMS_COMPAT_V1:'), 1)
        self.assertIn("uloop.process(E5_SIM, [ '' + card ]", RPC_TEXT)


class TestListProjection(HarnessMixin, unittest.TestCase):
    def test_list_scans_both_pools_and_projects_standard_fields(self) -> None:
        files = {
            f'{POOL0}/000001': pool_record(
                raw_id='000001',
                direction='mt',
                status='unread',
                peer='+8613800000000',
                scts='2026-10-07 12:34:56+08:00',
                text='第一条\n第二行',
            ),
            f'{POOL0}/000002': pool_record(
                raw_id='000002',
                direction='mt',
                status='read',
                peer='10086',
                scts='2026-10-07T12:00:00+08:00',
                text='第二条',
            ),
            f'{POOL1}/000001': pool_record(
                raw_id='000001',
                direction='mo',
                status='sent',
                peer='10010',
                scts='26/10/07,12:34:56+32',
                text='outgoing',
            ),
            f'{POOL1}/000002': pool_record(
                raw_id='000002',
                direction='mo',
                status='sent',
                peer='10011',
                scts='26/10/06,12:00:00-12',
                text='legacy negative zone',
            ),
        }
        result, calls = self.call(
            'list',
            {},
            dirs={POOL0: ['000001', '000002'], POOL1: ['000001', '000002']},
            files=files,
            ubus={
                'mu300dash.data_sim_get': {
                    'ok': 1,
                    'ready': True,
                    'saved_sim': 0,
                    'actual_sim': 1,
                }
            },
        )
        self.assertEqual(
            set(result),
            {'messages', 'sim', 'dual_sim', 'slots', 'updated'},
        )
        self.assertTrue(result['dual_sim'])
        self.assertEqual(result['slots'], {})
        self.assertIsNone(result['updated'])
        self.assertEqual(
            result['sim'],
            {'card': 1, 'name': 'SIM2', 'operator': None, 'state': None},
        )
        messages = result['messages']
        self.assertEqual([m['id'] for m in messages], [3, 2, 4, 5])
        self.assertEqual(
            [m['sim'] for m in messages],
            ['SIM2', 'SIM1', 'SIM1', 'SIM2'],
        )
        first = messages[0]
        self.assertEqual(
            set(first),
            {
                'id',
                'card',
                'sim',
                'number',
                'text',
                'time',
                'state',
                'direction',
                'unread',
            },
        )
        self.assertEqual(first['card'], 1)
        self.assertEqual(first['number'], '10010')
        self.assertEqual(first['text'], 'outgoing')
        self.assertEqual(first['time'], '2026-10-07T12:34:56+08:00')
        self.assertEqual(first['state'], 'sent')
        self.assertEqual(first['direction'], 'out')
        self.assertIs(first['unread'], False)

        incoming = messages[1]
        self.assertEqual(incoming['id'], 2)
        self.assertEqual(incoming['card'], 0)
        self.assertEqual(incoming['sim'], 'SIM1')
        self.assertEqual(incoming['number'], '+8613800000000')
        self.assertEqual(incoming['text'], '第一条\n第二行')
        self.assertEqual(incoming['time'], '2026-10-07T12:34:56+08:00')
        self.assertEqual(incoming['state'], 'unread')
        self.assertEqual(incoming['direction'], 'in')
        self.assertIs(incoming['unread'], True)

        read_message = messages[2]
        self.assertIs(read_message['unread'], False)
        self.assertEqual(read_message['state'], 'read')
        self.assertEqual(read_message['direction'], 'in')
        self.assertEqual(read_message['time'], '2026-10-07T12:00:00+08:00')

        negative_zone = messages[3]
        self.assertEqual(negative_zone['time'], '2026-10-06T12:00:00-03:00')
        self.assertEqual(negative_zone['id'], 5)
        # No sms_list/sms_show; only the read-only data SIM query is allowed.
        self.assertEqual(
            [(call['object'], call['method']) for call in calls['ubus']],
            [('mu300dash', 'data_sim_get')],
        )
        self.assertNotIn('sms_list', RPC_TEXT)
        self.assertNotIn('sms_show', RPC_TEXT)

    def test_list_accepts_iso_variants_and_text_time_without_offset(self) -> None:
        files = {
            f'{POOL0}/000001': pool_record(
                raw_id='000001',
                direction='mt',
                status='read',
                peer='100',
                scts='2025-12-31T23:59:59Z',
                text='z',
                extra='multipart_total: 1\n',
            ),
            f'{POOL0}/000002': pool_record(
                raw_id='000002',
                direction='mt',
                status='unread',
                peer='101',
                scts='2026-01-02T03:04:05+0800',
                text='compact zone',
            ),
            f'{POOL1}/000001': pool_record(
                raw_id='000001',
                direction='mo',
                status='sent',
                peer='102',
                scts='26/01/02,03:04:05',
                text='no zone',
            ),
        }
        result, _calls = self.call(
            'list',
            {},
            dirs={POOL0: ['000001', '000002'], POOL1: ['000001']},
            files=files,
        )
        by_id = {m['id']: m for m in result['messages']}
        self.assertEqual(by_id[2]['time'], '2025-12-31T23:59:59+00:00')
        self.assertEqual(by_id[4]['time'], '2026-01-02T03:04:05+08:00')
        self.assertEqual(by_id[3]['time'], '2026-01-02T03:04:05')
        self.assertEqual(
            result['sim'],
            {'card': 0, 'name': 'SIM1', 'operator': None, 'state': None},
        )

    def test_list_skips_symlink_nonregular_and_corrupt_records(self) -> None:
        valid = pool_record(
            raw_id='000001',
            direction='mt',
            status='read',
            peer='10086',
            scts='2026-02-28T10:00:00+08:00',
            text='valid',
        )
        files = {
            f'{POOL0}/000001': valid,
            f'{POOL0}/000005': 'id: 000005\ndir: mt\nstatus: unread\nscts: 2026-02-28T10:00:00+08:00\n\nmissing peer\n',
            f'{POOL0}/000006': pool_record(
                raw_id='000006',
                direction='mt',
                status='unread',
                peer='1',
                scts='2026-02-30T10:00:00+08:00',
                text='bad date',
            ),
            f'{POOL0}/000007': pool_record(
                raw_id='000007',
                direction='mt',
                status='bogus',
                peer='1',
                scts='2026-02-28T10:00:00+08:00',
                text='bad status',
            ),
            f'{POOL0}/000008': pool_record(
                raw_id='000008',
                direction='mt',
                status='unread',
                peer='1',
                scts='old',
                text='bad scts',
            ),
            f'{POOL0}/000009': 'broken header without colon\n\nbody\n',
            f'{POOL0}/000010': pool_record(
                raw_id='000010',
                direction='mt',
                status='unread',
                peer='1',
                scts='2026-02-28T10:00:00+08:00',
                text='dup',
                extra='dir: mt\n',
            ),
            f'{POOL0}/000011': pool_record(
                raw_id='000011',
                direction='mt',
                status='unread',
                peer='1',
                scts='2026-02-28T10:00:00+08:00',
                text='bad offset',
            ).replace('+08:00', '+14:30'),
            f'{POOL0}/000012': pool_record(
                raw_id='000012',
                direction='mo',
                status='read',
                peer='1',
                scts='2026-02-28T10:00:00+08:00',
                text='mo must be sent',
            ),
            f'{POOL0}/000013': pool_record(
                raw_id='000013',
                direction='mt',
                status='unread',
                peer='1',
                scts='26/02/28,10:00:00+60',
                text='quarter offset out of range',
            ),
            f'{POOL1}/000002': pool_record(
                raw_id='000002',
                direction='mt',
                status='unread',
                peer='2',
                scts='2026-02-28T11:00:00+08:00',
                text='unreadable',
            ),
            f'{POOL1}/000003': pool_record(
                raw_id='000003',
                direction='mt',
                status='unread',
                peer='3',
                scts='2026-02-28T09:00:00+08:00',
                text='stat error',
            ),
            f'{POOL1}/000004': pool_record(
                raw_id='000004',
                direction='mt',
                status='unread',
                peer='4',
                scts='2026-02-28T11:00:00+08:00',
                text='valid card1',
            ),
        }
        names0 = [
            '000001',
            '000002',
            '000003',
            '000004',
            '000005',
            '000006',
            '000007',
            '000008',
            '000009',
            '000010',
            '000011',
            '000012',
            '000013',
            'badname',
            '12345678901',
        ]
        result, calls = self.call(
            'list',
            {},
            dirs={POOL0: names0, POOL1: ['000002', '000003', '000004']},
            files=files,
            links={f'{POOL0}/000002': '/outside/secret'},
            otherNodes={
                f'{POOL0}/000003': 'dir',
                f'{POOL0}/000004': 'fifo',
            },
            readErrors=[f'{POOL1}/000002'],
            lstatErrors=[f'{POOL1}/000003'],
        )
        self.assertEqual([m['id'] for m in result['messages']], [9, 2])
        self.assertEqual(result['messages'][0]['text'], 'valid card1')
        self.assertEqual(result['messages'][1]['text'], 'valid')
        read_paths = calls['readfile']
        self.assertNotIn(f'{POOL0}/000002', read_paths)
        self.assertNotIn(f'{POOL0}/000003', read_paths)
        self.assertNotIn(f'{POOL0}/000004', read_paths)
        self.assertEqual(read_paths.count(f'{POOL1}/000004'), 1)

    def test_list_tolerates_missing_pools_and_ubus_failure(self) -> None:
        result, calls = self.call('list', {}, busAvailable=False)
        self.assertEqual(
            result,
            {
                'messages': [],
                'sim': {
                    'card': 0,
                    'name': 'SIM1',
                    'operator': None,
                    'state': None,
                },
                'dual_sim': True,
                'slots': {},
                'updated': None,
            },
        )
        self.assertEqual(calls['readfile'], [])
        self.assertEqual(calls['lsdir'], [POOL0, POOL1])
        result2, _calls2 = self.call(
            'list',
            {},
            dirs={POOL0: ['000001']},
            lsdirErrors=[POOL1],
            files={
                f'{POOL0}/000001': pool_record(
                    raw_id='000001',
                    direction='mt',
                    status='unread',
                    peer='10086',
                    scts='2026-02-28T10:00:00+08:00',
                    text='still listed',
                )
            },
            ubusThrows=['mu300dash.data_sim_get'],
        )
        self.assertEqual(len(result2['messages']), 1)
        self.assertEqual(result2['sim']['card'], 0)

    def test_list_rejects_unknown_fields_and_wrong_args_type(self) -> None:
        for args in ({'unexpected': 1}, [], 'text', 1, True):
            result, calls = self.call('list', args)
            self.assertFalse(result['ok'])
            self.assertEqual(result['error'], 'bad request')
            self.assertEqual(calls['lsdir'], [])
            self.assertEqual(calls['ubus'], [])


class TestSimAndSwitch(HarnessMixin, unittest.TestCase):
    def test_sim_uses_actual_then_saved_then_safe_zero(self) -> None:
        cases = [
            ({'ok': 1, 'actual_sim': 1, 'saved_sim': 0}, 1),
            ({'ok': 1, 'actual_sim': None, 'saved_sim': 1}, 1),
            ({'ok': 1, 'actual_sim': '0', 'saved_sim': '1'}, 0),
            ({'ok': 1, 'actual_sim': None, 'saved_sim': None}, 0),
            ({'ok': 0, 'error': 'dual_sim_unavailable'}, 0),
            ({'ok': 1, 'actual_sim': 9, 'saved_sim': 8}, 0),
        ]
        for reply, expected_card in cases:
            with self.subTest(reply=reply):
                result, calls = self.call(
                    'sim',
                    {},
                    ubus={'mu300dash.data_sim_get': reply},
                )
                self.assertEqual(
                    result,
                    {
                        'card': expected_card,
                        'name': 'SIM2' if expected_card == 1 else 'SIM1',
                        'operator': None,
                        'state': None,
                    },
                )
                self.assertEqual(
                    [(c['object'], c['method'], c['args']) for c in calls['ubus']],
                    [('mu300dash', 'data_sim_get', {})],
                )

    def test_sim_falls_back_when_bus_unavailable_or_throws(self) -> None:
        for scenario in (
            {'busAvailable': False},
            {'connectThrows': True},
            {'ubusThrows': ['mu300dash.data_sim_get']},
        ):
            with self.subTest(scenario=scenario):
                result, _calls = self.call('sim', {}, **scenario)
                self.assertEqual(
                    result,
                    {
                        'card': 0,
                        'name': 'SIM1',
                        'operator': None,
                        'state': None,
                    },
                )

    def test_sim_rejects_unknown_fields(self) -> None:
        result, calls = self.call('sim', {'card': 1})
        self.assertEqual(result, {'ok': False, 'error': 'bad request'})
        self.assertEqual(calls['ubus'], [])

    def test_switch_card_spawns_argv_without_shell_and_returns_ok(self) -> None:
        for card in (0, 1):
            with self.subTest(card=card):
                result, calls = self.call(
                    'switch_card',
                    {'card': card},
                    accessible={'/usr/sbin/e5-sim': True},
                )
                self.assertEqual(result, {'ok': True})
                self.assertEqual(
                    calls['uloopProcess'],
                    [
                        {
                            'program': '/usr/sbin/e5-sim',
                            'argv': [str(card)],
                            'env': None,
                        }
                    ],
                )
                self.assertEqual(calls['system'], [])
                self.assertEqual(calls['popen'], [])
                self.assertEqual(calls['ubus'], [])

    def test_switch_card_accepts_only_strict_integer_zero_or_one(self) -> None:
        for args in (
            {'card': '0'},
            {'card': '1'},
            {'card': 2},
            {'card': -1},
            {'card': True},
            {'card': False},
            {'card': None},
            {'card': []},
            {},
            {'card': 0, 'extra': 1},
            [],
            '0',
        ):
            with self.subTest(args=args):
                result, calls = self.call(
                    'switch_card',
                    args,
                    accessible={'/usr/sbin/e5-sim': True},
                )
                self.assertFalse(result['ok'])
                self.assertIn(result['error'], ('bad card', 'bad request'))
                self.assertEqual(calls['uloopProcess'], [])
                self.assertEqual(calls['system'], [])
                self.assertEqual(calls['popen'], [])

    def test_switch_card_reports_missing_helper_or_spawn_failure(self) -> None:
        cases = [
            {'accessible': {'/usr/sbin/e5-sim': False}},
            {'accessible': {'/usr/sbin/e5-sim': True}, 'uloopProcessResult': None},
            {'accessible': {'/usr/sbin/e5-sim': True}, 'uloopProcessThrows': True},
        ]
        for scenario in cases:
            with self.subTest(scenario=scenario):
                result, _calls = self.call(
                    'switch_card', {'card': 1}, **scenario
                )
                self.assertEqual(
                    result, {'ok': False, 'error': 'e5-sim unavailable'}
                )


class TestSend(HarnessMixin, unittest.TestCase):
    def test_send_maps_fields_to_ubus_and_never_leaks_body(self) -> None:
        secret = 'secret-body-中文-123'
        result, calls = self.call(
            'send',
            {
                'number': '+8613800000000',
                'text': secret,
                'card': '1',
            },
            ubus={
                'mu300dash.sms_send': {
                    'ok': 1,
                    'started': 1,
                    'job': 1,
                    'limit': 110,
                }
            },
        )
        self.assertEqual(
            result, {'ok': True, 'card': 1, 'sim': 'SIM2'}
        )
        self.assertEqual(len(calls['ubus']), 1)
        ubus_call = calls['ubus'][0]
        self.assertEqual(
            (ubus_call['object'], ubus_call['method']),
            ('mu300dash', 'sms_send'),
        )
        self.assertEqual(
            ubus_call['args'],
            {
                'num': '+8613800000000',
                'text': secret,
                'card': '1',
                'slot': '1',
            },
        )
        self.assert_no_shell_logs_or_body_leak(calls, secret, result)
        self.assertEqual(calls['connect'], [[None, 2]])

    def test_send_normalizes_ok_and_preserves_safe_standard_fields(self) -> None:
        secret = 'backend-secret-that-must-not-leak'
        cases = [
            (
                {
                    'ok': 1,
                    'id': 42,
                    'sim': 'SIM2',
                    'card': 1,
                    'parts': 2,
                    'error': secret,
                },
                '1',
                {'ok': True, 'id': 42, 'sim': 'SIM2', 'card': 1, 'parts': 2},
            ),
            (
                {
                    'ok': True,
                    'id': 'job-7',
                    'sim': 'SIM1',
                    'card': 0,
                    'parts': 0,
                },
                '0',
                {'ok': True, 'id': 'job-7', 'sim': 'SIM1', 'card': 0, 'parts': 0},
            ),
            (
                {
                    'ok': True,
                    'id': 'bad secret id',
                    'sim': 'SIM9',
                    'card': 3,
                    'parts': -1,
                },
                '0',
                {'ok': True, 'card': 0, 'sim': 'SIM1'},
            ),
        ]
        for reply, card, expected in cases:
            with self.subTest(reply=reply):
                result, calls = self.call(
                    'send',
                    {'number': '10086', 'text': 'hello', 'card': card},
                    ubus={'mu300dash.sms_send': reply},
                )
                self.assertEqual(result, expected)
                self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))
                self.assert_no_shell_logs_or_body_leak(calls, secret, result)

    def test_send_failure_never_reflects_backend_error_or_body(self) -> None:
        secret = 'private-body-should-never-return'
        cases = [
            (
                {'ok': 0, 'error': secret},
                {'ok': False, 'error': 'send failed'},
            ),
            (
                {'ok': 0, 'busy': 1, 'error': secret},
                {'ok': False, 'error': 'busy'},
            ),
            (
                {'ok': False, 'busy': True, 'error': secret},
                {'ok': False, 'error': 'busy'},
            ),
        ]
        for reply, expected in cases:
            with self.subTest(reply=reply):
                result, calls = self.call(
                    'send',
                    {'number': '10086', 'text': secret, 'card': '0'},
                    ubus={'mu300dash.sms_send': reply},
                )
                self.assertEqual(result, expected)
                self.assert_no_shell_logs_or_body_leak(calls, secret, result)

    def test_send_ubus_unavailable_or_null_returns_static_error(self) -> None:
        secret = 'hidden-body'
        for scenario in (
            {'busAvailable': False},
            {'ubusThrows': ['mu300dash.sms_send']},
            {'ubus': {}},
        ):
            with self.subTest(scenario=scenario):
                result, calls = self.call(
                    'send',
                    {'number': '10086', 'text': secret, 'card': '0'},
                    **scenario,
                )
                self.assertEqual(
                    result, {'ok': False, 'error': 'send unavailable'}
                )
                self.assertNotIn(secret, json.dumps(result, ensure_ascii=False))
                self.assertEqual(calls['uloopProcess'], [])
                self.assertEqual(calls['system'], [])

    def test_send_empty_card_resolves_current_sim_like_upstream(self) -> None:
        result, calls = self.call(
            'send',
            {'number': '10086', 'text': 'hi'},
            ubus={
                'mu300dash.data_sim_get': {
                    'ok': 1,
                    'actual_sim': 1,
                    'saved_sim': 0,
                },
                'mu300dash.sms_send': {'ok': 1},
            },
        )
        self.assertEqual(result['card'], 1)
        self.assertEqual(result['sim'], 'SIM2')
        self.assertEqual(
            [call['method'] for call in calls['ubus']],
            ['data_sim_get', 'sms_send'],
        )
        self.assertEqual(
            calls['ubus'][1]['args'],
            {'num': '10086', 'text': 'hi', 'card': '1', 'slot': '1'},
        )

        result2, calls2 = self.call(
            'send',
            {'number': '10086', 'text': 'hi', 'card': ''},
            ubus={
                'mu300dash.data_sim_get': {
                    'ok': 1,
                    'actual_sim': None,
                    'saved_sim': 1,
                },
                'mu300dash.sms_send': {'ok': True},
            },
        )
        self.assertEqual(result2['card'], 1)
        self.assertEqual(calls2['ubus'][1]['args']['slot'], '1')

        result3, calls3 = self.call(
            'send',
            {'number': '10086', 'text': 'hi', 'card': ''},
            ubus={'mu300dash.sms_send': {'ok': 1}},
        )
        self.assertEqual(result3['card'], 0)
        self.assertEqual(calls3['ubus'][0]['method'], 'data_sim_get')
        self.assertEqual(calls3['ubus'][1]['args']['slot'], '0')

    def test_send_validation_branches_reject_before_ubus(self) -> None:
        invalid_cases = [
            ({'number': '10086', 'text': '', 'card': '0'}, 'no text'),
            ({'number': '10086', 'card': '0'}, 'no text'),
            ({'number': '', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': 'abc', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '+', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '++123', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '1' * 21, 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '123 456', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '-123', 'text': 'hi', 'card': '0'}, 'bad number'),
            ({'number': '10086', 'text': 'x' * 481, 'card': '0'}, 'text too long'),
            ({'number': '10086', 'text': '汉' * 481, 'card': '0'}, 'text too long'),
            ({'number': '10086', 'text': 'hi', 'card': '2'}, 'bad card'),
            ({'number': '10086', 'text': 'hi', 'card': '01'}, 'bad card'),
            ({'number': '10086', 'text': 'hi', 'card': '-1'}, 'bad card'),
            ({'number': '10086', 'text': 'hi', 'card': 'true'}, 'bad card'),
            ({'number': '10086', 'text': 'hi', 'card': 1}, 'bad card'),
            ({'number': '10086', 'text': 'hi', 'card': None}, 'bad card'),
            ({'number': 10086, 'text': 'hi', 'card': '0'}, 'bad request'),
            ({'number': '10086', 'text': 123, 'card': '0'}, 'bad request'),
            (
                {'number': '10086', 'text': 'hi', 'card': '0', 'extra': 1},
                'bad request',
            ),
            ([], 'bad request'),
            ('10086', 'bad request'),
        ]
        for args, expected_error in invalid_cases:
            with self.subTest(args=args):
                result, calls = self.call('send', args)
                self.assertFalse(result['ok'])
                self.assertEqual(result['error'], expected_error)
                self.assertEqual(calls['ubus'], [])
                self.assertEqual(calls['uloopProcess'], [])

    def test_send_accepts_480_characters_and_20_digit_number(self) -> None:
        for text in ('a' * 480, '汉' * 480):
            with self.subTest(text_kind='ascii' if len(text) == 480 else 'unicode'):
                result, calls = self.call(
                    'send',
                    {
                        'number': '+' + '1' * 19,
                        'text': text,
                        'card': '0',
                    },
                    ubus={'mu300dash.sms_send': {'ok': 1}},
                )
                self.assertTrue(result['ok'])
                self.assertEqual(calls['ubus'][0]['args']['text'], text)
        result, _calls = self.call(
            'send',
            {'number': '1' * 20, 'text': '   ', 'card': '1'},
            ubus={'mu300dash.sms_send': {'ok': 1}},
        )
        self.assertTrue(result['ok'])


class TestDelete(HarnessMixin, unittest.TestCase):
    def test_delete_decodes_composite_id_and_uses_local_only_args(self) -> None:
        cases = [
            (2, '1', '0'),
            (3, '1', '1'),
            (247, '123', '1'),
            (2000000, '1000000', '0'),
            (2147483647, '1073741823', '1'),
        ]
        for composite, raw, card in cases:
            with self.subTest(composite=composite):
                result, calls = self.call(
                    'delete',
                    {'id': composite},
                    ubus={'mu300dash.sms_delete': {'ok': 1}},
                )
                self.assertEqual(result, {'ok': True})
                self.assertEqual(len(calls['ubus']), 1)
                call = calls['ubus'][0]
                self.assertEqual(
                    (call['object'], call['method']),
                    ('mu300dash', 'sms_delete'),
                )
                self.assertEqual(
                    call['args'],
                    {'id': raw, 'sim': '0', 'slot': card},
                )
                self.assertNotIn('card', call['args'])

    def test_delete_normalizes_true_and_backend_failures(self) -> None:
        result, _calls = self.call(
            'delete',
            {'id': 5},
            ubus={'mu300dash.sms_delete': {'ok': True}},
        )
        self.assertEqual(result, {'ok': True})
        for reply, expected in (
            ({'ok': 0, 'error': 'no message 1'}, 'not found'),
            ({'ok': 0, 'error': 'bad id'}, 'bad id'),
            ({'ok': 0, 'error': 'secret detail'}, 'delete failed'),
            ({'ok': False, 'error': 'secret detail'}, 'delete failed'),
        ):
            with self.subTest(reply=reply):
                result, _calls = self.call(
                    'delete',
                    {'id': 2},
                    ubus={'mu300dash.sms_delete': reply},
                )
                self.assertEqual(result['ok'], False)
                self.assertEqual(result['error'], expected)
                self.assertNotIn('secret', json.dumps(result))
        for scenario in (
            {'busAvailable': False},
            {'ubusThrows': ['mu300dash.sms_delete']},
            {'ubus': {}},
        ):
            with self.subTest(scenario=scenario):
                result, calls = self.call(
                    'delete', {'id': 2}, **scenario
                )
                self.assertEqual(
                    result, {'ok': False, 'error': 'delete unavailable'}
                )
                self.assertEqual(calls['uloopProcess'], [])

    def test_delete_rejects_invalid_types_bounds_and_unknown_fields(self) -> None:
        invalid = [
            ({}, 'bad request'),
            ({'id': 2, 'extra': 1}, 'bad request'),
            ([], 'bad request'),
            ({'id': 0}, 'bad id'),
            ({'id': 1}, 'bad id'),
            ({'id': -1}, 'bad id'),
            ({'id': 2147483648}, 'bad id'),
            ({'id': '2'}, 'bad id'),
            ({'id': None}, 'bad id'),
            ({'id': True}, 'bad id'),
        ]
        for args, expected in invalid:
            with self.subTest(args=args):
                result, calls = self.call('delete', args)
                self.assertFalse(result['ok'])
                self.assertEqual(result['error'], expected)
                self.assertEqual(calls['ubus'], [])


class TestForwardTest(HarnessMixin, unittest.TestCase):
    def test_forward_test_routes_shared_and_per_sim_profiles(self) -> None:
        shared, calls = self.call(
            'forward_test',
            {'card': 0},
            ubus={
                'mu300dash.forward_status': {
                    'mode': 'shared',
                    'profile': 'shared',
                    'status': {'history': []},
                },
                'mu300dash.forward_test': {'ok': 1, 'started': 1},
            },
        )
        self.assertEqual(shared, {'ok': True, 'started': True})
        self.assertEqual(
            [(c['method'], c['args']) for c in calls['ubus']],
            [
                ('forward_status', {'profile': 'shared'}),
                ('forward_test', {'profile': 'shared'}),
            ],
        )

        for card, profile in ((0, 'sim0'), (1, 'sim1')):
            with self.subTest(card=card):
                result, calls = self.call(
                    'forward_test',
                    {'card': card},
                    ubus={
                        'mu300dash.forward_status': {
                            'mode': 'per_sim',
                            'profile': 'shared',
                            'status': {'history': []},
                        },
                        'mu300dash.forward_test': {
                            'ok': True,
                            'started': True,
                        },
                    },
                )
                self.assertEqual(result, {'ok': True, 'started': True})
                self.assertEqual(
                    [(c['method'], c['args']) for c in calls['ubus']],
                    [
                        ('forward_status', {'profile': 'shared'}),
                        ('forward_test', {'profile': profile}),
                    ],
                )

        partial, _calls = self.call(
            'forward_test',
            {'card': 1},
            ubus={
                'mu300dash.forward_status': {'mode': 'shared'},
                'mu300dash.forward_test': {'ok': 1, 'started': 0},
            },
        )
        self.assertEqual(partial, {'ok': True, 'started': False})

    def test_forward_test_preserves_only_whitelisted_backend_errors(self) -> None:
        for error in (
            'disabled',
            'forward_busy',
            'forward_test_wait',
            'invalid_config',
        ):
            with self.subTest(error=error):
                result, _calls = self.call(
                    'forward_test',
                    {'card': 0},
                    ubus={
                        'mu300dash.forward_status': {'mode': 'shared'},
                        'mu300dash.forward_test': {'ok': 0, 'error': error},
                    },
                )
                self.assertEqual(result, {'ok': False, 'error': error})
        secret = 'https://secret.invalid/token body'
        result, _calls = self.call(
            'forward_test',
            {'card': 0},
            ubus={
                'mu300dash.forward_status': {'mode': 'shared'},
                'mu300dash.forward_test': {'ok': False, 'error': secret},
            },
        )
        self.assertEqual(
            result, {'ok': False, 'error': 'forward_failed'}
        )
        self.assertNotIn('secret', json.dumps(result))

    def test_forward_test_unavailable_and_validation(self) -> None:
        for scenario in (
            {'busAvailable': False},
            {'connectThrows': True},
            {'ubusThrows': ['mu300dash.forward_test']},
        ):
            with self.subTest(scenario=scenario):
                result, _calls = self.call(
                    'forward_test',
                    {'card': 0},
                    ubus={
                        'mu300dash.forward_status': {'mode': 'shared'}
                    },
                    **scenario,
                )
                self.assertEqual(
                    result, {'ok': False, 'error': 'forward_unavailable'}
                )
        for args, expected in (
            ({}, 'bad request'),
            ({'card': '0'}, 'bad card'),
            ({'card': 2}, 'bad card'),
            ({'card': -1}, 'bad card'),
            ({'card': True}, 'bad card'),
            ({'card': 0, 'extra': True}, 'bad request'),
            ([], 'bad request'),
        ):
            with self.subTest(args=args):
                result, calls = self.call('forward_test', args)
                self.assertFalse(result['ok'])
                self.assertEqual(result['error'], expected)
                self.assertEqual(calls['ubus'], [])


class TestForwardLog(HarnessMixin, unittest.TestCase):
    WHITELIST = {'time', 'card', 'sim', 'test', 'ok', 'code', 'error'}

    def test_forward_log_shared_filters_sensitive_fields_and_validates(self) -> None:
        history = [
            {
                'time': 1700000005,
                'kind': 'sms',
                'method': 'webhook',
                'result': 'sent',
                'slot': 0,
                'http_code': 200,
                'from': '+8613800000000',
                'text': 'secret-body',
                'url': 'https://secret.example/hook',
                'config': {'password': 'secret-password'},
            },
            {
                'time': 1700000004,
                'kind': 'test',
                'method': 'smtp',
                'result': 'delivery_failed',
                'slot': 1,
                'http_code': 0,
                'from': '10086',
                'text': 'secret-body',
            },
            {
                'time': 1700000003,
                'kind': 'call',
                'method': 'webhook',
                'result': 'disabled',
            },
            {
                'time': 1700000002,
                'kind': 'sms',
                'method': 'webhook',
                'result': 'unknown_secret_result',
                'slot': 0,
                'http_code': 200,
            },
            {
                'time': 1700000001,
                'kind': 'secret_kind',
                'method': 'webhook',
                'result': 'sent',
                'slot': 0,
            },
            {
                'time': '1700000000',
                'kind': 'sms',
                'method': 'webhook',
                'result': 'sent',
            },
            {
                'time': -1,
                'kind': 'sms',
                'method': 'webhook',
                'result': 'sent',
            },
            'not-an-object',
            {
                'time': 1699999999,
                'kind': 'sms',
                'method': 'webhook',
                'result': 'sent',
                'slot': 2,
                'http_code': 999,
            },
        ]
        result, calls = self.call(
            'forward_log',
            {},
            ubus={
                'mu300dash.forward_status': {
                    'mode': 'shared',
                    'profile': 'shared',
                    'status': {'history': history},
                }
            },
        )
        self.assertEqual(set(result), {'log'})
        entries = result['log']
        self.assertEqual(
            [e['time'] for e in entries],
            [1700000005, 1700000004, 1700000003, 1699999999],
        )
        for entry in entries:
            self.assertEqual(set(entry), self.WHITELIST)
        self.assertEqual(
            entries[0],
            {
                'time': 1700000005,
                'card': 0,
                'sim': 'SIM1',
                'test': False,
                'ok': True,
                'code': 200,
                'error': None,
            },
        )
        self.assertEqual(
            entries[1],
            {
                'time': 1700000004,
                'card': 1,
                'sim': 'SIM2',
                'test': True,
                'ok': False,
                'code': 0,
                'error': 'delivery_failed',
            },
        )
        self.assertEqual(
            entries[2],
            {
                'time': 1700000003,
                'card': None,
                'sim': None,
                'test': False,
                'ok': False,
                'code': 0,
                'error': 'disabled',
            },
        )
        self.assertEqual(
            entries[3],
            {
                'time': 1699999999,
                'card': None,
                'sim': None,
                'test': False,
                'ok': True,
                'code': 0,
                'error': None,
            },
        )
        serialized = json.dumps(result, ensure_ascii=False)
        for forbidden in (
            'secret',
            'webhook',
            'smtp',
            'password',
            'url',
            'method',
            'kind',
            'result',
            'http_code',
        ):
            self.assertNotIn(forbidden, serialized)
        self.assertEqual(
            [(c['method'], c['args']) for c in calls['ubus']],
            [('forward_status', {'profile': 'shared'})],
        )

    def test_forward_log_per_sim_merges_profiles_and_ignores_probe_history(self) -> None:
        probe = {
            'mode': 'per_sim',
            'profile': 'shared',
            'status': {
                'history': [
                    {
                        'time': 999,
                        'kind': 'test',
                        'method': 'webhook',
                        'result': 'sent',
                        'slot': 0,
                        'http_code': 200,
                    }
                ]
            },
        }
        sim0 = {
            'mode': 'per_sim',
            'profile': 'sim0',
            'status': {
                'history': [
                    {
                        'time': 1700000001,
                        'kind': 'sms',
                        'method': 'webhook',
                        'result': 'sent',
                        'slot': 0,
                        'http_code': 200,
                    },
                    {
                        'time': 1700000003,
                        'kind': 'test',
                        'method': 'webhook',
                        'result': 'service_rejected',
                        'slot': 0,
                        'http_code': 500,
                    },
                ]
            },
        }
        sim1 = {
            'mode': 'per_sim',
            'profile': 'sim1',
            'status': {
                'history': [
                    {
                        'time': 1700000002,
                        'kind': 'sms',
                        'method': 'webhook',
                        'result': 'sent',
                        'slot': 1,
                        'http_code': 204,
                    },
                    {
                        'time': 1700000004,
                        'kind': 'test',
                        'method': 'webhook',
                        'result': 'sent',
                    },
                ]
            },
        }
        result, calls = self.call(
            'forward_log',
            {},
            ubusQueue={
                'mu300dash.forward_status': [probe, sim0, sim1],
            },
        )
        entries = result['log']
        self.assertEqual(
            [entry['time'] for entry in entries],
            [1700000004, 1700000003, 1700000002, 1700000001],
        )
        self.assertEqual(
            [entry['card'] for entry in entries],
            [1, 0, 1, 0],
        )
        self.assertEqual(
            [entry['sim'] for entry in entries],
            ['SIM2', 'SIM1', 'SIM2', 'SIM1'],
        )
        self.assertEqual(entries[0]['error'], None)
        self.assertEqual(entries[1]['error'], 'service_rejected')
        self.assertEqual(entries[1]['code'], 500)
        self.assertEqual(
            [(c['method'], c['args']) for c in calls['ubus']],
            [
                ('forward_status', {'profile': 'shared'}),
                ('forward_status', {'profile': 'sim0'}),
                ('forward_status', {'profile': 'sim1'}),
            ],
        )
        for entry in entries:
            self.assertEqual(set(entry), self.WHITELIST)
            self.assertNotIn('_seq', entry)

    def test_forward_log_unavailable_or_error_returns_safe_empty_skeleton(self) -> None:
        for scenario in (
            {'busAvailable': False},
            {'connectThrows': True},
            {'ubusThrows': ['mu300dash.forward_status']},
            {
                'ubus': {
                    'mu300dash.forward_status': {
                        'ok': 0,
                        'error': 'secret error',
                    }
                }
            },
            {
                'ubus': {
                    'mu300dash.forward_status': {
                        'mode': 'shared',
                        'status': {},
                    }
                }
            },
        ):
            with self.subTest(scenario=scenario):
                result, _calls = self.call(
                    'forward_log', {}, **scenario
                )
                self.assertEqual(result, {'log': []})
                self.assertNotIn('secret', json.dumps(result))

    def test_forward_log_rejects_unknown_arguments(self) -> None:
        for args in ({'profile': 'sim0'}, [], 'x'):
            with self.subTest(args=args):
                result, calls = self.call('forward_log', args)
                self.assertEqual(
                    result, {'ok': False, 'error': 'bad request'}
                )
                self.assertEqual(calls['ubus'], [])


class TestStage(unittest.TestCase):
    def make_root(self, *, profile: str = 'nx302j', upstream: bool = True) -> Path:
        root = Path(tempfile.mkdtemp(prefix='nx302j-sms-stage-'))
        self.addCleanup(shutil.rmtree, root, True)
        (root / 'etc/e5').mkdir(parents=True)
        (root / 'etc/e5/device-profile').write_text(profile + '\n', encoding='utf-8')
        rpc_target = root / stage.RPC_PATH
        acl_target = root / stage.ACL_PATH
        rpc_target.parent.mkdir(parents=True)
        acl_target.parent.mkdir(parents=True)
        if upstream:
            rpc_target.write_bytes(
                UPSTREAM_RPC.read_bytes().replace(b'\r\n', b'\n')
            )
            acl_target.write_bytes(
                UPSTREAM_ACL.read_bytes().replace(b'\r\n', b'\n')
            )
        for relative, data in (
            ('usr/libexec/e5-sms', b'#!/bin/sh\necho untouched-helper\n'),
            ('usr/libexec/rpcd/e5-sms', b'#!/bin/sh\necho untouched-rpc\n'),
            ('usr/libexec/e5-sms-receive', b'#!/bin/sh\necho untouched-receive\n'),
            ('etc/config/e5-notify', b"config forward 'forward'\n"),
            ('etc/config/mu300', b"config main 'main'\n"),
        ):
            path = root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return root

    @staticmethod
    def snapshot(root: Path) -> dict[str, bytes]:
        return {
            str(path.relative_to(root)).replace('\\', '/'): path.read_bytes()
            for path in sorted(root.rglob('*'))
            if path.is_file()
        }

    def test_stage_replaces_only_two_files_and_is_idempotent(self) -> None:
        root = self.make_root()
        before = self.snapshot(root)
        precheck = stage.check(root)
        self.assertFalse(precheck['ok'])
        self.assertEqual(
            precheck['issues'],
            ['pending:' + stage.RPC_PATH],
        )
        self.assertEqual(self.snapshot(root), before)

        report = stage.stage(root)
        self.assertTrue(report['ok'])
        self.assertEqual(report['mode'], 'stage')
        self.assertEqual(report['files'], [stage.RPC_PATH, stage.ACL_PATH])
        self.assertEqual(set(report['changed']), {stage.RPC_PATH})
        after = self.snapshot(root)
        self.assertEqual(
            set(after) - set(before),
            set(),
        )
        changed_paths = {name for name in after if after[name] != before[name]}
        self.assertEqual(changed_paths, {stage.RPC_PATH})
        self.assertEqual(
            (root / stage.RPC_PATH).read_bytes(),
            stage._safe_rpc_bytes(),
        )
        self.assertEqual(
            (root / stage.ACL_PATH).read_bytes(),
            stage._safe_acl_bytes(),
        )
        if os.name != 'nt':
            self.assertEqual(stat.S_IMODE((root / stage.RPC_PATH).stat().st_mode), 0o644)
            self.assertEqual(stat.S_IMODE((root / stage.ACL_PATH).stat().st_mode), 0o644)

        second = stage.stage(root)
        self.assertEqual(second['changed'], [])
        self.assertEqual(self.snapshot(root), after)
        final_check = stage.check(root)
        self.assertEqual(
            final_check,
            {
                'ok': True,
                'mode': 'check',
                'root': str(root.resolve()),
                'files': [stage.RPC_PATH, stage.ACL_PATH],
                'issues': [],
            },
        )

    def test_stage_accepts_deployed_and_normalizes_crlf_upstream(self) -> None:
        root = self.make_root()
        rpc_path = root / stage.RPC_PATH
        acl_path = root / stage.ACL_PATH
        rpc_path.write_bytes(
            UPSTREAM_RPC.read_bytes().replace(b'\r\n', b'\n').replace(
                b'\n', b'\r\n'
            )
        )
        acl_path.write_bytes(
            UPSTREAM_ACL.read_bytes().replace(b'\r\n', b'\n').replace(
                b'\n', b'\r\n'
            )
        )
        pending = stage.check(root)
        self.assertEqual(
            pending['issues'],
            ['pending:' + stage.RPC_PATH, 'mismatch:' + stage.ACL_PATH],
        )
        report = stage.stage(root)
        self.assertEqual(set(report['changed']), {stage.RPC_PATH, stage.ACL_PATH})
        self.assertNotIn(b'\r\n', rpc_path.read_bytes())
        self.assertNotIn(b'\r\n', acl_path.read_bytes())
        self.assertEqual(stage.stage(root)['changed'], [])
        self.assertTrue(stage.check(root)['ok'])

    def test_stage_refuses_unknown_existing_files_without_writing(self) -> None:
        for relative in (stage.RPC_PATH, stage.ACL_PATH):
            with self.subTest(relative=relative):
                root = self.make_root()
                target = root / relative
                target.write_text('unknown same-name file\n', encoding='utf-8')
                before = self.snapshot(root)
                with self.assertRaises(ValueError):
                    stage.stage(root)
                self.assertEqual(self.snapshot(root), before)
                result = stage.check(root)
                self.assertFalse(result['ok'])
                self.assertIn('unrecognized:' + relative, result['issues'])
                if relative == stage.ACL_PATH:
                    self.assertIn('pending:' + stage.RPC_PATH, result['issues'])
                else:
                    self.assertEqual(
                        result['issues'], ['unrecognized:' + stage.RPC_PATH]
                    )

    def test_stage_refuses_missing_inputs(self) -> None:
        root = self.make_root(upstream=False)
        before = self.snapshot(root)
        with self.assertRaises(ValueError):
            stage.stage(root)
        self.assertEqual(self.snapshot(root), before)
        result = stage.check(root)
        self.assertFalse(result['ok'])
        self.assertEqual(
            result['issues'],
            ['missing:' + stage.RPC_PATH, 'missing:' + stage.ACL_PATH],
        )

    def test_stage_rejects_wrong_profile_host_root_and_bad_paths(self) -> None:
        for profile in ('other', '', 'nx302j extra'):
            with self.subTest(profile=profile):
                root = self.make_root(profile=profile)
                with self.assertRaises(ValueError):
                    stage.stage(root)
        with self.assertRaises(ValueError):
            stage.stage(Path('/'))
        with self.assertRaises(ValueError):
            stage._relative('../escape')
        with self.assertRaises(ValueError):
            stage._relative('/absolute/path')
        root = self.make_root()
        with self.assertRaises(ValueError):
            stage._check_components(root, '../escape', output=True)

    def test_stage_rejects_nonregular_target_and_symlinks(self) -> None:
        root = self.make_root()
        target = root / stage.RPC_PATH
        target.unlink()
        target.mkdir()
        with self.assertRaises(ValueError):
            stage.stage(root)

        symlink_root = self.make_root()
        outside = Path(tempfile.mkdtemp(prefix='nx302j-sms-outside-'))
        self.addCleanup(shutil.rmtree, outside, True)
        outside_file = outside / 'outside.uc'
        outside_file.write_text('outside must remain\n', encoding='utf-8')
        target = symlink_root / stage.RPC_PATH
        target.unlink()
        try:
            os.symlink(outside_file, target)
        except (OSError, NotImplementedError):
            # Windows without Developer Mode may disallow symlink creation.
            return
        with self.assertRaises(ValueError):
            stage.stage(symlink_root)
        self.assertEqual(outside_file.read_text(encoding='utf-8'), 'outside must remain\n')

        parent_root = self.make_root()
        parent_root_ucode = parent_root / 'usr/share/rpcd/ucode'
        shutil.rmtree(parent_root_ucode)
        outside_dir = outside / 'ucode'
        outside_dir.mkdir()
        (outside_dir / 'e5-sms.uc').write_bytes(
            UPSTREAM_RPC.read_bytes().replace(b'\r\n', b'\n')
        )
        os.symlink(outside_dir, parent_root_ucode)
        with self.assertRaises(ValueError):
            stage.stage(parent_root)

    def test_stage_validates_its_own_templates(self) -> None:
        temp = Path(tempfile.mkdtemp(prefix='nx302j-sms-template-'))
        self.addCleanup(shutil.rmtree, temp, True)
        shutil.copy2(RPC_SOURCE, temp / 'e5-sms.uc')
        shutil.copy2(ACL_SOURCE, temp / 'acl.json')
        with mock.patch.object(stage, 'HERE', temp):
            self.assertTrue(stage._safe_rpc_bytes().startswith(b'// NX302J'))
            stage._safe_acl_bytes()
            (temp / 'e5-sms.uc').write_text(
                RPC_TEXT.replace('NX302J_E5_SMS_COMPAT_V1', 'WRONG_MARKER'),
                encoding='utf-8',
            )
            with self.assertRaises(ValueError):
                stage._safe_rpc_bytes()
            (temp / 'e5-sms.uc').write_text(RPC_TEXT + '\nsystem("x");\n', encoding='utf-8')
            with self.assertRaises(ValueError):
                stage._safe_rpc_bytes()
            acl = json.loads(ACL_SOURCE.read_text(encoding='utf-8'))
            acl['luci-app-e5-sms']['read']['ubus']['e5-sms'].append('send')
            (temp / 'acl.json').write_text(json.dumps(acl), encoding='utf-8')
            with self.assertRaises(ValueError):
                stage._safe_acl_bytes()

    def test_stage_cli_emits_json_reports(self) -> None:
        root = self.make_root()
        command = [
            sys.executable,
            '-B',
            '-X',
            'utf8',
            str(STAGE_SCRIPT),
            '--root',
            str(root),
        ]
        before = subprocess.run(
            command + ['--check'],
            cwd=str(REPO),
            text=True,
            encoding='utf-8',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(before.returncode, 2, before.stderr)
        report = json.loads(before.stdout)
        self.assertFalse(report['ok'])
        self.assertEqual(report['mode'], 'check')
        self.assertEqual(report['issues'], [
            'pending:' + stage.RPC_PATH,
        ])
        staged = subprocess.run(
            command,
            cwd=str(REPO),
            text=True,
            encoding='utf-8',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(staged.returncode, 0, staged.stderr)
        stage_report = json.loads(staged.stdout)
        self.assertTrue(stage_report['ok'])
        self.assertEqual(stage_report['mode'], 'stage')
        after = subprocess.run(
            command + ['--check'],
            cwd=str(REPO),
            text=True,
            encoding='utf-8',
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            check=False,
        )
        self.assertEqual(after.returncode, 0, after.stderr)
        self.assertTrue(json.loads(after.stdout)['ok'])


if __name__ == '__main__':
    unittest.main()
