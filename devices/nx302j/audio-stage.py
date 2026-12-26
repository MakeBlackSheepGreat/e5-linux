#!/usr/bin/env python3
"""Offline NX302J audio assembly from this board's own captured parameters.

The shared E5 userspace owns the resulting route manifest, media ceiling,
volume script and UCM profile. Every board-specific route and gain comes from
the four NX302J inputs below. Missing or invalid inputs are rejected before
any staged file is changed.
"""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import re
import stat
import sys
import tempfile
import xml.etree.ElementTree as ET

def _replace_file(source, target):
    """Atomic replace on POSIX, byte-copy fallback for Windows offline tests."""
    try:
        os.replace(source, target)
    except OSError:
        if os.name != "nt":
            raise
        data = Path(source).read_bytes()
        Path(target).write_bytes(data)
        try:
            Path(source).unlink()
        except FileNotFoundError:
            pass


BOARD = 'nx302j'
MAX_XML_BYTES = 4 * 1024 * 1024

INPUTS = {
    'route': (Path('lib/firmware/nx302j-audio_route.xml'), 'NX302J audio route'),
    'pga': (Path('lib/firmware/nx302j-audio_pga.xml'), 'NX302J audio PGA calibration'),
    'config': (Path('lib/firmware/nx302j-audio_config.xml'), 'NX302J audio config'),
    'codec': (Path('lib/firmware/codec.xml'), 'NX302J codec calibration'),
}
ROUTES_FILE = Path('usr/share/e5/voice-routes.json')
MEDIA_MAX_FILE = Path('lib/firmware/nx302j-media-max')
VOLUME_FILE = Path('usr/libexec/e5-volume')
UCM_FILE = Path('usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf')
RECEIVER_WIRING_FILE = Path('etc/e5/receiver-wiring')

REQUIRED_ROUTE_PATHS = (
    'devices/handset/on',
    'devices/handset/off',
    'devices/speaker/on',
    'devices/speaker/off',
    'devices/main_mic/on',
    'devices/main_mic/off',
    'devices/headphone3p/on',
    'devices/headphone3p/off',
    'devices/headset-mic/on',
    'devices/headset-mic/off',
    'vbc_iis_mux/only_codec_p/on',
    'vbc_iis_mux/only_codec_c/on',
    "usecase_device/voice_playback[@device='0x1']/on",
    "usecase_device/voice_playback[@device='0x2']/on",
)
VOICE_PGA_PATHS = (
    ('Handset', (('NB1', '0'), ('WB1', '2'), ('SWB1', '4'), ('FB1', '5'))),
    ('Handsfree', (('NB1', '7'), ('WB1', '9'), ('SWB1', '11'), ('FB1', '12'))),
)
OBJECT_GROUPS = ('ROUTES', 'RECEIVER', 'RECEIVER_AOL', 'SPEAKER', 'CODEC_IIS', 'BLUETOOTH')
ARRAY_GROUPS = ('GAINS', 'PROFILES', 'BT_SRC')

VOLUME_MARKER = '# NX302J media maximum from this board audio_pga.xml'
VOLUME_LINE = 'HW_MAX=$(cat /lib/firmware/nx302j-media-max) || exit 1\n'
VOLUME_GAIN = '{ g=$((HW_MAX - (MAX - $1) * 2)); [ "$g" -ge 0 ] || g=0; echo "$g"; }'
UCM_BEGIN = '# begin NX302J factory codec IIS route'
UCM_END = '# end NX302J factory codec IIS route'
MAIN_MIC_ADC_GAIN = '6'
BOOLEAN_CONTROLS = {
    'Speaker Function', 'Earpiece Function', 'HeadPhone Function', 'HP Virt Switch',
    'Speaker Mute', 'Earpiece Mute', 'HeadPhone Mute', 'Speaker1 Function',
    'HPL Mixer DACLHPL Switch', 'HPR Mixer DACRHPR Switch',
    'EAR_HPL Mixer DACHPL Switch', 'HP_3P_CROSSTALK_EN', 'HP_4P_CROSSTALK_EN',
    'AO Mixer AOL Switch', 'AO Mixer AOR Switch', 'DA AOR Switch',
    'ADC_1 Mixer HPMICPGA_1 Switch', 'ADC_2 Mixer HPMICPGA_2 Switch',
    'ADC_1 Mixer MIC1PGA_1 Switch', 'HP Mic Function', 'Mic Function',
    'AUD ADC0L Switch', 'AUD ADC0R Switch',
}


