#!/usr/bin/env python3
"""Offline runtime assessment for NX302J from read-only device captures.

Input schema: ``nx302j-runtime-input-v1``
-----------------------------------------
The JSON document contains observations only.  This script never runs adb, ssh,
shell commands, network requests, or device probes.

Top-level fields:

  schema   required, exactly "nx302j-runtime-input-v1"
  device   required object with profile="nx302j".  platform, when present,
           must be "ums9620"; model, when present, must be "NX302J".
  capture  optional object.  read_only, when present, must be true.
           source, collected_at and tool are optional strings.
  touch    optional object:
             spi: {device, driver, bound}
             inputs: [{name, handlers, abs}, ...]
             irq_count: non-negative integer
             irq_delta: non-negative integer
             touch_events: non-negative integer
             firmware: {identify_ok, build_id}
  bluetooth optional object:
             adapter: {name, present, up, bd_address, rx_bytes, rx_events,
                       rfkill: {soft, hard}}
  display  optional object:
    visible: boolean from human observation of this run. False means blank.
    Missing or null leaves visibility unverified.
             cards: ["card0", ...]
             connectors: [{name, status, enabled, dpms, modes}, ...]
             backlight: {name, brightness, max_brightness, bl_power}
             output: {crtc_active, plane_attached, frame_count, frame_delta,
                      dispc_irq_count, dispc_irq_delta}
  ap_enumeration optional object:
             interfaces: [{name, type}, ...]
             ap_active: boolean
             scans: [{interface, type, exit_code, error, bss_count,
                      ssid_count}, ...]

Assessment rules:

  touch
    usable requires spi1.0 bound to nx302j_ovt_spi, an
    omnivision_tcm_touch input with an event handler and the five
    X/Y/MT position/tracking ABS capabilities, a positive IRQ count, and
    firmware identify evidence.
  bluetooth
    usable requires hci0 present and up, a non-zero valid BD address,
    rfkill clear, and positive HCI receive evidence.
  display
    usable requires visible=true, a DRM card and DSI connector connected and enabled at
    720x1612 or 1612x720, an on backlight, and active CRTC plus attached
    plane evidence.
  ap_enumeration
    Only a managed-interface scan can establish AP enumeration.  A successful
    scan with BSS results yields "usable"; a successful scan with zero BSS
    yields "empty"; failures yield "not_usable".  Scans made on an AP-mode
    interface are recorded and ignored because this device returns no scan
    results on that interface type.
  usable
    Interactive handheld usability requires display and touch usable.
    Bluetooth and AP enumeration remain independent verdicts.

Each section is optional.  Missing sections produce "not_collected" so an
incomplete capture cannot become a false positive.

Usage:
  python check-runtime.py capture.json
  python check-runtime.py - < capture.json
  python check-runtime.py --schema

Exit status: 0 when overall usable is true, 1 when false or unverified,
2 when the input document is invalid.
"""

import argparse
import json
import re
import sys
from pathlib import Path


INPUT_SCHEMA = 'nx302j-runtime-input-v1'
OUTPUT_SCHEMA = 'nx302j-runtime-status-v1'

TOUCH_INPUT_NAME = 'omnivision_tcm_touch'
TOUCH_SPI_DEVICE = 'spi1.0'
TOUCH_DRIVER = 'nx302j_ovt_spi'
TOUCH_ABS = {
    'ABS_X',
    'ABS_Y',
    'ABS_MT_POSITION_X',
    'ABS_MT_POSITION_Y',
    'ABS_MT_TRACKING_ID',
}
PANEL_RESOLUTIONS = {(720, 1612), (1612, 720)}
MAC_RE = re.compile(r'^[0-9a-fA-F]{2}(?::[0-9a-fA-F]{2}){5}$')
MODE_RE = re.compile(r'^\s*(\d+)\s*x\s*(\d+)(?:$|[@\s])')
ZERO_MAC = '00:00:00:00:00:00'


