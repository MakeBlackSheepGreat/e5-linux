#!/usr/bin/env python3
"""Offline NX302J 6.18 sound-card, AGDSP module and audio-service integration.

The script reads real kernel modules and their ELF .modinfo records, resolves
the NX302J audio dependency closure, stages the upstream e5 audio service with
NX302J-specific load order and UFS firmware lookup, and delegates every route,
gain and UCM value to devices/nx302j/audio-stage.py and this phone's captured
calibration files.  It performs no device, network or partition access.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
import fnmatch
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import runpy
import stat
import struct
import sys
import tarfile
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


HERE = Path(__file__).resolve().parent
TOP = HERE.parents[1]

BOARD = 'nx302j'
PROFILE_PATH = Path('etc/e5/device-profile')
SOUND_NODES = (
    ('sound@0', 'unisoc,vbc-v4-codec-sc2730'),
    ('sound@1', 'unisoc,i2s-null-codec'),
)
PCM_PLATFORM_DRIVER = 'sprd-pcm-audio'
PCM_PLATFORM_COMPONENT = 'sprd_pcm_dma'
SELECTED_PCM_PLATFORM_MODULE = 'sprd-dmaengine-pcm'
LEGACY_PCM_PLATFORM_MODULE = 'snd-soc-sprd-platform'
PCM_PLATFORM_BOARD_COMPATIBLE = 'unisoc,sharkl5-pcm-platform'

# The ordered seed list follows the E5 vendor audio stack, with the three
# dependencies of sipc-core included.  dependency_order() still reads every
# edge from the compiled .modinfo files and orders dependencies first.
REQUESTED_MODULES = (
    'unisoc-mailbox',
    'sprd_power_manager',
    'sipc-core',
    'agdsp_pd',
    'audio_mem',
    'audio_sipc',
    'sprd_audcp_boot',
    'sprd_audcp_dvfs',
    'mcdt_hw_r2p0',
    'sprd_apipe',
    'audio-pipe',
    'audio-dsp-dump',
    'voice_trigger_irq',
    'snd-soc-sprd-dummy-codec',
    'snd-soc-fsa4480',
    'snd-soc-sprd-pa-aw87xxx',
    'snd-soc-sprd-card',
    'snd-soc-sprd-codec-ump9620-power',
    'snd-soc-sprd-codec-ump9620-power-dev',
    'snd-soc-sprd-codec-ump9620',
    'snd-soc-sprd-tdm',
    'snd-soc-sprd-vbc-v4',
    'snd-soc-sprd-vbc-fe',
    'sprd-compr-2stage-dma',
    'sprd-platform-pcm-routing',
    SELECTED_PCM_PLATFORM_MODULE,
)

REQUIRED_CONFIG = {
    'CONFIG_SND': 'y',
    'CONFIG_SND_DYNAMIC_MINORS': 'y',
    'CONFIG_SND_TIMER': 'y',
    'CONFIG_SND_PCM': 'y',
    'CONFIG_SND_COMPRESS_OFFLOAD': 'y',
    'CONFIG_SND_PCM_TIMER': 'y',
    'CONFIG_SND_SOC': 'y',
    'CONFIG_SND_SOC_SPRD': 'm',
    'CONFIG_SND_SOC_SPRD_MCDT': 'm',
    'CONFIG_SND_SOC_UNISOC_CARD': 'm',
    'CONFIG_SND_SOC_UNISOC_CODEC_UMP9620': 'm',
    'CONFIG_SND_SOC_UNISOC_CODEC_UMP9620_POWER': 'm',
    'CONFIG_SND_SOC_UNISOC_CODEC_UMP9620_POWER_DEV': 'm',
    'CONFIG_SND_SOC_UNISOC_PA_AW87XXX': 'm',
    'CONFIG_SND_SOC_UNISOC_HEADSET_FSA4480': 'm',
    'CONFIG_SND_SOC_UNISOC_VBC_V4': 'm',
    'CONFIG_SND_SOC_UNISOC_VBC_FE': 'm',
    'CONFIG_SND_SOC_UNISOC_TDM': 'm',
    'CONFIG_SND_SOC_UNISOC_DUMMY_CODEC': 'm',
    'CONFIG_SND_SOC_UNISOC_PCM_ROUTING': 'm',
    'CONFIG_SND_SOC_UNISOC_DMAENGINE_PCM': 'm',
    'CONFIG_SND_SOC_UNISOC_COMPR_2STAGE_DMA': 'm',
    'CONFIG_UNISOC_AUDIO': 'y',
    'CONFIG_UNISOC_AUDIO_MEM': 'm',
    'CONFIG_UNISOC_AUDIO_AGDSP_PD': 'm',
    'CONFIG_UNISOC_AUDIO_SIPC': 'm',
    'CONFIG_UNISOC_AUDIO_PIPE': 'm',
    'CONFIG_UNISOC_AUDIO_APIPE': 'm',
    'CONFIG_UNISOC_AUDIO_CP_BOOT': 'm',
    'CONFIG_UNISOC_AUDIO_CP_DVFS': 'm',
    'CONFIG_UNISOC_AUDIO_DSP_DUMP': 'm',
    'CONFIG_UNISOC_AUDIO_VOICE_TRIGGER_IRQ': 'm',
    'CONFIG_UNISOC_AUDIO_MCDT_R2P0': 'm',
    'CONFIG_UNISOC_MAILBOX': 'm',
    'CONFIG_UNISOC_MODEM_POWER_MANAGER': 'm',
}
DISABLED_CONFIG = ('CONFIG_SND_SOC_UNISOC_PDM_R2P0',)

INPUT_PATHS = {
    'route': Path('lib/firmware/nx302j-audio_route.xml'),
    'pga': Path('lib/firmware/nx302j-audio_pga.xml'),
    'config': Path('lib/firmware/nx302j-audio_config.xml'),
    'codec': Path('lib/firmware/codec.xml'),
}
CALIBRATION_SOURCES = {
    'route': 'audio_route.xml',
    'pga': 'audio_pga.xml',
    'config': 'audio_config.xml',
    'codec': 'codec.xml',
    'audio_structure': 'audio_structure',
    'dsp_vbc': 'dsp_vbc',
    'cvs': 'cvs',
    'aw87xxx_acf': 'aw87xxx_acf.bin',
}
CALIBRATION_DESTS = {
    'audio_structure': Path('lib/firmware/audio_structure'),
    'dsp_vbc': Path('lib/firmware/dsp_vbc'),
    'cvs': Path('lib/firmware/cvs'),
    'aw87xxx_acf': Path('lib/firmware/aw87xxx_acf.bin'),
}
OPTIONAL_CALIBRATION_SOURCES = {
    'agdsp': ('l_agdsp_b.bin', Path('lib/firmware/l_agdsp_b.img')),
    'dsp_smartamp': ('dsp_smartamp', Path('lib/firmware/dsp_smartamp')),
}

SHARED_VOLUME = Path('usr/libexec/e5-volume')
SHARED_UCM = Path('usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf')
ROUTE_MANIFEST = Path('usr/share/e5/voice-routes.json')
UPSTREAM_VOLUME = TOP / 'openwrt/overlay/usr/libexec/e5-volume'
UPSTREAM_UCM = TOP / 'rootfs/overlay/usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf'
UPSTREAM_DSP = TOP / 'rootfs/overlay/opt/e5/e5-audio-dsp'
UPSTREAM_INIT = TOP / 'openwrt/overlay/etc/init.d/e5-audio'
UPSTREAM_SERVICE = TOP / 'rootfs/overlay/etc/systemd/system/e5-audio.service'
UPSTREAM_MODPROBE = TOP / 'rootfs/overlay/etc/modprobe.d/e5-audio.conf'
UPSTREAM_CTL_RAW = TOP / 'rootfs/overlay/opt/e5/e5-ctl-raw'
UPSTREAM_FILES = {
    Path('etc/config/e5-audio'): TOP / 'openwrt/overlay/etc/config/e5-audio',
    Path('etc/wireplumber/wireplumber.conf.d/50-e5-sprdphone.conf'):
        TOP / 'rootfs/overlay/etc/wireplumber/wireplumber.conf.d/50-e5-sprdphone.conf',
    Path('etc/systemd/system/alsa-restore.service'):
        TOP / 'rootfs/overlay/etc/systemd/system/alsa-restore.service',
    Path('etc/udev/rules.d/90-alsa-restore.rules'):
        TOP / 'rootfs/overlay/etc/udev/rules.d/90-alsa-restore.rules',
    Path('usr/share/alsa/ucm2/conf.d/sprdphone-sc273/sprdphone-sc2730.conf'):
        TOP / 'rootfs/overlay/usr/share/alsa/ucm2/conf.d/sprdphone-sc273/sprdphone-sc2730.conf',
}
SYMLINKS = {
    Path('etc/rc.d/S97e5-audio'): '../init.d/e5-audio',
    Path('etc/systemd/system/multi-user.target.wants/e5-audio.service'):
        '../e5-audio.service',
}
AUDIO_STAGE = HERE / 'audio-stage.py'
BUILD_SCREEN = TOP / 'devices/common/build-screen-native.py'

MAX_MODULE_BYTES = 64 * 1024 * 1024
MAX_MODULE_COUNT = 2048
MAX_FIRMWARE_BYTES = 32 * 1024 * 1024
MAX_SHARED_BYTES = 2 * 1024 * 1024
AGDSP_B_SIZE = 6291456
AGDSP_B_SHA256 = (
    'dbb0e0001dfccbdd14f86d6c327df42f14aebdaf855dfca05cb21ac113cf62f0'
)
MEDIA_MAX_PATH = Path('lib/firmware/nx302j-media-max')
SOURCE_PATCHES = {
    'codec_control_registration': HERE / 'audio.py',
    'i2c_pa_power_hook': HERE / 'audio-dapm.py',
}
EXPECTED_SOURCE_COMMIT = '020b970e351eee3887e6caaf2d653926e7086e44'
REMAINING_HARDWARE_GATES = (
    'sprdphone card and UMP9620 codec bind, with codec/PA regulator calibration',
    'AGDSP B write, power-domain wake and first aud_send_cmd reply',
    'FE_ST_VOICE enumeration in /proc/asound/pcm and hostless playback/capture RUNNING',
    'AW87xxx I2C probe, extral-iic-pa=2 path and Receiver/Music/Off readback',
    'Earpiece and speaker acoustic output plus hardware volume 0..15 and media ceiling 34',
)


@dataclass(frozen=True)
class ModuleRecord:
    filename: str
    name: str
    depends: tuple[str, ...]
    aliases: tuple[str, ...]
    vermagic: str
    data: bytes

    @property
    def key(self):
        return normalize_name(self.name)


def normalize_name(name):
    return str(name).strip().replace('-', '_')


def _elf_sections(data):
    if not isinstance(data, (bytes, bytearray)):
        raise TypeError('module payload must be bytes')
    data = bytes(data)
    if len(data) < 64 or data[:4] != b'\x7fELF':
        raise ValueError('Invalid kernel module ELF header')
    if data[4] != 2 or data[5] != 1:
        raise ValueError('Kernel module must be little-endian ELF64')
    shoff = struct.unpack_from('<Q', data, 40)[0]
    shentsize, shnum, shstrndx = struct.unpack_from('<HHH', data, 58)
    if shentsize < 64 or shnum < 2 or shstrndx >= shnum:
        raise ValueError('Malformed kernel module section table')
    if shoff < 64 or shoff + shentsize * shnum > len(data):
        raise ValueError('Kernel module section table is out of bounds')

    sections = []
    for index in range(shnum):
        offset = shoff + index * shentsize
        sections.append(struct.unpack_from('<IIQQQQIIQQ', data, offset))
    string_section = sections[shstrndx]
    str_offset, str_size = string_section[4], string_section[5]
    if str_offset + str_size > len(data):
        raise ValueError('Kernel module section names are out of bounds')
    names = data[str_offset:str_offset + str_size]

    def section_name(offset):
        if offset >= len(names):
            raise ValueError('Malformed kernel module section name')
        end = names.find(b'\0', offset)
        if end < 0:
            raise ValueError('Unterminated kernel module section name')
        return names[offset:end].decode('ascii', 'replace')

    return sections, section_name


def module_symbols(data):
    """Read undefined globals and defined symbols from the ELF64 SYMTAB."""
    sections, _ = _elf_sections(data)
    imported, defined = set(), set()
    for sym in sections:
        if sym[1] != 2:  # SHT_SYMTAB
            continue
        off, size, link, stride = sym[4], sym[5], sym[6], sym[9]
        if (stride != 24 or size % stride or off + size > len(data) or
                link >= len(sections) or sections[link][1] != 3):
            raise ValueError('Malformed audio ELF symbol table')
        start, length = sections[link][4:6]
        if start + length > len(data):
            raise ValueError('Malformed audio ELF strings')
        names = data[start:start+length]
        for pos in range(off, off + size, stride):
            index, info, _, section = struct.unpack_from('<IBBH', data, pos)
            if not index:
                continue
            end = names.find(b'\0', index)
            if end < 0:
                raise ValueError('Malformed audio ELF symbol name')
            name = names[index:end].decode('ascii', 'replace')
            if section:
                defined.add(name)
            elif info >> 4 == 1:
                imported.add(name)
    return imported, defined


def parse_modinfo(data):
    """Parse a little-endian ELF64 module's dedicated .modinfo section."""
    sections, section_name = _elf_sections(data)
    records = {}
    found = False
    for section in sections:
        if section_name(section[0]) != '.modinfo':
            continue
        found = True
        offset, size = section[4], section[5]
        if offset + size > len(data) or size == 0:
            raise ValueError('Kernel module .modinfo is out of bounds')
        for entry in data[offset:offset + size].split(b'\0'):
            if not entry:
                continue
            if b'=' not in entry:
                raise ValueError('Malformed kernel module .modinfo entry')
            key, value = entry.split(b'=', 1)
            try:
                key_text = key.decode('ascii')
                value_text = value.decode('utf-8')
            except UnicodeError as exc:
                raise ValueError('Unreadable kernel module .modinfo') from exc
            records.setdefault(key_text, []).append(value_text)
    if not found:
        raise ValueError('Kernel module has no .modinfo section')
    return {key: tuple(values) for key, values in records.items()}


