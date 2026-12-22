#!/usr/bin/env python3
"""Restore the pinned NX302J BQ256xx/FGU support in an offline kernel tree.

The adapter applies the reviewed NX302J power-driver patches to a staging copy first.
It changes the requested tree only after every patch and compatible match has
been validated. It never builds, deploys, flashes, accesses a device or uses
the network.
"""
from dataclasses import dataclass
import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile


HERE = Path(__file__).resolve().parent
REPOSITORY = HERE.parents[2]
DEFAULT_PATCH_DIR = HERE / 'charge-patches'

BQ = 'drivers/power/supply/bq256xx_charger.c'
FGU = 'drivers/power/supply/sc27xx_fuel_gauge.c'
ADC = 'drivers/iio/adc/sc27xx_adc.c'
EFUSE = 'drivers/nvmem/sc27xx-efuse.c'
EXPECTED_FILES = frozenset((BQ, FGU, ADC, EFUSE))


@dataclass(frozen=True)
class PatchSpec:
    name: str
    sha256: str
    markers: tuple


PATCHES = (
    PatchSpec(
        '0004-nvmem-sc27xx-efuse-add-UMP9620.patch',
        'fb76b10b0b9b6a00d69086a4dc26abdeadcd3e75f19879491525fd3e0f52cad9',
        ('"sprd,ump9620-efuse"', 'ump9620_edata'),
    ),
    PatchSpec(
        '0005-iio-sc27xx-adc-add-UMP9620.patch',
        '8890b17f5897dc8b054eed0445f7c03ef7049cd7b24f669f66c23871f29e84f0',
        ('"sprd,ump9620-adc"', 'vote_regmap'),
    ),
    PatchSpec(
        '0006-power-sc27xx-fuel-gauge-add-UMP9620.patch',
        'ae7ff4d4b2ed50f80965978b323404110bd7264ebd961dfb8b5ffa289082710a',
        ('"sprd,ump9620-fgu"', 'ump9620_info'),
    ),
    PatchSpec(
        '0009-power-bq256xx-drive-the-U30-Air-charger.patch',
        '349815187196608f871b9de0d3e3a63a6afdf2f0b57f080e8d9c5f7900be272a',
        ('bool bq2560x_chg;', 'bq2560x_chg_detect('),
    ),
    PatchSpec(
        '0010-power-sc27xx-fuel-gauge-status-from-bq256xx.patch',
        'dcbe5eef57c72984748bebd0a411d168e4736e5221c090301cdc33971dff588b',
        ('"bq256xx-charger",', "MU300: the U30 Air's SGM41511 (patch 0009)"),
    ),
    PatchSpec(
        '0029-power-bq256xx-notify-charge-switch.patch',
        '86cfda783d585526e1a8396acacaaac14276b25b38afea5b9bd771db1f3a89cc',
        (
            'WRITE_ONCE(bq->chg_off, val->intval == '
            'POWER_SUPPLY_CHARGE_TYPE_NONE);\n\t\tpower_supply_changed(psy);',
        ),
    ),
)

OF_TABLE = 'static const struct of_device_id bq256xx_of_match[] = {'
OF_ANCHOR = (
    '\t{ .compatible = "ti,bq25601", '
    '.data = &bq256xx_chip_info_tbl[BQ25601] },\n'
)
OF_ENTRY = (
    '\t{ .compatible = "ti,bq2560x_chg", '
    '.data = &bq256xx_chip_info_tbl[BQ25601] },\n'
)
I2C_TABLE = 'static const struct i2c_device_id bq256xx_i2c_ids[] = {'
I2C_ANCHOR = (
    '\t{ "bq25601", '
    '(kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n'
)
I2C_ENTRY = (
    '\t{ "bq2560x_chg", '
    '(kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n'
)
I2C_NAMED_ANCHOR = (
    '\t{ .name = "bq25601", '
    '.driver_data = (kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n'
)
I2C_NAMED_ENTRY = (
    '\t{ .name = "bq2560x_chg", '
    '.driver_data = (kernel_ulong_t)&bq256xx_chip_info_tbl[BQ25601] },\n'
)