INPUT_EXAMPLE = {
    'schema': INPUT_SCHEMA,
    'capture': {
        'read_only': True,
        'source': 'device-readonly-capture',
        'collected_at': '2026-12-15T00:00:00+08:00',
        'tool': 'manual-json-capture',
    },
    'device': {
        'profile': 'nx302j',
        'platform': 'ums9620',
        'model': 'NX302J',
        'kernel': '7.2.8',
    },
    'touch': {
        'spi': {
            'device': TOUCH_SPI_DEVICE,
            'driver': TOUCH_DRIVER,
            'bound': True,
        },
        'inputs': [
            {
                'name': TOUCH_INPUT_NAME,
                'handlers': ['kbd', 'event1'],
                'abs': sorted(TOUCH_ABS),
            },
        ],
        'irq_count': 379,
        'irq_delta': 0,
        'touch_events': 0,
        'firmware': {
            'identify_ok': True,
            'build_id': '2100091131',
        },
    },
    'bluetooth': {
        'adapter': {
            'name': 'hci0',
            'present': True,
            'up': True,
            'bd_address': '02:00:00:00:00:01',
            'rx_bytes': 16,
            'rx_events': 1,
            'rfkill': {'soft': False, 'hard': False},
        },
    },
    'display': {'visible': True,
        'cards': ['card0'],
        'connectors': [
            {
                'name': 'card0-DSI-1',
                'status': 'connected',
                'enabled': True,
                'dpms': 'On',
                'modes': ['720x1612', '720x1612', '720x1612'],
            },
        ],
        'backlight': {
            'name': 'sprd_backlight',
            'brightness': 2048,
            'max_brightness': 4095,
            'bl_power': 0,
        },
        'output': {
            'crtc_active': True,
            'plane_attached': True,
            'frame_count': 5,
            'frame_delta': 4,
            'dispc_irq_count': 28251,
            'dispc_irq_delta': 120,
        },
    },
    'ap_enumeration': {
        'interfaces': [
            {'name': 'wlan0', 'type': 'ap'},
            {'name': 'wlan1', 'type': 'managed'},
        ],
        'ap_active': False,
        'scans': [
            {
                'interface': 'wlan1',
                'type': 'managed',
                'exit_code': 0,
                'error': '',
                'bss_count': 51,
                'ssid_count': 48,
            },
        ],
    },
}

FORMAT = {
    'schema': INPUT_SCHEMA,
    'output_schema': OUTPUT_SCHEMA,
    'required': ['schema', 'device.profile'],
    'optional_sections': ['capture', 'touch', 'bluetooth', 'display',
                          'ap_enumeration'],
    'states': ['usable', 'not_usable', 'unverified', 'empty',
               'not_collected'],
    'overall_usable_criteria': ['display', 'touch'],
    'independent_capabilities': ['bluetooth', 'ap_enumeration'],
    'example': INPUT_EXAMPLE,
}


def _object(value, where):
    if not isinstance(value, dict):
        raise ValueError(where + ' must be an object')
    return value


def _keys(value, allowed, where):
    unknown = sorted(set(value) - set(allowed))
    if unknown:
        raise ValueError(where + ' has unknown field(s): ' + ', '.join(unknown))


def _optional_string(value, where):
    if value is not None and not isinstance(value, str):
        raise ValueError(where + ' must be a string')


def _optional_bool(value, where):
    if value is not None and not isinstance(value, bool):
        raise ValueError(where + ' must be a boolean')


def _optional_int(value, where, *, minimum=None, negative=False):
    if value is None:
        return
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(where + ' must be an integer')
    if not negative and minimum is None:
        minimum = 0
    if minimum is not None and value < minimum:
        raise ValueError(where + ' must be >= ' + str(minimum))


def _optional_object(value, where):
    if value is not None:
        _object(value, where)


def _optional_list(value, where):
    if value is not None and not isinstance(value, list):
        raise ValueError(where + ' must be a list')


