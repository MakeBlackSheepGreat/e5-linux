"""Install the pinned NX302J SPI/TCM source set into an offline LTS tree."""
from pathlib import Path
import re
import subprocess
import tempfile

HERE = Path(__file__).resolve().parent
VENDOR = 'b50db5b6224c11db42a246e8fcdaad1e1d59f478'
TP = 'drivers/vendor/common/touchscreen_v2/'
ROMBOOT_FIRMWARE_DELAY_MS = 20000


def sources():
    for name in ('ztp_core.c', 'ztp_report_algo.c', 'ztp_state_change.c', 'ztp_ufp.c',
                 'lcd_state_notify.c', 'ztp_common.h', 'ztp_core.h', 'ztp_ufp.h'):
        yield TP + name, name
    for suffix in ('common_interface.c', 'common_interface.h', 'tcm_core.c', 'tcm_core.h',
                   'tcm_csv_parser.c', 'tcm_device.c', 'tcm_diagnostics.c', 'tcm_recovery.c',
                   'tcm_spi.c', 'tcm_testing.c', 'tcm_testing.h', 'tcm_touch.c',
                   'tcm_zeroflash.c', 'tcm_zeroflash.h'):
        yield TP + 'omnivision_tcm/omnivision_' + suffix, 'omnivision_' + suffix
    name = 'firmware_config/rose/omnivision_config.h'
    yield TP + 'omnivision_tcm/' + name, name
    for name in ('include/vendor/common/zte_tpd.h', 'include/vendor/comdef/zlog_common_base.h'):
        yield name, name


def defer_romboot_firmware(tree):
    """Wait only on the initial workqueue path, never in REPORT_HDL_ROMBOOT.

    The first 6.18 request at 2.467s precedes switch_root at 4.338s. The
    historical 7.2.8 download succeeded at 23.976s. Late binds and recovery
    reports must not acquire a fixed delay or block the IRQ handler.
    """
    path = tree / 'omnivision_tcm_zeroflash.c'
    text = path.read_text(encoding='utf-8')
    if 'NX302J_ROMBOOT_FIRMWARE_DELAY_MS' in text:
        return
    header = '#include "omnivision_tcm_zeroflash.h"'
    if text.count(header) != 1:
        raise ValueError('zeroflash header anchor changed')
    text = text.replace(
        header,
        header + '\n\n#include <linux/delay.h>\n#include <linux/ktime.h>\n'
        '#define NX302J_ROMBOOT_FIRMWARE_DELAY_MS %d' % ROMBOOT_FIRMWARE_DELAY_MS,
        1,
    )
    anchor = re.compile(
        r'(?m)^([ \t]*)case TYPE_ROMBOOT:\s*\n'
        r'([ \t]*)zeroflash_do_romboot_firmware_download\(\);'
    )
    if len(anchor.findall(text)) != 1:
        raise ValueError('zeroflash ROMBOOT function anchor changed')
    text = anchor.sub(
        r'\1case TYPE_ROMBOOT: {\n'
        r'\2/* Only the initial workqueue request can precede switch_root. */\n'
        r'\2u64 now = ktime_to_ms(ktime_get_boottime());\n\n'
        r'\2if (now < NX302J_ROMBOOT_FIRMWARE_DELAY_MS)\n'
        r'\2\tmsleep(NX302J_ROMBOOT_FIRMWARE_DELAY_MS - now);\n'
        r'\2zeroflash_do_romboot_firmware_download();\n\1}', text)
    path.write_text(text, encoding='utf-8')


def keep_identify_in_one_transfer(tree):
    """Read TD4160's 4 + 24 + 1 byte identify frame in the first SPI transfer."""
    path = tree / 'omnivision_tcm_core.c'
    text = path.read_text(encoding='utf-8')
    old = '#define MIN_READ_LENGTH 9'
    new = ('/* TD4160 ROM and application identification fit the 32-byte SPI FIFO. */\n'
           '#define MIN_READ_LENGTH (MESSAGE_HEADER_SIZE + sizeof(struct ovt_tcm_identification) + 1)')
    if text.count('#define MIN_READ_LENGTH ') != 1 or not all(
            text.count(anchor) == 1 for anchor in (
                'tcm_hcd->read_length = MIN_READ_LENGTH;',
                'total_length = MAX(total_length, MIN_READ_LENGTH);',
                'tcm_hcd->read_length + 1);')):
        raise ValueError('unexpected predictive read or input allocation')
    if new in text:
        return
    if old not in text.splitlines():
        raise ValueError('unexpected TD4160 read length')
    path.write_text(text.replace(old, new, 1), encoding='utf-8')


def pace_continued_read(tree):
    """Give the controller time to prepare A5/03 between SPI messages."""
    path = tree / 'omnivision_tcm_core.c'
    text = path.read_text(encoding='utf-8')
    start = text.index('static int ovt_tcm_continued_read(')
    end = text.index('\n}', start)
    block = text[start:end]
    anchor = '\t\tretval = ovt_tcm_read(tcm_hcd,\n\t\t\t\ttcm_hcd->temp.buf,\n\t\t\t\txfer_length + 2);'
    delay = '\t\tusleep_range(100, 150);\n'
    if block.count(anchor) != 1:
        raise ValueError('unexpected TD4160 continued read')
    if delay + anchor in block:
        return
    path.write_text(text[:start] + block.replace(anchor, delay + anchor) + text[end:],
                    encoding='utf-8')


def install(root, vendor):
    parent = root / 'drivers/input/touchscreen'
    target = parent / 'nx302j_ovt'
    if target.exists() or not parent.is_dir():
        raise ValueError('Expected clean touchscreen directory')
    with tempfile.TemporaryDirectory(dir=parent) as work:
        tree = Path(work)
        for source, dest in sources():
            data = subprocess.check_output(['git', '-C', str(vendor), 'show', VENDOR + ':' + source])
            path = tree / dest
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data.replace(b'\r\n', b'\n'))
        subprocess.run(['patch', '--batch', '--fuzz=0', '-p1'], cwd=tree,
                       input=(HERE/'ovt-lts.patch').read_text().encode(), check=True)
        defer_romboot_firmware(tree)
        keep_identify_in_one_transfer(tree)
        pace_continued_read(tree)
        (tree/'Makefile').write_text((HERE/'ovt-lts.mk').read_text())
        tree.rename(target)
    with (parent/'Kconfig').open('a') as file:
        file.write('\nconfig TOUCHSCREEN_NX302J_OVT\n\ttristate "NX302J OmniVision TCM SPI"\n'
                   '\tdepends on INPUT_TOUCHSCREEN && SPI && OF_GPIO && ARCH_SPRD\n')
    with (parent/'Makefile').open('a') as file:
        file.write('\nobj-$(CONFIG_TOUCHSCREEN_NX302J_OVT) += nx302j_ovt/\n')
