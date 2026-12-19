"""Offline NX302J runtime-state regressions; never contacts hardware."""

import copy
import json
from pathlib import Path
import runpy
import subprocess
import sys
import tempfile
import unittest


HERE = Path(__file__).resolve().parent
API = runpy.run_path(str(HERE / 'check-runtime.py'))


def sample():
    return copy.deepcopy(API['INPUT_EXAMPLE'])


class RuntimeAssessment(unittest.TestCase):
    def test_healthy_capture_is_usable_and_all_capabilities_are_separate(self):
        result = API['evaluate'](sample())
        for name in ('touch', 'bluetooth', 'display', 'ap_enumeration'):
            self.assertEqual(result[name]['state'], 'usable', name)
        self.assertEqual(result['usable']['state'], 'usable')
        self.assertTrue(result['usable']['value'])
        self.assertEqual(result['usable']['criteria'], ['display', 'touch'])
        self.assertEqual(result['usable']['blockers'], [])

    def test_known_nx302j_failures_do_not_hide_independent_results(self):
        capture = sample()
        capture['bluetooth']['adapter'].update(
            up=False, bd_address='00:00:00:00:00:00', rx_bytes=0, rx_events=0)
        capture['ap_enumeration']['scans'] = [
            {
                'interface': 'wlan0',
                'type': '__ap',
                'exit_code': 237,
                'error': 'command failed: No such device (-19)',
                'bss_count': 0,
                'ssid_count': 0,
            },
            {
                'interface': 'wlan1',
                'type': 'managed',
                'exit_code': 0,
                'error': '',
                'bss_count': 51,
                'ssid_count': 48,
            },
        ]
        result = API['evaluate'](capture)
        self.assertEqual(result['bluetooth']['state'], 'not_usable')
        self.assertIn('hci0 is DOWN', result['bluetooth']['reasons'])
        self.assertEqual(result['ap_enumeration']['state'], 'usable')
        self.assertEqual(len(result['ap_enumeration']['evidence'][
            'ignored_ap_interface_scans']), 1)
        self.assertEqual(result['usable']['state'], 'usable')
        self.assertTrue(result['usable']['value'])
        self.assertEqual(result['usable']['independent'], {
            'bluetooth': 'not_usable',
            'ap_enumeration': 'usable',
        })

    def test_display_and_touch_are_required_for_overall_usability(self):
        capture = sample()
        capture['display']['connectors'][0]['enabled'] = False
        result = API['evaluate'](capture)
        self.assertEqual(result['display']['state'], 'not_usable')
        self.assertEqual(result['usable']['state'], 'not_usable')
        self.assertFalse(result['usable']['value'])
        self.assertEqual(result['usable']['blockers'], ['display'])

        capture = sample()
        capture['touch']['spi']['bound'] = False
        result = API['evaluate'](capture)
        self.assertEqual(result['touch']['state'], 'not_usable')
        self.assertEqual(result['usable']['state'], 'not_usable')
        self.assertEqual(result['usable']['blockers'], ['touch'])

    def test_missing_sections_stay_unverified(self):
        capture = sample()
        del capture['touch']
        del capture['display']
        result = API['evaluate'](capture)
        self.assertEqual(result['touch']['state'], 'not_collected')
        self.assertEqual(result['display']['state'], 'not_collected')
        self.assertEqual(result['usable']['state'], 'unverified')
        self.assertIsNone(result['usable']['value'])

        capture = sample()
        del capture['bluetooth']
        del capture['ap_enumeration']
        result = API['evaluate'](capture)
        self.assertEqual(result['bluetooth']['state'], 'not_collected')
        self.assertEqual(result['ap_enumeration']['state'], 'not_collected')
        self.assertEqual(result['usable']['state'], 'usable')

    def test_touch_requires_binding_handler_abs_irq_and_handshake(self):
        cases = [
            (lambda c: c['touch']['inputs'][0].update(
                name='gpio-keys'), 'not_usable'),
            (lambda c: c['touch']['inputs'][0].update(
                abs=['ABS_X', 'ABS_Y']), 'not_usable'),
            (lambda c: c['touch']['inputs'][0].pop('handlers'),
             'unverified'),
            (lambda c: c['touch']['spi'].pop('bound'), 'unverified'),
            (lambda c: c['touch'].update(irq_count=0, irq_delta=0), 'not_usable'),
            (lambda c: c['touch'].pop('firmware'), 'unverified'),
        ]
        for mutate, expected in cases:
            with self.subTest(expected=expected):
                capture = sample()
                mutate(capture)
                self.assertEqual(
                    API['evaluate'](capture)['touch']['state'], expected)

    def test_bluetooth_requires_valid_address_rfkill_clear_and_rx(self):
        capture = sample()
        capture['bluetooth']['adapter']['name'] = 'hci1'
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'not_usable')

        capture = sample()
        capture['bluetooth']['adapter']['bd_address'] = '00:00:00:00:00:00'
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'not_usable')

        capture = sample()
        capture['bluetooth']['adapter']['rfkill']['soft'] = True
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'not_usable')

        capture = sample()
        del capture['bluetooth']['adapter']['rfkill']['hard']
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'unverified')

        capture = sample()
        capture['bluetooth']['adapter']['rx_bytes'] = 0
        capture['bluetooth']['adapter']['rx_events'] = 0
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'not_usable')

        capture = sample()
        del capture['bluetooth']['adapter']['rx_bytes']
        del capture['bluetooth']['adapter']['rx_events']
        self.assertEqual(
            API['evaluate'](capture)['bluetooth']['state'], 'unverified')

    def test_visual_confirmation(self):
        capture = sample()
        del capture['display']['visible']
        self.assertEqual(API['evaluate'](capture)['usable']['state'], 'unverified')
        capture['display']['visible'] = False
        result = API['evaluate'](capture)
        self.assertEqual(result['display']['state'], 'not_usable')
        self.assertFalse(result['usable']['value'])
        capture['display']['visible'] = 'true'
        with self.assertRaises(ValueError):
            API['evaluate'](capture)

    def test_display_requires_panel_mode_backlight_and_active_output(self):
        capture = sample()
        capture['display']['connectors'][0]['name'] = 'card0-HDMI-A-1'
        self.assertEqual(
            API['evaluate'](capture)['display']['state'], 'not_usable')

        capture = sample()
        capture['display']['connectors'][0]['modes'] = ['1080x2400']
        self.assertEqual(
            API['evaluate'](capture)['display']['state'], 'not_usable')

        capture = sample()
        capture['display']['backlight']['brightness'] = 0
        self.assertEqual(
            API['evaluate'](capture)['display']['state'], 'not_usable')

        capture = sample()
        capture['display'].pop('output')
        self.assertEqual(
            API['evaluate'](capture)['display']['state'], 'unverified')

        capture = sample()
        capture['display']['connectors'][0]['modes'] = ['1612x720']
        self.assertEqual(
            API['evaluate'](capture)['display']['state'], 'usable')

    def test_ap_enumeration_distinguishes_managed_ap_and_empty_results(self):
        capture = sample()
        capture['ap_enumeration']['scans'] = [{
            'interface': 'wlan0',
            'type': '__ap',
            'exit_code': 237,
            'error': 'No such device (-19)',
            'bss_count': 0,
            'ssid_count': 0,
        }]
        result = API['evaluate'](capture)
        self.assertEqual(result['ap_enumeration']['state'], 'unverified')
        self.assertEqual(len(result['ap_enumeration']['evidence'][
            'ignored_ap_interface_scans']), 1)

        capture = sample()
        capture['ap_enumeration']['scans'][0].update(
            bss_count=0, ssid_count=0)
        capture['ap_enumeration']['ap_active'] = True
        result = API['evaluate'](capture)
        self.assertEqual(result['ap_enumeration']['state'], 'empty')
        self.assertIn('zero BSS is ambiguous',
                      ' '.join(result['ap_enumeration']['reasons']))

        capture = sample()
        capture['ap_enumeration']['scans'][0].update(
            exit_code=237, error='No such device (-19)', bss_count=0)
        self.assertEqual(
            API['evaluate'](capture)['ap_enumeration']['state'], 'not_usable')