def validate_capture(document):
    """Validate the capture envelope and all present section field types."""
    _object(document, 'input')
    _keys(document, {
        'schema', 'device', 'capture', 'touch', 'bluetooth', 'display',
        'ap_enumeration',
    }, 'input')
    if document.get('schema') != INPUT_SCHEMA:
        raise ValueError('schema must be ' + INPUT_SCHEMA)

    device = _object(document.get('device'), 'device')
    _keys(device, {'profile', 'platform', 'model', 'kernel'}, 'device')
    if device.get('profile') != 'nx302j':
        raise ValueError('device.profile must be nx302j')
    if 'platform' in device and device['platform'] != 'ums9620':
        raise ValueError('device.platform must be ums9620')
    if 'model' in device and device['model'] != 'NX302J':
        raise ValueError('device.model must be NX302J')
    for key in ('platform', 'model', 'kernel'):
        if key in device:
            _optional_string(device[key], 'device.' + key)

    if 'capture' in document:
        capture = _object(document['capture'], 'capture')
        _keys(capture, {'read_only', 'source', 'collected_at', 'tool'},
              'capture')
        _optional_bool(capture.get('read_only'), 'capture.read_only')
        if capture.get('read_only') is False:
            raise ValueError('capture.read_only must be true')
        for key in ('source', 'collected_at', 'tool'):
            _optional_string(capture.get(key), 'capture.' + key)

    if 'touch' in document:
        touch = _object(document['touch'], 'touch')
        _keys(touch, {'spi', 'inputs', 'irq_count', 'irq_delta',
                      'touch_events', 'firmware'}, 'touch')
        if 'spi' in touch:
            spi = _object(touch['spi'], 'touch.spi')
            _keys(spi, {'device', 'driver', 'bound'}, 'touch.spi')
            for key in ('device', 'driver'):
                if key in spi:
                    _optional_string(spi[key], 'touch.spi.' + key)
            _optional_bool(spi.get('bound'), 'touch.spi.bound')
        if 'inputs' in touch:
            _optional_list(touch['inputs'], 'touch.inputs')
            for index, item in enumerate(touch['inputs'] or []):
                where = 'touch.inputs[' + str(index) + ']'
                item = _object(item, where)
                _keys(item, {'name', 'handlers', 'abs'}, where)
                if 'name' in item:
                    _optional_string(item['name'], where + '.name')
                for key in ('handlers', 'abs'):
                    if key in item:
                        _optional_list(item[key], where + '.' + key)
                        for entry in item[key] or []:
                            if not isinstance(entry, str):
                                raise ValueError(where + '.' + key +
                                                 ' entries must be strings')
        for key in ('irq_count', 'irq_delta', 'touch_events'):
            _optional_int(touch.get(key), 'touch.' + key)
        if 'firmware' in touch:
            firmware = _object(touch['firmware'], 'touch.firmware')
            _keys(firmware, {'identify_ok', 'build_id'}, 'touch.firmware')
            _optional_bool(firmware.get('identify_ok'),
                           'touch.firmware.identify_ok')
            _optional_string(firmware.get('build_id'),
                             'touch.firmware.build_id')

    if 'bluetooth' in document:
        bluetooth = _object(document['bluetooth'], 'bluetooth')
        _keys(bluetooth, {'adapter'}, 'bluetooth')
        if 'adapter' in bluetooth:
            adapter = _object(bluetooth['adapter'], 'bluetooth.adapter')
            _keys(adapter, {
                'name', 'present', 'up', 'bd_address', 'rx_bytes',
                'rx_events', 'rfkill',
            }, 'bluetooth.adapter')
            for key in ('name', 'bd_address'):
                if key in adapter:
                    _optional_string(adapter[key],
                                     'bluetooth.adapter.' + key)
            for key in ('present', 'up'):
                _optional_bool(adapter.get(key), 'bluetooth.adapter.' + key)
            for key in ('rx_bytes', 'rx_events'):
                _optional_int(adapter.get(key), 'bluetooth.adapter.' + key)
            if 'rfkill' in adapter:
                rfkill = _object(adapter['rfkill'],
                                 'bluetooth.adapter.rfkill')
                _keys(rfkill, {'soft', 'hard'},
                      'bluetooth.adapter.rfkill')
                for key in ('soft', 'hard'):
                    _optional_bool(rfkill.get(key),
                                   'bluetooth.adapter.rfkill.' + key)

    if 'display' in document:
        display = _object(document['display'], 'display')
        _optional_bool(display.get('visible'), 'display.visible')
        _keys(display, {'visible', 'cards', 'connectors', 'backlight', 'output'},
              'display')
        if 'cards' in display:
            _optional_list(display['cards'], 'display.cards')
            for card in display['cards'] or []:
                if not isinstance(card, str):
                    raise ValueError('display.cards entries must be strings')
        if 'connectors' in display:
            _optional_list(display['connectors'], 'display.connectors')
            for index, item in enumerate(display['connectors'] or []):
                where = 'display.connectors[' + str(index) + ']'
                item = _object(item, where)
                _keys(item, {'name', 'status', 'enabled', 'dpms', 'modes'},
                      where)
                for key in ('name', 'status', 'dpms'):
                    if key in item:
                        _optional_string(item[key], where + '.' + key)
                if 'enabled' in item and not isinstance(item['enabled'],
                                                        (bool, str)):
                    raise ValueError(where + '.enabled must be boolean or string')
                if 'modes' in item:
                    _optional_list(item['modes'], where + '.modes')
                    for mode in item['modes'] or []:
                        if not isinstance(mode, str):
                            raise ValueError(where + '.modes entries must be strings')
        if 'backlight' in display and display['backlight'] is not None:
            backlight = _object(display['backlight'], 'display.backlight')
            _keys(backlight, {
                'name', 'brightness', 'max_brightness', 'bl_power',
            }, 'display.backlight')
            for key in ('name',):
                if key in backlight:
                    _optional_string(backlight[key],
                                     'display.backlight.' + key)
            for key in ('brightness', 'max_brightness'):
                _optional_int(backlight.get(key),
                              'display.backlight.' + key)
            _optional_int(backlight.get('bl_power'),
                          'display.backlight.bl_power', negative=True)
        if 'output' in display:
            output = _object(display['output'], 'display.output')
            _keys(output, {
                'crtc_active', 'plane_attached', 'frame_count',
                'frame_delta', 'dispc_irq_count', 'dispc_irq_delta',
            }, 'display.output')
            for key in ('crtc_active', 'plane_attached'):
                _optional_bool(output.get(key), 'display.output.' + key)
            for key in ('frame_count', 'frame_delta', 'dispc_irq_count',
                        'dispc_irq_delta'):
                _optional_int(output.get(key), 'display.output.' + key)

    if 'ap_enumeration' in document:
        ap = _object(document['ap_enumeration'], 'ap_enumeration')
        _keys(ap, {'interfaces', 'ap_active', 'scans'}, 'ap_enumeration')
        _optional_bool(ap.get('ap_active'), 'ap_enumeration.ap_active')
        if 'interfaces' in ap:
            _optional_list(ap['interfaces'], 'ap_enumeration.interfaces')
            for index, item in enumerate(ap['interfaces'] or []):
                where = 'ap_enumeration.interfaces[' + str(index) + ']'
                item = _object(item, where)
                _keys(item, {'name', 'type'}, where)
                for key in ('name', 'type'):
                    if key in item:
                        _optional_string(item[key], where + '.' + key)
        if 'scans' in ap:
            _optional_list(ap['scans'], 'ap_enumeration.scans')
            for index, item in enumerate(ap['scans'] or []):
                where = 'ap_enumeration.scans[' + str(index) + ']'
                item = _object(item, where)
                _keys(item, {
                    'interface', 'type', 'exit_code', 'error',
                    'bss_count', 'ssid_count',
                }, where)
                for key in ('interface', 'type', 'error'):
                    if key in item:
                        _optional_string(item[key], where + '.' + key)
                _optional_int(item.get('exit_code'), where + '.exit_code',
                              negative=True)
                for key in ('bss_count', 'ssid_count'):
                    _optional_int(item.get(key), where + '.' + key)
    return document


