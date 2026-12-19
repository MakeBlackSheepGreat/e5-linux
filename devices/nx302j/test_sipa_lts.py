import hashlib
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


HERE = Path(__file__).resolve().parent
MODULE = runpy.run_path(str(HERE / "sipa-lts.py"))
POWER_LOCK_PATCH = HERE.parent / "common/sipa-data-path.patch"
SOURCE_ROOT = Path("drivers/unisoc_platform/net/sipa_delegate")
CMN = SOURCE_ROOT / "sipa_dele_cmn.c"
CP = SOURCE_ROOT / "sipa_dele_cp_in_ap.c"
PRIV = SOURCE_ROOT / "sipa_dele_priv.h"
DT_PROBE = Path("arch/arm64/boot/dts/unisoc/nx302j-sipa-probe.dts")
GCC = shutil.which("gcc")


PRIV_FIXTURE = """\
#ifndef _SIPA_DELE_PRIV_H_
#define _SIPA_DELE_PRIV_H_
#include <linux/mutex.h>
#include <linux/sipc.h>
#include <linux/sipa.h>
struct sipa_delegator {
\tbool connected;
\tstruct mutex power_lock;
};
#endif
"""


CP_FIXTURE = """\
#include <linux/device.h>
static struct cp_delegator *s_cp_delegator;
static DEVICE_ATTR_RW(sipa_dele_reset);
static struct attribute *sipa_dele_attrs[] = {
\t&dev_attr_sipa_dele_reset.attr,
\tNULL,
};
ATTRIBUTE_GROUPS(sipa_dele);
static int sipa_dele_init_sysfs(struct cp_delegator *cp_delegator)
{
\tstruct sipa_delegator *delegator = &cp_delegator->delegator;
\treturn sysfs_create_groups(&delegator->pdev->kobj, sipa_dele_groups);
}
static void cp_on_cmd(struct sipa_delegator *delegator)
{
\tmutex_lock(&delegator->power_lock);
\tif (delegator->cfg->sipa_sys_eb)
\t\tpm_runtime_resume_and_get(delegator->pdev);
\telse
\t\tpm_stay_awake(delegator->pdev);
\tmutex_unlock(&delegator->power_lock);
}
static void cp_restart(struct sipa_delegator *delegator)
{
\tmutex_lock(&delegator->power_lock);
\tpm_relax(delegator->pdev);
\tmutex_unlock(&delegator->power_lock);
}
static int cp_init(void)
{
\tmutex_init(&s_cp_delegator->delegator.power_lock);
\tret = sipa_delegator_start(&s_cp_delegator->delegator);
\tsipa_dele_init_sysfs(s_cp_delegator);
\twake_up_process(s_cp_delegator->delegator.thread);
\treturn ret;
}
"""


CMN_FIXTURE = """\
#include <linux/errno.h>
#include <linux/kthread.h>
#include "sipa_dele_priv.h"

static int conn_thread(void *data)
{
\tstruct smsg mrecv;
\tstruct sipa_delegator *delegator = data;
\tint ret;

\tret = smsg_ch_open(delegator->dst, delegator->chan, -1);
\tif (ret != 0) {
\t\tpr_err("sipa_delegator failed to open\\n");
\t\tdelegator->thread = NULL;
\t\treturn ret;
\t}

\tdelegator->connected = true;
\tdelegator->on_open(delegator, 0, 0);

\twhile (!kthread_should_stop()) {
\t\tsmsg_set(&mrecv, delegator->chan, 0, 0, 0);
\t\tret = smsg_recv(delegator->dst, &mrecv, -1);
\t\tif (ret == -EIO || ret == -ENODEV) {
\t\t\t/* channel state is FREE */
\t\t\tusleep_range(5000, 10000);
\t\t\tcontinue;
\t\t}

\t\tswitch (mrecv.type) {
\t\tcase SMSG_TYPE_OPEN:
\t\t\tsmsg_open_ack(delegator->dst, delegator->chan);
\t\t\tdelegator->connected = true;
\t\t\tdelegator->on_open(delegator, mrecv.flag, mrecv.value);
\t\t\tbreak;
\t\tcase SMSG_TYPE_CLOSE:
\t\t\tsmsg_close_ack(delegator->dst, delegator->chan);
\t\t\tdelegator->connected = false;
\t\t\tdelegator->on_close(delegator, mrecv.flag, mrecv.value);
\t\t\tbreak;
\t\tcase SMSG_TYPE_CMD:
\t\t\tdelegator->on_cmd(delegator, mrecv.flag, mrecv.value);
\t\t\tbreak;
\t\tdefault:
\t\t\tbreak;
\t\t}
\t}
\treturn ret;
}

int sipa_delegator_init(struct sipa_delegator *delegator)
{
\tdelegator->connected = false;
\tdelegator->is_powered = true;
\treturn 0;
}

static int common_rm_dependency(void)
{
\tret = sipa_rm_add_dependency(delegator->cons_prod,
\t\t\t\t     delegator->prod_id);
\tif (ret == -EINPROGRESS)
\t\tret = 0;
\tif (ret)
\t\tgoto del_res;
del_res:
\treturn ret;
}
"""