class RecoveryError(ValueError):
    """The requested tree or inputs do not satisfy the recovery contract."""


def _directory(value, label):
    path = Path(value)
    if path.is_symlink():
        raise RecoveryError(f'{label} must not be a symlink')
    try:
        path = path.resolve(strict=True)
    except (OSError, RuntimeError) as error:
        raise RecoveryError(f'{label} is unavailable: {error}') from error
    if not path.is_dir():
        raise RecoveryError(f'{label} is not a directory: {path}')
    return path


def _source(root, relative):
    path = root / relative
    try:
        resolved = path.resolve(strict=True)
        resolved.relative_to(root)
    except (OSError, RuntimeError, ValueError) as error:
        raise RecoveryError(f'source escapes the kernel tree: {relative}') from error
    if path.is_symlink() or not resolved.is_file():
        raise RecoveryError(f'required source is unavailable: {relative}')
    return resolved


def _patch_bundle(patch_dir):
    bundle = []
    for spec in PATCHES:
        path = patch_dir / spec.name
        if path.is_symlink() or not path.is_file():
            raise RecoveryError(f'patch is unavailable: {spec.name}')
        data = path.read_bytes()
        digest = hashlib.sha256(data).hexdigest()
        if digest != spec.sha256:
            raise RecoveryError(
                f'patch integrity mismatch: {spec.name}: expected '
                f'{spec.sha256}, got {digest}'
            )
        bundle.append((spec, data))
    return tuple(bundle)


def _affected_files(bundle):
    affected = set()
    for _spec, data in bundle:
        for raw in data.splitlines():
            if raw.startswith(b'--- a/'):
                name = raw[6:].decode('utf-8', 'strict').split('\t', 1)[0]
            elif raw.startswith(b'+++ b/'):
                name = raw[6:].decode('utf-8', 'strict').split('\t', 1)[0]
            else:
                continue
            if name == '/dev/null' or name.startswith(('/', '\\')):
                raise RecoveryError('patch contains an unsafe absolute path')
            parts = Path(name).parts
            if '..' in parts:
                raise RecoveryError('patch contains a parent traversal')
            affected.add(name.replace('\\', '/'))
    if affected != EXPECTED_FILES:
        raise RecoveryError(
            'patch bundle file set changed: expected '
            + ', '.join(sorted(EXPECTED_FILES))
            + '; got '
            + ', '.join(sorted(affected))
        )
    return tuple(sorted(affected))


def _table_text(source, header):
    start = source.find(header)
    if start < 0:
        raise RecoveryError(f'charger table anchor is missing: {header}')
    end = source.find('\n};', start)
    if end < 0:
        raise RecoveryError(f'charger table terminator is missing: {header}')
    return start, end, source[start:end]


def match_charger_tables(source):
    """Add the vendor and I2C compatible, accepting a complete prior match."""
    _of_start, _of_end, of_text = _table_text(source, OF_TABLE)
    _i2c_start, _i2c_end, i2c_text = _table_text(source, I2C_TABLE)
    of_present = 'ti,bq2560x_chg' in of_text
    i2c_present = '"bq2560x_chg"' in i2c_text
    if of_present != i2c_present:
        raise RecoveryError('charger compatible matching is only partially present')
    if of_present:
        return source, False

    of_start, _of_end, of_text = _table_text(source, OF_TABLE)
    if of_text.count(OF_ANCHOR) != 1:
        raise RecoveryError('bq25601 OF table entry is missing or ambiguous')
    source = source[:of_start] + of_text.replace(
        OF_ANCHOR, OF_ANCHOR + OF_ENTRY, 1
    ) + source[of_start + len(of_text):]

    _i2c_start, _i2c_end, i2c_text = _table_text(source, I2C_TABLE)
    matches = [
        (anchor, entry)
        for anchor, entry in (
            (I2C_ANCHOR, I2C_ENTRY),
            (I2C_NAMED_ANCHOR, I2C_NAMED_ENTRY),
        )
        if anchor in i2c_text
    ]
    if len(matches) != 1 or i2c_text.count(matches[0][0]) != 1:
        raise RecoveryError('bq25601 I2C table entry is missing or ambiguous')
    anchor, entry = matches[0]
    i2c_start, _i2c_end, i2c_text = _table_text(source, I2C_TABLE)
    source = source[:i2c_start] + i2c_text.replace(
        anchor, anchor + entry, 1
    ) + source[i2c_start + len(i2c_text):]
    return source, True