def _result(state, checks, reasons, evidence):
    return {
        'state': state,
        'checks': checks,
        'reasons': reasons,
        'evidence': evidence,
    }


def _resolve(checks, usable_reason, evidence):
    if any(value is False for value in checks.values()):
        reasons = [_message(name) for name, value in checks.items()
                   if value is False]
        return _result('not_usable', checks, reasons, evidence)
    missing = [_message(name) for name, value in checks.items()
               if value is None]
    if missing:
        return _result('unverified', checks, missing, evidence)
    return _result('usable', checks, [usable_reason], evidence)


MESSAGES = {
    'visible': 'panel visibility requires positive visual confirmation',
    'driver_bound': 'spi1.0 is not bound to nx302j_ovt_spi',
    'input_present': 'omnivision_tcm_touch input device is absent',
    'event_handler': 'touch input has no event handler',
    'multitouch_abs': 'touch input lacks required X/Y/MT ABS capabilities',
    'touch_irq': 'touch IRQ count is zero',
    'firmware_identify': 'touch firmware identify evidence is missing',
    'present': 'hci0 is absent',
    'adapter_name': 'Bluetooth adapter is not hci0',
    'up': 'hci0 is DOWN',
    'address_valid': 'hci0 has an invalid or zero BD address',
    'rfkill_clear': 'hci0 is blocked by rfkill',
    'hci_rx': 'hci0 has no HCI receive evidence',
    'cards': 'no DRM card was captured',
    'connector': 'no matching DSI connector was captured',
    'connected': 'DRM connector is not connected',
    'enabled': 'DRM connector is disabled',
    'dpms_on': 'DRM connector DPMS is off',
    'panel_mode': 'DRM connector lacks a 720x1612/1612x720 mode',
    'backlight': 'backlight device is absent',
    'backlight_on': 'backlight is off',
    'backlight_max': 'backlight max_brightness is zero',
    'crtc_active': 'display CRTC is not active',
    'plane_attached': 'display plane is not attached',
}