def _module_record(filename, data):
    modinfo = parse_modinfo(data)
    names = modinfo.get('name')
    declared = names[0].strip() if names else Path(filename).stem
    if not declared:
        raise ValueError('Kernel module has an empty name: ' + filename)
    depends_text = (modinfo.get('depends') or ('',))[0]
    depends = tuple(item.strip() for item in depends_text.split(',') if item.strip())
    vermagic_values = modinfo.get('vermagic') or ()
    if len(vermagic_values) > 1:
        raise ValueError('Kernel module has multiple vermagic values: ' + filename)
    vermagic = vermagic_values[0] if vermagic_values else ''
    return ModuleRecord(
        filename=filename,
        name=declared,
        depends=depends,
        aliases=tuple(modinfo.get('alias') or ()),
        vermagic=vermagic,
        data=data,
    )


def _add_module(records, record):
    if len(record.data) > MAX_MODULE_BYTES:
        raise ValueError('Kernel module exceeds size limit: ' + record.filename)
    stem = normalize_name(Path(record.filename).stem)
    for key in {stem, record.key}:
        if not key:
            raise ValueError('Empty kernel module name: ' + record.filename)
        previous = records.get(key)
        if previous is not None and previous.filename != record.filename:
            raise ValueError('Duplicate kernel module name: ' + key)
        records[key] = record


def read_modules(source, release=None):
    """Read real .ko files from a directory or tar without extracting them."""
    source = Path(source)
    records = {}
    count = 0
    if source.is_dir():
        for path in sorted(source.rglob('*.ko'), key=lambda item: item.as_posix()):
            if not path.is_file():
                continue
            count += 1
            if count > MAX_MODULE_COUNT:
                raise ValueError('Too many kernel modules in source')
            data = path.read_bytes()
            _add_module(records, _module_record(path.name, data))
    elif source.is_file():
        try:
            with tarfile.open(source, 'r:*') as archive:
                for member in archive.getmembers():
                    if not member.isfile() or not member.name.endswith('.ko'):
                        continue
                    pure = PurePosixPath(member.name)
                    if pure.is_absolute() or '..' in pure.parts:
                        raise ValueError('Unsafe kernel module tar path: ' + member.name)
                    if release is not None:
                        marker = ('lib', 'modules', str(release))
                        parts = pure.parts
                        if not any(parts[i:i + 3] == marker
                                   for i in range(max(0, len(parts) - 2))):
                            continue
                    count += 1
                    if count > MAX_MODULE_COUNT:
                        raise ValueError('Too many kernel modules in source')
                    if member.size > MAX_MODULE_BYTES:
                        raise ValueError('Kernel module exceeds size limit: ' + pure.name)
                    stream = archive.extractfile(member)
                    if stream is None:
                        raise ValueError('Cannot read kernel module: ' + member.name)
                    data = stream.read(MAX_MODULE_BYTES + 1)
                    if len(data) > MAX_MODULE_BYTES:
                        raise ValueError('Kernel module exceeds size limit: ' + pure.name)
                    _add_module(records, _module_record(pure.name, data))
        except (tarfile.TarError, OSError) as exc:
            raise ValueError('Cannot read module archive (' + str(source) + '): ' + str(exc)) from exc
    else:
        raise ValueError('Module source does not exist: ' + str(source))
    if count == 0:
        raise ValueError('No kernel modules found in ' + str(source))
    if release is not None:
        for record in set(records.values()):
            if not record.vermagic:
                raise ValueError('Missing vermagic in ' + record.filename)
            if record.vermagic.split(None, 1)[0] != release:
                raise ValueError(
                    'Module ' + record.filename + ' targets ' +
                    record.vermagic.split(None, 1)[0] + ', expected ' + release)
    return records


def _lookup(records, name):
    key = normalize_name(name)
    record = records.get(key)
    if record is None:
        raise ValueError('Missing kernel module dependency: ' + str(name))
    return record


def dependency_order(records, requested=REQUESTED_MODULES, release=None):
    """Return ModuleRecord objects in dependency-first order."""
    unique = {}
    for record in records.values():
        unique.setdefault(record.filename, record)
    ordered = []
    state = {}

    def visit(name, trail):
        record = _lookup(records, name)
        filename = record.filename
        if state.get(filename) == 2:
            return
        if state.get(filename) == 1:
            cycle = trail[trail.index(filename):] + [filename]
            raise ValueError('Kernel module dependency cycle: ' + ' -> '.join(cycle))
        state[filename] = 1
        next_trail = trail + [filename]
        for dependency in record.depends:
            visit(dependency, next_trail)
        state[filename] = 2
        ordered.append(record)

    for name in requested:
        visit(name, [])

    if release is not None:
        for record in ordered:
            if not record.vermagic:
                raise ValueError('Missing vermagic in ' + record.filename)
            if record.vermagic.split(None, 1)[0] != release:
                raise ValueError(
                    'Module ' + record.filename + ' targets ' +
                    record.vermagic.split(None, 1)[0] + ', expected ' + release)
    return ordered


def resolve_modules(source, *, release=None, requested=REQUESTED_MODULES):
    records = read_modules(source, release=release)
    ordered = dependency_order(records, requested=requested, release=release)
    if release is None:
        releases = {
            record.vermagic.split(None, 1)[0]
            for record in ordered if record.vermagic
        }
        if len(releases) != 1:
            raise ValueError('Selected modules do not share one kernel release')
        release = next(iter(releases))
    return records, ordered, release


def validate_config(text):
    """Validate a candidate kernel config against NX302J audio requirements."""
    if isinstance(text, (bytes, bytearray)):
        text = bytes(text).decode('utf-8')
    values = {}
    for raw in text.splitlines():
        line = raw.strip()
        if line.startswith('CONFIG_') and '=' in line:
            key, value = line.split('=', 1)
            values[key] = value
        elif line.startswith('# CONFIG_') and line.endswith(' is not set'):
            key = line[2:-len(' is not set')]
            values[key] = 'n'
    errors = []
    for key, expected in REQUIRED_CONFIG.items():
        actual = values.get(key)
        if actual != expected:
            errors.append(key + '=' + expected + ' (found ' + str(actual or 'missing') + ')')
    for key in DISABLED_CONFIG:
        if values.get(key) not in (None, 'n'):
            errors.append(key + ' must stay unset (found ' + values[key] + ')')
    if errors:
        raise ValueError('NX302J audio kernel config mismatch: ' + '; '.join(errors))
    return {'required': len(REQUIRED_CONFIG), 'disabled': len(DISABLED_CONFIG)}


def of_modalias(compatible, node='sound'):
    return 'of:N' + node + 'T<NULL>C' + compatible


def alias_matches(aliases, compatible, node='sound'):
    modalias = of_modalias(compatible, node=node)
    return any(alias.startswith('of:') and fnmatch.fnmatchcase(modalias, alias)
               for alias in aliases)


def validate_sound_aliases(records):
    """Verify how compiled OF aliases match NX302J sound@0 and sound@1."""
    card = _lookup(records, 'snd-soc-sprd-card')
    codec = _lookup(records, 'snd-soc-sprd-codec-ump9620')
    report = []
    for node, compatible in SOUND_NODES:
        matched = alias_matches(card.aliases, compatible, node=node)
        report.append({
            'node': node,
            'compatible': compatible,
            'matched': matched,
            'module': card.filename if matched else None,
        })
    if not report[0]['matched']:
        raise ValueError(
            'snd-soc-sprd-card.ko does not alias ' + SOUND_NODES[0][1])
    if not alias_matches(codec.aliases, 'unisoc,ump9620-audio-codec'):
        raise ValueError('snd-soc-sprd-codec-ump9620.ko lacks its UMP9620 OF alias')
    pa = _lookup(records, 'snd-soc-sprd-pa-aw87xxx')
    _, symbols = module_symbols(pa.data)
    for consumer, required in (
            (codec, ('aw87xxx_add_codec_controls',)),
            (card, ('aw87xxx_show_current_profile', 'aw87xxx_set_profile'))):
        imports, _ = module_symbols(consumer.data)
        for name in required:
            if name not in imports or '__ksymtab_' + name not in symbols or name not in symbols:
                raise ValueError(consumer.filename + ' missing AW87xxx linkage: ' + name)
        if pa.key not in {normalize_name(dep) for dep in consumer.depends}:
            raise ValueError(consumer.filename + ' missing AW87xxx module dependency')
    return report