def _native_lts_power(sources):
    # linux-lts-e5 020b970e + NX302J EFUSE cell name fix. The ADC uses
    # the native variant implementation, without the 7.2 vote_regmap field.
    pins = {EFUSE: 'b7364a28e45227e0b404a490cd0bc78ebaedfc7f1978b4d5840d4e5caa9b7c45',
            ADC: '83a0337e028b64281470785639fe9813ec29804ae66ad9c8843017985e05cd8d'}
    return all(hashlib.sha256(sources[k].encode()).hexdigest() == v for k, v in pins.items())


def _patch_state(sources):
    states = {}
    for spec in PATCHES:
        relative = {
            PATCHES[0].name: EFUSE,
            PATCHES[1].name: ADC,
            PATCHES[2].name: FGU,
            PATCHES[3].name: BQ,
            PATCHES[4].name: FGU,
            PATCHES[5].name: BQ,
        }[spec.name]
        states[spec.name] = all(
            marker in sources[relative] for marker in spec.markers
        )
    if _native_lts_power(sources):
        states[PATCHES[0].name] = states[PATCHES[1].name] = True
    return states


def _nx_limits(source):
    # Use the NX302J factory charger limits. The stock Android register dump
    # in backup/meta/dmesg.txt is print_regs REG02=0xb2 (3.0 A) and
    # sqc_mp_set_cv 4400, so 3.0 A/4.4 V is the hardware ceiling; the vendor
    # battery node advertises the same 3.4 A/4.4 V cell while Android applies
    # 3.0 A. JEITA and the SDP/CDP/DCP input budgets stay with the drivers.
    edits = [
        ('#define BQ2560X_CHG_ICHG_MAX_uA',
         '#define BQ2560X_CHG_ICHG_MAX_uA\t\t3000000 /* NX302J stock fcc[3000] */'),
        ('#define BQ2560X_CHG_VBATREG_MAX_uV',
         '#define BQ2560X_CHG_VBATREG_MAX_uV\t4400000 /* NX302J stock fcv[4400] */'),
    ]
    for prefix, replacement in edits:
        lines = [line for line in source.splitlines() if line.startswith(prefix)]
        if len(lines) != 1:
            raise RecoveryError('unexpected charger limit ' + prefix)
        source = source.replace(lines[0], replacement, 1)
    # Set the stock programmed defaults on the per-device info copy made in
    # probe (the global chip_info table is const). The NX302J Android trace
    # programs 3.0 A and 4.4 V; keep the IINDPM detector and the userspace
    # 100 mA discharge floor independent.
    defaults = [(
        '\t\tinfo->has_usb_detect = true;\n\t\tbq->chip_info = info;',
        '\t\tinfo->has_usb_detect = true;\n'
        '\t\tinfo->bq256xx_def_ichg = 3000000;\n'
        '\t\tinfo->bq256xx_def_vbatreg = 4400000;\n'
        '\t\tbq->chip_info = info;',
    )]
    for anchor, replacement in defaults:
        if replacement in source:
            continue
        if source.count(anchor) != 1:
            raise RecoveryError('unexpected charger default ' + anchor)
        source = source.replace(anchor, replacement, 1)
    # Leave input-current control to the upstream charger detector and the
    # e5-charge policy. The detector already maps SDP 500 mA, CDP 1.5 A,
    # DCP 2 A and non-standard 1 A; the policy writes 100 mA while stopped
    # to let the battery discharge toward the start threshold.
    for anchor, extra in [
        ('\t\tdev_info(dev, "part %u, rev %u\\n", (part >> 3) & 0xf, part & 0x3);',
         '\t\tif (((part >> 3) & 0xf) != 2)\n'
         '\t\t\treturn dev_err_probe(dev, -ENODEV, "unexpected NX302J charger ID\\n");'),
    ]:
        if source.count(anchor) != 1:
            raise RecoveryError('unexpected charger source ' + anchor)
        if extra + '\n' + anchor not in source:
            source = source.replace(anchor, extra + '\n' + anchor, 1)
    return source