def _message(name):
    return MESSAGES.get(name, name.replace('_', ' ') + ' is missing')


def _bool_or_none(value):
    return value if isinstance(value, bool) else None


def _assess_touch(document):
    if 'touch' not in document:
        return _result('not_collected', {}, ['touch capture was not provided'],
                       {})
    touch = document['touch']
    spi = touch.get('spi')
    inputs = touch.get('inputs')
    firmware = touch.get('firmware') or {}

    driver_bound = None
    if isinstance(spi, dict):
        bound = spi.get('bound')
        device = spi.get('device')
        driver = spi.get('driver')
        if (bound is False
                or (device is not None and device != TOUCH_SPI_DEVICE)
                or (driver is not None and driver != TOUCH_DRIVER)):
            driver_bound = False
        elif (bound is True
              and device == TOUCH_SPI_DEVICE
              and driver == TOUCH_DRIVER):
            driver_bound = True

    matching = []
    input_present = None
    event_handler = None
    multitouch_abs = None
    if isinstance(inputs, list):
        matching = [
            item for item in inputs
            if str(item.get('name', '')).strip() == TOUCH_INPUT_NAME
        ]
        input_present = bool(matching)
        if matching:
            handlers = [
                item['handlers'] for item in matching if 'handlers' in item
            ]
            event_handler = any(
                any(str(handler).strip().lower().startswith('event')
                    for handler in item)
                for item in handlers
            ) if handlers else None
        else:
            event_handler = False
        required = {name.upper() for name in TOUCH_ABS}
        if matching:
            capabilities = [
                item['abs'] for item in matching if 'abs' in item
            ]
            multitouch_abs = any(
                required.issubset({str(name).strip().upper()
                                   for name in item})
                for item in capabilities
            ) if capabilities else None
        else:
            multitouch_abs = False

    irq_count = touch.get('irq_count')
    irq_delta = touch.get('irq_delta')
    touch_events = touch.get('touch_events')
    activity_values = [value for value in (irq_count, irq_delta, touch_events)
                       if value is not None]
    touch_irq = None if not activity_values else any(
        value > 0 for value in activity_values)

    build_id = firmware.get('build_id')
    identify_ok = firmware.get('identify_ok')
    firmware_identify = None
    if identify_ok is True:
        firmware_identify = True
    elif identify_ok is False:
        firmware_identify = False
    elif isinstance(build_id, str) and build_id.strip():
        firmware_identify = build_id.strip().lower() not in {
            '0', 'none', 'unknown', 'n/a',
        }

    checks = {
        'driver_bound': driver_bound,
        'input_present': input_present,
        'event_handler': event_handler,
        'multitouch_abs': multitouch_abs,
        'touch_irq': touch_irq,
        'firmware_identify': firmware_identify,
    }
    evidence = {
        'spi': spi,
        'input_names': [item.get('name') for item in matching],
        'irq_count': irq_count,
        'irq_delta': irq_delta,
        'touch_events': touch_events,
        'firmware_build_id': build_id,
    }
    return _resolve(checks, 'touch driver and input are usable', evidence)


