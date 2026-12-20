#!/usr/bin/env python3
"""Port the reusable NX302J SIPA delegate readiness ABI to linux-lts-e5.

The common devices/common/SIPA fixes already serialize the two
``sipa_sys_eb`` power paths.  This device hook adds the two facts the old
MU300 loader needs before it may reach PDP activation:

* ``sipa_dele_ready`` reports the real channel status.
* ``sipa_dele_wait`` waits for OPEN completion, failure, interruption, or the
  established three-second timeout.

Only the three delegate source files below are edited.  DT resources, module
load order, PDP policy, and hardware configuration are left alone.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path, PurePosixPath
import re
import struct
import sys
import tempfile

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
PROJECT = HERE.parents[2]
SOURCE_ROOT = PurePosixPath("drivers/unisoc_platform/net/sipa_delegate")
CMN = SOURCE_ROOT / "sipa_dele_cmn.c"
CP = SOURCE_ROOT / "sipa_dele_cp_in_ap.c"
PRIV = SOURCE_ROOT / "sipa_dele_priv.h"
SOURCE_FILES = (CMN, CP, PRIV)

READY_FUNCTIONS = r'''
static ssize_t sipa_dele_ready_show(struct device *dev,
				   struct device_attribute *attr, char *buf)
{
	return sysfs_emit(buf, "%d\n",
		atomic_read(&s_cp_delegator->delegator.channel_status));
}
static DEVICE_ATTR_RO(sipa_dele_ready);

/* A one-shot, interruptible startup gate. The three-second ceiling replaces
 * the old loader's log scan; a ready channel returns immediately. No resource
 * is requested or held by this read, so idle PM stays unchanged. */
static ssize_t sipa_dele_wait_show(struct device *dev,
				  struct device_attribute *attr, char *buf)
{
	struct sipa_delegator *delegator = &s_cp_delegator->delegator;
	int status;
	long ret;

	status = atomic_read(&delegator->channel_status);
	if (!status) {
		ret = wait_event_interruptible_timeout(delegator->channel_wait,
			atomic_read(&delegator->channel_status) != 0,
			msecs_to_jiffies(3000));
		if (ret < 0)
			return ret;
		if (!ret)
			return -ETIMEDOUT;
		status = atomic_read(&delegator->channel_status);
	}
	if (status < 0)
		return status;
	/* CLOSE can race a wake-up. Do not report that channel as ready. */
	if (status != 1)
		return -EAGAIN;
	return sysfs_emit(buf, "1\n");
}
static DEVICE_ATTR_RO(sipa_dele_wait);
'''

CHANNEL_HELPER = r'''
static void sipa_dele_channel_status(struct sipa_delegator *delegator, int status)
{
	if (atomic_xchg(&delegator->channel_status, status) != status)
		wake_up_interruptible_all(&delegator->channel_wait);
}
'''

COMMON_FIX_MARKERS = (
    (
        PRIV,
        b"struct mutex power_lock;",
        "CP power-lock storage",
    ),
    (
        CP,
        b"if (delegator->cfg->sipa_sys_eb)",
        "CP sipa_sys_eb power branch",
    ),
    (
        CP,
        b"pm_runtime_resume_and_get(delegator->pdev)",
        "runtime-PM resume ordering",
    ),
    (
        CP,
        b"pm_stay_awake(delegator->pdev)",
        "non-runtime-PM wake ordering",
    ),
    (
        CP,
        b"pm_relax(delegator->pdev)",
        "non-runtime-PM release ordering",
    ),
    (
        CMN,
        b"if (ret == -EINPROGRESS)\n\t\tret = 0;",
        "asynchronous dependency success",
    ),
    (
        CP,
        b"ret = sipa_delegator_start(&s_cp_delegator->delegator);",
        "delegate start after setup",
    ),
    (
        CP,
        b"sipa_dele_init_sysfs(s_cp_delegator);",
        "sysfs setup before thread wake",
    ),
    (
        CP,
        b"wake_up_process(s_cp_delegator->delegator.thread);",
        "connection-thread wake after callbacks",
    ),
)

POWER_LOCK_OPERATIONS = (
    (
        b"mutex_lock(&delegator->power_lock);",
        2,
        "CP power-lock acquisition",
    ),
    (
        b"mutex_unlock(&delegator->power_lock);",
        2,
        "CP power-lock release",
    ),
    (
        b"mutex_init(&s_cp_delegator->delegator.power_lock);",
        1,
        "CP power-lock initialization",
    ),
)

READINESS_MARKERS = (
    b"static ssize_t sipa_dele_ready_show",
    b"static ssize_t sipa_dele_wait_show",
    b"wait_event_interruptible_timeout(delegator->channel_wait",
    b"DEVICE_ATTR_RO(sipa_dele_ready)",
    b"DEVICE_ATTR_RO(sipa_dele_wait)",
    b"atomic_t channel_status;",
    b"wait_queue_head_t channel_wait;",
    b"static void sipa_dele_channel_status",
    b"sipa_dele_channel_status(delegator, 1);",
    b"sipa_dele_channel_status(delegator, 0);",
)

READINESS_SOURCE_MARKERS = (
    (PRIV, b"#include <linux/wait.h>", "waitqueue header"),
    (PRIV, b"atomic_t channel_status;", "channel_status field"),
    (PRIV, b"wait_queue_head_t channel_wait;", "channel_wait field"),
    (
        CP,
        b"static ssize_t sipa_dele_ready_show",
        "ready callback definition",
    ),
    (
        CP,
        b"static ssize_t sipa_dele_wait_show",
        "wait callback definition",
    ),
    (
        CP,
        b"static DEVICE_ATTR_RO(sipa_dele_ready);",
        "ready attribute declaration",
    ),
    (
        CP,
        b"static DEVICE_ATTR_RO(sipa_dele_wait);",
        "wait attribute declaration",
    ),
    (
        CP,
        b"&dev_attr_sipa_dele_ready.attr,",
        "ready attribute registration",
    ),
    (
        CP,
        b"&dev_attr_sipa_dele_wait.attr,",
        "wait attribute registration",
    ),
    (
        CMN,
        b"static void sipa_dele_channel_status",
        "channel status helper definition",
    ),
    (
        CMN,
        b"sipa_dele_channel_status(delegator, 1);",
        "channel ready transition",
    ),
    (
        CMN,
        b"sipa_dele_channel_status(delegator, 0);",
        "channel reset transition",
    ),
    (
        CMN,
        b"atomic_set(&delegator->channel_status, 0);",
        "channel status initialization",
    ),
    (
        CMN,
        b"init_waitqueue_head(&delegator->channel_wait);",
        "channel waitqueue initialization",
    ),
)

READINESS_ATTRS_BLOCK = r'''
static struct attribute *sipa_dele_attrs[] = {
	&dev_attr_sipa_dele_reset.attr,
	&dev_attr_sipa_dele_ready.attr,
	&dev_attr_sipa_dele_wait.attr,
	NULL,
};
ATTRIBUTE_GROUPS(sipa_dele);
'''

READINESS_RECV_ERROR_BLOCK = r'''
		if (ret < 0) {
			if (kthread_should_stop())
				break;
			/* Only FREE/missing proves loss of this channel. Other read
			 * errors must not revoke a successfully opened connection.
			 * Never interpret an unfilled mrecv after a failed receive. */
			if (ret == -EIO || ret == -ENODEV) {
				delegator->connected = false;
				sipa_dele_channel_status(delegator, 0);
			}
			usleep_range(5000, 10000);
			continue;
		}
'''

READINESS_OPEN_BLOCK = r'''
		case SMSG_TYPE_OPEN:
			smsg_open_ack(delegator->dst, delegator->chan);
			delegator->connected = true;
			delegator->on_open(delegator, mrecv.flag, mrecv.value);
			sipa_dele_channel_status(delegator, 1);
			break;
'''

READINESS_CLOSE_BLOCK = r'''
		case SMSG_TYPE_CLOSE:
			smsg_close_ack(delegator->dst, delegator->chan);
			delegator->connected = false;
			delegator->on_close(delegator, mrecv.flag, mrecv.value);
			sipa_dele_channel_status(delegator, 0);
			break;
'''

READINESS_SOURCE_BLOCKS = (
    (CP, READY_FUNCTIONS, "ready/wait sysfs callbacks"),
    (CP, READINESS_ATTRS_BLOCK, "readiness attribute table"),
    (
        CP,
        "sysfs_create_groups(&delegator->pdev->kobj, sipa_dele_groups);",
        "readiness sysfs group creation",
    ),
    (CMN, CHANNEL_HELPER, "channel status wake helper"),
    (
        CMN,
        '''
		delegator->thread = NULL;
		sipa_dele_channel_status(delegator, ret);
		return ret;
''',
        "initial OPEN failure status",
    ),
    (
        CMN,
        '''
	delegator->connected = true;
	delegator->on_open(delegator, 0, 0);
	sipa_dele_channel_status(delegator, 1);
''',
        "initial OPEN readiness",
    ),
    (CMN, READINESS_RECV_ERROR_BLOCK, "receive error state handling"),
    (CMN, READINESS_OPEN_BLOCK, "reopened channel readiness"),
    (CMN, READINESS_CLOSE_BLOCK, "closed channel readiness reset"),
    (
        CMN,
        '''
	delegator->connected = false;
	atomic_set(&delegator->channel_status, 0);
	init_waitqueue_head(&delegator->channel_wait);
''',
        "readiness initialization",
    ),
)

RUNTIME_LOADER = PurePosixPath("opt/mu300/bin/sipa-dele-start")
RUNTIME_DIALER = PurePosixPath("opt/mu300/bin/mobile-data")

_ELF_HEADER = struct.Struct("<16sHHIQQQIHHHHHH")
_ELF_SECTION = struct.Struct("<IIQQQQIIQQ")
_ELF_SYMBOL = struct.Struct("<IBBHQQ")
_ELF_RELA = struct.Struct("<QQq")
_ELF_MAGIC = b"\x7fELF"
_ET_REL = 1
_EM_AARCH64 = 183
_SHT_SYMTAB = 2
_SHT_RELA = 4
_SHT_NOBITS = 8
_SHN_UNDEF = 0
_STT_OBJECT = 1
_STT_FUNC = 2
_STT_SECTION = 3
_R_AARCH64_ABS64 = 257
_R_AARCH64_CALL26 = 283


class _ElfSymbol:
    __slots__ = ("name", "info", "other", "shndx", "value", "size")

    def __init__(self, name, info, other, shndx, value, size):
        self.name = name
        self.info = info
        self.other = other
        self.shndx = shndx
        self.value = value
        self.size = size

    @property
    def stype(self):
        return self.info & 0xF


class _ElfSection:
    __slots__ = (
        "index", "name", "type", "flags", "offset", "size", "link", "info",
        "align", "entsize",
    )

    def __init__(
        self, index, name, section_type, flags, offset, size, link, info,
        align, entsize,
    ):
        self.index = index
        self.name = name
        self.type = section_type
        self.flags = flags
        self.offset = offset
        self.size = size
        self.link = link
        self.info = info
        self.align = align
        self.entsize = entsize


class _ElfRelocation:
    __slots__ = ("offset", "rtype", "symbol_index", "addend", "symbol")

    def __init__(self, offset, rtype, symbol_index, addend, symbol):
        self.offset = offset
        self.rtype = rtype
        self.symbol_index = symbol_index
        self.addend = addend
        self.symbol = symbol


def _safe_join(root: Path, relative: PurePosixPath) -> Path:
    path = root.joinpath(*relative.parts)
    if path.is_symlink():
        raise ValueError("Refusing symlink in SIPA source path: " + str(relative))
    return path


def _root(path: str | os.PathLike[str]) -> Path:
    root = Path(path).resolve()
    if not root.is_dir() and not root.is_file():
        raise ValueError("Path does not exist: " + str(root))
    return root


def _read_sources(root: Path) -> dict[PurePosixPath, bytes]:
    files = {}
    for relative in SOURCE_FILES:
        path = _safe_join(root, relative)
        if not path.is_file():
            raise ValueError("Missing SIPA delegate source: " + str(relative))
        files[relative] = path.read_bytes()
    return files


def _replace_once(text: str, old: str, new: str, label: str) -> str:
    count = text.count(old)
    if count != 1:
        raise ValueError(
            "Unexpected SIPA delegate source shape for %s (anchor count %d)"
            % (label, count)
        )
    return text.replace(old, new, 1)


def _decode_sources(files: dict[PurePosixPath, bytes]) -> dict[PurePosixPath, str]:
    decoded = {}
    for relative, data in files.items():
        try:
            decoded[relative] = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise ValueError("SIPA delegate source is not UTF-8: " + str(relative)) from exc
    return decoded


def _strip_c_comments(text: str) -> str:
    """Remove C comments while preserving strings, literals, and line structure."""
    output = []
    index = 0
    quote = None
    length = len(text)
    while index < length:
        char = text[index]
        following = text[index + 1] if index + 1 < length else ""
        if quote is not None:
            output.append(char)
            if char == "\\" and index + 1 < length:
                output.append(following)
                index += 2
                continue
            if char == quote:
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            output.append(char)
            index += 1
            continue
        if char == "/" and following == "/":
            output.append("  ")
            index += 2
            while index < length and text[index] not in "\r\n":
                output.append(" ")
                index += 1
            continue
        if char == "/" and following == "*":
            output.append("  ")
            index += 2
            while index < length:
                if (
                    text[index] == "*"
                    and index + 1 < length
                    and text[index + 1] == "/"
                ):
                    output.append("  ")
                    index += 2
                    break
                output.append(text[index] if text[index] in "\r\n" else " ")
                index += 1
            continue
        output.append(char)
        index += 1
    return "".join(output)


def _compact_c(text: str) -> str:
    return " ".join(_strip_c_comments(text).split())


def _elf_cstring(blob: bytes, offset: int, label: str) -> str:
    if offset < 0 or offset >= len(blob):
        raise ValueError("ELF %s string offset is out of range" % label)
    end = blob.find(b"\x00", offset)
    if end < 0:
        raise ValueError("ELF %s string is not NUL-terminated" % label)
    return blob[offset:end].decode("utf-8", errors="replace")


def _parse_elf64_module(data: bytes) -> dict:
    if len(data) < _ELF_HEADER.size:
        raise ValueError("file is shorter than an ELF64 header")
    header = _ELF_HEADER.unpack_from(data, 0)
    (
        ident, elf_type, machine, version, _entry, _phoff, shoff, _flags,
        ehsize, _phentsize, _phnum, shentsize, shnum, shstrndx,
    ) = header
    if ident[:4] != _ELF_MAGIC or ident[4] != 2 or ident[5] != 1:
        raise ValueError("expected a little-endian ELF64 image")
    if ident[6] != 1 or version != 1:
        raise ValueError("unsupported ELF version")
    if elf_type != _ET_REL or machine != _EM_AARCH64:
        raise ValueError("expected a relocatable AArch64 kernel module")
    if ehsize < _ELF_HEADER.size or shentsize < _ELF_SECTION.size or shnum == 0:
        raise ValueError("invalid ELF header sizes")
    if shoff + shentsize * shnum > len(data):
        raise ValueError("section table extends beyond the file")
    if shstrndx >= shnum:
        raise ValueError("invalid section-name string table index")

    raw_sections = []
    for index in range(shnum):
        values = _ELF_SECTION.unpack_from(data, shoff + index * shentsize)
        raw_sections.append(values)
    shstr_header = raw_sections[shstrndx]
    shstr_offset, shstr_size = shstr_header[4], shstr_header[5]
    if shstr_header[1] != 3 or shstr_offset + shstr_size > len(data):
        raise ValueError("invalid ELF section-name string table")
    shstr = data[shstr_offset:shstr_offset + shstr_size]

    sections = []
    for index, values in enumerate(raw_sections):
        (
            name_offset, section_type, flags, _address, offset, size, link,
            info, align, entsize,
        ) = values
        if index == 0 and name_offset == 0 and section_type == 0:
            name = ""
        else:
            name = _elf_cstring(shstr, name_offset, "section name")
        if section_type != _SHT_NOBITS and offset + size > len(data):
            raise ValueError("ELF section %d extends beyond the file" % index)
        sections.append(
            _ElfSection(
                index, name, section_type, flags, offset, size, link, info,
                align, entsize,
            )
        )

    def section_bytes(index: int) -> bytes:
        if index < 0 or index >= len(sections):
            raise ValueError("invalid ELF section index %d" % index)
        section = sections[index]
        if section.type == _SHT_NOBITS:
            raise ValueError("ELF section %d has no file data" % index)
        return data[section.offset:section.offset + section.size]

    symtabs = [section for section in sections if section.type == _SHT_SYMTAB]
    if len(symtabs) != 1:
        raise ValueError("expected exactly one ELF symbol table")
    symtab = symtabs[0]
    if symtab.link >= len(sections):
        raise ValueError("invalid symbol string table index")
    strtab_section = sections[symtab.link]
    if strtab_section.type != 3:
        raise ValueError("symbol table does not link to a string table")
    if symtab.entsize != _ELF_SYMBOL.size or symtab.size % symtab.entsize:
        raise ValueError("invalid ELF symbol table entry size")
    strtab = section_bytes(strtab_section.index)
    symtab_data = section_bytes(symtab.index)
    symbols = []
    for offset in range(0, len(symtab_data), symtab.entsize):
        name_offset, info, other, shndx, value, size = _ELF_SYMBOL.unpack_from(
            symtab_data, offset
        )
        name = _elf_cstring(strtab, name_offset, "symbol name") if name_offset else ""
        symbols.append(_ElfSymbol(name, info, other, shndx, value, size))

    relocations = {}
    for section in sections:
        if section.type != _SHT_RELA:
            continue
        if section.link != symtab.index or section.info >= len(sections):
            raise ValueError("invalid ELF relocation section links")
        if section.entsize != _ELF_RELA.size or section.size % section.entsize:
            raise ValueError("invalid ELF relocation entry size")
        reloc_data = section_bytes(section.index)
        entries = relocations.setdefault(section.info, [])
        for offset in range(0, len(reloc_data), section.entsize):
            target_offset, r_info, addend = _ELF_RELA.unpack_from(
                reloc_data, offset
            )
            symbol_index = r_info >> 32
            if symbol_index >= len(symbols):
                raise ValueError("ELF relocation references an invalid symbol")
            entries.append(
                _ElfRelocation(
                    target_offset,
                    r_info & 0xFFFFFFFF,
                    symbol_index,
                    addend,
                    symbols[symbol_index],
                )
            )
    return {
        "data": data,
        "sections": sections,
        "section_bytes": section_bytes,
        "symbols": symbols,
        "relocations": relocations,
    }


def _elf_module_symbol(
    elf: dict, name: str, expected_type: int, minimum_size: int
) -> _ElfSymbol:
    matches = [
        symbol for symbol in elf["symbols"]
        if symbol.name == name and symbol.shndx != _SHN_UNDEF
    ]
    if len(matches) != 1:
        raise ValueError("%s is not defined exactly once" % name)
    symbol = matches[0]
    if symbol.stype != expected_type:
        raise ValueError("%s has the wrong ELF symbol type" % name)
    if symbol.size < minimum_size or symbol.shndx >= len(elf["sections"]):
        raise ValueError("%s has no valid compiled body" % name)
    return symbol


def _elf_relocations_for(elf: dict, section_index: int) -> list[_ElfRelocation]:
    return elf["relocations"].get(section_index, [])


def _elf_relocation_map(elf: dict, section_index: int) -> dict[int, _ElfRelocation]:
    result = {}
    for relocation in _elf_relocations_for(elf, section_index):
        if relocation.offset in result:
            raise ValueError("duplicate ELF relocation at one offset")
        result[relocation.offset] = relocation
    return result


def _elf_target(elf: dict, relocation: _ElfRelocation) -> tuple[int, int] | None:
    symbol = relocation.symbol
    if symbol.shndx == _SHN_UNDEF:
        return None
    if symbol.stype == _STT_SECTION:
        return symbol.shndx, relocation.addend
    return symbol.shndx, symbol.value + relocation.addend


def _elf_targets_symbol(
    elf: dict, relocation: _ElfRelocation, symbol: _ElfSymbol
) -> bool:
    return _elf_target(elf, relocation) == (symbol.shndx, symbol.value)


def _elf_bytes_at(
    elf: dict, section_index: int, offset: int, size: int
) -> bytes | None:
    sections = elf["sections"]
    if not 0 <= section_index < len(sections):
        return None
    section = sections[section_index]
    if offset < 0 or size < 0 or offset + size > section.size:
        return None
    if section.type == _SHT_NOBITS:
        return b"\x00" * size
    blob = elf["section_bytes"](section_index)
    return blob[offset:offset + size]


def _elf_relocation_string(
    elf: dict, relocation: _ElfRelocation, expected: bytes
) -> bool:
    target = _elf_target(elf, relocation)
    if target is None:
        return False
    section_index, offset = target
    section = elf["sections"][section_index]
    if section.type == _SHT_NOBITS or not 0 <= offset < section.size:
        return False
    blob = elf["section_bytes"](section_index)
    end = blob.find(b"\x00", offset)
    if end < 0 or end > section.size:
        return False
    return blob[offset:end] == expected


def _elf_call_targets(elf: dict, symbol: _ElfSymbol, names: set[str]) -> set[str]:
    targets = set()
    for relocation in _elf_relocations_for(elf, symbol.shndx):
        if not symbol.value <= relocation.offset < symbol.value + symbol.size:
            continue
        if relocation.rtype == _R_AARCH64_CALL26 and relocation.symbol.name in names:
            targets.add(relocation.symbol.name)
    return targets


def _elf_has_string_target(
    elf: dict, symbol: _ElfSymbol, expected: bytes
) -> bool:
    for relocation in _elf_relocations_for(elf, symbol.shndx):
        if not symbol.value <= relocation.offset < symbol.value + symbol.size:
            continue
        if _elf_relocation_string(elf, relocation, expected):
            return True
    return False
def validate_common_fixes(root: str | os.PathLike[str]) -> dict:
    """Require the existing common sipa_sys_eb and resource-order fixes."""
    root_path = _root(root)
    files = _read_sources(root_path)
    missing = [
        label
        for relative, marker, label in COMMON_FIX_MARKERS
        if marker not in files[relative]
    ]
    cp = files[CP]
    power_lock_operations = 0
    for marker, expected, label in POWER_LOCK_OPERATIONS:
        found = cp.count(marker)
        power_lock_operations += found
        if found != expected:
            missing.append("%s count %d (found %d)" % (label, expected, found))
    order = (
        b"mutex_init(&s_cp_delegator->delegator.power_lock);",
        b"ret = sipa_delegator_start(&s_cp_delegator->delegator);",
        b"sipa_dele_init_sysfs(s_cp_delegator);",
        b"wake_up_process(s_cp_delegator->delegator.thread);",
    )
    positions = [cp.find(marker) for marker in order]
    if -1 not in positions and positions != sorted(positions):
        missing.append("CP startup ordering")
    if b"wake_up_process(delegator->thread);" in files[CMN]:
        missing.append("common delegate early-wake removal")
    if missing:
        raise ValueError(
            "Apply devices/common/sipa.py before the NX302J readiness hook; "
            "missing: " + ", ".join(missing)
        )
    return {
        "common_sipa_sys_eb_fix": True,
        "common_einprogress_fix": True,
        "common_startup_order_fix": True,
        "power_lock_file": str(CP),
        "power_lock_operations": power_lock_operations,
    }


def _patch_priv(text: str) -> str:
    code = _strip_c_comments(text)
    if "#include <linux/wait.h>" not in code:
        text = _replace_once(
            text,
            "#include <linux/sipc.h>\n#include <linux/sipa.h>\n",
            "#include <linux/sipc.h>\n#include <linux/sipa.h>\n"
            "#include <linux/wait.h>\n",
            "wait header",
        )
    if "atomic_t channel_status;" not in code:
        text = _replace_once(
            text,
            "\tbool connected;\n",
            "\tbool connected;\n"
            "\t/* 0: handshake pending, 1: channel usable, negative: open failed. */\n"
            "\tatomic_t channel_status;\n"
            "\twait_queue_head_t channel_wait;\n",
            "delegate readiness fields",
        )
    return text


def _patch_cp(text: str) -> str:
    code = _strip_c_comments(text)
    if "DEVICE_ATTR_RO(sipa_dele_ready)" not in code:
        text = _replace_once(
            text,
            "static DEVICE_ATTR_RW(sipa_dele_reset);\n",
            "static DEVICE_ATTR_RW(sipa_dele_reset);\n" + READY_FUNCTIONS,
            "readiness sysfs functions",
        )
    if "&dev_attr_sipa_dele_wait.attr" not in code:
        text = _replace_once(
            text,
            "\t&dev_attr_sipa_dele_reset.attr,\n"
            "\tNULL,\n",
            "\t&dev_attr_sipa_dele_reset.attr,\n"
            "\t&dev_attr_sipa_dele_ready.attr,\n"
            "\t&dev_attr_sipa_dele_wait.attr,\n"
            "\tNULL,\n",
            "readiness sysfs attributes",
        )
    return text


def _patch_cmn(text: str) -> str:
    if "static void sipa_dele_channel_status" not in _strip_c_comments(text):
        text = _replace_once(
            text,
            '#include "sipa_dele_priv.h"\n',
            '#include "sipa_dele_priv.h"\n' + CHANNEL_HELPER,
            "channel status helper",
        )

    text = _replace_once(
        text,
        "\t\tdelegator->thread = NULL;\n"
        "\t\treturn ret;\n",
        "\t\tdelegator->thread = NULL;\n"
        "\t\tsipa_dele_channel_status(delegator, ret);\n"
        "\t\treturn ret;\n",
        "initial OPEN failure",
    )
    text = _replace_once(
        text,
        "\tdelegator->connected = true;\n"
        "\tdelegator->on_open(delegator, 0, 0);\n",
        "\tdelegator->connected = true;\n"
        "\tdelegator->on_open(delegator, 0, 0);\n"
        "\tsipa_dele_channel_status(delegator, 1);\n",
        "initial OPEN completion",
    )
    text = _replace_once(
        text,
        "\t\tif (ret == -EIO || ret == -ENODEV) {\n"
        "\t\t\t/* channel state is FREE */\n"
        "\t\t\tusleep_range(5000, 10000);\n"
        "\t\t\tcontinue;\n"
        "\t\t}\n",
        "\t\tif (ret < 0) {\n"
        "\t\t\tif (kthread_should_stop())\n"
        "\t\t\t\tbreak;\n"
        "\t\t\t/* Only FREE/missing proves loss of this channel. Other read\n"
        "\t\t\t * errors must not revoke a successfully opened connection.\n"
        "\t\t\t * Never interpret an unfilled mrecv after a failed receive. */\n"
        "\t\t\tif (ret == -EIO || ret == -ENODEV) {\n"
        "\t\t\t\tdelegator->connected = false;\n"
        "\t\t\t\tsipa_dele_channel_status(delegator, 0);\n"
        "\t\t\t}\n"
        "\t\t\tusleep_range(5000, 10000);\n"
        "\t\t\tcontinue;\n"
        "\t\t}\n",
        "receive error handling",
    )
    text = _replace_once(
        text,
        "\t\t\tdelegator->connected = true;\n"
        "\t\t\tdelegator->on_open(delegator, mrecv.flag, mrecv.value);\n",
        "\t\t\tdelegator->connected = true;\n"
        "\t\t\tdelegator->on_open(delegator, mrecv.flag, mrecv.value);\n"
        "\t\t\tsipa_dele_channel_status(delegator, 1);\n",
        "reopened channel",
    )
    text = _replace_once(
        text,
        "\t\t\tdelegator->connected = false;\n"
        "\t\t\tdelegator->on_close(delegator, mrecv.flag, mrecv.value);\n",
        "\t\t\tdelegator->connected = false;\n"
        "\t\t\tdelegator->on_close(delegator, mrecv.flag, mrecv.value);\n"
        "\t\t\tsipa_dele_channel_status(delegator, 0);\n",
        "closed channel",
    )
    text = _replace_once(
        text,
        "\tdelegator->connected = false;\n"
        "\tdelegator->is_powered = true;\n",
        "\tdelegator->connected = false;\n"
        "\tatomic_set(&delegator->channel_status, 0);\n"
        "\tinit_waitqueue_head(&delegator->channel_wait);\n"
        "\tdelegator->is_powered = true;\n",
        "delegate initialization",
    )
    return text


def _atomic_replace_many(changes: list[tuple[Path, bytes]]) -> None:
    staged: list[tuple[Path, Path]] = []
    try:
        for path, data in changes:
            descriptor, name = tempfile.mkstemp(
                prefix="." + path.name + ".", suffix=".sipa-lts.tmp",
                dir=str(path.parent),
            )
            temporary = Path(name)
            staged.append((path, temporary))
            with os.fdopen(descriptor, "wb") as stream:
                stream.write(data)
                stream.flush()
                os.fsync(stream.fileno())
        for path, temporary in staged:
            _replace_file(temporary, path)
        staged.clear()
    finally:
        for _, temporary in staged:
            if temporary.exists():
                temporary.unlink()


def apply(root: str | os.PathLike[str]) -> dict:
    """Apply the readiness ABI after the common SIPA fixes, atomically."""
    root_path = _root(root)
    if not root_path.is_dir():
        raise ValueError("Kernel source path is not a directory: " + str(root_path))
    audit = validate_common_fixes(root_path)
    files = _read_sources(root_path)
    decoded = _decode_sources(files)
    normalized = {
        relative: _compact_c(decoded[relative]) for relative in SOURCE_FILES
    }
    present = [
        label
        for relative, marker, label in READINESS_SOURCE_MARKERS
        if _compact_c(marker.decode("ascii")) in normalized[relative]
    ]
    if present:
        report = audit_source(root_path)
        if not report["ready"]:
            raise ValueError(
                "Partial/unknown SIPA readiness ABI already present; missing: "
                + ", ".join(report["blockers"])
            )
        report.update(audit)
        report["status"] = "already-applied"
        return report

    changed = {
        PRIV: _patch_priv(decoded[PRIV]),
        CP: _patch_cp(decoded[CP]),
        CMN: _patch_cmn(decoded[CMN]),
    }
    writes = []
    for relative in SOURCE_FILES:
        data = changed[relative].encode("utf-8")
        if data != files[relative]:
            writes.append((_safe_join(root_path, relative), data))
    if writes:
        _atomic_replace_many(writes)
    report = audit_source(root_path)
    report.update(audit)
    report["status"] = "applied" if writes else "already-applied"
    return report


def audit_source(root: str | os.PathLike[str]) -> dict:
    """Inspect the delegate source without writing."""
    root_path = _root(root)
    if not root_path.is_dir():
        raise ValueError("Kernel source path is not a directory: " + str(root_path))
    files = _read_sources(root_path)
    decoded = _decode_sources(files)
    normalized = {
        relative: _compact_c(decoded[relative]) for relative in SOURCE_FILES
    }
    readiness_missing = []
    for relative, marker, label in READINESS_SOURCE_MARKERS:
        if _compact_c(marker.decode("ascii")) not in normalized[relative]:
            readiness_missing.append(label)
    for relative, block, label in READINESS_SOURCE_BLOCKS:
        if _compact_c(block) not in normalized[relative]:
            readiness_missing.append(label)
    blockers = list(readiness_missing)
    common_fixes_ready = True
    try:
        validate_common_fixes(root_path)
    except ValueError as exc:
        common_fixes_ready = False
        blockers.append(str(exc))
    return {
        "kernel": str(root_path),
        "ready": not blockers,
        "readiness_missing": readiness_missing,
        "common_fixes_ready": common_fixes_ready,
        "blockers": blockers,
        "files": [str(relative) for relative in SOURCE_FILES],
        "hardware_resources_changed": False,
        "remote_base_is_readiness_signal": False,
    }


def audit_module(
    module: str | os.PathLike[str], *, release: str | None = None
) -> dict:
    """Check the compiled persistent delegate for the loader-facing ABI."""
    path = _root(module)
    if not path.is_file() or path.is_symlink():
        raise ValueError("SIPA delegate module is not a regular file: " + str(path))
    data = path.read_bytes()
    try:
        elf = _parse_elf64_module(data)
    except ValueError as exc:
        raise ValueError(
            "sipa-dele.ko is not a valid ELF64 AArch64 relocatable module: "
            + str(exc)
        ) from exc

    problems = []
    modinfo_sections = [
        section for section in elf["sections"] if section.name == ".modinfo"
    ]
    actual_release = None
    if len(modinfo_sections) != 1:
        problems.append(".modinfo section is missing or duplicated")
    else:
        modinfo = elf["section_bytes"](modinfo_sections[0].index)
        entries = [
            item.decode("ascii", errors="replace")
            for item in modinfo.split(b"\x00")
            if item
        ]
        versions = [item[len("vermagic="):] for item in entries
                    if item.startswith("vermagic=")]
        if len(versions) != 1:
            problems.append(".modinfo vermagic entry is missing or duplicated")
        else:
            fields = versions[0].split()
            actual_release = fields[0] if fields else None
            if actual_release is None:
                problems.append(".modinfo vermagic has no release")

    required_symbols = (
        ("sipa_dele_ready_show", _STT_FUNC, 16),
        ("sipa_dele_wait_show", _STT_FUNC, 32),
        ("sipa_dele_channel_status", _STT_FUNC, 16),
        ("conn_thread", _STT_FUNC, 32),
        ("dev_attr_sipa_dele_ready", _STT_OBJECT, 32),
        ("dev_attr_sipa_dele_wait", _STT_OBJECT, 32),
        ("sipa_dele_attrs", _STT_OBJECT, 24),
        ("sipa_dele_groups", _STT_OBJECT, 16),
    )
    symbols: dict[str, _ElfSymbol] = {}
    for name, symbol_type, minimum_size in required_symbols:
        try:
            symbols[name] = _elf_module_symbol(
                elf, name, symbol_type, minimum_size
            )
        except ValueError as exc:
            problems.append(str(exc))

    if not problems:
        ready_show = symbols["sipa_dele_ready_show"]
        wait_show = symbols["sipa_dele_wait_show"]
        wake_helper = symbols["sipa_dele_channel_status"]
        for function, expected_format in (
            (ready_show, b"%d\n"),
            (wait_show, b"1\n"),
        ):
            if "sysfs_emit" not in _elf_call_targets(
                elf, function, {"sysfs_emit"}
            ):
                problems.append(
                    function.name + " does not call sysfs_emit"
                )
            if not _elf_has_string_target(elf, function, expected_format):
                problems.append(
                    function.name + " does not reference its readiness format"
                )
        wait_calls = _elf_call_targets(
            elf,
            wait_show,
            {
                "init_wait_entry",
                "prepare_to_wait_event",
                "schedule_timeout",
                "finish_wait",
            },
        )
        missing_wait_calls = {
            "init_wait_entry",
            "prepare_to_wait_event",
            "schedule_timeout",
            "finish_wait",
        } - wait_calls
        if missing_wait_calls:
            problems.append(
                "sipa_dele_wait_show lacks waitqueue calls: "
                + ", ".join(sorted(missing_wait_calls))
            )
        if "__wake_up" not in _elf_call_targets(
            elf, wake_helper, {"__wake_up"}
        ):
            problems.append(
                "sipa_dele_channel_status does not wake the waitqueue"
            )

        for attr_name, function_name, node_name in (
            ("dev_attr_sipa_dele_ready", "sipa_dele_ready_show",
             b"sipa_dele_ready"),
            ("dev_attr_sipa_dele_wait", "sipa_dele_wait_show",
             b"sipa_dele_wait"),
        ):
            attr = symbols[attr_name]
            function = symbols[function_name]
            relocations = _elf_relocation_map(elf, attr.shndx)
            name_relocation = relocations.get(attr.value)
            if (
                name_relocation is None
                or name_relocation.rtype != _R_AARCH64_ABS64
                or not _elf_relocation_string(
                    elf, name_relocation, node_name
                )
            ):
                problems.append(
                    attr_name + " does not expose " + node_name.decode("ascii")
                )
            show_relocation = relocations.get(attr.value + 16)
            if (
                show_relocation is None
                or show_relocation.rtype != _R_AARCH64_ABS64
                or not _elf_targets_symbol(elf, show_relocation, function)
            ):
                problems.append(
                    attr_name + " is not bound to " + function_name
                )
            mode_bytes = _elf_bytes_at(elf, attr.shndx, attr.value + 8, 2)
            if mode_bytes is None:
                problems.append(attr_name + " has no attribute mode")
            else:
                mode = int.from_bytes(mode_bytes, "little")
                if mode & 0o444 == 0 or mode & 0o222:
                    problems.append(attr_name + " is not a read-only node")
            store_bytes = _elf_bytes_at(elf, attr.shndx, attr.value + 24, 8)
            if store_bytes is None or any(store_bytes):
                problems.append(attr_name + " unexpectedly has a store method")

        attrs = symbols["sipa_dele_attrs"]
        attrs_relocations = _elf_relocation_map(elf, attrs.shndx)
        registered = set()
        for offset, relocation in attrs_relocations.items():
            if not (
                attrs.value <= offset < attrs.value + attrs.size - 8
                and relocation.rtype == _R_AARCH64_ABS64
            ):
                continue
            for attr_name in (
                "dev_attr_sipa_dele_ready",
                "dev_attr_sipa_dele_wait",
            ):
                if _elf_targets_symbol(elf, relocation, symbols[attr_name]):
                    registered.add(attr_name)
        for attr_name in (
            "dev_attr_sipa_dele_ready",
            "dev_attr_sipa_dele_wait",
        ):
            if attr_name not in registered:
                problems.append(
                    "sipa_dele_attrs does not register " + attr_name
                )
        attrs_tail = _elf_bytes_at(
            elf, attrs.shndx, attrs.value + attrs.size - 8, 8
        )
        if attrs_tail is None or any(attrs_tail):
            problems.append("sipa_dele_attrs is not NULL-terminated")

        groups = symbols["sipa_dele_groups"]
        group_relocations = _elf_relocation_map(elf, groups.shndx)
        group_pointer = group_relocations.get(groups.value)
        group_target = (
            _elf_target(elf, group_pointer)
            if group_pointer is not None
            and group_pointer.rtype == _R_AARCH64_ABS64
            else None
        )
        group_linked = False
        if group_target is None:
            problems.append("sipa_dele_groups does not point to a group")
        else:
            group_section, group_offset = group_target
            if not 0 <= group_section < len(elf["sections"]):
                problems.append("sipa_dele_groups target section is invalid")
            else:
                for relocation in _elf_relocations_for(elf, group_section):
                    if not (
                        group_offset <= relocation.offset
                        < group_offset + 0x40
                        and relocation.rtype == _R_AARCH64_ABS64
                        and _elf_targets_symbol(elf, relocation, attrs)
                    ):
                        continue
                    group_linked = True
                    break
                if not group_linked:
                    problems.append(
                        "sipa_dele_groups does not register sipa_dele_attrs"
                    )
        groups_tail = _elf_bytes_at(
            elf, groups.shndx, groups.value + groups.size - 8, 8
        )
        if groups_tail is None or any(groups_tail):
            problems.append("sipa_dele_groups is not NULL-terminated")

    if problems:
        raise ValueError(
            "sipa-dele.ko lacks the kernel readiness ABI: "
            + "; ".join(problems)
        )
    if release is not None and actual_release != release:
        raise ValueError(
            "sipa-dele.ko vermagic %r differs from %r"
            % (actual_release, release)
        )
    return {
        "module": str(path),
        "sha256": hashlib.sha256(data).hexdigest(),
        "release": actual_release,
        "readiness_abi": True,
    }


_SHELL_FATAL = r"(?:exit|return)[ \t]+(?:[1-9][0-9]*|\$\?)"
_SHELL_BRACE_CHUNK = r"(?:\$\{[^{}]*\}|[^{}])*?"
_SHELL_FAIL_ACTION = (
    r"(?:" + _SHELL_FATAL
    + r"|\{" + _SHELL_BRACE_CHUNK + _SHELL_FATAL
    + _SHELL_BRACE_CHUNK + r"\})"
)


def _strip_shell_comments(text: str) -> str:
    """Remove shell comments without treating # inside words or quotes as one."""
    output = []
    index = 0
    quote = None
    length = len(text)
    while index < length:
        char = text[index]
        if quote == "'":
            output.append(char)
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            output.append(char)
            if char == "\\" and index + 1 < length:
                output.append(text[index + 1])
                index += 2
                continue
            if char == '"':
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            output.append(char)
            index += 1
            continue
        if char == "\\" and index + 1 < length:
            output.append(char)
            output.append(text[index + 1])
            index += 2
            continue
        if char == "#":
            previous = text[index - 1] if index else "\n"
            if previous in " \t\r\n;|&()":
                while index < length and text[index] not in "\r\n":
                    output.append(" ")
                    index += 1
                continue
        output.append(char)
        index += 1
    return "".join(output)