def make_sipa_module(release="6.18.54-nx302j-lts3", *, skip=None):
    """Build a minimal ELF64 AArch64 module with the readiness wiring."""
    text_size = 0x200
    rodata_strings = bytearray(b"%d\n\x00" + b"1\n\x00")
    ready_name_offset = len(rodata_strings)
    rodata_strings.extend(b"sipa_dele_ready\x00")
    wait_name_offset = len(rodata_strings)
    rodata_strings.extend(b"sipa_dele_wait\x00")
    rodata_strings_padded = bytes(rodata_strings).ljust(
        (len(rodata_strings) + 7) & ~7, b"\x00"
    )

    rodata = bytearray(0x80)
    group_offset = 0x20
    data = bytearray(0xA0)
    groups_offset = 0x00
    attrs_offset = 0x20
    reset_attr_offset = 0x40
    ready_attr_offset = 0x60
    wait_attr_offset = 0x80
    struct.pack_into("<H", data, ready_attr_offset + 8, 0o444)
    struct.pack_into("<H", data, wait_attr_offset + 8, 0o444)

    modinfo = (
        b"description=test readiness module\x00"
        b"name=sipa_dele\x00"
        b"vermagic=" + release.encode("ascii")
        + b" SMP preempt mod_unload aarch64\x00"
    )

    channel_offset = 0x00
    conn_offset = 0x20
    ready_show_offset = 0xA0
    wait_show_offset = 0xE0
    symbols = [
        ("", 0, 0, 0, 0, 0),
        (".text", 0, 3, 1, 0, 0),
        (".rodata.str1.8", 0, 3, 2, 0, 0),
        (".rodata", 0, 3, 3, 0, 0),
        (".data", 0, 3, 4, 0, 0),
        ("sipa_dele_channel_status", 0, 2, 1, channel_offset, 0x20),
        ("conn_thread", 0, 2, 1, conn_offset, 0x80),
        ("sipa_dele_ready_show", 0, 2, 1, ready_show_offset, 0x40),
        ("sipa_dele_wait_show", 0, 2, 1, wait_show_offset, 0x100),
        ("sipa_dele_groups", 0, 1, 4, groups_offset, 0x10),
        ("sipa_dele_attrs", 0, 1, 4, attrs_offset, 0x20),
        ("dev_attr_sipa_dele_reset", 0, 1, 4, reset_attr_offset, 0x20),
        ("dev_attr_sipa_dele_ready", 0, 1, 4, ready_attr_offset, 0x20),
        ("dev_attr_sipa_dele_wait", 0, 1, 4, wait_attr_offset, 0x20),
    ]
    first_global = len(symbols)
    for name in (
        "sysfs_emit",
        "__wake_up",
        "init_wait_entry",
        "prepare_to_wait_event",
        "schedule_timeout",
        "finish_wait",
    ):
        symbols.append((name, 1, 0, 0, 0, 0))

    symbol_strings = bytearray(b"\x00")
    symbol_offsets = {"": 0}
    for name, *_rest in symbols:
        if name and name not in symbol_offsets:
            symbol_offsets[name] = len(symbol_strings)
            symbol_strings.extend(name.encode("ascii") + b"\x00")
    symbol_indices = {
        name: index for index, (name, *_rest) in enumerate(symbols) if name
    }

    symtab = bytearray()
    for name, bind, symbol_type, shndx, value, size in symbols:
        symtab.extend(
            struct.pack(
                "<IBBHQQ",
                symbol_offsets[name],
                (bind << 4) | symbol_type,
                0,
                shndx,
                value,
                size,
            )
        )

    def rela_entry(offset, rtype, symbol_name, addend=0):
        symbol_index = symbol_indices[symbol_name]
        info = (symbol_index << 32) | rtype
        return struct.pack("<QQq", offset, info, addend)

    text_relocs = bytearray()
    for function_offset, format_offset in (
        (ready_show_offset, 0),
        (wait_show_offset, 4),
    ):
        text_relocs.extend(
            rela_entry(
                function_offset + 0x08, 275, ".rodata.str1.8", format_offset
            )
        )
        text_relocs.extend(
            rela_entry(
                function_offset + 0x0C, 277, ".rodata.str1.8", format_offset
            )
        )
        text_relocs.extend(
            rela_entry(function_offset + 0x20, 283, "sysfs_emit")
        )
    if skip != "wait_calls":
        for offset, name in (
            (0x30, "init_wait_entry"),
            (0x34, "prepare_to_wait_event"),
            (0x38, "schedule_timeout"),
            (0x3C, "finish_wait"),
        ):
            text_relocs.extend(
                rela_entry(wait_show_offset + offset, 283, name)
            )
    if skip != "wake_call":
        text_relocs.extend(
            rela_entry(channel_offset + 0x08, 283, "__wake_up")
        )

    rodata_relocs = bytearray()
    if skip != "attr_link":
        rodata_relocs.extend(
            rela_entry(
                group_offset + 0x20, 257, ".data", attrs_offset
            )
        )

    data_relocs = bytearray()
    data_relocs.extend(
        rela_entry(groups_offset, 257, ".rodata", group_offset)
    )
    data_relocs.extend(
        rela_entry(attrs_offset, 257, "dev_attr_sipa_dele_reset")
    )
    if skip != "attr_link":
        data_relocs.extend(
            rela_entry(attrs_offset + 8, 257, "dev_attr_sipa_dele_ready")
        )
    data_relocs.extend(
        rela_entry(attrs_offset + 16, 257, "dev_attr_sipa_dele_wait")
    )
    data_relocs.extend(
        rela_entry(
            ready_attr_offset, 257, ".rodata.str1.8", ready_name_offset
        )
    )
    if skip != "show_link":
        data_relocs.extend(
            rela_entry(
                ready_attr_offset + 16, 257, "sipa_dele_ready_show"
            )
        )
    data_relocs.extend(
        rela_entry(
            wait_attr_offset, 257, ".rodata.str1.8", wait_name_offset
        )
    )
    data_relocs.extend(
        rela_entry(wait_attr_offset + 16, 257, "sipa_dele_wait_show")
    )

    section_names = [
        "",
        ".text",
        ".rodata.str1.8",
        ".rodata",
        ".data",
        ".modinfo",
        ".rela.text",
        ".rela.rodata",
        ".rela.data",
        ".symtab",
        ".strtab",
        ".shstrtab",
    ]
    shstrtab = bytearray(b"\x00")
    shname_offsets = {"": 0}
    for name in section_names[1:]:
        shname_offsets[name] = len(shstrtab)
        shstrtab.extend(name.encode("ascii") + b"\x00")

    payloads = {
        1: bytes(text_size),
        2: rodata_strings_padded,
        3: bytes(rodata),
        4: bytes(data),
        5: modinfo,
        6: bytes(text_relocs),
        7: bytes(rodata_relocs),
        8: bytes(data_relocs),
        9: bytes(symtab),
        10: bytes(symbol_strings),
        11: bytes(shstrtab),
    }
    metadata = {
        1: (".text", 1, 0x6, 0, 0, 4, 0),
        2: (".rodata.str1.8", 1, 0x2, 0, 0, 1, 0),
        3: (".rodata", 1, 0x2, 0, 0, 8, 0),
        4: (".data", 1, 0x3, 0, 0, 8, 0),
        5: (".modinfo", 1, 0x2, 0, 0, 1, 0),
        6: (".rela.text", 4, 0x40, 9, 1, 8, 24),
        7: (".rela.rodata", 4, 0x40, 9, 3, 8, 24),
        8: (".rela.data", 4, 0x40, 9, 4, 8, 24),
        9: (".symtab", 2, 0, 10, first_global, 8, 24),
        10: (".strtab", 3, 0, 0, 0, 1, 0),
        11: (".shstrtab", 3, 0, 0, 0, 1, 0),
    }

    image = bytearray(64)
    offsets = {}
    for index in range(1, len(section_names)):
        _, _, _, _, _, align, _ = metadata[index]
        if align > 1 and len(image) % align:
            image.extend(b"\x00" * (align - len(image) % align))
        offsets[index] = len(image)
        image.extend(payloads[index])
    if len(image) % 8:
        image.extend(b"\x00" * (8 - len(image) % 8))
    section_table_offset = len(image)
    image.extend(b"\x00" * 64)
    for index in range(1, len(section_names)):
        name, section_type, flags, link, info, align, entsize = metadata[index]
        image.extend(
            struct.pack(
                "<IIQQQQIIQQ",
                shname_offsets[name],
                section_type,
                flags,
                0,
                offsets[index],
                len(payloads[index]),
                link,
                info,
                align,
                entsize,
            )
        )
    ident = b"\x7fELF" + bytes((2, 1, 1, 0)) + b"\x00" * 8
    header = struct.pack(
        "<16sHHIQQQIHHHHHH",
        ident,
        1,
        183,
        1,
        0,
        0,
        section_table_offset,
        0,
        64,
        0,
        0,
        64,
        len(section_names),
        11,
    )
    image[:64] = header
    return bytes(image)