def _display(path, root):
    try:
        return path.resolve().relative_to(root.resolve()).as_posix()
    except ValueError:
        return str(path)


def _require_file(path, label, root):
    if not path.is_file():
        raise ValueError('Missing ' + label + ': ' + _display(path, root))


def _read_text(path, label, root):
    _require_file(path, label, root)
    try:
        return path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read ' + label + ' (' + _display(path, root) + '): ' + str(exc)) from exc


def _read_xml(path, label, root):
    _require_file(path, label, root)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError('Cannot read ' + label + ' (' + _display(path, root) + '): ' + str(exc)) from exc
    if len(data) > MAX_XML_BYTES:
        raise ValueError(label + ' XML exceeds ' + str(MAX_XML_BYTES) + ' bytes')
    upper = data.upper()
    if b'<!DOCTYPE' in upper or b'<!ENTITY' in upper:
        raise ValueError('Unsafe XML in ' + label + ': ' + _display(path, root))
    try:
        return ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError('Invalid ' + label + ' XML (' + _display(path, root) + '): ' + str(exc)) from exc


def _parse_int(raw, label):
    if raw is None or raw == '':
        raise ValueError('Missing integer for ' + label)
    try:
        return int(raw, 0)
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid integer for ' + label + ': ' + str(raw)) from exc


def _require_node(parent, path, label):
    node = parent.find(path)
    if node is None:
        raise ValueError('Missing ' + label + ': ' + path)
    return node


def _check_profile(root):
    path = root / 'etc/e5/device-profile'
    value = _read_text(path, 'NX302J device profile', root).strip()
    if value != BOARD:
        raise ValueError('Audio profile belongs to another board: ' +
                         (value or '<empty>') + '; expected ' + BOARD)


def _controls(route, path):
    node = _require_node(route, path, 'NX302J audio route')
    if node.findall('ctl') == []:
        raise ValueError('Empty NX302J audio route: ' + path)
    result = {}
    for ctl in node.findall('ctl'):
        name, value = ctl.get('name'), ctl.get('val')
        if not name or value is None or value == '':
            raise ValueError('Incomplete NX302J route control: ' + path)
        if len(name) > 256 or len(value) > 1024:
            raise ValueError('Oversized NX302J route control: ' + path)
        text = name + value
        if any(ord(char) < 32 or ord(char) == 127 or char in "'\"\\" for char in text):
            raise ValueError('Invalid NX302J route control syntax: ' + path)
        count = _parse_int(ctl.get('count', '1'), 'route control count at ' + path)
        if not 1 <= count <= 128:
            raise ValueError('Invalid NX302J route control count: ' + path)
        if name == 'VBC_IIS_MST_WIDTH_SET':
            value = 'MST_' + value
        result[name] = ','.join([value] * count)
    return result


def _parse_manifest(text, label):
    try:
        routes = json.loads(text)
    except json.JSONDecodeError as exc:
        raise ValueError('Invalid ' + label + ': ' + str(exc)) from exc
    if not isinstance(routes, dict):
        raise ValueError(label + ' must be a JSON object')
    for group in OBJECT_GROUPS:
        if not isinstance(routes.get(group), dict):
            raise ValueError('Incomplete ' + label + ': ' + group + ' must be an object')
    for group in ARRAY_GROUPS:
        value = routes.get(group)
        if not isinstance(value, list) or any(not isinstance(item, str) for item in value):
            raise ValueError('Incomplete ' + label + ': ' + group + ' must be a string array')
    return routes