def _skip_shell_parameter(text: str, index: int) -> int:
    """Return the index just after a ${...} expansion."""
    depth = 1
    quote = None
    while index < len(text):
        char = text[index]
        if quote == "'":
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if char == "\\" and index + 1 < len(text):
                index += 2
                continue
            if char == '"':
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            index += 1
            continue
        if char == "\\" and index + 1 < len(text):
            index += 2
            continue
        if char == "$" and index + 1 < len(text) and text[index + 1] == "{":
            depth += 1
            index += 2
            continue
        if char == "}":
            depth -= 1
            index += 1
            if depth == 0:
                return index
            continue
        index += 1
    return index


def _shell_function(code: str, name: str) -> str | None:
    match = re.search(
        r"(?m)^[ \t]*(?:function[ \t]+)?" + re.escape(name)
        + r"[ \t]*\([ \t]*\)[ \t]*\{",
        code,
    )
    if match is None:
        return None
    opening = match.end() - 1
    depth = 1
    quote = None
    index = opening + 1
    while index < len(code):
        char = code[index]
        if quote == "'":
            if char == "'":
                quote = None
            index += 1
            continue
        if quote == '"':
            if char == "\\" and index + 1 < len(code):
                index += 2
                continue
            if char == '"':
                quote = None
            index += 1
            continue
        if char in ("'", '"'):
            quote = char
            index += 1
            continue
        if char == "\\" and index + 1 < len(code):
            index += 2
            continue
        if char == "$" and index + 1 < len(code) and code[index + 1] == "{":
            index = _skip_shell_parameter(code, index + 2)
            continue
        if char == "{":
            depth += 1
        elif char == "}":
            depth -= 1
            if depth == 0:
                return code[opening + 1:index]
        index += 1
    return None