class CaptureValidation(unittest.TestCase):
    def test_invalid_identity_and_read_only_contract_are_rejected(self):
        capture = sample()
        capture['device']['profile'] = 'changxing60'
        with self.assertRaisesRegex(ValueError, 'device.profile'):
            API['evaluate'](capture)

        capture = sample()
        capture['device']['platform'] = 'other'
        with self.assertRaisesRegex(ValueError, 'device.platform'):
            API['evaluate'](capture)

        capture = sample()
        capture['capture']['read_only'] = False
        with self.assertRaisesRegex(ValueError, 'read_only'):
            API['evaluate'](capture)

    def test_unknown_fields_and_bad_types_are_rejected(self):
        capture = sample()
        capture['touch']['irq_count'] = True
        with self.assertRaisesRegex(ValueError, 'integer'):
            API['evaluate'](capture)

        capture = sample()
        capture['display']['connectors'][0]['mdoe'] = []
        with self.assertRaisesRegex(ValueError, 'unknown field'):
            API['evaluate'](capture)

        capture = sample()
        capture['ap_enumeration']['scans'][0]['bss_count'] = -1
        with self.assertRaisesRegex(ValueError, '>= 0'):
            API['evaluate'](capture)

    def test_evaluation_does_not_mutate_the_capture(self):
        capture = sample()
        before = copy.deepcopy(capture)
        API['evaluate'](capture)
        self.assertEqual(capture, before)


class CommandLine(unittest.TestCase):
    def run_cli(self, *arguments, stdin=None):
        return subprocess.run(
            [sys.executable, str(HERE / 'check-runtime.py'), *arguments],
            input=stdin, text=True, capture_output=True, check=False)

    def test_schema_option_documents_the_input_format(self):
        process = self.run_cli('--schema')
        self.assertEqual(process.returncode, 0, process.stderr)
        document = json.loads(process.stdout)
        self.assertEqual(document['schema'], API['INPUT_SCHEMA'])
        self.assertEqual(document['overall_usable_criteria'],
                         ['display', 'touch'])
        self.assertIn('display', document['example'])

    def test_cli_reads_json_file_and_uses_exit_status_for_usability(self):
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / 'capture.json'
            path.write_text(json.dumps(sample()), encoding='utf-8')
            process = self.run_cli(str(path))
            self.assertEqual(process.returncode, 0, process.stderr)
            self.assertEqual(json.loads(process.stdout)['usable']['state'],
                             'usable')

        invalid = json.dumps({'schema': 'wrong'})
        process = self.run_cli('-', stdin=invalid)
        self.assertEqual(process.returncode, 2)
        self.assertIn('invalid runtime capture', process.stderr)


if __name__ == '__main__':
    unittest.main()