def _voice_config(pga, config):
    levels = _require_node(config, 'voice_volume', 'NX302J voice volume config')
    steps = _parse_int(levels.get('levels'), 'NX302J voice_volume levels')
    if not 1 <= steps <= 15:
        raise ValueError('Unsupported NX302J voice volume levels: expected 1..15')
    gains = {}
    for device, bands in VOICE_PGA_PATHS:
        for band, mode in bands:
            path = 'Audio/' + device + '/' + band + '/VBC_DAC1_DG'
            curve = _require_node(pga, path, 'NX302J voice PGA control')
            values = []
            for index in range(1, 16):
                node = curve.find('volume' + str(index))
                if node is None:
                    raise ValueError('Missing NX302J voice PGA entry: ' + path + '/volume' + str(index))
                values.append(_parse_int(node.get('val'), 'NX302J voice PGA ' + path + '/volume' + str(index)))
            # NX302J UNI Handsfree NB1/WB1 has a one-unit drop at step 10.
            # The shared voice daemon consumes one gain per mode. Keep the
            # minimum calibrated gain so no step exceeds the factory value.
            if (device == 'Handsfree' and mode in ('7', '9') and steps == 10
                    and values == [26] * 9 + [25] * 6):
                gains[mode] = min(values)
                continue
            if len(set(values)) != 1 or not 14 <= values[0] <= 127:
                raise ValueError('Unsupported NX302J voice PGA curve: ' + path +
                                 ' must be flat and in 14..127')
            gains[mode] = values[0]
    return {'steps': steps, 'dac_gain': gains}


def _media_max(pga):
    path = 'Music/Handsfree/Playback/VBC_DAC0_DG/volume0'
    node = _require_node(pga, path, 'NX302J media gain control')
    maximum = _parse_int(node.get('val'), 'NX302J media gain')
    if not 1 <= maximum <= 127:
        raise ValueError('Invalid NX302J media gain: expected 1..127')
    return maximum


def _codec_gains(codec):
    base = 'Music/Handsfree/Playback/'
    ao_node = _require_node(codec, base + 'ao_playback_volume/volume6', 'NX302J codec AO gain')
    dac_node = _require_node(codec, base + 'dacs_playback_volume/volume6', 'NX302J codec DAC gain')
    ao = _parse_int(ao_node.get('val'), 'NX302J codec AO gain')
    dac = _parse_int(dac_node.get('val'), 'NX302J codec DAC gain')
    headset = 'Music/Headset/Record/'
    adc1_node = _require_node(
        codec, headset + 'adc1_capture_volume', 'NX302J headset ADC1 gain')
    adc2_node = _require_node(
        codec, headset + 'adc2_capture_volume', 'NX302J headset ADC2 gain')
    headset_adc1 = _parse_int(adc1_node.get('val'), 'NX302J headset ADC1 gain')
    headset_adc2 = _parse_int(adc2_node.get('val'), 'NX302J headset ADC2 gain')
    if (not 0 <= ao <= 7 or not 0 <= dac <= 3 or
            not 0 <= headset_adc1 <= 7 or not 0 <= headset_adc2 <= 7):
        raise ValueError(
            'Invalid NX302J codec gains: AO 0..7, DAC 0..3, headset ADC 0..7')
    return ao, dac, headset_adc1, headset_adc2


def _patch_volume(text):
    if VOLUME_MARKER in text:
        if (text.count(VOLUME_MARKER) != 1 or text.count(VOLUME_LINE) != 1 or
                text.count('HW_MAX - (MAX - $1) * 2') != 1 or
                text.count('&& g=$HW_MAX') != 1):
            raise ValueError('Malformed NX302J e5-volume HW_MAX block')
        return text
    if 'HW_MAX=' in text:
        raise ValueError('e5-volume already contains another board-specific HW_MAX setting')
    if text.count('MAX=15\n') != 1:
        raise ValueError('Unexpected shared e5-volume MAX setting')
    gain_pattern = re.compile(r'echo \$\(\(\d+ - \(MAX - \$1\) \* 2\)\)')
    cap_pattern = re.compile(r'&& g=\d+(?=\n)')
    if len(gain_pattern.findall(text)) != 1 or len(cap_pattern.findall(text)) != 1:
        raise ValueError('Unexpected shared e5-volume gain curve')
    text = gain_pattern.sub(lambda _match: VOLUME_GAIN, text)
    text = cap_pattern.sub(lambda _match: '&& g=$HW_MAX', text)
    return text.replace('MAX=15\n', 'MAX=15\n' + VOLUME_MARKER + '\n' + VOLUME_LINE, 1)


def _ucm_csets(controls):
    lines = []
    for name, value in controls.items():
        if name in BOOLEAN_CONTROLS and value in ('0', '1'):
            value = 'on' if value == '1' else 'off'
        lines.append("\t\tcset \"name='" + name + "' " + value + "\"\n")
    return ''.join(lines)