_NX_HEALTH_OLD = """\
\tcase POWER_SUPPLY_PROP_HEALTH:
\t\tval->intval = POWER_SUPPLY_HEALTH_UNKNOWN;
\t\tif (state.wdt_fault) {
\t\t\tval->intval =
\t\t\t\tPOWER_SUPPLY_HEALTH_WATCHDOG_TIMER_EXPIRE;
\t\t} else if (state.bat_fault) {
\t\t\tval->intval = POWER_SUPPLY_HEALTH_OVERVOLTAGE;
\t\t} else {
\t\t\tswitch (state.chrg_stat) {
\t\t\tcase BQ256XX_CHRG_FAULT_INPUT:
\t\t\t\tval->intval =
\t\t\t\t\tPOWER_SUPPLY_HEALTH_UNSPEC_FAILURE;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_CHRG_FAULT_THERM:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_OVERHEAT;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_CHRG_FAULT_CST_EXPIRE:
\t\t\t\tval->intval =
\t\t\t\tPOWER_SUPPLY_HEALTH_SAFETY_TIMER_EXPIRE;
\t\t\t\tbreak;
\t\t\tdefault:
\t\t\t\tbreak;
\t\t\t}

\t\t\tswitch (state.ntc_fault) {
\t\t\tcase BQ256XX_NTC_FAULT_WARM:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_WARM;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_COOL:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_COOL;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_COLD:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_COLD;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_HOT:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_HOT;
\t\t\t\tbreak;
\t\t\tdefault:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_GOOD;
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tbreak;
"""

_NX_HEALTH_NEW = """\
\tcase POWER_SUPPLY_PROP_HEALTH:
\t\tval->intval = POWER_SUPPLY_HEALTH_UNKNOWN;
\t\tif (state.wdt_fault) {
\t\t\tval->intval =
\t\t\t\tPOWER_SUPPLY_HEALTH_WATCHDOG_TIMER_EXPIRE;
\t\t} else if (state.bat_fault) {
\t\t\tval->intval = POWER_SUPPLY_HEALTH_OVERVOLTAGE;
\t\t} else if (state.chrg_fault) {
\t\t\t/*
\t\t\t * NX302J: REG09 CHRG_FAULT names the charging fault;
\t\t\t * REG08 CHRG_STAT is a charging phase, not a fault code.
\t\t\t * The NTC table must not overwrite a charging safety fault.
\t\t\t */
\t\t\tswitch (state.chrg_fault) {
\t\t\tcase BQ256XX_CHRG_FAULT_INPUT:
\t\t\t\tval->intval =
\t\t\t\t\tPOWER_SUPPLY_HEALTH_UNSPEC_FAILURE;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_CHRG_FAULT_THERM:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_OVERHEAT;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_CHRG_FAULT_CST_EXPIRE:
\t\t\t\tval->intval =
\t\t\t\tPOWER_SUPPLY_HEALTH_SAFETY_TIMER_EXPIRE;
\t\t\t\tbreak;
\t\t\tdefault:
\t\t\t\tbreak;
\t\t\t}
\t\t} else {
\t\t\tswitch (state.ntc_fault) {
\t\t\tcase BQ256XX_NTC_FAULT_WARM:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_WARM;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_COOL:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_COOL;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_COLD:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_COLD;
\t\t\t\tbreak;
\t\t\tcase BQ256XX_NTC_FAULT_HOT:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_HOT;
\t\t\t\tbreak;
\t\t\tdefault:
\t\t\t\tval->intval = POWER_SUPPLY_HEALTH_GOOD;
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tbreak;
"""


