#!/usr/bin/env python3
"""Bridge the upstream UMP96xx fuel gauge to NX302J's BQ256xx charger.

The shared e5-linux fuel-gauge stack expects charger-manager to write the
charging status into the FGU and registers the fuel gauge as an UNKNOWN
power supply. NX302J uses the upstream BQ256xx driver directly without
charger-manager, so this board hook keeps the upstream UMP96xx coulomb
counter and capacity tracker while reading status and USB type from the
actual charger supply. The public supply path stays ``sc27xx-fgu``.
"""
from pathlib import Path

CORE = 'drivers/power/supply/sprd_fuel_gauge_core.c'
NX_CHARGER = 'bq256xx-charger'
MARKER = '/* NX302J: BQ256xx status bridge for the upstream UMP96xx FGU. */'

HELPER = f'''\
{MARKER}
static void sprd_fgu_sync_charger(struct sprd_fgu_data *data)
{{
	struct power_supply *charger;
	union power_supply_propval val;
	int ret;

	charger = power_supply_get_by_name("{NX_CHARGER}");
	if (!charger)
		return;

	ret = power_supply_get_property(charger, POWER_SUPPLY_PROP_STATUS, &val);
	if (!ret && data->chg_sts != val.intval) {{
		data->chg_sts = val.intval;
		if (data->chg_sts != POWER_SUPPLY_STATUS_CHARGING) {{
			struct timespec64 cur_time =
				ktime_to_timespec64(ktime_get_boottime());

			data->stop_charge_times = cur_time.tv_sec;
		}}
	}}

	ret = power_supply_get_property(charger, POWER_SUPPLY_PROP_USB_TYPE, &val);
	if (!ret)
		data->chg_type = val.intval;

	power_supply_put(charger);
}}

'''


class FuelGaugeError(ValueError):
    """The kernel tree does not match the reviewed upstream FGU source."""


def _replace_section(source, start_marker, end_marker, old, new, label):
    start = source.find(start_marker)
    if start < 0:
        raise FuelGaugeError(f'missing section anchor: {label}')
    end = source.find(end_marker, start)
    if end < 0:
        raise FuelGaugeError(f'missing section terminator: {label}')
    section = source[start:end]
    if section.count(old) != 1:
        raise FuelGaugeError(f'unexpected source in {label}')
    return source[:start] + section.replace(old, new, 1) + source[end:]


def _replace_once(source, old, new, label):
    if new in source:
        return source
    if source.count(old) != 1:
        raise FuelGaugeError(f'unexpected source in {label}')
    return source.replace(old, new, 1)