def _shell_wait_variables(code: str) -> set[str]:
    variables = set()
    for match in re.finditer(
        r"\bfor[ \t]+([A-Za-z_][A-Za-z0-9_]*)[ \t]+in[ \t]+([^;\r\n]+)",
        code,
    ):
        if "sipa_dele_wait" in match.group(2):
            variables.add(match.group(1))
    for _ in range(4):
        before = set(variables)
        for match in re.finditer(
            r"(?m)^[ \t]*([A-Za-z_][A-Za-z0-9_]*)="
            r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?[ \t]*(?:[;\r\n]|$)",
            code,
        ):
            if match.group(2) in variables:
                variables.add(match.group(1))
        if variables == before:
            break
    return variables


def _shell_state_token(variable: str) -> str:
    name = re.escape(variable)
    return r'(?:"\$\{?' + name + r'\}?"|\$\{?' + name + r'\}?)'


def _shell_wait_contract(code: str) -> tuple[bool, str | None]:
    wait_variables = _shell_wait_variables(code)
    reads = []
    for match in re.finditer(
        r"(?P<var>[A-Za-z_][A-Za-z0-9_]*)=\$\([ \t]*cat[ \t]+"
        r"(?P<arg>[^)\r\n]+?)[ \t]*\)",
        code,
    ):
        argument = match.group("arg")
        referenced = set(
            re.findall(r"\$\{?([A-Za-z_][A-Za-z0-9_]*)\}?", argument)
        )
        if (
            "sipa_dele_wait" not in argument
            and not referenced.intersection(wait_variables)
        ):
            continue
        tail = code[match.end():]
        tail_match = re.match(
            r"[ \t]*\|\|[ \t]*" + _SHELL_FAIL_ACTION, tail
        )
        reads.append((match, bool(tail_match)))
    if not reads:
        return False, "loader does not read sipa_dele_wait"
    if any(not fail_closed for _, fail_closed in reads):
        return False, "loader does not fail closed when sipa_dele_wait fails"
    read, _ = reads[0]
    variable = read.group("var")
    token = _shell_state_token(variable)
    check = re.search(
        r"\[[ \t]*" + token + r'[ \t]*=[ \t]*"?1"?[ \t]*\]'
        r"[ \t]*\|\|[ \t]*" + _SHELL_FAIL_ACTION,
        code,
    )
    if check is None:
        return False, "loader does not accept only readiness state 1"
    between = code[read.end():check.start()]
    if re.search(
        r"(?m)(?:^|[;\r\n])[ \t]*" + re.escape(variable) + r"=[^=]",
        between,
    ):
        return False, "loader overwrites captured readiness state"
    return True, None