def validate_pcm_platform_provider(records, ordered=None):
    """Select the one sprd-pcm-audio provider and report compiled conflicts."""
    if ordered is None:
        ordered = dependency_order(records)
    selected_names = {
        record.key for record in ordered
    } | {
        normalize_name(Path(record.filename).stem) for record in ordered
    }
    platform = _lookup(records, SELECTED_PCM_PLATFORM_MODULE)
    if platform.key not in selected_names:
        raise ValueError('Selected sprd-pcm-audio provider is outside the closure')
    if normalize_name(LEGACY_PCM_PLATFORM_MODULE) in selected_names:
        raise ValueError('Legacy sprd-pcm-audio provider is in the selected closure')
    for value in (PCM_PLATFORM_DRIVER, PCM_PLATFORM_COMPONENT):
        if value.encode('utf-8') not in platform.data:
            raise ValueError(
                'Selected NX302J PCM platform missing compiled strings: ' + value)
    if not alias_matches(platform.aliases, PCM_PLATFORM_BOARD_COMPATIBLE):
        raise ValueError(
            'Selected NX302J PCM platform lacks ' + PCM_PLATFORM_BOARD_COMPATIBLE)
    providers = {
        record.filename: record
        for record in records.values()
        if (b'platform:sprd-audio' in record.data and
            PCM_PLATFORM_DRIVER.encode('ascii') in record.data)
    }
    expected_providers = {
        SELECTED_PCM_PLATFORM_MODULE + '.ko',
        LEGACY_PCM_PLATFORM_MODULE + '.ko',
    }
    unexpected = sorted(set(providers) - expected_providers)
    if unexpected:
        raise ValueError(
            'Unexpected sprd-pcm-audio provider modules: ' + ', '.join(unexpected))
    legacy = records.get(normalize_name(LEGACY_PCM_PLATFORM_MODULE))
    if legacy is not None:
        for value in (PCM_PLATFORM_DRIVER, PCM_PLATFORM_COMPONENT):
            if value.encode('utf-8') not in legacy.data:
                raise ValueError(
                    'Legacy sprd-pcm-audio provider missing compiled strings: ' + value)
    return {
        'selected': platform.filename,
        'driver': PCM_PLATFORM_DRIVER,
        'component': PCM_PLATFORM_COMPONENT,
        'compatible': PCM_PLATFORM_BOARD_COMPATIBLE,
        'compiled_providers': sorted(providers),
        'excluded': (
            [legacy.filename] if legacy is not None and
            legacy.key not in selected_names else []
        ),
    }


def _sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open('rb') as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b''):
            digest.update(block)
    return digest.hexdigest()


def _sha256_stream(stream):
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b''):
        digest.update(block)
    return digest.hexdigest()


def _safe_relative_posix(raw, label):
    if not isinstance(raw, str) or not raw or '\\' in raw:
        raise ValueError('Unsafe ' + label + ' path: ' + repr(raw))
    pure = PurePosixPath(raw)
    if pure.is_absolute() or '..' in pure.parts or str(pure) != raw:
        raise ValueError('Unsafe ' + label + ' path: ' + raw)
    return pure


def _candidate_path(candidate, raw, label):
    pure = _safe_relative_posix(raw, label)
    path = (candidate / Path(*pure.parts)).resolve()
    if candidate not in path.parents:
        raise ValueError('Unsafe ' + label + ' path: ' + raw)
    return path


def _expected_source_commit():
    """Read the pinned candidate commit from the existing LTS preparation hook."""
    prepare = HERE / 'prepare-lts.py'
    if prepare.is_file():
        match = re.search(
            r"^REV\s*=\s*['\"]([0-9a-f]{40})['\"]",
            prepare.read_text(encoding='utf-8'),
            re.MULTILINE,
        )
        if match:
            return match.group(1)
    return EXPECTED_SOURCE_COMMIT


def validate_source_coverage():
    """Exercise the NX302J source patches against minimal real C anchors."""
    for label, path in SOURCE_PATCHES.items():
        if not path.is_file():
            raise ValueError('Missing NX302J audio source patch: ' + str(path))
    audio = runpy.run_path(str(SOURCE_PATCHES['codec_control_registration']))
    dapm = runpy.run_path(str(SOURCE_PATCHES['i2c_pa_power_hook']))
    with tempfile.TemporaryDirectory(prefix='nx302j-audio-source-') as folder:
        root = Path(folder)
        codec_path = root / audio['RELATIVE']
        codec_path.parent.mkdir(parents=True)
        codec_path.write_bytes((
            'static int sprd_codec_soc_probe(struct snd_soc_component *codec)\n'
            '{\n\tint ret;\n\treturn 0;\n}\n/* power down chip */\n'
            'UNCHANGED\n'
        ).encode('utf-8'))
        hook_path = root / dapm['RELATIVE']
        hook_path.parent.mkdir(parents=True)
        hook_path.write_bytes((
            'static u32 extral_iic_pa_en;\n'
            'extern int gPA_type;\n'
            'extern int aw87xxx_set_profile(int dev_index, char *profile);\n'
            'static char *aw_profile[]={"Music","Off"};\n'
            'static int hook_general_spk(int id, int on)\n'
            '{\n\tint gpio, mode;\n#if 0\nLEGACY_SYMBOL_LOOKUP\n#endif\n'
            '\tgpio = id; mode = on; return gpio + mode;\n}\n'
            'static int hook_general_spk_for_aw87xxx(int id, int on)\n'
            '{\n\tint ret;\n\tif (on) ret = aw87xxx_set_profile(0, aw_profile[0]);\n'
            '\telse ret = aw87xxx_set_profile(0, aw_profile[1]);\n\treturn ret;\n}\n'
            'static struct sprd_asoc_ext_hook_map ext_hook_arr[] = {\n'
            '{"general_speaker", hook_general_spk, EN_LEVEL},\n'
            '{"hook_general_spk_for_aw87xxx", hook_general_spk_for_aw87xxx, !EN_LEVEL},\n};\n'
            'static int sprd_asoc_card_parse_hook(struct device *dev, struct sprd_asoc_ext_hook *ext_hook)\n'
            '{\n u32 extral_iic_pa = 0;\n'
            ' if (!of_property_read_u32(np, "extral-iic-pa", &extral_iic_pa)) {\n'
            '  extral_iic_pa_en = extral_iic_pa;\n'
            '  ext_hook->ext_ctrl[BOARD_FUNC_SPK] = ext_hook_arr[BOARD_FUNC_SPK].hook;\n'
            '  return 0;\n }\n return -EINVAL;\n}\n'
        ).encode('utf-8'))

        if not audio['apply'](root):
            raise ValueError('NX302J codec patch unexpectedly reported already applied')
        if not dapm['apply'](root):
            raise ValueError('NX302J DAPM patch unexpectedly reported already applied')
        first = (codec_path.read_bytes(), hook_path.read_bytes())
        if audio['apply'](root) or dapm['apply'](root):
            raise ValueError('NX302J audio source patches are not idempotent')
        if first != (codec_path.read_bytes(), hook_path.read_bytes()):
            raise ValueError('Second NX302J audio source patch changed the source')

        codec_text = first[0].decode('utf-8')
        hook_text = first[1].decode('utf-8')
        codec_facts = audio['validate_source'](codec_text)
        hook_facts = dapm['validate_source'](hook_text)
        if 'UNCHANGED' not in codec_text or '#if 0' not in hook_text:
            raise ValueError('NX302J audio source patch damaged unrelated code')
        if not codec_text.rstrip().endswith('UNCHANGED'):
            raise ValueError('NX302J codec patch changed the surrounding source')
        legacy_codec = codec_text.replace(audio['MARKER'], audio['LEGACY_MARKERS'][0])
        audio['validate_source'](legacy_codec)

    prepare = (HERE / 'prepare-lts.py').read_text(encoding='utf-8')
    legacy_entry = bool(re.search(
        r"HERE\.parent\s*/\s*['\"]changxing60['\"]", prepare))
    return {
        'covered': True,
        'patches': {
            name: str(path.relative_to(HERE)) for name, path in SOURCE_PATCHES.items()
        },
        'codec': codec_facts,
        'dapm': hook_facts,
        'idempotent': True,
        'preserves_unrelated_source': True,
        'prepare_lts_uses_nx302j_patches': not legacy_entry,
        'note': (
            'Local NX302J source patches are covered; prepare-lts.py still imports '
            'the equivalent changxing60 hooks until that outside-scope file is updated.'
            if legacy_entry else
            'nx302j/audio.py and nx302j/audio-dapm.py are selected by prepare-lts.py.'
        ),
    }