def _ucm_section(name, comment, conflicts, enable, disable, value):
    lines = ['SectionDevice."' + name + '" {', '\tComment "' + comment + '"', '']
    if conflicts:
        lines.append('\tConflictingDevice [')
        lines.extend('\t\t"' + item + '"' for item in conflicts)
        lines.append('\t]')
        lines.append('')
    lines.append('\tEnableSequence [')
    lines.extend(_ucm_csets(enable).rstrip('\n').split('\n'))
    lines.append('\t]')
    lines.append('\tDisableSequence [')
    lines.extend(_ucm_csets(disable).rstrip('\n').split('\n'))
    lines.append('\t]')
    lines.append('')
    lines.append('\tValue {')
    lines.extend('\t\t' + item for item in value)
    lines.append('\t}')
    lines.append('}')
    return '\n'.join(lines) + '\n'


def _ucm_section_end(text, start):
    opening = text.find('{', start)
    if opening < 0:
        raise ValueError('Malformed NX302J UCM device section')
    depth = 0
    quoted = False
    escaped = False
    for index in range(opening, len(text)):
        char = text[index]
        if quoted:
            if escaped:
                escaped = False
            elif char == '\\':
                escaped = True
            elif char == '"':
                quoted = False
            continue
        if char == '"':
            quoted = True
        elif char == '{':
            depth += 1
        elif char == '}':
            depth -= 1
            if depth == 0:
                return index + 1
    raise ValueError('Unterminated NX302J UCM device section')


def _replace_ucm_section(text, name, block):
    header = 'SectionDevice."' + name + '" {'
    start = text.find(header)
    if start < 0:
        return text.rstrip('\n') + '\n\n' + block
    end = _ucm_section_end(text, start)
    return text[:start] + block[:-1] + text[end:]