def _shell_call_propagates(code: str, position: int) -> bool:
    tail = code[position:]
    if re.match(r"[ \t]*\|\|[ \t]*" + _SHELL_FAIL_ACTION, tail):
        return True
    line_end = tail.find("\n")
    if line_end < 0:
        line_end = len(tail)
    remainder = tail[:line_end].strip(" \t\r;")
    if remainder:
        return False
    following = tail[line_end + 1:] if line_end < len(tail) else ""
    return re.match(
        r"^[ \t]*(?:exit|return)[ \t]+\$\?[ \t]*(?:[;\r\n]|$)",
        following,
    ) is not None


def audit_runtime(root: str | os.PathLike[str]) -> dict:
    """Check the existing MU300 gate, when that runtime is present."""
    root_path = _root(root)
    if not root_path.is_dir():
        raise ValueError("Offline root is not a directory: " + str(root_path))
    loader_path = _safe_join(root_path, RUNTIME_LOADER)
    dialer_path = _safe_join(root_path, RUNTIME_DIALER)
    report = {
        "root": str(root_path),
        "loader": str(RUNTIME_LOADER),
        "dialer": str(RUNTIME_DIALER),
        "checked": False,
        "blockers": [],
    }
    if not loader_path.exists() and not dialer_path.exists():
        report["blockers"].append("MU300 SIPA runtime gate is absent")
        return report
    if not loader_path.is_file():
        report["blockers"].append("sipa-dele-start is missing")
        return report
    if not dialer_path.is_file():
        report["blockers"].append("mobile-data is missing")
        return report

    loader = _strip_shell_comments(loader_path.read_text(encoding="utf-8"))
    dialer = _strip_shell_comments(dialer_path.read_text(encoding="utf-8"))

    if re.search(r"(?<![A-Za-z0-9_])dmesg(?![A-Za-z0-9_])", loader):
        report["blockers"].append("loader still uses a dmesg readiness heuristic")
    if "AT+SPACTCARD=$MU300_SIM_SLOT;+CGATT?" not in loader:
        report["blockers"].append("loader does not scope CGATT to the selected SIM")
    wait_ok, wait_problem = _shell_wait_contract(loader)
    if not wait_ok and wait_problem not in report["blockers"]:
        report["blockers"].append(wait_problem)

    insmods = list(
        re.finditer(r"(?<![A-Za-z0-9_-])insmod(?![A-Za-z0-9_-])", loader)
    )
    if insmods:
        readiness_functions = []
        for match in re.finditer(
            r"(?m)^[ \t]*(?:function[ \t]+)?"
            r"([A-Za-z_][A-Za-z0-9_]*)[ \t]*\([ \t]*\)[ \t]*\{",
            loader,
        ):
            name = match.group(1)
            body = _shell_function(loader, name)
            if body is not None and _shell_wait_contract(body)[0]:
                readiness_functions.append(name)
        if not readiness_functions:
            report["blockers"].append(
                "loader does not verify readiness after insmod"
            )
        else:
            names = "|".join(re.escape(name) for name in readiness_functions)
            calls = list(
                re.finditer(
                    r"(?m)^[ \t]*(?:" + names
                    + r")(?=[ \t;\r\n]|$)",
                    loader,
                )
            )
            if any(
                not _shell_call_propagates(loader, call.end())
                for call in calls
            ):
                report["blockers"].append(
                    "loader does not propagate readiness failure"
                )
            for insmod in insmods:
                if not any(call.start() > insmod.end() for call in calls):
                    report["blockers"].append(
                        "loader does not verify readiness after insmod"
                    )
                    break

    up_locked = _shell_function(dialer, "up_locked")
    activation_pattern = re.compile(r"AT\+CGACT=1(?!\d)")
    if up_locked is None:
        report["blockers"].append("mobile-data gate is missing or not before CGACT")
    else:
        outside = dialer.replace(up_locked, "", 1)
        if activation_pattern.search(outside):
            report["blockers"].append(
                "mobile-data activates a PDP outside gated up_locked"
            )
        gate_match = re.search(
            r"(?m)^[ \t]*(?:[A-Za-z_][A-Za-z0-9_]*=(?:"
            r'"[^"]*"|\'[^\']*\'|[^\s;|&]+)[ \t]+)*(?:\S*/)?'
            r"sipa-dele-start(?=[ \t\r\n]|$)[^\r\n]*?\|\|[ \t]*"
            + _SHELL_FAIL_ACTION,
            up_locked,
        )
        if gate_match is None:
            gate_match = re.search(
                r"(?m)^[ \t]*if[ \t]+![ \t]*(?:"
                r"[A-Za-z_][A-Za-z0-9_]*=[^ \t\r\n]+[ \t]+)*"
                r"(?:\S*/)?sipa-dele-start(?=[ \t\r\n;]|$)[^\r\n;]*"
                r"(?:;[ \t]*then|\r?\n[ \t]*then)\b[^\n]*?"
                + _SHELL_FATAL + r".*?\bfi\b",
                up_locked,
                re.DOTALL,
            )
        activations = list(activation_pattern.finditer(up_locked))
        if gate_match is None:
            report["blockers"].append(
                "mobile-data gate is missing or not before CGACT"
            )
        elif not activations:
            report["blockers"].append(
                "mobile-data gate is missing or not before CGACT"
            )
        elif any(match.start() < gate_match.start() for match in activations):
            report["blockers"].append(
                "mobile-data gate is missing or not before CGACT"
            )
    report["checked"] = True
    report["ready"] = not report["blockers"]
    return report