def validate_compiled_audio(records, ordered=None):
    """Check compiled NX302J codec, AW87xxx, AGDSP and voice-PCM evidence."""
    aliases = validate_sound_aliases(records)
    if ordered is None:
        ordered = dependency_order(records)
    expected = dependency_order(records)
    if [item.filename for item in ordered] != [item.filename for item in expected]:
        raise ValueError('NX302J audio module ordering changed unexpectedly')
    if len(ordered) != len(REQUESTED_MODULES):
        raise ValueError(
            'NX302J audio closure has ' + str(len(ordered)) + ' modules, expected ' +
            str(len(REQUESTED_MODULES)))
    order_index = {}
    for index, record in enumerate(ordered):
        order_index[record.key] = index
        order_index[normalize_name(Path(record.filename).stem)] = index
    symbol_cache = {}

    def symbols(record):
        if record.filename not in symbol_cache:
            symbol_cache[record.filename] = module_symbols(record.data)
        return symbol_cache[record.filename]

    def require_imports(record, names, label):
        imported, _ = symbols(record)
        missing = [name for name in names if name not in imported]
        if missing:
            raise ValueError(label + ' missing imports: ' + ', '.join(missing))

    def require_defined(record, names, label, *, exported=False):
        _, defined = symbols(record)
        required = list(names)
        if exported:
            required.extend('__ksymtab_' + name for name in names)
        missing = [name for name in required if name not in defined]
        if missing:
            raise ValueError(label + ' missing symbols: ' + ', '.join(missing))

    def require_strings(record, values, label):
        missing = [value for value in values if value.encode('utf-8') not in record.data]
        if missing:
            raise ValueError(label + ' missing compiled strings: ' + ', '.join(missing))

    def require_dependency(consumer, dependency, label):
        if dependency.key not in {normalize_name(item) for item in consumer.depends}:
            raise ValueError(label + ' missing dependency on ' + dependency.filename)

    codec = _lookup(records, 'snd-soc-sprd-codec-ump9620')
    card = _lookup(records, 'snd-soc-sprd-card')
    pa = _lookup(records, 'snd-soc-sprd-pa-aw87xxx')
    if not alias_matches(codec.aliases, 'unisoc,ump9620-audio-codec'):
        raise ValueError('Real UMP9620 codec has no matching OF alias')
    require_defined(
        codec,
        ('sprd_codec_soc_probe', 'sprd_codec_snd_controls'),
        'Real UMP9620 codec',
    )
    require_imports(
        codec, ('aw87xxx_add_codec_controls',), 'Real UMP9620 codec')
    require_dependency(codec, pa, 'Real UMP9620 codec')

    pa_symbols = (
        'aw87xxx_add_codec_controls',
        'aw87xxx_show_current_profile',
        'aw87xxx_set_profile',
    )
    require_defined(pa, pa_symbols, 'AW87xxx PA', exported=True)
    require_imports(
        pa, ('request_firmware', 'release_firmware'), 'AW87xxx PA firmware loader')
    require_strings(
        pa,
        ('aw87xxx_profile_switch_%d', 'Off', 'Music', 'Receiver', 'aw87xxx_acf.bin'),
        'AW87xxx PA',
    )
    require_imports(
        card,
        ('aw87xxx_show_current_profile', 'aw87xxx_set_profile'),
        'NX302J sound card AW87xxx hook',
    )
    require_dependency(card, pa, 'NX302J sound card AW87xxx hook')
    require_defined(
        card,
        ('hook_general_spk', 'extral_iic_pa_en'),
        'NX302J sound card AW87xxx hook',
    )
    require_strings(
        card, ('Music', 'Off'), 'NX302J sound card AW87xxx hook')

    agdsp_names = (
        'unisoc-mailbox', 'sprd_power_manager', 'sipc-core', 'agdsp_pd',
        'audio_mem', 'audio_sipc', 'sprd_audcp_boot', 'sprd_audcp_dvfs',
        'mcdt_hw_r2p0', 'sprd_apipe', 'audio-pipe', 'audio-dsp-dump',
        'voice_trigger_irq',
    )
    agdsp = {}
    for name in agdsp_names:
        record = _lookup(records, name)
        agdsp[normalize_name(name)] = record
        if record.key not in order_index:
            raise ValueError('AGDSP closure omitted module: ' + record.filename)
    sipc = agdsp['sipc_core']
    agdsp_pd = agdsp['agdsp_pd']
    audio_sipc = agdsp['audio_sipc']
    audcp_boot = agdsp['sprd_audcp_boot']
    audio_mem = agdsp['audio_mem']
    require_defined(
        sipc,
        ('smsg_ch_open', 'smsg_recv', 'smsg_send', 'smsg_ch_close'),
        'AGDSP sipc-core',
        exported=True,
    )
    require_imports(
        agdsp_pd,
        ('smsg_ch_open', 'smsg_recv', 'smsg_send', 'smsg_ch_close',
         'mbox_send_message'),
        'AGDSP power domain',
    )
    require_defined(
        agdsp_pd,
        ('agdsp_set_mboxchan', 'agdsp_can_access'),
        'AGDSP power domain',
        exported=True,
    )
    require_dependency(agdsp_pd, sipc, 'AGDSP power domain')
    require_imports(
        audio_sipc,
        ('agdsp_set_mboxchan', 'mbox_request_channel', 'mbox_send_message'),
        'AGDSP audio_sipc',
    )
    require_defined(
        audio_sipc,
        ('aud_send_cmd', 'aud_get_aud_ipc_smsg_addr',
         'aud_get_aud_ipc_smsg_para_addr'),
        'AGDSP audio_sipc',
        exported=True,
    )
    require_strings(
        audio_sipc,
        ('out,cmd =%d id:%d ret-value:%d,repeat_count=%d',
         'failed to get command(%d), ret=%d'),
        'AGDSP audio_sipc command protocol',
    )
    require_dependency(audio_sipc, agdsp_pd, 'AGDSP audio_sipc')
    require_dependency(audio_sipc, audio_mem, 'AGDSP audio_sipc')
    require_imports(
        audcp_boot,
        ('aud_get_aud_ipc_smsg_addr', 'aud_get_aud_ipc_smsg_para_addr',
         'audio_mem_alloc'),
        'AGDSP boot loader',
    )
    require_defined(
        audcp_boot,
        ('agdsp_store', 'start_store', 'stop_store', 'status_show'),
        'AGDSP boot loader',
    )
    require_dependency(audcp_boot, audio_sipc, 'AGDSP boot loader')
    require_dependency(audcp_boot, audio_mem, 'AGDSP boot loader')
    require_defined(
        audio_mem, ('audio_mem_alloc',), 'AGDSP audio_mem', exported=True)
    if not (order_index['sipc_core'] < order_index['agdsp_pd'] <
            order_index['audio_sipc'] < order_index['sprd_audcp_boot']):
        raise ValueError('AGDSP modules are not in dependency-first order')

    platform_report = validate_pcm_platform_provider(records, ordered)

    vbc_fe = _lookup(records, 'snd-soc-sprd-vbc-fe')
    vbc_v4 = _lookup(records, 'snd-soc-sprd-vbc-v4')
    routing = _lookup(records, 'sprd-platform-pcm-routing')
    voice_ids = (
        'FE_DAI_ID_VOICE', 'FE_DAI_VOICE_C', 'FE_DAI_VOICE_P',
        'FE_IF_VOICE_C', 'FE_IF_VOICE_P', 'FE_IF_VOICE_PCM_P',
        'FE_DAI_ID_VOICE_CAPTURE', 'FE_DAI_VOICE_CAP_C',
    )
    require_strings(vbc_fe, voice_ids, 'FE_ST_VOICE VBC front end')
    require_defined(
        vbc_fe,
        ('pcm_voice_play_mcdt', 'vbc_pcm_voice_capture_mcdt'),
        'FE_ST_VOICE VBC front end',
    )
    require_defined(
        vbc_v4,
        ('scene_voice_pcm_startup', 'scene_voice_capture_startup',
         'scene_voice_startup', 'voice_pcm_ops'),
        'FE_ST_VOICE VBC backend',
    )
    require_strings(
        routing,
        ('FE_IF_VOICE_P', 'FE_IF_VOICE_C', 'S_VOICE_P_CODEC', 'S_VOICE_C_CODEC'),
        'FE_ST_VOICE PCM routing',
    )
    literal_modules = [
        record.filename for record in ordered if b'FE_ST_VOICE' in record.data
    ]
    return {
        'closure_modules': len(ordered),
        'real_codec': {
            'module': codec.filename,
            'of_alias': 'unisoc,ump9620-audio-codec',
            'probe_symbols': ['sprd_codec_soc_probe', 'sprd_codec_snd_controls'],
            'aw87xxx_registration': 'aw87xxx_add_codec_controls',
        },
        'aw87xxx': {
            'exports': list(pa_symbols),
            'card_imports': ['aw87xxx_show_current_profile', 'aw87xxx_set_profile'],
            'profiles': ['Off', 'Receiver', 'Music'],
            'firmware': 'aw87xxx_acf.bin',
        },
        'agdsp': {
            'modules': [agdsp[normalize_name(name)].filename for name in agdsp_names],
            'command': 'aud_send_cmd',
            'power_domain': 'agdsp_pd',
            'firmware_loader': 'sprd_audcp_boot',
        },
        'pcm_platform': platform_report,
        'fe_st_voice': {
            'compiled_capability': True,
            'literal_required': False,
            'literal_present': bool(literal_modules),
            'literal_in_audio_modules': literal_modules,
            'runtime_enumeration': 'not_verified',
            'note': 'FE_ST_VOICE is a runtime PCM name; modules use voice DAI/pcm symbols.',
        },
        'sound_nodes': aliases,
    }