def _patch_ucm(text, controls, codec_iis, maximum, ao, dac, headset_adc1, headset_adc2):
    begin_line = '\t\t' + UCM_BEGIN + '\n'
    end_line = '\t\t' + UCM_END + '\n'
    block = begin_line + ''.join(
        "\t\tcset \"name='" + name + "' " + value + "\"\n"
        for name, value in codec_iis.items()
    ) + end_line
    anchor = '\tEnableSequence [\n'
    start = text.find(anchor)
    if start < 0:
        raise ValueError('Missing NX302J UCM enable sequence')
    body_start = start + len(anchor)
    body_end = text.find('\t]\n', body_start)
    if body_end < 0:
        raise ValueError('Unterminated NX302J UCM enable sequence')
    if begin_line in text or end_line in text:
        if text.count(begin_line) != 1 or text.count(end_line) != 1:
            raise ValueError('Malformed NX302J UCM codec route block')
        begin = text.find(begin_line)
        end = text.find(end_line, begin)
        if not (body_start <= begin < end < body_end):
            raise ValueError('NX302J UCM codec route block is outside the shared verb')
        text = text[:begin] + block + text[end + len(end_line):]
    else:
        body = text[body_start:body_end]
        if body and not body.endswith('\n'):
            body += '\n'
        text = text[:body_start] + body + block + text[body_end:]
    replacements = (
        (r"(name='VBC DAC0 DG Set' )\d+,\d+", str(maximum) + ',' + str(maximum),
         'VBC DAC0 DG Set'),
        (r"(name='AO Gain AO Playback Volume' )\d+", str(ao), 'AO Gain AO Playback Volume'),
        (r"(name='DAC Gain DAC Playback Volume' )\d+", str(dac),
         'DAC Gain DAC Playback Volume'),
    )
    for pattern, value, name in replacements:
        text, count = re.subn(pattern, lambda match, value=value: match.group(1) + value, text)
        if count < 1:
            raise ValueError('Missing NX302J UCM gain control: ' + name)

    handset = controls['devices/handset/on']
    handset_off = controls['devices/handset/off']
    speaker = controls['devices/speaker/on']
    speaker_off = controls['devices/speaker/off']
    main_mic = controls['devices/main_mic/on']
    main_mic_off = controls['devices/main_mic/off']
    def expand_headphone_crosstalk(values):
        expanded = dict(values)
        enabled = expanded.pop('HP_CROSSTALK_EN', None)
        gain = expanded.pop('HP_CROSSTALK_GAIN', None)
        if enabled is not None:
            expanded['HP_3P_CROSSTALK_EN'] = enabled
            expanded['HP_4P_CROSSTALK_EN'] = enabled
        if gain is not None:
            expanded['HP_3P_CROSSTALK_GAIN'] = gain
            expanded['HP_4P_CROSSTALK_GAIN'] = gain
        return expanded

    headphone = expand_headphone_crosstalk(controls['devices/headphone3p/on'])
    headphone_off = expand_headphone_crosstalk(controls['devices/headphone3p/off'])
    headset_mic = controls['devices/headset-mic/on']
    headset_mic_off = controls['devices/headset-mic/off']
    handset_scene = controls["usecase_device/voice_playback[@device='0x1']/on"]
    speaker_scene = controls["usecase_device/voice_playback[@device='0x2']/on"]
    park_ear = {
        'Earpiece Function': '0',
        'EAR_HPL Mixer DACHPL Switch': '0',
        'HPL EAR Sel': 'HPL',
        'VBC_MIXER1_DAC0': 'NOT_MIX',
    }
    speaker_enable = {
        'Speaker Mute': 'off',
        'Speaker1 Function': 'off',
        **park_ear,
        **speaker,
        'aw87xxx_profile_switch_0': speaker_scene['aw87xxx_profile_switch_0'],
    }
    earpiece_enable = {
        'Speaker Mute': 'off',
        **park_ear,
        **handset,
        'aw87xxx_profile_switch_0': handset_scene['aw87xxx_profile_switch_0'],
    }
    headphone_enable = {
        **headphone,
        'Speaker Function': '0',
        'Earpiece Function': '0',
        'EAR_HPL Mixer DACHPL Switch': '0',
        'VBC_MIXER1_DAC0': 'NOT_MIX',
        'aw87xxx_profile_switch_0': 'Off',
    }
    mic_enable = {
        **main_mic,
        'ADC_1 Gain ADC_1 Capture Volume': MAIN_MIC_ADC_GAIN,
    }
    headset_mic_enable = {
        **headset_mic,
        'ADC_1 Gain ADC_1 Capture Volume': str(headset_adc1),
        'ADC_2 Gain ADC_2 Capture Volume': str(headset_adc2),
    }
    headset_mic_disable = {
        **headset_mic_off,
        'ADC_1 Gain ADC_1 Capture Volume': MAIN_MIC_ADC_GAIN,
        'ADC_2 Gain ADC_2 Capture Volume': '0',
    }
    sections = (
        ('Speaker', 'Speaker', ('Earpiece', 'Headphones'), speaker_enable, speaker_off, (
            'PlaybackPriority 100',
            'PlaybackPCM "hw:${CardId},3"',
            'PlaybackChannels 2',
            'PlaybackRate 48000',
        )),
        ('Earpiece', 'Earpiece (shared AOL receiver)', ('Speaker', 'Headphones'),
         earpiece_enable, handset_off, (
             'PlaybackPriority 50',
             'PlaybackPCM "hw:${CardId},3"',
             'PlaybackChannels 2',
             'PlaybackRate 48000',
         )),
        ('Headphones', 'Headphones', ('Speaker', 'Earpiece'),
         headphone_enable, headphone_off, (
             'PlaybackPriority 200',
             'PlaybackPCM "hw:${CardId},3"',
             'PlaybackChannels 2',
             'PlaybackRate 48000',
             'JackControl "Headset Jack"',
         )),
        ('Mic', 'Internal Microphone', ('Headset Mic',), mic_enable, main_mic_off, (
            'CapturePriority 100',
            'CapturePCM "hw:${CardId},2"',
            'CaptureChannels 1',
            'CaptureRate 48000',
        )),
        ('Headset Mic', 'Headset Microphone', ('Mic',),
         headset_mic_enable, headset_mic_disable, (
             'CapturePriority 200',
             'CapturePCM "hw:${CardId},2"',
             'CaptureChannels 1',
             'CaptureRate 48000',
             'JackControl "Headset Jack"',
         )),
    )
    for name, comment, conflicts, enable, disable, value in sections:
        text = _replace_ucm_section(
            text, name,
            _ucm_section(name, comment, conflicts, enable, disable, value),
        )
    return text