def _json(value: object) -> None:
    print(json.dumps(value, ensure_ascii=False, indent=2, sort_keys=True))


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    apply_parser = sub.add_parser("apply", help="apply the readiness ABI")
    apply_parser.add_argument("kernel", type=Path)

    audit_parser = sub.add_parser("audit", help="audit delegate source")
    audit_parser.add_argument("kernel", type=Path)
    audit_parser.add_argument("--module", type=Path)
    audit_parser.add_argument("--root", type=Path)
    audit_parser.add_argument("--release")

    module_parser = sub.add_parser("module", help="audit a compiled sipa-dele.ko")
    module_parser.add_argument("module", type=Path)
    module_parser.add_argument("--release")

    runtime_parser = sub.add_parser("runtime", help="audit an offline MU300 root")
    runtime_parser.add_argument("root", type=Path)

    args = parser.parse_args(argv)
    try:
        if args.command == "apply":
            _json(apply(args.kernel))
            return 0
        if args.command == "module":
            _json(audit_module(args.module, release=args.release))
            return 0
        if args.command == "runtime":
            report = audit_runtime(args.root)
            _json(report)
            return 0 if report.get("ready") else 1

        report = audit_source(args.kernel)
        reports = {"source": report}
        if args.module is not None:
            reports["module"] = audit_module(
                args.module, release=args.release
            )
        if args.root is not None:
            reports["runtime"] = audit_runtime(args.root)
        _json(reports)
        ok = report["ready"]
        if args.module is not None:
            ok = ok and reports["module"]["readiness_abi"]
        if args.root is not None:
            ok = ok and bool(reports["runtime"].get("ready"))
        return 0 if ok else 1
    except (OSError, ValueError) as exc:
        print("sipa-lts: " + str(exc), file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
