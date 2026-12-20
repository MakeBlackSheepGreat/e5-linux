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

REQUIRED_ROUTE_PATHS = (
    'devices/handset/on',
    'devices/speaker/on',
    'devices/main_mic/on',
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
    if not 0 <= ao <= 7 or not 0 <= dac <= 3:
        raise ValueError('Invalid NX302J codec gains: AO 0..7, DAC 0..3')
    return ao, dac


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


def _patch_ucm(text, codec_iis, maximum, ao, dac):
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

    route_xml = _read_xml(paths['route'], 'NX302J audio route', root)
    pga_xml = _read_xml(paths['pga'], 'NX302J audio PGA calibration', root)
    config_xml = _read_xml(paths['config'], 'NX302J audio config', root)
    codec_xml = _read_xml(paths['codec'], 'NX302J codec calibration', root)

    controls = {path: _controls(route_xml, path) for path in REQUIRED_ROUTE_PATHS}
    handset = controls['devices/handset/on']
    speaker = controls['devices/speaker/on']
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
    ao, dac = _codec_gains(codec_xml)

    routes = _parse_manifest(
        _read_text(routes_path, 'shared voice route manifest', root),
        'shared voice route manifest')
    routes['ROUTES'] = {**routes['ROUTES'], **main_mic}
    routes['CODEC_IIS'] = {**routes['CODEC_IIS'], **codec_p, **codec_c}
    routes['RECEIVER'] = {**routes['RECEIVER'], **handset, **handset_scene}
    routes['RECEIVER_AOL'] = {**routes['RECEIVER_AOL'], **handset, **handset_scene}
    routes['SPEAKER'] = {**routes['SPEAKER'], **speaker, **speaker_scene}
    routes['VOICE_VOLUME'] = voice_config

    volume_text = _patch_volume(_read_text(volume_path, 'shared e5-volume script', root))
    ucm_text = _patch_ucm(
        _read_text(ucm_path, 'shared UCM profile', root), codec_p, maximum, ao, dac)
    routes_text = json.dumps(routes, ensure_ascii=True, separators=(',', ':')) + '\n'

    _write_if_changed(routes_path, routes_text)
    _write_if_changed(media_max_path, str(maximum) + '\n')
    _write_if_changed(volume_path, volume_text)
    _write_if_changed(ucm_path, ucm_text)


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
