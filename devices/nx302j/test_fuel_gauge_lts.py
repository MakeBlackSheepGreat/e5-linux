"""Offline tests for the NX302J upstream UMP96xx FGU board bridge."""
import runpy
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
MODULE = runpy.run_path(str(HERE / 'fuel-gauge-lts.py'))

SOURCE = '''\
static int sprd_fgu_get_property(struct power_supply *psy,
\t\t\t\t enum power_supply_property psp,
\t\t\t\t union power_supply_propval *val)
{
\tstruct sprd_fgu_data *data = power_supply_get_drvdata(psy);
\tif (!sprd_fgu_probe_is_ready(data))
\t\treturn -EINVAL;
\tmutex_lock(&data->lock);

\tswitch (psp) {
\tcase POWER_SUPPLY_PROP_HEALTH:
\t\tval->intval = 0;
\t\tbreak;
\tcase POWER_SUPPLY_PROP_CAPACITY:
\t\tif (val->intval == 1) {
\t\t\tval->intval = 2;
\t\t\tbreak;
\t\t}
\t\tval->intval = sprd_fgu_capacity_remap(data, data->bat_soc);
\t\tbreak;
\t}
\tmutex_unlock(&data->lock);
\treturn 0;
}

static int sprd_fgu_read_saved_cap(struct sprd_fgu_info *info,
\t\tint (*read_cap)(struct sprd_fgu_info *, int *),
\t\tint expected, int *actual)
{
\treturn 0;
}

static void sprd_fgu_external_power_changed(struct power_supply *psy)
{
\tstruct sprd_fgu_data *data = power_supply_get_drvdata(psy);

\tif (!data) {
\t\tpr_err("%s:line%d: NULL pointer!!!\\n", __func__, __LINE__);
\t\treturn;
\t}

\tpower_supply_changed(data->battery);
}

static enum power_supply_property sprd_fgu_props[] = {
\tPOWER_SUPPLY_PROP_HEALTH,
\tPOWER_SUPPLY_PROP_PRESENT,
};

static const struct power_supply_desc sprd_fgu_desc = {
\t.name\t\t\t= "sc27xx-fgu",
\t.type\t\t\t= POWER_SUPPLY_TYPE_UNKNOWN,
\t.properties\t\t= sprd_fgu_props,
};

static void sprd_fgu_cap_calculate_work(struct work_struct *work)
{
\tstruct sprd_fgu_info *fgu_info;
\tint ret;

\tfgu_info = data->fgu_info;

\tret = fgu_info->ops->get_cc_uah(fgu_info, &data->work_enter_cc_uah, false);
\tret = sprd_fgu_get_capacity(data, &data->bat_soc);
\tif (ret) {
\t\tdev_err(data->dev, "failed get capacity!!\\n");
\t\tgoto out;
\t}

\twork_cycle = sprd_fgu_cap_calc_work_cycle(data);
}

static void sprd_fgu_cap_track_work(struct work_struct *work)
{
}

static int sprd_fgu_probe(struct platform_device *pdev)
{
\tmutex_init(&data->lock);
\tmutex_init(&data->discharge_lock);
\tinit_completion(&data->probe_init);
}
'''


class FuelGaugeLtsTests(unittest.TestCase):
    def test_integrates_upstream_ump96xx_with_bq256xx_status(self):
        patched = MODULE['integrate'](SOURCE)
        self.assertIn(MODULE['MARKER'], patched)
        self.assertIn('power_supply_get_by_name("bq256xx-charger")', patched)
        self.assertIn('POWER_SUPPLY_PROP_STATUS', patched)
        self.assertIn('\tcase POWER_SUPPLY_PROP_STATUS:', patched)
        self.assertIn('\t\tval->intval = data->chg_sts;', patched)
        self.assertIn(
            '\t\tval->intval = DIV_ROUND_CLOSEST(\n'
            '\t\t\tsprd_fgu_capacity_remap(data, data->bat_soc), 10);',
            patched,
        )
        self.assertIn('\t.type\t\t\t= POWER_SUPPLY_TYPE_BATTERY,', patched)
        self.assertEqual(
            patched.count('sprd_fgu_sync_charger(data);'),
            4,
        )
        self.assertIn(
            '\tif (psp == POWER_SUPPLY_PROP_STATUS)\n'
            '\t\tsprd_fgu_sync_charger(data);\n\n'
            '\tmutex_lock(&data->lock);',
            patched,
        )
        self.assertIn(
            '\tsprd_fgu_sync_charger(data);\n'
            '\tpower_supply_changed(data->battery);',
            patched,
        )
        self.assertIn(
            '\tsprd_fgu_sync_charger(data);\n\n'
            '\tret = fgu_info->ops->get_cc_uah',
            patched,
        )
        self.assertIn(
            '\tstatic int last_saved_cap = SPRD_FGU_MAGIC_NUMBER;\n'
            '\t\tint save_cap = DIV_ROUND_CLOSEST(data->bat_soc, 10) * 10;',
            patched,
        )
        self.assertIn(
            'ret = sprd_fgu_save_capacity(data, save_cap);',
            patched,
        )
        self.assertIn(
            '\tinit_completion(&data->probe_init);\n'
            '\tsprd_fgu_sync_charger(data);',
            patched,
        )

    def test_integration_is_idempotent(self):
        patched = MODULE['integrate'](SOURCE)
        self.assertEqual(MODULE['integrate'](patched), patched)

    def test_partial_bridge_is_rejected(self):
        patched = MODULE['integrate'](SOURCE)
        partial = patched.replace('\tcase POWER_SUPPLY_PROP_STATUS:\n', '')
        with self.assertRaisesRegex(
            MODULE['FuelGaugeError'], 'partial NX302J FGU bridge'
        ):
            MODULE['integrate'](partial)

    def test_missing_anchor_is_rejected(self):
        broken = SOURCE.replace(
            'static int sprd_fgu_read_saved_cap',
            'static int unrelated',
        )
        with self.assertRaisesRegex(
            MODULE['FuelGaugeError'], 'missing upstream FGU property section'
        ):
            MODULE['integrate'](broken)


if __name__ == '__main__':
    unittest.main()