def function(source, name):
    marker = name + "("
    start = source.index(marker)
    start = source.rfind("\n", 0, start) + 1
    if not source[start:source.index(marker)].strip():
        previous = source.rfind("\n", 0, start - 1)
        start = previous + 1
    brace = source.index("{", start)
    depth = 0
    for index in range(brace, len(source)):
        if source[index] == "{":
            depth += 1
        elif source[index] == "}":
            depth -= 1
            if depth == 0:
                return source[start:index + 1]
    raise AssertionError("unterminated C function: " + name)


class SipaFixture(unittest.TestCase):
    def setUp(self):
        self.tempdir = tempfile.TemporaryDirectory(prefix="nx302j-sipa-")
        self.addCleanup(self.tempdir.cleanup)
        self.root = Path(self.tempdir.name) / "kernel"
        for relative, text in (
            (PRIV, PRIV_FIXTURE),
            (CP, CP_FIXTURE),
            (CMN, CMN_FIXTURE),
            (DT_PROBE, "/ { remote-base = <0x1>; };\n"),
        ):
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")

    def run_c(self, code):
        if GCC is None:
            self.skipTest("gcc is required")
        with tempfile.TemporaryDirectory(prefix="nx302j-sipa-c-") as folder:
            source = Path(folder) / "test.c"
            binary = Path(folder) / "test.exe" if os.name == "nt" else Path(folder) / "test"
            source.write_text(
                "#include <stddef.h>\n" + code.replace("\\t", "    "),
                encoding="utf-8",
                newline="\n",
            )
            build = subprocess.run(
                [GCC, "-std=c11", "-Wall", "-Werror", "-Wno-unused-function",
                 str(source), "-o", str(binary)],
                capture_output=True, text=True, timeout=30,
            )
            self.assertEqual(build.returncode, 0, build.stderr)
            subprocess.run([str(binary)], check=True, timeout=15)

    def test_apply_is_complete_idempotent_and_touches_only_three_files(self):
        def tree_hashes():
            return {
                path.relative_to(self.root): hashlib.sha256(path.read_bytes()).hexdigest()
                for path in self.root.rglob("*")
                if path.is_file()
            }

        before = tree_hashes()
        first = MODULE["apply"](self.root)
        self.assertEqual(first["status"], "applied")
        self.assertTrue(first["ready"])
        self.assertFalse(first["hardware_resources_changed"])
        self.assertFalse(first["remote_base_is_readiness_signal"])
        after = tree_hashes()
        changed = {path for path in before if before[path] != after[path]}
        self.assertEqual(changed, set((PRIV, CP, CMN)))
        self.assertNotIn(DT_PROBE, changed)
        second = MODULE["apply"](self.root)
        self.assertEqual(second["status"], "already-applied")
        self.assertEqual(after, tree_hashes())

    def test_common_sipa_sys_eb_fix_is_a_hard_precondition(self):
        report = MODULE["validate_common_fixes"](self.root)
        self.assertEqual(report["power_lock_file"], CP.as_posix())
        self.assertEqual(report["power_lock_operations"], 5)

        path = self.root / CP
        text = path.read_text(encoding="utf-8")
        path.write_text(
            text.replace(
                "\tmutex_lock(&delegator->power_lock);\n",
                "",
            ),
            encoding="utf-8",
            newline="\n",
        )
        before = path.read_bytes()
        with self.assertRaisesRegex(ValueError, "devices/common/sipa.py"):
            MODULE["apply"](self.root)
        self.assertEqual(path.read_bytes(), before)

    def test_common_patch_assigns_all_power_locks_to_cp(self):
        additions = {}
        current = None
        for line in POWER_LOCK_PATCH.read_text(encoding="utf-8").splitlines():
            if line.startswith("+++ b/"):
                current = line[len("+++ b/"):]
                additions.setdefault(current, [])
            elif current is not None and line.startswith("+") and not line.startswith("+++"):
                additions[current].append(line[1:])

        cp = additions[CP.as_posix()]
        cmn = additions[CMN.as_posix()]
        total = 0
        for marker, expected, _ in MODULE["POWER_LOCK_OPERATIONS"]:
            text = marker.decode("ascii")
            found = sum(line.count(text) for line in cp)
            self.assertEqual(found, expected)
            total += found
        self.assertEqual(total, 5)
        self.assertNotIn("power_lock", "\n".join(cmn))

    def test_unknown_anchor_is_rejected_without_partial_writes(self):
        cmn = self.root / CMN
        cmn.write_text(
            cmn.read_text(encoding="utf-8").replace(
                "\tdelegator->connected = true;\n"
                "\tdelegator->on_open(delegator, 0, 0);\n",
                "\tdelegator->connected = true;\n",
            ),
            encoding="utf-8",
            newline="\n",
        )
        snapshot = {
            relative: (self.root / relative).read_bytes()
            for relative in (PRIV, CP, CMN)
        }
        with self.assertRaisesRegex(ValueError, "initial OPEN completion"):
            MODULE["apply"](self.root)
        self.assertEqual(
            snapshot,
            {
                relative: (self.root / relative).read_bytes()
                for relative in (PRIV, CP, CMN)
            },
        )

    def test_partial_readiness_abi_is_rejected_without_writes(self):
        cp = self.root / CP
        cp.write_text(
            cp.read_text(encoding="utf-8").replace(
                "static DEVICE_ATTR_RW(sipa_dele_reset);\n",
                "static DEVICE_ATTR_RW(sipa_dele_reset);\n"
                "static DEVICE_ATTR_RO(sipa_dele_ready);\n",
            ),
            encoding="utf-8",
            newline="\n",
        )
        snapshot = {
            path.relative_to(self.root): path.read_bytes()
            for path in self.root.rglob("*")
            if path.is_file()
        }
        with self.assertRaisesRegex(ValueError, "Partial/unknown"):
            MODULE["apply"](self.root)
        self.assertEqual(
            snapshot,
            {
                path.relative_to(self.root): path.read_bytes()
                for path in self.root.rglob("*")
                if path.is_file()
            },
        )

    def test_wait_ready_timeout_interrupt_failure_and_close_race(self):
        MODULE["apply"](self.root)
        source = (self.root / CP).read_text(encoding="utf-8")
        model = r'''
#include <assert.h>
#include <errno.h>
#include <stdarg.h>
#include <stdio.h>
#define ssize_t long
struct device { int unused; };
struct device_attribute { int unused; };
struct sipa_delegator { int channel_status, channel_wait; };
struct wrapper { struct sipa_delegator delegator; } instance;
static struct wrapper *s_cp_delegator = &instance;
static int waits, next_status;
static long wait_result;
static int atomic_read(int *value) { return *value; }
static unsigned msecs_to_jiffies(unsigned value) { return value; }
static long do_wait(unsigned timeout) {
\tassert(timeout == 3000);
\twaits++;
\tinstance.delegator.channel_status = next_status;
\treturn wait_result;
}
#define wait_event_interruptible_timeout(queue, condition, timeout) \
\t((condition) ? 1 : do_wait(timeout))
static int sysfs_emit(char *buf, const char *format, ...) {
\tva_list args;
\tva_start(args, format);
\tint count = vsprintf(buf, format, args);
\tva_end(args);
\treturn count;
}
'''
        checks = r'''
int main(void) {
\tchar buf[40];
\tinstance.delegator.channel_status = 1;
\tassert(sipa_dele_wait_show(0, 0, buf) == 2 && !waits && !strcmp(buf, "1\n"));
\tinstance.delegator.channel_status = -ENODEV;
\tassert(sipa_dele_wait_show(0, 0, buf) == -ENODEV && !waits);
\tfor (int pass = 0; pass < 5; pass++) {
\t\tinstance.delegator.channel_status = 0;
\t\tnext_status = 1;
\t\twait_result = 1;
\t\tif (pass == 1) wait_result = 0;
\t\tif (pass == 2) wait_result = -EINTR;
\t\tif (pass == 3) next_status = -EIO;
\t\tif (pass == 4) next_status = 0;
\t\tlong ret = sipa_dele_wait_show(0, 0, buf);
\t\tlong expected[] = {2, -ETIMEDOUT, -EINTR, -EIO, -EAGAIN};
\t\tassert(ret == expected[pass] && waits == pass + 1);
\t}
\tinstance.delegator.channel_status = 0;
\tassert(sipa_dele_ready_show(0, 0, buf) == 2 && !strcmp(buf, "0\n"));
\tinstance.delegator.channel_status = -19;
\tassert(sipa_dele_ready_show(0, 0, buf) == 4 && !strcmp(buf, "-19\n"));
\treturn 0;
}
'''
        self.run_c(
            model
            + "\n#include <string.h>\n"
            + function(source, "sipa_dele_ready_show")
            + function(source, "sipa_dele_wait_show")
            + checks
        )

    def test_channel_status_tracks_open_close_error_and_reopen(self):
        MODULE["apply"](self.root)
        source = (self.root / CMN).read_text(encoding="utf-8")
        model = r'''
#include <assert.h>
#include <stdbool.h>
#include <errno.h>
#define pr_info(...) ((void)0)
#define pr_err(...) ((void)0)
enum { SMSG_TYPE_OPEN = 1, SMSG_TYPE_CLOSE, SMSG_TYPE_CMD };
struct smsg { int channel, type, flag, value; };
struct sipa_delegator {
\tint dst, chan, channel_status, channel_wait, thread_value, *thread;
\tbool connected;
\tvoid (*on_open)(void *, int, int), (*on_close)(void *, int, int),
\t\t(*on_cmd)(void *, int, int);
};
static int step, open_error, opens, closes, commands, wakes;
static struct sipa_delegator *current;
static int atomic_xchg(int *value, int next) {
\tint old = *value;
\t*value = next;
\treturn old;
}
static void wake_up_interruptible_all(int *wait) { wakes++; }
static int smsg_ch_open(int dst, int chan, int timeout) { return open_error; }
static int kthread_should_stop(void) { return step >= 5; }
static void usleep_range(int low, int high) {}
static void smsg_set(struct smsg *msg, int channel, int type, int flag, int value) {
\tmsg->channel = channel;
\tmsg->type = type;
}
static int smsg_recv(int dst, struct smsg *msg, int timeout) {
\tstep++;
\tswitch (step) {
\tcase 1: msg->type = SMSG_TYPE_CLOSE; break;
\tcase 2: assert(!current->channel_status && !current->connected); return -EIO;
\tcase 3: msg->type = SMSG_TYPE_OPEN; break;
\tcase 4: assert(current->channel_status == 1 && current->connected);
\t\tmsg->type = SMSG_TYPE_CMD; break;
\tdefault: break;
\t}
\treturn 0;
}
static void smsg_open_ack(int dst, int channel) {}
static void smsg_close_ack(int dst, int channel) {}
static void on_open(void *data, int flag, int value) {
\tassert(((struct sipa_delegator *)data)->connected);
\topens++;
}
static void on_close(void *data, int flag, int value) {
\tassert(!((struct sipa_delegator *)data)->connected);
\tcloses++;
}
static void on_command(void *data, int flag, int value) { commands++; }
'''
        checks = r'''
int main(void) {
\tstruct sipa_delegator delegator = {
\t\t.thread_value = 1, .on_open = on_open, .on_close = on_close,
\t\t.on_cmd = on_command
\t};
\tdelegator.thread = &delegator.thread_value;
\tcurrent = &delegator;
\tassert(!conn_thread(&delegator));
\tassert(opens == 2 && closes == 1 && commands == 1 && wakes == 3);
\tstep = 0;
\topen_error = -ENODEV;
\tdelegator.channel_status = 0;
\tassert(conn_thread(&delegator) == -ENODEV);
\tassert(delegator.channel_status == -ENODEV && !delegator.thread);
\treturn 0;
}
'''
        self.run_c(
            model
            + function(source, "sipa_dele_channel_status")
            + function(source, "conn_thread")
            + checks
        )

    def test_source_audit_handles_comments_and_requires_registration(self):
        cp = self.root / CP
        comment = (
            "\n/* sipa_dele_ready_show sipa_dele_wait_show "
            "DEVICE_ATTR_RO(sipa_dele_ready) "
            "DEVICE_ATTR_RO(sipa_dele_wait) */\n"
        )
        cp.write_text(
            cp.read_text(encoding="utf-8") + comment,
            encoding="utf-8",
            newline="\n",
        )
        report = MODULE["apply"](self.root)
        self.assertEqual(report["status"], "applied")
        self.assertTrue(report["ready"], report)

        installed = cp.read_text(encoding="utf-8")
        tampered = installed.replace(
            "\t&dev_attr_sipa_dele_wait.attr,\n", "", 1
        )
        self.assertNotEqual(tampered, installed)
        cp.write_text(tampered, encoding="utf-8", newline="\n")
        snapshot = cp.read_bytes()
        audit = MODULE["audit_source"](self.root)
        self.assertFalse(audit["ready"])
        self.assertIn(
            "wait attribute registration", audit["readiness_missing"]
        )
        with self.assertRaisesRegex(ValueError, "Partial/unknown"):
            MODULE["apply"](self.root)
        self.assertEqual(cp.read_bytes(), snapshot)

    def test_module_audit_requires_elf_symbols_and_sysfs_wiring(self):
        release = "6.18.54-nx302j-lts3"
        module = (
            self.root / "lib/modules" / release / "sipa-dele.ko"
        )
        module.parent.mkdir(parents=True)
        module.write_bytes(make_sipa_module(release))
        report = MODULE["audit_module"](module, release=release)
        self.assertTrue(report["readiness_abi"])
        self.assertEqual(report["release"], release)

        with self.assertRaisesRegex(ValueError, "ELF64 AArch64"):
            module.write_bytes(
                b"vermagic=" + release.encode() + b"\x00"
                b"sipa_dele_wait\x00sipa_dele_ready\x00"
            )
            MODULE["audit_module"](module, release=release)

        for defect in ("attr_link", "show_link", "wait_calls", "wake_call"):
            with self.subTest(defect=defect):
                module.write_bytes(make_sipa_module(release, skip=defect))
                with self.assertRaisesRegex(ValueError, "readiness ABI"):
                    MODULE["audit_module"](module, release=release)

        module.write_bytes(make_sipa_module(release))
        with self.assertRaisesRegex(ValueError, "vermagic"):
            MODULE["audit_module"](module, release="other-release")

    def test_runtime_gate_contracts_reject_comment_and_failure_bypasses(self):
        runtime = Path(self.tempdir.name) / "root"
        loader = runtime / "opt/mu300/bin/sipa-dele-start"
        dialer = runtime / "opt/mu300/bin/mobile-data"
        loader.parent.mkdir(parents=True)
        dialer.parent.mkdir(parents=True, exist_ok=True)
        safe_loader = (
            "#!/bin/sh\n"
            "# dmesg | grep is deliberately not a readiness signal\n"
            "state=$(cat \"$SYSFS\"/*/sipa_dele_wait) || exit 1\n"
            "[ \"$state\" = 1 ] || exit 1\n"
            "mu300-at -t 8 \"AT+SPACTCARD=$MU300_SIM_SLOT;+CGATT?\"\n"
        )
        safe_dialer = (
            "up_locked() {\n"
            "  MU300_DELE_WAIT=20 /opt/mu300/bin/sipa-dele-start "
            ">/tmp/sipa.log 2>&1 || {\n"
            "    echo 'delegate blocked' >&2\n"
            "    exit 1\n"
            "  }\n"
            "  mu300-at \"AT+CGACT=1,$CID\"\n"
            "}\n"
        )
        loader.write_text(safe_loader, encoding="utf-8", newline="\n")
        dialer.write_text(safe_dialer, encoding="utf-8", newline="\n")
        runtime_report = MODULE["audit_runtime"](runtime)
        self.assertTrue(runtime_report["ready"], runtime_report)

        loader.write_text(
            "#!/bin/sh\n"
            "# state=$(cat /sys/*/sipa_dele_wait) || exit 1\n"
            "# [ \"$state\" = 1 ] || exit 1\n"
            "mu300-at -t 8 \"AT+SPACTCARD=$MU300_SIM_SLOT;+CGATT?\"\n",
            encoding="utf-8",
            newline="\n",
        )
        commented = MODULE["audit_runtime"](runtime)
        self.assertFalse(commented["ready"])
        self.assertIn(
            "loader does not read sipa_dele_wait", commented["blockers"]
        )

        loader.write_text(
            "#!/bin/sh\n"
            "state=$(cat \"$SYSFS\"/*/sipa_dele_wait) || exit 1\n"
            "[ \"$state\" = 1 ] || exit 1\n"
            "mu300-at -t 8 \"AT+SPACTCARD=$MU300_SIM_SLOT;+CGATT?\"\n",
            encoding="utf-8",
            newline="\n",
        )
        unchecked = loader.read_text(encoding="utf-8").replace(
            "[ \"$state\" = 1 ] || exit 1\n", ""
        )
        loader.write_text(
            unchecked,
            encoding="utf-8",
            newline="\n",
        )
        accepted_any = MODULE["audit_runtime"](runtime)
        self.assertFalse(accepted_any["ready"])
        self.assertIn(
            "loader does not accept only readiness state 1",
            accepted_any["blockers"],
        )

        loader.write_text(
            "#!/bin/sh\n"
            "state=$(cat \"$SYSFS\"/*/sipa_dele_wait) || true\n"
            "[ \"$state\" = 1 ] || exit 1\n"
            "mu300-at -t 8 \"AT+SPACTCARD=$MU300_SIM_SLOT;+CGATT?\"\n",
            encoding="utf-8",
            newline="\n",
        )
        masked = MODULE["audit_runtime"](runtime)
        self.assertFalse(masked["ready"])
        self.assertIn(
            "loader does not fail closed when sipa_dele_wait fails",
            masked["blockers"],
        )

        loader.write_text(
            "#!/bin/sh\n"
            "state=$(cat \"$SYSFS\"/*/sipa_dele_wait) || exit 1\n"
            "[ \"$state\" = 1 ] || exit 1\n"
            "mu300-at 'AT+CGATT?'\n",
            encoding="utf-8",
            newline="\n",
        )
        unscoped = MODULE["audit_runtime"](runtime)
        self.assertFalse(unscoped["ready"])
        self.assertIn(
            "loader does not scope CGATT to the selected SIM",
            unscoped["blockers"],
        )

        dialer.write_text(
            "up_locked() {\n"
            "  mu300-at \"AT+CGACT=1,$CID\"\n"
            "  /opt/mu300/bin/sipa-dele-start || exit 1\n"
            "}\n",
            encoding="utf-8",
            newline="\n",
        )
        early_pdp = MODULE["audit_runtime"](runtime)
        self.assertFalse(early_pdp["ready"])
        self.assertIn(
            "mobile-data gate is missing or not before CGACT",
            early_pdp["blockers"],
        )

        dialer.write_text(
            "up_locked() {\n"
            "  # /opt/mu300/bin/sipa-dele-start || exit 1\n"
            "  mu300-at \"AT+CGACT=1,$CID\"\n"
            "}\n",
            encoding="utf-8",
            newline="\n",
        )
        commented_gate = MODULE["audit_runtime"](runtime)
        self.assertFalse(commented_gate["ready"])
        self.assertIn(
            "mobile-data gate is missing or not before CGACT",
            commented_gate["blockers"],
        )

        dialer.write_text(
            "up_locked() {\n"
            "  /opt/mu300/bin/sipa-dele-start || true\n"
            "  mu300-at \"AT+CGACT=1,$CID\"\n"
            "}\n",
            encoding="utf-8",
            newline="\n",
        )
        nonfatal_gate = MODULE["audit_runtime"](runtime)
        self.assertFalse(nonfatal_gate["ready"])
        self.assertIn(
            "mobile-data gate is missing or not before CGACT",
            nonfatal_gate["blockers"],
        )

        loader.write_text(
            safe_loader
            + "delegate_ready() {\n"
            "  state=$(cat \"$SYSFS\"/*/sipa_dele_wait) || exit 1\n"
            "  [ \"$state\" = 1 ] || exit 1\n"
            "}\n"
            "if modem_up; then\n"
            "  insmod \"$KO\" || exit 1\n"
            "  delegate_ready || true\n"
            "  exit 0\n"
            "fi\n",
            encoding="utf-8",
            newline="\n",
        )
        post_load_bypass = MODULE["audit_runtime"](runtime)
        self.assertFalse(post_load_bypass["ready"])
        self.assertIn(
            "loader does not propagate readiness failure",
            post_load_bypass["blockers"],
        )

        loader.write_text(
            "dmesg | grep remote-base\n",
            encoding="utf-8",
            newline="\n",
        )
        blocked = MODULE["audit_runtime"](runtime)
        self.assertFalse(blocked["ready"])
        self.assertIn(
            "loader still uses a dmesg readiness heuristic",
            blocked["blockers"],
        )

    def test_cli_apply_and_audit_json(self):
        result = subprocess.run(
            [sys.executable, "-B", "-X", "utf8",
             str(HERE / "sipa-lts.py"), "apply", str(self.root)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        report = json.loads(result.stdout)
        self.assertEqual(report["status"], "applied")
        audit = subprocess.run(
            [sys.executable, "-B", "-X", "utf8",
             str(HERE / "sipa-lts.py"), "audit", str(self.root)],
            capture_output=True, text=True, timeout=30,
        )
        self.assertEqual(audit.returncode, 0, audit.stderr)
        self.assertTrue(json.loads(audit.stdout)["source"]["ready"])


if __name__ == "__main__":
    unittest.main()