def _nx_health(source):
    """Decode REG09 CHRG_FAULT for NX302J and keep charger faults visible.

    The pinned linux-lts-e5 bq256xx driver switches on ``state.chrg_stat``
    (REG08 charging phase) with ``BQ256XX_CHRG_FAULT_*`` constants, while the
    computed ``state.chrg_fault`` (REG09 bits 5:4) is never read.  A normal
    fast-charge phase happens to equal the input-fault code, and the NTC
    table's ``default`` overwrites every charging fault with GOOD.  NX302J
    uses this charger for real charging and safety limits, so decode the
    fault bits and keep watchdog, battery and charging faults ahead of NTC.
    """
    if _NX_HEALTH_NEW in source:
        if _NX_HEALTH_OLD in source:
            raise RecoveryError('charger health contains both old and new forms')
        return source
    if source.count(_NX_HEALTH_OLD) != 1:
        raise RecoveryError('unexpected NX302J charger health block')
    return source.replace(_NX_HEALTH_OLD, _NX_HEALTH_NEW, 1)


def _nx_policy(source):
    return _nx_health(_nx_limits(source))


def _validate_sources(sources):
    state = _patch_state(sources)
    missing = [name for name, applied in state.items() if not applied]
    if missing:
        raise RecoveryError('recovered markers are missing: ' + ', '.join(missing))
    _matched, added = match_charger_tables(sources[BQ])
    if added:
        raise RecoveryError('charger compatible matching is incomplete')
    if _native_lts_power(sources) and _nx_policy(sources[BQ]) != sources[BQ]:
        raise RecoveryError('NX302J charger policy missing')


def _git_apply(root, patch):
    environment = os.environ.copy()
    environment.update(
        {
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': os.devnull,
            'LC_ALL': 'C',
        }
    )
    command = [
        'git',
        '-c',
        'core.safecrlf=false',
        '-c',
        'core.autocrlf=false',
        'apply',
        '--whitespace=nowarn',
        '-p1',
    ]
    result = subprocess.run(
        command,
        cwd=root,
        input=patch,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        check=False,
        env=environment,
    )
    if result.returncode:
        detail = result.stderr.decode('utf-8', 'replace').strip()
        raise RecoveryError(f'git apply failed: {detail or result.returncode}')


def _stage(kernel, affected, bundle):
    snapshot = {}
    for relative in affected:
        snapshot[relative] = _source(kernel, relative).read_bytes()

    sources = {
        relative: data.decode('utf-8').replace('\r\n', '\n').replace('\r', '\n')
        for relative, data in snapshot.items()
    }
    state = _patch_state(sources)
    native_only = _native_lts_power(sources) and not any(state[s.name] for s in PATCHES[2:])
    if not native_only and any(state.values()) and not all(state.values()):
        partial = ', '.join(name for name, value in state.items() if value)
        raise RecoveryError('refusing a mixed partial recovery tree: ' + partial)
    if all(state.values()):
        _validate_sources(sources)
        return snapshot, None, 'already-applied'

    matched_source, matched = match_charger_tables(sources[BQ])
    sources[BQ] = matched_source
    with tempfile.TemporaryDirectory(prefix='nx302j-charge-') as folder:
        staging = Path(folder)
        for relative, text in sources.items():
            target = staging / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding='utf-8', newline='')
        for _spec, data in bundle:
            if native_only and _spec in PATCHES[:2]:
                continue
            _git_apply(staging, data)
        staged = {
            relative: (staging / relative).read_bytes()
            for relative in affected
        }
    if native_only:
        staged[BQ] = _nx_policy(staged[BQ].decode('utf-8')).encode('utf-8')
    staged_sources = {
        relative: data.decode('utf-8')
        for relative, data in staged.items()
    }
    _validate_sources(staged_sources)
    return snapshot, staged, 'matched' if matched else 'already-matched'