def integrate(source):
    """Return the reviewed NX302J board bridge or raise on source drift."""
    if MARKER in source:
        expected = (
            ('NX302J BQ status case', '\tcase POWER_SUPPLY_PROP_STATUS:\n\t\tval->intval = data->chg_sts;'),
            ('NX302J BQ status property', '\tPOWER_SUPPLY_PROP_STATUS,\n'),
            ('NX302J public percent capacity',
             'DIV_ROUND_CLOSEST(\n'
             '\t\t\tsprd_fgu_capacity_remap(data, data->bat_soc), 10)'),
            ('NX302J battery supply type', '\t.type\t\t\t= POWER_SUPPLY_TYPE_BATTERY,'),
            ('NX302J charger sync in external event', '\tsprd_fgu_sync_charger(data);\n\tpower_supply_changed'),
            ('NX302J charger sync in work', '\tsprd_fgu_sync_charger(data);\n\n\tret = fgu_info->ops->get_cc_uah'),
            ('NX302J retained SOC update',
             'static int last_saved_cap = SPRD_FGU_MAGIC_NUMBER;'),
            ('NX302J retained SOC save',
             'ret = sprd_fgu_save_capacity(data, save_cap);'),
            ('NX302J charger sync at probe', '\tinit_completion(&data->probe_init);\n\tsprd_fgu_sync_charger(data);'),
        )
        missing = [label for label, needle in expected if needle not in source]
        if missing:
            raise FuelGaugeError(
                'partial NX302J FGU bridge: ' + ', '.join(missing)
            )
        return source

    patched = source

    get_start = 'static int sprd_fgu_get_property(struct power_supply *psy,'
    get_end = 'static int sprd_fgu_read_saved_cap(struct sprd_fgu_info *info,'
    start = patched.find(get_start)
    end = patched.find(get_end, start)
    if start < 0 or end < 0:
        raise FuelGaugeError('missing upstream FGU property section')
    section = patched[start:end]
    if section.count(get_start) != 1:
        raise FuelGaugeError('ambiguous upstream FGU property section')
    section = get_start + section[len(get_start):]
    patched = patched[:start] + HELPER + section + patched[end:]

    patched = _replace_once(
        patched,
        "\tmutex_lock(&data->lock);\n\n\tswitch (psp) {\n\tcase POWER_SUPPLY_PROP_HEALTH:",
        "\tif (psp == POWER_SUPPLY_PROP_STATUS)\n"
        "\t\tsprd_fgu_sync_charger(data);\n\n"
        "\tmutex_lock(&data->lock);\n\n\tswitch (psp) {\n"
        "\tcase POWER_SUPPLY_PROP_STATUS:\n"
        "\t\tval->intval = data->chg_sts;\n"
        "\t\tbreak;\n\n"
        "\tcase POWER_SUPPLY_PROP_HEALTH:",
        'FGU get_property status',
    )

    patched = _replace_once(
        patched,
        "static void sprd_fgu_external_power_changed(struct power_supply *psy)\n"
        "{\n"
        "\tstruct sprd_fgu_data *data = power_supply_get_drvdata(psy);\n\n"
        "\tif (!data) {\n"
        "\t\tpr_err(\"%s:line%d: NULL pointer!!!\\n\", __func__, __LINE__);\n"
        "\t\treturn;\n"
        "\t}\n\n"
        "\tpower_supply_changed(data->battery);\n"
        "}\n",
        "static void sprd_fgu_external_power_changed(struct power_supply *psy)\n"
        "{\n"
        "\tstruct sprd_fgu_data *data = power_supply_get_drvdata(psy);\n\n"
        "\tif (!data) {\n"
        "\t\tpr_err(\"%s:line%d: NULL pointer!!!\\n\", __func__, __LINE__);\n"
        "\t\treturn;\n"
        "\t}\n\n"
        "\tsprd_fgu_sync_charger(data);\n"
        "\tpower_supply_changed(data->battery);\n"
        "}\n",
        'FGU external_power_changed',
    )

    patched = _replace_once(
        patched,
        "static enum power_supply_property sprd_fgu_props[] = {\n"
        "\tPOWER_SUPPLY_PROP_HEALTH,",
        "static enum power_supply_property sprd_fgu_props[] = {\n"
        "\tPOWER_SUPPLY_PROP_STATUS,\n"
        "\tPOWER_SUPPLY_PROP_HEALTH,",
        'FGU property table',
    )

    patched = _replace_once(
        patched,
        "\t\tval->intval = sprd_fgu_capacity_remap(data, data->bat_soc);\n"
        "\t\tbreak;",
        "\t\tval->intval = DIV_ROUND_CLOSEST(\n"
        "\t\t\tsprd_fgu_capacity_remap(data, data->bat_soc), 10);\n"
        "\t\tbreak;",
        'FGU public percent capacity',
    )

    patched = _replace_once(
        patched,
        "\t.type\t\t\t= POWER_SUPPLY_TYPE_UNKNOWN,",
        "\t.type\t\t\t= POWER_SUPPLY_TYPE_BATTERY,",
        'FGU supply type',
    )

    patched = _replace_section(
        patched,
        'static void sprd_fgu_cap_calculate_work(struct work_struct *work)',
        'static void sprd_fgu_cap_track_work(struct work_struct *work)',
        "\tfgu_info = data->fgu_info;\n\n"
        "\tret = fgu_info->ops->get_cc_uah(fgu_info, &data->work_enter_cc_uah, false);",
        "\tfgu_info = data->fgu_info;\n"
        "\tsprd_fgu_sync_charger(data);\n\n"
        "\tret = fgu_info->ops->get_cc_uah(fgu_info, &data->work_enter_cc_uah, false);",
        'FGU cap_calculate_work',
    )

    patched = _replace_section(
        patched,
        'static void sprd_fgu_cap_calculate_work(struct work_struct *work)',
        'static void sprd_fgu_cap_track_work(struct work_struct *work)',
        "\tret = sprd_fgu_get_capacity(data, &data->bat_soc);\n"
        "\tif (ret) {\n"
        "\t\tdev_err(data->dev, \"failed get capacity!!\\n\");\n"
        "\t\tgoto out;\n"
        "\t}\n\n"
        "\twork_cycle = sprd_fgu_cap_calc_work_cycle(data);",
        "\tret = sprd_fgu_get_capacity(data, &data->bat_soc);\n"
        "\tif (ret) {\n"
        "\t\tdev_err(data->dev, \"failed get capacity!!\\n\");\n"
        "\t\tgoto out;\n"
        "\t}\n\n"
        "\t/* NX302J has no charger-manager: persist cm_batt_works' UI SOC. */\n"
        "\t{\n"
        "\t\tstatic int last_saved_cap = SPRD_FGU_MAGIC_NUMBER;\n"
        "\t\tint save_cap = DIV_ROUND_CLOSEST(data->bat_soc, 10) * 10;\n\n"
        "\t\tif (last_saved_cap == SPRD_FGU_MAGIC_NUMBER ||\n"
        "\t\t    save_cap != last_saved_cap) {\n"
        "\t\t\tret = sprd_fgu_save_capacity(data, save_cap);\n"
        "\t\t\tif (ret)\n"
        "\t\t\t\tdev_err(data->dev, \"failed to retain SOC: %d\\n\", ret);\n"
        "\t\t\telse\n"
        "\t\t\t\tlast_saved_cap = save_cap;\n"
        "\t\t}\n"
        "\t}\n\n"
        "\twork_cycle = sprd_fgu_cap_calc_work_cycle(data);",
        'FGU retained SOC persistence',
    )

    patched = _replace_once(
        patched,
        "\tmutex_init(&data->lock);\n"
        "\tmutex_init(&data->discharge_lock);\n"
        "\tinit_completion(&data->probe_init);\n",
        "\tmutex_init(&data->lock);\n"
        "\tmutex_init(&data->discharge_lock);\n"
        "\tinit_completion(&data->probe_init);\n"
        "\tsprd_fgu_sync_charger(data);\n",
        'FGU probe initial charger sync',
    )

    return patched


def apply(kernel):
    path = Path(kernel).resolve() / CORE
    if path.is_symlink() or not path.is_file():
        raise FuelGaugeError(f'missing upstream FGU source: {path}')
    original = path.read_text(encoding='utf-8')
    patched = integrate(original)
    if patched != original:
        path.write_text(patched, encoding='utf-8', newline='')
    return patched != original