def _assess_bluetooth(document):
    if 'bluetooth' not in document:
        return _result('not_collected', {},
                       ['bluetooth capture was not provided'], {})
    adapter = document['bluetooth'].get('adapter')
    if not isinstance(adapter, dict):
        return _result('unverified', {},
                       ['bluetooth.adapter was not provided'], {})

    address = adapter.get('bd_address')
    address_valid = None
    if isinstance(address, str) and address.strip():
        address_valid = bool(MAC_RE.fullmatch(address.strip())) and (
            address.strip().lower() != ZERO_MAC)

    rfkill = adapter.get('rfkill')
    rfkill_clear = None
    if isinstance(rfkill, dict):
        flags = [rfkill.get('soft'), rfkill.get('hard')]
        if any(flag is True for flag in flags):
            rfkill_clear = False
        elif all(flag is False for flag in flags):
            rfkill_clear = True

    adapter_name = None
    if 'name' in adapter:
        adapter_name = str(adapter.get('name', '')).strip() == 'hci0'

    rx_values = [adapter.get('rx_bytes'), adapter.get('rx_events')]
    known_rx = [value for value in rx_values if value is not None]
    hci_rx = None if not known_rx else any(value > 0 for value in known_rx)

    checks = {
        'adapter_name': adapter_name,
        'present': _bool_or_none(adapter.get('present')),
        'up': _bool_or_none(adapter.get('up')),
        'address_valid': address_valid,
        'rfkill_clear': rfkill_clear,
        'hci_rx': hci_rx,
    }
    evidence = {
        'name': adapter.get('name'),
        'present': adapter.get('present'),
        'up': adapter.get('up'),
        'bd_address': address,
        'rx_bytes': adapter.get('rx_bytes'),
        'rx_events': adapter.get('rx_events'),
        'rfkill': rfkill,
    }
    return _resolve(checks, 'Bluetooth controller is up and responsive',
                    evidence)


def _mode_matches(modes):
    for mode in modes:
        match = MODE_RE.match(str(mode))
        if match and (int(match.group(1)), int(match.group(2))) in PANEL_RESOLUTIONS:
            return True
    return False