def _write_if_changed(path, text):
    data = text.encode('utf-8')
    if path.is_file() and path.read_bytes() == data:
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    mode = stat.S_IMODE(path.stat().st_mode) if path.exists() else 0o644
    descriptor, temporary = tempfile.mkstemp(prefix=path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
        os.chmod(temporary, mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def stage_audio(root, *, route=None, pga=None, config=None, codec=None):
    """Stage NX302J audio into an offline root, refusing donor inputs."""
    root = Path(root).resolve()
    _check_profile(root)
    overrides = {'route': route, 'pga': pga, 'config': config, 'codec': codec}
    paths = {}
    missing = []
    for key, (default, label) in INPUTS.items():
        path = Path(overrides[key]) if overrides[key] is not None else root / default
        paths[key] = path
        if not path.is_file():
            missing.append(label + ' (' + _display(path, root) + ')')
    if missing:
        raise ValueError('Missing NX302J board-specific audio parameters: ' + '; '.join(missing))

    routes_path = root / ROUTES_FILE
    media_max_path = root / MEDIA_MAX_FILE
    volume_path = root / VOLUME_FILE
    ucm_path = root / UCM_FILE
    receiver_wiring_path = root / RECEIVER_WIRING_FILE

    route_xml = _read_xml(paths['route'], 'NX302J audio route', root)
    pga_xml = _read_xml(paths['pga'], 'NX302J audio PGA calibration', root)
    config_xml = _read_xml(paths['config'], 'NX302J audio config', root)
    codec_xml = _read_xml(paths['codec'], 'NX302J codec calibration', root)

    controls = {path: _controls(route_xml, path) for path in REQUIRED_ROUTE_PATHS}
    handset = controls['devices/handset/on']
    speaker = controls['devices/speaker/on']
    if (handset != speaker or handset.get('Speaker Function') != '1' or
            handset.get('AOL EAR Sel') != 'AOL'):
        raise ValueError('NX302J handset/speaker no longer share the verified AOL transducer')
    main_mic = controls['devices/main_mic/on']
    codec_p = controls['vbc_iis_mux/only_codec_p/on']
    codec_c = controls['vbc_iis_mux/only_codec_c/on']
    handset_scene = controls["usecase_device/voice_playback[@device='0x1']/on"]
    speaker_scene = controls["usecase_device/voice_playback[@device='0x2']/on"]
    profile_control = 'aw87xxx_profile_switch_0'
    if profile_control in handset_scene and handset_scene[profile_control] != 'Receiver':
        raise ValueError('Invalid NX302J receiver PA profile')
    if profile_control in speaker_scene and speaker_scene[profile_control] != 'Music':
        raise ValueError('Invalid NX302J speaker PA profile')

    voice_config = _voice_config(pga_xml, config_xml)
    maximum = _media_max(pga_xml)
    ao, dac, headset_adc1, headset_adc2 = _codec_gains(codec_xml)

    routes = _parse_manifest(
        _read_text(routes_path, 'shared voice route manifest', root),
        'shared voice route manifest')
    routes['ROUTES'] = {**routes['ROUTES'], **main_mic}
    routes['CODEC_IIS'] = {**routes['CODEC_IIS'], **codec_p, **codec_c}
    routes['SPEAKER'] = {**routes['SPEAKER'], **speaker, **speaker_scene}
    routes['RECEIVER_AOL'] = {**routes['SPEAKER'], **handset, **handset_scene}
    routes['VOICE_VOLUME'] = voice_config

    volume_text = _patch_volume(_read_text(volume_path, 'shared e5-volume script', root))
    ucm_text = _patch_ucm(
        _read_text(ucm_path, 'shared UCM profile', root), controls, codec_p,
        maximum, ao, dac, headset_adc1, headset_adc2)
    routes_text = json.dumps(routes, ensure_ascii=True, separators=(',', ':')) + '\n'

    _write_if_changed(routes_path, routes_text)
    _write_if_changed(media_max_path, str(maximum) + '\n')
    _write_if_changed(volume_path, volume_text)
    _write_if_changed(ucm_path, ucm_text)
    _write_if_changed(receiver_wiring_path, 'aol\n')


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--root', required=True, type=Path)
    parser.add_argument('--route', type=Path, help='NX302J audio_route.xml')
    parser.add_argument('--pga', type=Path, help='NX302J audio_pga.xml')
    parser.add_argument('--config', type=Path, help='NX302J audio_config.xml')
    parser.add_argument('--codec', type=Path, help='NX302J codec.xml')
    args = parser.parse_args(argv)
    try:
        stage_audio(args.root, route=args.route, pga=args.pga,
                    config=args.config, codec=args.codec)
    except ValueError as exc:
        print('error: ' + str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