def _commit(kernel, affected, snapshot, staged):
    for relative in affected:
        if _source(kernel, relative).read_bytes() != snapshot[relative]:
            raise RecoveryError(
                f'concurrent source modification detected: {relative}'
            )
    try:
        for relative in affected:
            _source(kernel, relative).write_bytes(staged[relative])
    except Exception:
        for relative in affected:
            _source(kernel, relative).write_bytes(snapshot[relative])
        raise


def apply(kernel, patch_dir=None, *, check_only=False):
    """Validate or install the pinned BQ/FGU recovery into an offline tree.

    ``check_only`` performs the complete staged application but leaves the
    requested kernel unchanged. The library default commits after validation
    so build preparation can call this adapter directly.
    """
    if type(check_only) is not bool:
        raise RecoveryError('check_only must be a boolean')
    kernel = _directory(kernel, 'kernel')
    if kernel == Path(kernel.anchor):
        raise RecoveryError('filesystem root is not an offline kernel tree')
    try:
        kernel.relative_to(REPOSITORY)
    except ValueError:
        pass
    else:
        raise RecoveryError(
            'refusing to modify the source repository; pass a separate '
            'offline kernel checkout'
        )

    patch_dir = _directory(
        DEFAULT_PATCH_DIR if patch_dir is None else patch_dir, 'patch directory'
    )
    try:
        patch_dir.relative_to(kernel)
    except ValueError:
        pass
    else:
        raise RecoveryError('patch directory must be outside the kernel tree')
    try:
        kernel.relative_to(patch_dir)
    except ValueError:
        pass
    else:
        raise RecoveryError('kernel tree must be outside the patch directory')

    bundle = _patch_bundle(patch_dir)
    affected = _affected_files(bundle)
    for relative in affected:
        _source(kernel, relative)

    snapshot, staged, matching = _stage(kernel, affected, bundle)
    changed = staged is not None
    if changed and not check_only:
        _commit(kernel, affected, snapshot, staged)
    elif changed:
        staged = None

    status = 'checked' if check_only else (
        'applied' if changed else 'already-applied'
    )
    return {
        'status': status,
        'kernel': str(kernel),
        'patch_dir': str(patch_dir),
        'patches': [
            {'name': spec.name, 'sha256': spec.sha256}
            for spec in PATCHES
        ],
        'matching': matching,
        'changed': changed and not check_only,
        'would_change': changed,
        'files': list(affected),
        'device_access': False,
        'network_access': False,
        'build_or_flash': False,
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kernel', help='separate offline linux-lts-e5 checkout')
    parser.add_argument(
        '--patch-dir',
        help='directory containing the six pinned board charge patches',
    )
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument(
        '--check',
        action='store_true',
        help='fully stage and validate without changing the kernel tree',
    )
    mode.add_argument(
        '--apply',
        action='store_true',
        help='commit the validated source changes to the offline kernel tree',
    )
    arguments = parser.parse_args(argv)
    try:
        result = apply(
            arguments.kernel,
            arguments.patch_dir,
            check_only=arguments.check,
        )
    except (OSError, RecoveryError) as error:
        print(json.dumps({'error': type(error).__name__, 'detail': str(error)}))
        return 2
    print(json.dumps(result, ensure_ascii=False, sort_keys=True))
    return 0


if __name__ == '__main__':
    sys.exit(main())