def _assess_display(document):
    if 'display' not in document:
        return _result('not_collected', {}, ['display capture was not provided'],
                       {})
    display = document['display']
    cards = display.get('cards')
    connectors = display.get('connectors')
    backlight = display.get('backlight')
    output = display.get('output')

    cards_ok = None if cards is None else bool(cards)
    connector = None
    if isinstance(connectors, list) and connectors:
        connector = next(
            (item for item in connectors
             if 'dsi' in str(item.get('name', '')).lower()),
            None,
        )

    connected = enabled = dpms_on = panel_mode = None
    if isinstance(connector, dict):
        if 'status' in connector:
            connected = (
                str(connector.get('status', '')).strip().lower() == 'connected'
            )
        raw_enabled = connector.get('enabled')
        if isinstance(raw_enabled, bool):
            enabled = raw_enabled
        elif isinstance(raw_enabled, str):
            enabled = raw_enabled.strip().lower() == 'enabled'
        if 'dpms' in connector:
            dpms_on = str(connector.get('dpms', '')).strip().lower() == 'on'
        if 'modes' in connector:
            panel_mode = _mode_matches(connector.get('modes') or [])

    backlight_present = backlight_on = backlight_max = None
    if 'backlight' in display:
        if backlight is None:
            backlight_present = False
        elif isinstance(backlight, dict):
            backlight_present = True
            brightness = backlight.get('brightness')
            maximum = backlight.get('max_brightness')
            bl_power = backlight.get('bl_power')
            brightness_on = None if brightness is None else brightness > 0
            bl_power_on = None if bl_power is None else bl_power == 0
            if brightness_on is False or bl_power_on is False:
                backlight_on = False
            elif brightness_on is True and bl_power_on is True:
                backlight_on = True
            if maximum is not None:
                backlight_max = maximum > 0

    crtc_active = plane_attached = None
    if isinstance(output, dict):
        crtc_active = _bool_or_none(output.get('crtc_active'))
        plane_attached = _bool_or_none(output.get('plane_attached'))

    checks = {
        'cards': cards_ok,
        'connector': None if connectors is None else connector is not None,
        'connected': connected,
        'enabled': enabled,
        'dpms_on': dpms_on,
        'panel_mode': panel_mode,
        'backlight': backlight_present,
        'backlight_on': backlight_on,
        'backlight_max': backlight_max,
        'crtc_active': crtc_active,
        'plane_attached': plane_attached,
    }
    evidence = {
        'cards': cards,
        'connector': connector,
        'backlight': backlight,
        'output': output,
    }
    checks['visible'] = display.get('visible')
    return _resolve(checks, 'DRM active and image visually confirmed',
                    evidence)


def _kind(value):
    normalized = str(value or '').strip().lower()
    if normalized in {'ap', '__ap', 'access-point'}:
        return 'ap'
    if normalized in {'managed', 'station'}:
        return 'managed'
    return normalized or None


def _assess_ap_enumeration(document):
    if 'ap_enumeration' not in document:
        return _result('not_collected', {},
                       ['AP enumeration capture was not provided'], {})
    section = document['ap_enumeration']
    interfaces = section.get('interfaces')
    scans = section.get('scans')
    ap_active = section.get('ap_active')
    interface_types = {}
    for item in interfaces or []:
        name = str(item.get('name', '')).strip()
        if name:
            interface_types[name] = _kind(item.get('type'))

    success = []
    empty = []
    failed = []
    unknown = []
    ignored_ap = []
    for scan in scans or []:
        name = str(scan.get('interface', '')).strip()
        scan_type = _kind(scan.get('type')) or interface_types.get(name)
        exit_code = scan.get('exit_code')
        error = str(scan.get('error') or '').strip()
        bss_count = scan.get('bss_count')
        summary = {
            'interface': name,
            'type': scan_type,
            'exit_code': exit_code,
            'error': error,
            'bss_count': bss_count,
            'ssid_count': scan.get('ssid_count'),
        }
        if scan_type == 'ap':
            ignored_ap.append(summary)
            continue
        if scan_type != 'managed':
            unknown.append(summary)
            continue
        if exit_code is None:
            unknown.append(summary)
        elif exit_code != 0 or error:
            failed.append(summary)
        elif bss_count is None:
            unknown.append(summary)
        elif bss_count > 0:
            success.append(summary)
        else:
            empty.append(summary)

    evidence = {
        'interfaces': interfaces,
        'ap_active': ap_active,
        'successful_managed_scans': success,
        'empty_managed_scans': empty,
        'failed_managed_scans': failed,
        'indeterminate_scans': unknown,
        'ignored_ap_interface_scans': ignored_ap,
    }
    checks = {
        'managed_scan_enumerated_ap': True if success else None,
    }
    if success:
        return _result(
            'usable',
            checks,
            ['managed interface enumerated ' + str(len(success)) +
             ' AP scan(s)'],
            evidence,
        )
    if empty:
        reasons = ['managed scan completed with zero BSS']
        if ap_active is True:
            reasons.append('AP was active during the scan; zero BSS is ambiguous')
        return _result('empty', {'managed_scan_enumerated_ap': False},
                       reasons, evidence)
    if failed:
        return _result(
            'not_usable',
            {'managed_scan_enumerated_ap': False},
            ['managed-interface scan failed: ' + str(len(failed)) +
             ' attempt(s)'],
            evidence,
        )
    if ignored_ap and not interface_types:
        return _result(
            'unverified',
            {'managed_scan_enumerated_ap': None},
            ['AP-mode interface scans were ignored; no managed scan evidence'],
            evidence,
        )
    if ignored_ap:
        return _result(
            'unverified',
            {'managed_scan_enumerated_ap': None},
            ['AP-mode interface scans were ignored; scan a managed interface'],
            evidence,
        )
    if unknown:
        return _result(
            'unverified',
            {'managed_scan_enumerated_ap': None},
            ['managed scan result is incomplete'],
            evidence,
        )
    if interfaces is not None and not interfaces and scans is not None and not scans:
        return _result(
            'not_usable',
            {'managed_scan_enumerated_ap': False},
            ['no wireless interface was captured'],
            evidence,
        )
    if 'managed' in interface_types.values():
        return _result(
            'unverified',
            {'managed_scan_enumerated_ap': None},
            ['managed interface was captured without a scan result'],
            evidence,
        )
    return _result(
        'unverified',
        {'managed_scan_enumerated_ap': None},
        ['no managed-interface scan evidence was captured'],
        evidence,
    )