def validate_candidate(candidate, *, release=None, modules=None, config=None):
    """Verify an offline LTS candidate's manifest, hashes and tar membership."""
    candidate = Path(candidate).resolve()
    if not candidate.is_dir():
        raise ValueError('Candidate directory does not exist: ' + str(candidate))
    required = (
        'baseline.json', 'container-support.json', 'SHA256SUMS',
        'kernel.release', 'config', 'modules.tar',
    )
    for name in required:
        path = candidate / name
        if not path.is_file():
            raise ValueError('Incomplete NX302J candidate: missing ' + name)

    release_text = (candidate / 'kernel.release').read_text(encoding='utf-8').strip()
    if not release_text:
        raise ValueError('Candidate kernel.release is empty')
    if release is not None and release_text != str(release):
        raise ValueError(
            'Candidate kernel.release ' + release_text + ' does not match ' + str(release))

    baseline_path = candidate / 'baseline.json'
    try:
        baseline = json.loads(baseline_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('Cannot read candidate baseline.json: ' + str(exc)) from exc
    if not isinstance(baseline, dict) or baseline.get('profile') != BOARD:
        raise ValueError('Candidate baseline profile is not nx302j')
    commit = baseline.get('source_commit')
    expected_commit = _expected_source_commit()
    if not isinstance(commit, str) or not re.fullmatch(r'[0-9a-f]{40}', commit):
        raise ValueError('Candidate baseline has invalid source_commit')
    if commit != expected_commit:
        raise ValueError(
            'Candidate source_commit ' + commit + ' does not match LTS baseline ' +
            expected_commit)
    digest = baseline.get('sha256')
    if not isinstance(digest, str) or not re.fullmatch(r'[0-9a-f]{64}', digest):
        raise ValueError('Candidate baseline has invalid config input sha256')

    sums = {}
    for line_number, raw in enumerate(
            (candidate / 'SHA256SUMS').read_text(encoding='utf-8').splitlines(), 1):
        if not raw.strip():
            continue
        match = re.fullmatch(r'([0-9a-fA-F]{64}) [ *](.+)', raw.rstrip())
        if not match:
            raise ValueError('Malformed candidate SHA256SUMS line ' + str(line_number))
        name = match.group(2)
        _safe_relative_posix(name, 'SHA256SUMS')
        if name in sums:
            raise ValueError('Duplicate candidate SHA256SUMS entry: ' + name)
        sums[name] = match.group(1).lower()
    if not sums:
        raise ValueError('Candidate SHA256SUMS is empty')
    for name in ('config', 'modules.tar'):
        if name not in sums:
            raise ValueError('Candidate SHA256SUMS omits ' + name)
    for name, expected in sums.items():
        path = _candidate_path(candidate, name, 'SHA256SUMS')
        if not path.is_file():
            raise ValueError('Candidate SHA256SUMS file is missing: ' + name)
        actual = _sha256_file(path)
        if actual != expected:
            raise ValueError('Candidate SHA256SUMS mismatch: ' + name)

    support_path = candidate / 'container-support.json'
    try:
        support = json.loads(support_path.read_text(encoding='utf-8'))
    except (OSError, UnicodeError, json.JSONDecodeError) as exc:
        raise ValueError('Cannot read candidate container-support.json: ' + str(exc)) from exc
    if not isinstance(support, dict):
        raise ValueError('Candidate container-support.json is not an object')
    if support.get('release') != release_text:
        raise ValueError('Candidate container-support release mismatch')
    support_hashes = support.get('sha256')
    if not isinstance(support_hashes, dict) or not support_hashes:
        raise ValueError('Candidate container-support.json has no file hashes')

    module_hashes = {}
    top_hashes = {}
    for raw_name, expected in support_hashes.items():
        pure = _safe_relative_posix(raw_name, 'container-support')
        if not isinstance(expected, str) or not re.fullmatch(r'[0-9a-f]{64}', expected):
            raise ValueError('Invalid container-support digest for ' + raw_name)
        if pure.parts[0] == 'modules' and len(pure.parts) == 2 and pure.suffix == '.ko':
            module_hashes[pure.name] = expected
        elif len(pure.parts) == 1:
            top_hashes[raw_name] = expected
        else:
            raise ValueError('Unexpected container-support entry: ' + raw_name)
    for raw_name, expected in top_hashes.items():
        path = candidate / raw_name
        if not path.is_file():
            raise ValueError('Candidate top-level file is missing: ' + raw_name)
        if _sha256_file(path) != expected:
            raise ValueError('Candidate container-support hash mismatch: ' + raw_name)
    if 'modules.tar' not in sums or sums['modules.tar'] != support_hashes.get('modules.tar'):
        raise ValueError('Candidate manifests disagree on modules.tar digest')

    archive_digests = {}
    archive_prefix = PurePosixPath('lib', 'modules', release_text)
    try:
        with tarfile.open(candidate / 'modules.tar', 'r:*') as archive:
            for member in archive.getmembers():
                if member.isdir():
                    continue
                if not member.isfile():
                    raise ValueError(
                        'Candidate modules.tar contains non-regular member: ' + member.name)
                pure = _safe_relative_posix(member.name, 'modules.tar')
                if pure.parent != archive_prefix or pure.suffix != '.ko':
                    raise ValueError(
                        'Candidate modules.tar member is outside module root: ' + member.name)
                if pure.name in archive_digests:
                    raise ValueError(
                        'Duplicate candidate module tar member: ' + pure.name)
                if member.size > MAX_MODULE_BYTES:
                    raise ValueError('Candidate module exceeds size limit: ' + pure.name)
                stream = archive.extractfile(member)
                if stream is None:
                    raise ValueError('Cannot read candidate module: ' + pure.name)
                archive_digests[pure.name] = _sha256_stream(stream)
    except (tarfile.TarError, OSError) as exc:
        raise ValueError('Cannot read candidate modules.tar: ' + str(exc)) from exc
    if set(archive_digests) != set(module_hashes):
        raise ValueError(
            'Candidate container-support module list does not match modules.tar')
    for name, expected in module_hashes.items():
        if archive_digests[name] != expected:
            raise ValueError('Candidate modules.tar member hash mismatch: ' + name)

    flat_dir = candidate / 'modules'
    if flat_dir.exists():
        if not flat_dir.is_dir():
            raise ValueError('Candidate modules path is not a directory')
        for path in sorted(flat_dir.iterdir()):
            if not path.is_file() or path.suffix != '.ko':
                raise ValueError('Unexpected candidate modules entry: ' + path.name)
            if path.name not in module_hashes:
                raise ValueError(
                    'Candidate flat module is not in container-support: ' + path.name)
            if _sha256_file(path) != module_hashes[path.name]:
                raise ValueError('Candidate flat module hash mismatch: ' + path.name)

    config_path = candidate / 'config'
    if config is not None and Path(config).resolve() != config_path.resolve():
        raise ValueError('Candidate config path does not match --candidate')
    if modules is not None and Path(modules).resolve() != (candidate / 'modules.tar').resolve():
        raise ValueError('Candidate modules path does not match --candidate')
    config_report = validate_config(config_path.read_bytes())
    return {
        'release': release_text,
        'profile': BOARD,
        'source_commit': commit,
        'config_input_sha256': digest,
        'sha256sums_verified': len(sums),
        'container_files_verified': len(top_hashes),
        'tar_members_verified': len(archive_digests),
        'flat_modules_verified': (
            len([p for p in flat_dir.iterdir() if p.is_file()])
            if flat_dir.is_dir() else 0
        ),
        'config': config_report,
    }


def _text(path, label, max_bytes=MAX_SHARED_BYTES):
    path = Path(path)
    try:
        data = path.read_bytes()
    except OSError as exc:
        raise ValueError('Cannot read ' + label + ' (' + str(path) + '): ' + str(exc)) from exc
    if len(data) > max_bytes:
        raise ValueError(label + ' exceeds size limit: ' + str(path))
    try:
        return data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
    except UnicodeError as exc:
        raise ValueError(label + ' is not UTF-8: ' + str(path)) from exc


def _strict_text(path, label, max_bytes=MAX_FIRMWARE_BYTES):
    text = _text(path, label, max_bytes=max_bytes)
    return text


def _replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise ValueError('Unexpected upstream ' + label + ' anchor count ' + str(count))
    return text.replace(old, new, 1)


def _shell_module_list(names):
    lines = []
    for index in range(0, len(names), 4):
        lines.append(' '.join(names[index:index + 4]))
    return 'MODULES="' + '\n'.join(lines) + '"'


def build_service(ordered):
    """Adapt the upstream e5-audio-dsp to the real NX302J module closure."""
    names = [record.filename[:-3] for record in ordered]
    text = _strict_text(UPSTREAM_DSP, 'upstream e5-audio-dsp', max_bytes=MAX_SHARED_BYTES)
    if not text.startswith('#!/bin/sh\n'):
        raise ValueError('Unexpected upstream e5-audio-dsp header')
    text = text.replace(
        "Bring up the E5's Unisoc sound card",
        "Bring up the NX302J Unisoc sound card (6.18 NX302J integration)", 1)
    text = _replace_once(
        text,
        '#   e5-audio-dsp load      modprobe the 24 vendor audio modules, bind the card',
        '#   e5-audio-dsp load      modprobe the ' + str(len(names)) +
        ' NX302J modules, bind the card',
        'e5-audio-dsp header')
    start = text.index('# And unlike the F50, this device carries its own AGDSP image:')
    end = text.index('\n#\n# There is no request_firmware()', start)
    text = text[:start] + (
        '# NX302J uses its own UFS l_agdsp_a image.  Offline staging places it at\n'
        '# $FW when supplied; otherwise this script only checks the named UFS link.'
    ) + text[end:]
    text = _replace_once(
        text,
        'PART_BYNAME=/dev/block/by-name/l_agdsp_a\n'
        'PART_FALLBACK=/dev/mmcblk0p26\n',
        'PART_BYNAME=/dev/block/by-name/l_agdsp_a\n',
        'e5-audio-dsp UFS fallback')
    start = text.index('# Dependency-ordered, but modprobe pulls')
    end = text.index('MODULES="', start)
    close = text.index('"', end + len('MODULES="'))
    text = text[:start] + (
        '# Dependency order comes from the compiled modules\' own .modinfo records.\n'
        '# The list contains the sipc-core support modules and excludes the\n'
        '# unselected PDM v2 module from the candidate build.\n'
    ) + _shell_module_list(names) + text[close + 1:]
    text = _replace_once(
        text,
        '    amixer -q -c 0 cset name=SYS_IIS0 vbc_iis3 || return 1\n'
        '    card=$(awk \'/sprdphone/ {print $1; exit}\' /proc/asound/cards 2>/dev/null)\n'
        '    [ -n "$card" ] || { echo "no sprdphone card" >&2; return 1; }\n',
        '    card=$(awk \'/sprdphone/ {print $1; exit}\' /proc/asound/cards 2>/dev/null)\n'
        '    [ -n "$card" ] || { echo "no sprdphone card" >&2; return 1; }\n'
        '    amixer -q -c "$card" cset name=SYS_IIS0 vbc_iis3 || return 1\n',
        'e5-audio-dsp SYS_IIS0 card lookup')
    text = _replace_once(
        text,
        '    for p in "$PART_BYNAME" "$PART_FALLBACK"; do\n',
        '    for p in "$PART_BYNAME"; do\n',
        'e5-audio-dsp firmware partition loop')
    text = text.replace('l_agdsp_a', 'l_agdsp_b')
    text = _replace_once(text, 'bs=1M count=6', 'bs=4096 count=1536', 'UFS block size')
    text = _replace_once(text, '    if [ -n "${1:-}" ]; then\n        room=',
        '    [ -n "${1:-}" ] && [ "${2:-}" = ' + str(AGDSP_B_SIZE) + ' ] || exit 1\n'
        '    [ "$(wc -c < "$FW")" = ' + str(AGDSP_B_SIZE) + ' ] || exit 1\n'
        '    [ "$(head -c 11 "$FW")" = SharkL5_AUD ] || exit 1\n'
        "    [ \"$(sha256sum \"$FW\" 2>/dev/null | awk '{print $1}')\" = '" +
        AGDSP_B_SHA256 + "' ] || {\n"
        '        echo "unexpected NX302J AGDSP B SHA-256: $FW" >&2\n'
        '        exit 1\n'
        '    }\n'
        '    if [ -n "${1:-}" ]; then\n        room=', 'AGDSP reserved memory')
    text = _replace_once(
        text,
        '    if [ -f /run/e5-audio-dsp.started ] && dsp_running; then\n'
        '        echo "the DSP is already running"; do_profiles "$prof_mode"; set_routes; exit 0\n'
        '    fi\n',
        '    if [ -f /run/e5-audio-dsp.started ] && dsp_running && dsp_alive; then\n'
        '        echo "the DSP is already running"; do_profiles "$prof_mode"; set_routes; exit 0\n'
        '    fi\n',
        'e5-audio-dsp stale startup marker')
    text = _replace_once(
        text,
        '            0) echo "wrote $FW ($(wc -c < "$FW") bytes); the power domain comes up on demand"\n'
        '               dsp_alive && echo "and the DSP answered a command on the first try" ||\n'
        '                   echo "but the core is not answering -- see dmesg for \'failed to get command\'" ;;\n',
        '            0) echo "wrote $FW ($(wc -c < "$FW") bytes); the power domain comes up on demand"\n'
        '               if dsp_alive; then\n'
        '                   do_profiles "$prof_mode"\n'
        '                   echo "and the DSP answered a command on the first try"\n'
        '               else\n'
        '                   echo "but the core is not answering -- see dmesg for \'failed to get command\'"\n'
        '                   exit 1\n'
        '               fi ;;\n',
        'NX302J DSP profile retry')
    if 'mmcblk0p26' in text or 'snd-soc-sprd-pdm-r2p0' in text:
        raise ValueError('Adapted service still contains E5-only audio assumptions')
    return text


def build_systemd_service(count):
    text = _strict_text(UPSTREAM_SERVICE, 'upstream e5-audio.service')
    text = _replace_once(
        text,
        'Description=E5 Unisoc sound card and audio DSP (sprdphone-sc2730)',
        'Description=NX302J Unisoc sound card and audio DSP (sprdphone-sc2730)',
        'e5-audio.service description')
    text = _replace_once(
        text,
        '# modprobe the 24 vendor audio modules, register the card, write the AGDSP image',
        '# modprobe the ' + str(count) + ' NX302J audio modules, register the card, write the AGDSP image',
        'e5-audio.service module count')
    return text


def build_modprobe():
    """Keep the compiled legacy platform provider from being autoloaded."""
    text = _strict_text(UPSTREAM_MODPROBE, 'upstream e5-audio.conf')
    if text and not text.endswith('\n'):
        text += '\n'
    return text + (
        '\n# NX302J: both this module and snd-soc-sprd-platform register the\n'
        '# platform_driver name sprd-pcm-audio.  The selected provider is\n'
        '# sprd-dmaengine-pcm, whose OF table matches unisoc,sharkl5-pcm-platform.\n'
        'blacklist ' + LEGACY_PCM_PLATFORM_MODULE + '\n'
    )


def _validate_modprobe(text):
    lines = [line.strip() for line in text.splitlines()]
    blocked = 'blacklist ' + LEGACY_PCM_PLATFORM_MODULE
    if lines.count(blocked) != 1:
        raise ValueError('Generated NX302J modprobe policy does not blacklist legacy PCM')
    for module in (SELECTED_PCM_PLATFORM_MODULE, PCM_PLATFORM_COMPONENT):
        if 'blacklist ' + module in lines:
            raise ValueError('Generated NX302J modprobe policy blocks selected PCM')
    return {
        'selected': SELECTED_PCM_PLATFORM_MODULE,
        'blacklisted': LEGACY_PCM_PLATFORM_MODULE,
    }


def _resolve_root(root):
    path = Path(root)
    try:
        resolved = path.resolve(strict=True)
    except OSError as exc:
        raise ValueError('Offline root does not exist: ' + str(path)) from exc
    if not resolved.is_dir():
        raise ValueError('Offline root is not a directory: ' + str(path))
    if resolved == Path(resolved.anchor):
        raise ValueError('Refusing to stage into a filesystem root: ' + str(resolved))
    return resolved


def _safe_entry(root, relative, *, allow_missing=False):
    current = root
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Unsafe offline-root path: ' + relative.as_posix())
    for part in relative.parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            if allow_missing:
                return current
            raise ValueError('Missing offline-root entry: ' + relative.as_posix())
        if stat.S_ISLNK(info.st_mode):
            raise ValueError('Refusing symlink in offline-root path: ' + relative.as_posix())
    resolved = current.resolve(strict=False)
    if resolved != root and root not in resolved.parents:
        raise ValueError('Path escapes offline root: ' + relative.as_posix())
    return current


def _safe_destination(root, relative):
    relative = Path(relative)
    if relative.is_absolute() or '..' in relative.parts:
        raise ValueError('Unsafe offline-root path: ' + relative.as_posix())
    current = root
    for part in relative.parent.parts:
        current = current / part
        try:
            info = current.lstat()
        except FileNotFoundError:
            return root / relative
        if stat.S_ISLNK(info.st_mode):
            raise ValueError(
                'Refusing symlink in offline-root path: ' + relative.as_posix())
        if not stat.S_ISDIR(info.st_mode):
            raise ValueError(
                'Offline-root parent is not a directory: ' + relative.as_posix())
    return root / relative


def _check_profile(root):
    path = _safe_entry(root, PROFILE_PATH)
    info = path.lstat()
    if not stat.S_ISREG(info.st_mode):
        raise ValueError('NX302J device profile is not a regular file')
    try:
        profile = path.read_text(encoding='utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise ValueError('Cannot read NX302J device profile') from exc
    if profile != BOARD:
        raise ValueError(
            'Audio profile belongs to another board: ' +
            (profile or '<empty>') + '; expected ' + BOARD)


def _read_existing_or(root, relative, fallback, label):
    destination = _safe_entry(root, relative, allow_missing=True)
    if destination.exists():
        info = destination.lstat()
        if not stat.S_ISREG(info.st_mode):
            raise ValueError(label + ' destination is not a regular file: ' +
                             relative.as_posix())
        return destination.read_bytes()
    return Path(fallback).read_bytes()


def _manifest_bytes():
    value = runpy.run_path(str(BUILD_SCREEN))['route_manifest']()
    if isinstance(value, str):
        value = value.encode('utf-8')
    if not isinstance(value, (bytes, bytearray)):
        raise ValueError('Shared route_manifest() did not return bytes or text')
    return bytes(value)


def _audio_stage():
    return runpy.run_path(str(AUDIO_STAGE))['stage_audio']


def _xml_control(data, path, label):
    try:
        root = ET.fromstring(data)
    except ET.ParseError as exc:
        raise ValueError('Invalid ' + label + ' XML: ' + str(exc)) from exc
    node = root.find(path)
    if node is None:
        raise ValueError('Missing ' + label + ' path: ' + path)
    return node


def _integer(value, label):
    try:
        return int(value, 0)
    except (TypeError, ValueError) as exc:
        raise ValueError('Invalid ' + label + ': ' + repr(value)) from exc


def _validate_generated_audio(shadow, blobs):
    """Validate real audio-stage outputs inside a temporary shadow root."""
    pga = blobs[INPUT_PATHS['pga']]
    audio_config = blobs[INPUT_PATHS['config']]
    codec = blobs[INPUT_PATHS['codec']]
    levels_node = _xml_control(audio_config, 'voice_volume', 'NX302J audio config')
    steps = _integer(levels_node.get('levels'), 'NX302J voice_volume levels')
    if not 1 <= steps <= 15:
        raise ValueError('Generated NX302J voice volume steps are out of range')

    expected_gains = {}
    for device, band, mode in (
            ('Handset', 'NB1', '0'), ('Handset', 'WB1', '2'),
            ('Handset', 'SWB1', '4'), ('Handset', 'FB1', '5'),
            ('Handsfree', 'NB1', '7'), ('Handsfree', 'WB1', '9'),
            ('Handsfree', 'SWB1', '11'), ('Handsfree', 'FB1', '12')):
        curve = _xml_control(
            pga,
            'Audio/' + device + '/' + band + '/VBC_DAC1_DG',
            'NX302J voice PGA',
        )
        values = []
        for index in range(1, 16):
            node = curve.find('volume' + str(index))
            if node is None:
                raise ValueError('Missing NX302J voice PGA entry')
            values.append(_integer(node.get('val'), 'NX302J voice PGA gain'))
        expected_gains[mode] = min(values)

    maximum = _integer(
        _xml_control(
            pga, 'Music/Handsfree/Playback/VBC_DAC0_DG/volume0',
            'NX302J media PGA',
        ).get('val'),
        'NX302J media maximum',
    )
    ao = _integer(
        _xml_control(
            codec, 'Music/Handsfree/Playback/ao_playback_volume/volume6',
            'NX302J codec AO gain',
        ).get('val'),
        'NX302J codec AO gain',
    )
    dac = _integer(
        _xml_control(
            codec, 'Music/Handsfree/Playback/dacs_playback_volume/volume6',
            'NX302J codec DAC gain',
        ).get('val'),
        'NX302J codec DAC gain',
    )
    headset_adc1 = _integer(
        _xml_control(
            codec, 'Music/Headset/Record/adc1_capture_volume',
            'NX302J headset ADC1 gain',
        ).get('val'),
        'NX302J headset ADC1 gain',
    )
    headset_adc2 = _integer(
        _xml_control(
            codec, 'Music/Headset/Record/adc2_capture_volume',
            'NX302J headset ADC2 gain',
        ).get('val'),
        'NX302J headset ADC2 gain',
    )
    if (not (1 <= maximum <= 127 and 0 <= ao <= 7 and 0 <= dac <= 3) or
            not 0 <= headset_adc1 <= 7 or not 0 <= headset_adc2 <= 7):
        raise ValueError('Generated NX302J codec/media gain is out of range')

    media = (shadow / MEDIA_MAX_PATH).read_bytes()
    if media != (str(maximum) + '\n').encode('ascii'):
        raise ValueError('Staged NX302J media maximum does not match factory PGA')

    wiring = (shadow / Path('etc/e5/receiver-wiring')).read_text(encoding='utf-8').strip()
    if wiring != 'aol':
        raise ValueError('Staged NX302J receiver wiring mismatch')

    routes = json.loads((shadow / ROUTE_MANIFEST).read_text(encoding='utf-8'))
    receiver = routes.get('RECEIVER_AOL', {})
    if (receiver.get('aw87xxx_profile_switch_0') != 'Receiver' or
            receiver.get('Earpiece Function') != 'off' or
            receiver.get('EAR_HPL Mixer DACHPL Switch') != 'off' or
            receiver.get('HPL EAR Sel') != 'HPL' or
            receiver.get('AOL EAR Sel') != 'AOL' or
            receiver.get('Speaker Function') != '1'):
        raise ValueError('Staged NX302J receiver route/PA profile mismatch')
    speaker = routes.get('SPEAKER', {})
    if (speaker.get('aw87xxx_profile_switch_0') != 'Music' or
            speaker.get('Earpiece Function') != 'off' or
            speaker.get('Speaker Function') != '1'):
        raise ValueError('Staged NX302J speaker route/PA profile mismatch')
    voice = routes.get('VOICE_VOLUME')
    if not isinstance(voice, dict) or voice.get('steps') != steps:
        raise ValueError('Staged NX302J VOICE_VOLUME step count mismatch')
    gains = voice.get('dac_gain')
    if gains != expected_gains:
        raise ValueError('Staged NX302J VOICE_VOLUME gain table mismatch')

    volume = (shadow / SHARED_VOLUME).read_text(encoding='utf-8')
    if ('MAX=15\n' not in volume or
            'HW_MAX=$(cat /lib/firmware/nx302j-media-max) || exit 1' not in volume or
            'HW_MAX - (MAX - $1) * 2' not in volume or
            '&& g=$HW_MAX' not in volume or
            '39 - (MAX - $1) * 2' in volume or '&& g=39' in volume):
        raise ValueError('Staged NX302J e5-volume HW_MAX gate failed')

    ucm = (shadow / SHARED_UCM).read_text(encoding='utf-8')
    required_ucm = (
        "name='VBC DAC0 DG Set' " + str(maximum) + ',' + str(maximum),
        "name='AO Gain AO Playback Volume' " + str(ao),
        "name='DAC Gain DAC Playback Volume' " + str(dac),
        'SectionDevice."Speaker"',
        'SectionDevice."Earpiece"',
        'SectionDevice."Headphones"',
        'SectionDevice."Headset Mic"',
        'JackControl "Headset Jack"',
        "name='AOL EAR Sel' AOL",
        "name='HeadPhone Function' on",
        "name='HP_3P_CROSSTALK_EN' on",
        "name='HP_4P_CROSSTALK_EN' on",
        "name='HP_3P_CROSSTALK_GAIN' 16400,16400",
        "name='HP_4P_CROSSTALK_GAIN' 16400,16400",
        "name='ADC_1 Gain ADC_1 Capture Volume' " + str(headset_adc1),
        "name='ADC_2 Gain ADC_2 Capture Volume' " + str(headset_adc2),
    )
    for item in required_ucm:
        if item not in ucm:
            raise ValueError('Staged NX302J UCM gate missing: ' + item)
    if '39,39' in ucm:
        raise ValueError('Staged NX302J UCM retained the donor media ceiling')
    return {
        'voice_volume': {'steps': steps, 'dac_gain': gains},
        'media_max': maximum,
        'codec_gains': {
            'ao': ao, 'dac': dac,
            'headset_adc1': headset_adc1, 'headset_adc2': headset_adc2,
        },
        'pa_profiles': {
            'RECEIVER_AOL': 'Receiver', 'SPEAKER': 'Music',
        },
        'receiver_wiring': 'aol',
        'volume_script': 'HW_MAX from nx302j-media-max',
        'ucm': [
            'VBC DAC0 DG Set', 'AO Gain', 'DAC Gain',
            'Speaker', 'Earpiece', 'Headphones', 'Mic', 'Headset Mic',
        ],
    }


def _validate_service_payload(service_text, ordered):
    """Gate the generated audio service before it can be staged."""
    expected_names = [record.filename[:-3] for record in ordered]
    if 'MODULES="' not in service_text:
        raise ValueError('Generated NX302J audio service has no module list')
    modules_line = service_text.split('MODULES="', 1)[1].split('"', 1)[0]
    if modules_line.split() != expected_names:
        raise ValueError('Generated NX302J audio service module order mismatch')
    required = (
        'PART_BYNAME=/dev/block/by-name/l_agdsp_b',
        'bs=4096 count=1536',
        'wc -c < "$FW")" = ' + str(AGDSP_B_SIZE),
        'SharkL5_AUD',
        AGDSP_B_SHA256,
        'aud_send_cmd out,cmd',
        'failed to get command',
    )
    for item in required:
        if item not in service_text:
            raise ValueError('Generated NX302J audio service gate missing: ' + item)
    checks = (
        (AGDSP_B_SHA256, 'echo 1 > "$BOOT/stop"', 'AGDSP SHA check before stop'),
        ('echo 1 > "$BOOT/stop"', 'dd if="$FW" of="$BOOT/agdsp"', 'stop before image write'),
        ('dd if="$FW" of="$BOOT/agdsp"', 'echo 1 > "$BOOT/start"', 'image write before start'),
    )
    for before, after, label in checks:
        if service_text.find(before) < 0 or service_text.find(after) < 0:
            raise ValueError('Generated NX302J audio service ordering failed: ' + label)
        if service_text.index(before) >= service_text.index(after):
            raise ValueError('Generated NX302J audio service ordering failed: ' + label)
    if 'mmcblk0p26' in service_text or 'snd-soc-sprd-pdm-r2p0' in service_text:
        raise ValueError('Generated NX302J audio service retained donor assumptions')
    return {
        'modules': len(expected_names),
        'agdsp_size': AGDSP_B_SIZE,
        'agdsp_sha256': AGDSP_B_SHA256,
        'order': 'verify -> stop -> dd -> start',
        'command_probe': 'aud_send_cmd / failed to get command',
    }


def _validate_shadow_modules(shadow, ordered, release):
    module_root = shadow / 'lib/modules' / release
    audio_dir = module_root / 'audio'
    audio_dir.mkdir(parents=True, exist_ok=True)
    for record in ordered:
        (audio_dir / record.filename).write_bytes(record.data)
    payloads = _module_payloads(ordered, release)
    for name, text in payloads.items():
        (module_root / name).write_text(text, encoding='utf-8', newline='\n')
    expected_order = ['audio/' + record.filename for record in ordered]
    if payloads['modules.order'].splitlines() != expected_order:
        raise ValueError('Shadow NX302J modules.order does not match module closure')
    dep_lines = {
        line.split(':', 1)[0]: line.split(':', 1)[1].strip()
        for line in payloads['modules.dep'].splitlines()
    }
    if set(dep_lines) != {'audio/' + record.filename for record in ordered}:
        raise ValueError('Shadow NX302J modules.dep does not cover the audio closure')
    for record in ordered:
        path = 'audio/' + record.filename
        expected_deps = []
        lookup = {}
        for item in ordered:
            lookup[normalize_name(Path(item.filename).stem)] = item
            lookup[item.key] = item
        for dependency in record.depends:
            target = lookup.get(normalize_name(dependency))
            if target is None:
                raise ValueError('Shadow NX302J dependency missing: ' + dependency)
            expected_deps.append('audio/' + target.filename)
        if dep_lines[path].split() != expected_deps:
            raise ValueError('Shadow NX302J modules.dep mismatch for ' + record.filename)
    if ('alias of:N*T*Cunisoc,vbc-v4-codec-sc2730 snd_soc_sprd_card'
            not in payloads['modules.alias']):
        raise ValueError('Shadow NX302J modules.alias misses sound@0')
    return {
        'directory': 'lib/modules/' + release + '/audio',
        'modules': len(ordered),
        'indexes': ['modules.order', 'modules.dep', 'modules.alias'],
    }


def _preflight_audio(root_shared, inputs, blobs, *, ordered=None, release=None,
                     service_text=None):
    """Run real staging and output gates in a temporary shadow root."""
    with tempfile.TemporaryDirectory(prefix='nx302j-sound-') as folder:
        shadow = Path(folder)
        profile = shadow / PROFILE_PATH
        profile.parent.mkdir(parents=True, exist_ok=True)
        profile.write_text(BOARD + '\n', encoding='utf-8')
        for relative, data in root_shared.items():
            path = shadow / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        for relative, data in blobs.items():
            path = shadow / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        _audio_stage()(shadow)
        details = {'calibration_outputs': _validate_generated_audio(shadow, blobs)}
        if service_text is not None:
            if ordered is None:
                raise ValueError('Service payload validation requires module records')
            details['agdsp_service'] = _validate_service_payload(service_text, ordered)
        if ordered is not None and release is not None:
            details['module_package'] = _validate_shadow_modules(shadow, ordered, release)
        return details


def _write_if_changed(path, data, mode=0o644):
    if isinstance(data, str):
        data = data.encode('utf-8')
    else:
        data = bytes(data)
    path = Path(path)
    if path.is_file() and not path.is_symlink() and path.read_bytes() == data:
        if os.name != 'nt':
            current_mode = stat.S_IMODE(path.stat().st_mode)
            if current_mode != mode:
                os.chmod(path, mode)
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    existing_mode = None
    if path.exists():
        if not path.is_file() or path.is_symlink():
            raise ValueError('Destination is not a regular file: ' + str(path))
        existing_mode = stat.S_IMODE(path.stat().st_mode)
    descriptor, temporary = tempfile.mkstemp(
        prefix='.' + path.name + '.', suffix='.tmp', dir=str(path.parent))
    try:
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.chmod(temporary, existing_mode if existing_mode is not None else mode)
        _replace_file(temporary, path)
    finally:
        if os.path.exists(temporary):
            os.unlink(temporary)
    return True


def _ensure_symlink(path, target):
    path = Path(path)
    if path.exists() or path.is_symlink():
        if not path.is_symlink():
            raise ValueError('Symlink target path is already in use: ' + str(path))
        current = os.readlink(path).replace('\\', '/')
        if current == target:
            return False
        raise ValueError('Conflicting symlink at ' + str(path) + ': ' + current)
    path.parent.mkdir(parents=True, exist_ok=True)
    os.symlink(target, path, target_is_directory=False)
    return True


def _remove_stock_pulseaudio_links(root):
    """Remove package links that would open the card before the AGDSP starts."""
    removed = []
    rc_d = root / 'etc' / 'rc.d'
    for name in ('S99pulseaudio', 'K65pulseaudio'):
        path = rc_d / name
        if not path.is_symlink():
            continue
        target = os.readlink(path).replace('\\', '/')
        if target != '../init.d/pulseaudio':
            raise ValueError(
                'Unexpected stock PulseAudio service link: '
                + name + ' -> ' + target
            )
        path.unlink()
        removed.append('etc/rc.d/' + name)
    for path in sorted(rc_d.glob('*e5-pulseaudio')) if rc_d.is_dir() else ():
        if not path.is_symlink():
            continue
        target = os.readlink(path).replace('\\', '/')
        if target != '../init.d/e5-pulseaudio':
            raise ValueError(
                'Unexpected on-demand PulseAudio service link: '
                + path.name + ' -> ' + target
            )
        path.unlink()
        removed.append('etc/rc.d/' + path.name)
    return removed


def _materialize_audio_module_links(root, module_root, ordered):
    """Replace build-tree module symlinks with regular audio module files."""
    for record in ordered:
        path = root / module_root / 'audio' / record.filename
        if not path.is_symlink():
            continue
        target = os.readlink(path).replace('\\', '/')
        if target not in ('../' + record.filename, record.filename):
            raise ValueError(
                'Unexpected audio module symlink: '
                + path.as_posix() + ' -> ' + target
            )
        source = path.parent / target
        if source.is_symlink() or not source.is_file():
            raise ValueError(
                'Audio module symlink target is not a regular file: '
                + path.as_posix()
            )
        data = source.read_bytes()
        path.unlink()
        path.write_bytes(data)


def _module_payloads(ordered, release):
    names = {record.filename: record for record in ordered}
    lookup = {}
    for record in ordered:
        lookup[normalize_name(Path(record.filename).stem)] = record
        lookup[record.key] = record
    dep_lines = []
    alias_lines = []
    order_lines = []
    for record in sorted(ordered, key=lambda item: item.filename):
        dependencies = []
        for dependency in record.depends:
            target = lookup.get(normalize_name(dependency))
            if target is None:
                raise ValueError('Missing kernel module dependency: ' + dependency)
            relative = 'audio/' + target.filename
            if relative not in dependencies:
                dependencies.append(relative)
        dep_lines.append(
            'audio/' + record.filename + ': ' +
            (' '.join(dependencies) if dependencies else ''))
    for record in ordered:
        order_lines.append('audio/' + record.filename)
        for alias in record.aliases:
            alias_lines.append('alias ' + alias + ' ' + normalize_name(record.name))
    dep_text = '\n'.join(sorted(dep_lines)) + '\n'
    order_text = '\n'.join(order_lines) + '\n'
    alias_text = ('# Generated from the staged modules\' real .modinfo records.\n' +
                  '\n'.join(sorted(set(alias_lines))) + '\n')
    return {
        'modules.dep': dep_text,
        'modules.order': order_text,
        'modules.alias': alias_text,
    }


def _read_module_index(root, relative):
    path = _safe_destination(root, relative)
    try:
        info = path.lstat()
    except FileNotFoundError:
        return None
    if not stat.S_ISREG(info.st_mode):
        raise ValueError(
            'Existing module index is not a regular file: ' + relative.as_posix())
    if info.st_size > MAX_FIRMWARE_BYTES:
        raise ValueError(
            'Existing module index exceeds size limit: ' + relative.as_posix())
    try:
        text = path.read_text(encoding='utf-8')
    except (OSError, UnicodeError) as exc:
        raise ValueError(
            'Cannot read existing module index: ' + relative.as_posix()) from exc
    return text.replace('\r\n', '\n').replace('\r', '\n')


def _merge_module_index(name, existing, audio_payload, managed_paths,
                        managed_names):
    if existing is None:
        return audio_payload

    def is_managed(path):
        clean = path.strip()
        return (
            clean in managed_paths or
            normalize_name(PurePosixPath(clean).stem) in managed_names
        )

    if name == 'modules.order':
        keep = lambda line: not is_managed(line)
    elif name == 'modules.dep':
        def keep(line):
            path, separator, _dependencies = line.partition(':')
            return not separator or not is_managed(path)
    else:
        def keep(line):
            parts = line.split()
            return not (
                len(parts) >= 3 and parts[0] == 'alias' and
                normalize_name(parts[-1]) in managed_names)
    lines = [line for line in existing.splitlines() if keep(line)]
    additions = audio_payload.splitlines()
    if name == 'modules.alias':
        additions = [
            line for line in additions
            if line and not line.lstrip().startswith('#')
        ]
    lines.extend(additions)
    return '\n'.join(lines) + '\n' if lines else ''


def _root_module_payloads(root, module_root, ordered, release):
    payloads = _module_payloads(ordered, release)
    managed_paths = {'audio/' + record.filename for record in ordered}
    managed_names = {
        normalize_name(Path(record.filename).stem) for record in ordered
    } | {record.key for record in ordered} | {
        normalize_name(LEGACY_PCM_PLATFORM_MODULE),
        normalize_name(LEGACY_PCM_PLATFORM_MODULE + '.ko'),
    }
    merged = {}
    for name, audio_payload in payloads.items():
        existing = _read_module_index(root, module_root / name)
        merged[name] = _merge_module_index(
            name, existing, audio_payload, managed_paths, managed_names)
    return merged


def _collect_inputs(root, calibration, overrides):
    calibration_path = Path(calibration) if calibration is not None else None
    if calibration_path is not None and not calibration_path.is_dir():
        raise ValueError('Calibration directory does not exist: ' + str(calibration_path))
    blobs = {}
    missing = []
    for key, default in INPUT_PATHS.items():
        if overrides.get(key) is not None:
            source = Path(overrides[key])
        elif calibration_path is not None:
            source = calibration_path / CALIBRATION_SOURCES[key]
        else:
            source = root / default
        if not source.is_file():
            missing.append(str(source))
            continue
        try:
            data = source.read_bytes()
        except OSError as exc:
            raise ValueError('Cannot read audio input ' + str(source) + ': ' + str(exc)) from exc
        if not data:
            raise ValueError('Empty audio input: ' + str(source))
        if len(data) > MAX_FIRMWARE_BYTES:
            raise ValueError('Audio input exceeds size limit: ' + str(source))
        blobs[default] = data
    if missing:
        raise ValueError('Missing NX302J board-specific audio parameters: ' +
                         '; '.join(missing))
    if calibration_path is not None:
        for key, source_name in CALIBRATION_SOURCES.items():
            if key in INPUT_PATHS:
                continue
            source = calibration_path / source_name
            if not source.is_file():
                raise ValueError('Missing NX302J calibration file: ' + str(source))
            data = source.read_bytes()
            if not data or len(data) > MAX_FIRMWARE_BYTES:
                raise ValueError('Invalid calibration file size: ' + str(source))
            blobs[CALIBRATION_DESTS[key]] = data
        for key, (source_name, destination) in OPTIONAL_CALIBRATION_SOURCES.items():
            source = calibration_path / source_name
            if source.is_file():
                data = source.read_bytes()
                if not data or len(data) > MAX_FIRMWARE_BYTES:
                    raise ValueError('Invalid calibration file size: ' + str(source))
                if key == 'agdsp' and (
                        len(data) != AGDSP_B_SIZE or
                        hashlib.sha256(data).hexdigest() != AGDSP_B_SHA256):
                    raise ValueError('Unexpected NX302J AGDSP B firmware, verify the board backup')
                blobs[destination] = data
    return blobs


def _validate_destinations(root, paths):
    for relative in paths:
        path = _safe_destination(root, relative)
        if path.exists() or path.is_symlink():
            info = path.lstat()
            if not stat.S_ISREG(info.st_mode) or stat.S_ISLNK(info.st_mode):
                raise ValueError('Destination is not a regular file: ' + relative.as_posix())
    for relative, target in SYMLINKS.items():
        path = _safe_destination(root, relative)
        if path.exists() or path.is_symlink():
            if not path.is_symlink():
                raise ValueError('Symlink target path is already in use: ' + relative.as_posix())
            current = os.readlink(path).replace('\\', '/')
            if current != target:
                raise ValueError('Conflicting symlink at ' + relative.as_posix() + ': ' + current)


def _shared_payloads(root):
    volume = _read_existing_or(root, SHARED_VOLUME, UPSTREAM_VOLUME, 'Shared e5-volume')
    ucm = _read_existing_or(root, SHARED_UCM, UPSTREAM_UCM, 'Shared UCM profile')
    manifest_path = _safe_entry(root, ROUTE_MANIFEST, allow_missing=True)
    if manifest_path.exists():
        if not manifest_path.is_file() or manifest_path.is_symlink():
            raise ValueError('Shared voice route manifest is not a regular file')
        manifest = manifest_path.read_bytes()
    else:
        manifest = _manifest_bytes()
    return {SHARED_VOLUME: volume, SHARED_UCM: ucm, ROUTE_MANIFEST: manifest}


def _infer_candidate(modules):
    source = Path(modules)
    if not source.is_file() or source.name != 'modules.tar':
        return None
    parent = source.parent
    markers = (
        'baseline.json', 'container-support.json', 'SHA256SUMS',
        'kernel.release', 'config',
    )
    if all((parent / name).is_file() for name in markers):
        return parent
    return None


def _validation_states(*, source, compiled, packaged, evidence):
    return {
        'source_coverage': {
            'status': 'passed' if source else 'not_verified',
            'evidence': evidence.get('source_coverage'),
        },
        'compiled': {
            'status': 'passed' if compiled else 'not_verified',
            'evidence': evidence.get('compiled'),
        },
        'packaged': {
            'status': 'passed' if packaged else 'not_run',
            'evidence': evidence.get('packaged'),
            'scope': 'offline shadow staging only; no device or partition write',
        },
        'deployed': {
            'status': 'not_verified',
            'evidence': 'offline audit never writes or boots a device',
        },
        'hardware_verified': {
            'status': 'not_verified',
            'evidence': 'no device access, playback or acoustic measurement was performed',
        },
    }


def inspect_sound(modules, *, release=None, config=None, calibration=None,
                  candidate=None):
    records, ordered, resolved_release = resolve_modules(modules, release=release)
    source_report = validate_source_coverage()
    compiled_report = validate_compiled_audio(records, ordered)
    candidate_path = Path(candidate) if candidate is not None else _infer_candidate(modules)
    candidate_report = None
    if candidate_path is not None:
        module_arg = Path(modules) if Path(modules).is_file() else None
        candidate_report = validate_candidate(
            candidate_path, release=resolved_release, modules=module_arg)
    service_text = build_service(ordered)
    service_report = _validate_service_payload(service_text, ordered)
    config_report = None
    if config is not None:
        config_report = validate_config(Path(config).read_bytes())
    packaged_report = None
    if calibration is not None:
        calibration_path = Path(calibration)
        if not calibration_path.is_dir():
            raise ValueError('Calibration directory does not exist: ' + str(calibration_path))
        root = HERE
        blobs = _collect_inputs(root, calibration_path, {})
        shared = {
            SHARED_VOLUME: UPSTREAM_VOLUME.read_bytes(),
            SHARED_UCM: UPSTREAM_UCM.read_bytes(),
            ROUTE_MANIFEST: _manifest_bytes(),
        }
        packaged_report = _preflight_audio(
            shared, INPUT_PATHS, blobs, ordered=ordered,
            release=resolved_release, service_text=service_text)
    report = {
        'board': BOARD,
        'release': resolved_release,
        'modules': [record.filename for record in ordered],
        'module_order': [Path(record.filename).stem for record in ordered],
        'sound_nodes': compiled_report['sound_nodes'],
        'source_coverage': True,
        'compiled': True,
        'packaged': packaged_report is not None,
        'deployed': False,
        'hardware_verified': False,
        'remaining_hardware_gates': list(REMAINING_HARDWARE_GATES),
        'service_gate': service_report,
    }
    if config_report is not None:
        report['config'] = config_report
    if calibration is not None:
        report['calibration'] = 'validated'
    if candidate_report is not None:
        report['candidate'] = candidate_report
    report['validation'] = _validation_states(
        source=True,
        compiled=True,
        packaged=packaged_report is not None,
        evidence={
            'source_coverage': source_report,
            'compiled': compiled_report,
            'packaged': packaged_report,
        },
    )
    return report


def stage_sound(root, modules, *, release=None, candidate_config=None,
                calibration=None, route=None, pga=None, audio_config=None,
                codec=None, candidate=None):
    """Validate all inputs, then stage NX302J audio into an offline root."""
    root = _resolve_root(root)
    _check_profile(root)
    records, ordered, resolved_release = resolve_modules(modules, release=release)
    source_report = validate_source_coverage()
    compiled_report = validate_compiled_audio(records, ordered)
    candidate_path = Path(candidate) if candidate is not None else _infer_candidate(modules)
    candidate_report = None
    if candidate_path is not None:
        module_arg = Path(modules) if Path(modules).is_file() else None
        candidate_report = validate_candidate(
            candidate_path, release=resolved_release, modules=module_arg)
    if candidate_config is not None:
        config_path = Path(candidate_config)
        if not config_path.is_file():
            raise ValueError('Candidate kernel config does not exist: ' + str(config_path))
        validate_config(config_path.read_bytes())

    overrides = {'route': route, 'pga': pga, 'config': audio_config, 'codec': codec}
    blobs = _collect_inputs(root, calibration, overrides)
    shared = _shared_payloads(root)

    # Everything that reads upstream files or validates board data happens
    # before any file in the requested root is created or replaced.
    service_text = build_service(ordered)
    service_report = _validate_service_payload(service_text, ordered)
    systemd_text = build_systemd_service(len(ordered))
    modprobe_text = build_modprobe()
    modprobe_report = _validate_modprobe(modprobe_text)
    init_text = _strict_text(UPSTREAM_INIT, 'upstream OpenWrt e5-audio init')
    ctl_raw = UPSTREAM_CTL_RAW.read_bytes()
    init_conf = UPSTREAM_FILES[Path('etc/config/e5-audio')].read_text(encoding='utf-8')
    raw_block = Path('etc/systemd/system/e5-audio.service')
    planned = {}
    planned.update(blobs)
    planned.update(shared)
    planned[Path('opt/e5/e5-audio-dsp')] = service_text.encode('utf-8')
    planned[Path('opt/e5/e5-ctl-raw')] = ctl_raw
    planned[Path('usr/libexec/e5-volume')] = shared[SHARED_VOLUME]
    planned[Path('usr/share/alsa/ucm2/sprdphone-sc273/HiFi.conf')] = shared[SHARED_UCM]
    planned[Path('etc/init.d/e5-audio')] = init_text.encode('utf-8')
    planned[Path('etc/config/e5-audio')] = init_conf.replace('\r\n', '\n').encode('utf-8')
    planned[Path('etc/modprobe.d/e5-audio.conf')] = modprobe_text.encode('utf-8')
    planned[raw_block] = systemd_text.encode('utf-8')
    for relative, source in UPSTREAM_FILES.items():
        if relative == Path('etc/config/e5-audio'):
            continue
        planned[relative] = source.read_bytes()
    module_root = Path('lib/modules') / resolved_release
    for record in ordered:
        planned[module_root / 'audio' / record.filename] = record.data
    for name, text in _root_module_payloads(
            root, module_root, ordered, resolved_release).items():
        planned[module_root / name] = text.encode('utf-8')

    _materialize_audio_module_links(root, module_root, ordered)
    _validate_destinations(root, planned)
    packaged_report = _preflight_audio(
        shared, INPUT_PATHS, blobs, ordered=ordered,
        release=resolved_release, service_text=service_text)

    executable_paths = {
        Path('opt/e5/e5-audio-dsp'),
        Path('opt/e5/e5-ctl-raw'),
        Path('usr/libexec/e5-volume'),
        Path('etc/init.d/e5-audio'),
    }
    for relative, data in planned.items():
        mode = 0o755 if relative in executable_paths else 0o644
        _write_if_changed(root / relative, data, mode=mode)
    removed_service_links = _remove_stock_pulseaudio_links(root)
    for relative, target in SYMLINKS.items():
        _ensure_symlink(root / relative, target)
    _audio_stage()(root)
    _validate_generated_audio(root, blobs)
    report = {
        'board': BOARD,
        'release': resolved_release,
        'module_dir': (root / module_root / 'audio').as_posix(),
        'module_order': [Path(record.filename).stem for record in ordered],
        'sound_nodes': compiled_report['sound_nodes'],
        'calibration': calibration is not None,
        'source_coverage': True,
        'compiled': True,
        'packaged': True,
        'deployed': False,
        'hardware_verified': False,
        'removed_service_links': removed_service_links,
        'remaining_hardware_gates': list(REMAINING_HARDWARE_GATES),
        'service_gate': service_report,
        'modprobe_gate': modprobe_report,
        'validation': _validation_states(
            source=True,
            compiled=True,
            packaged=True,
            evidence={
                'source_coverage': source_report,
                'compiled': compiled_report,
                'packaged': packaged_report,
            },
        ),
    }
    if candidate_report is not None:
        report['candidate'] = candidate_report
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest='command', required=True)
    for name in ('check', 'stage'):
        command = subparsers.add_parser(name)
        command.add_argument('--modules', required=True, type=Path,
                             help='compiled modules directory or modules tar')
        command.add_argument('--release', help='expected kernel release, for example 6.18.54-nx302j-lts2')
        command.add_argument('--config', type=Path,
                             help='candidate kernel config to validate')
        command.add_argument('--calibration', type=Path,
                             help='directory containing the NX302J captured audio files')
        command.add_argument('--candidate', type=Path,
                             help='offline LTS candidate directory to verify')
        if name == 'check':
            continue
        command.add_argument('--root', required=True, type=Path,
                             help='offline root to stage')
        command.add_argument('--route', type=Path, help='NX302J audio_route.xml')
        command.add_argument('--pga', type=Path, help='NX302J audio_pga.xml')
        command.add_argument('--audio-config', type=Path, help='NX302J audio_config.xml')
        command.add_argument('--codec', type=Path, help='NX302J codec.xml')
    args = parser.parse_args(argv)
    try:
        if args.command == 'check':
            report = inspect_sound(
                args.modules, release=args.release, config=args.config,
                calibration=args.calibration, candidate=args.candidate)
            print(json.dumps(report, indent=2, ensure_ascii=True))
            return 0
        report = stage_sound(
            args.root, args.modules, release=args.release,
            candidate_config=args.config, calibration=args.calibration,
            route=args.route, pga=args.pga, audio_config=args.audio_config,
            codec=args.codec, candidate=args.candidate)
        print(json.dumps(report, indent=2, ensure_ascii=True))
        return 0
    except (OSError, ValueError, tarfile.TarError) as exc:
        print('error: ' + str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