def evaluate(document):
    """Validate a read-only capture and return the offline status document."""
    validate_capture(document)
    touch = _assess_touch(document)
    bluetooth = _assess_bluetooth(document)
    display = _assess_display(document)
    ap_enumeration = _assess_ap_enumeration(document)
    sections = {
        'touch': touch,
        'bluetooth': bluetooth,
        'display': display,
        'ap_enumeration': ap_enumeration,
    }
    criteria = ['display', 'touch']
    blockers = [name for name in criteria if sections[name]['state'] != 'usable']
    if any(sections[name]['state'] == 'not_usable' for name in criteria):
        usable_state = 'not_usable'
        usable_value = False
    elif blockers:
        usable_state = 'unverified'
        usable_value = None
    else:
        usable_state = 'usable'
        usable_value = True
    return {
        'schema': OUTPUT_SCHEMA,
        'device': document['device'],
        'touch': touch,
        'bluetooth': bluetooth,
        'display': display,
        'ap_enumeration': ap_enumeration,
        'usable': {
            'state': usable_state,
            'value': usable_value,
            'criteria': criteria,
            'blockers': blockers,
            'independent': {
                'bluetooth': bluetooth['state'],
                'ap_enumeration': ap_enumeration['state'],
            },
        },
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('input', nargs='?', default='-',
                        help='JSON capture file, or - for stdin')
    parser.add_argument('--schema', action='store_true',
                        help='print the input format and example, then exit')
    args = parser.parse_args(argv)
    if args.schema:
        json.dump(FORMAT, sys.stdout, ensure_ascii=False, indent=2)
        sys.stdout.write('\n')
        return 0
    try:
        if args.input == '-':
            document = json.load(sys.stdin)
        else:
            document = json.loads(Path(args.input).read_text(encoding='utf-8'))
        result = evaluate(document)
    except (OSError, json.JSONDecodeError, ValueError) as error:
        sys.stderr.write('invalid runtime capture: ' + str(error) + '\n')
        return 2
    json.dump(result, sys.stdout, ensure_ascii=False, indent=2)
    sys.stdout.write('\n')
    return 0 if result['usable']['value'] is True else 1


if __name__ == '__main__':
    sys.exit(main())
