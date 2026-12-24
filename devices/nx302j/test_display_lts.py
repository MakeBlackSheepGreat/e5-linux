#!/usr/bin/env python3
"""Offline unit tests for display-lts.py."""

from __future__ import annotations

import importlib.util
import json
import os
import runpy
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path


HERE = Path(__file__).resolve().parent
FIXTURE_ROOT = HERE / "fixtures" / "display-baseline"
FIXTURE_DRIVERS = FIXTURE_ROOT / "drivers"
CANDIDATE_CONFIG = FIXTURE_ROOT / "candidate5.config"
SCRIPT = HERE / "display-lts.py"

KCONFIG_TEXT = """\
config ARCH_FORCE_MAX_ORDER
\tint "Maximum zone order"
\tdefault "13" if ARM64_64K_PAGES
\tdefault "11" if ARM64_16K_PAGES
\tdefault "10"

config UNRELATED
\tbool "unrelated"
"""

GOOD_CONFIG = """\
CONFIG_ARM64_4K_PAGES=y
CONFIG_ARCH_FORCE_MAX_ORDER=11
# CONFIG_CMA is not set
# CONFIG_DMA_CMA is not set
# CONFIG_IOMMU_SUPPORT is not set
# CONFIG_UNISOC_IOMMU is not set
CONFIG_UNISOC_DISP=m
CONFIG_DRM_SPRD_DPU0=y
# CONFIG_DRM_SPRD_DPU1 is not set
CONFIG_DRM_SPRD_DSI=y
"""


def load_display_lts():
    name = "nx302j_display_lts"
    spec = importlib.util.spec_from_file_location(name, SCRIPT)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    sys.modules[name] = module
    spec.loader.exec_module(module)
    return module


mod = load_display_lts()


def snapshot(root: Path) -> dict[str, tuple[bytes, int]]:
    result = {}
    for path in sorted(root.rglob("*")):
        if path.is_file():
            stat = path.stat()
            result[str(path.relative_to(root))] = (
                path.read_bytes(),
                stat.st_mtime_ns,
            )
    return result


class DisplayLtsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="nx302j-display-lts-")
        self.root = Path(self.temp.name)
        shutil.copytree(FIXTURE_DRIVERS, self.root / "drivers")
        self.kconfig = self.root / "arch" / "arm64" / "Kconfig"
        self.kconfig.parent.mkdir(parents=True)
        self.kconfig.write_text(KCONFIG_TEXT, encoding="utf-8")

    def tearDown(self):
        self.temp.cleanup()

    def reset_tree(self):
        shutil.rmtree(self.root / "drivers")
        shutil.copytree(FIXTURE_DRIVERS, self.root / "drivers")
        self.kconfig.parent.mkdir(parents=True, exist_ok=True)
        self.kconfig.write_text(KCONFIG_TEXT, encoding="utf-8")

    def test_snapshot_shape_is_the_expected_618_baseline(self):
        self.assertTrue(FIXTURE_DRIVERS.is_dir())
        self.assertTrue(CANDIDATE_CONFIG.is_file())
        before = mod.audit_sources(self.root)
        self.assertFalse(before["ok"])
        statuses = {item["id"]: item["status"] for item in before["checks"]}
        for check_id, spec in (
            (x.check_id, x) for x in mod.TD4160_CHECKS
        ):
            self.assertEqual(statuses[check_id], "missing", spec.file)
        for spec in mod.UPSTREAM_SPECS:
            self.assertEqual(statuses[spec.check_id], "present", spec.check_id)
        self.assertEqual(statuses["td4160.arch.max_order"], "missing")
        self.assertEqual(statuses[mod.PANEL_HANDOFF_CHECK_ID], "missing")

    def test_apply_all_evidence_backed_fixes_and_idempotence(self):
        clock = self.root / mod.CLOCK
        clock_before = clock.read_bytes()
        result = mod.apply(self.root)
        self.assertTrue(result["ok"])
        self.assertEqual(
            result["changed"],
            sorted(
                [
                    mod.KCONFIG,
                    mod.DPHY_API,
                    mod.DPHY,
                    mod.DRM,
                    mod.DPU,
                    mod.GLOBAL_DPU,
                    mod.CRTC,
                    mod.DSI,
                    mod.PANEL,
                    mod.LCD_BIAS,
                ]
            ),
        )
        self.assertEqual(result["missing_optional"], [])

        dsi = (self.root / mod.DSI).read_text(encoding="utf-8")
        self.assertNotIn("if (dsi->glb->reset)", dsi)
        self.assertNotIn("dsi->glb->reset(&dsi->ctx);", dsi)
        encoder = dsi.split("static void sprd_dsi_encoder_enable", 1)[1]
        self.assertIn("static void sprd_dsi_prepare_glb", dsi)
        self.assertIn("static void sprd_dsi_force_hw_gate_restore", dsi)
        self.assertNotIn("sprd_dsi_restore_glb", dsi)
        self.assertLess(
            encoder.index("sprd_dsi_force_hw_gate_restore();"),
            encoder.index("sprd_dphy_enable(dsi->phy);"),
        )
        self.assertLess(
            encoder.index("sprd_dsi_force_hw_gate_restore();"),
            encoder.index("sprd_dsi_prepare_glb(dsi);"),
        )
        self.assertIn("if (sprd_dsi_system_resume_pending)", encoder)
        self.assertIn("clock_prepared = true;", encoder)
        resume_block = encoder.split("if (sprd_dsi_system_resume_pending)", 1)[1]
        resume_block = resume_block.split(
            "sprd_dsi_system_resume_pending = false;", 1
        )[0]
        self.assertNotIn("dpu->glb->disable", resume_block)
        self.assertNotIn("sprd_dsi_restore_glb", resume_block)
        self.assertIn("sprd_dsi_enable(dsi, clock_prepared);", encoder)
        self.assertLess(
            encoder.index("sprd_dphy_enable(dsi->phy);"),
            encoder.index("sprd_dsi_enable(dsi, clock_prepared);"),
        )
        drm = (self.root / mod.DRM).read_text(encoding="utf-8")
        self.assertIn("extern void sprd_dsi_mark_system_resume(void);", drm)
        self.assertIn("sprd_dsi_mark_system_resume();", drm)
        self.assertIn("static bool sprd_dsi_first_enable_done;", dsi)
        self.assertIn(
            "(sprd_dsi_first_enable_done &&\n"
            "\t     encoder->crtc->state->mode_changed &&\n"
            "\t     !encoder->crtc->state->active_changed)",
            dsi,
        )
        self.assertIn(
            "if (dsi->ctx.enabled && sprd_dsi_first_enable_done)",
            dsi,
        )
        self.assertIn(
            "sprd_dsi_state_reset(dsi);\n"
            "\tsprd_dsi_first_enable_done = true;",
            dsi,
        )
        self.assertIn("#include <linux/delay.h>", dsi)
        self.assertIn("#include <linux/io.h>", dsi)
        gate_restore = dsi.split("static void sprd_dsi_force_hw_gate_restore", 1)[1]
        gate_restore = gate_restore.split("static void sprd_dsi_enable", 1)[0]
        self.assertIn("sprd,ums9620-dpu-vsp-gate", gate_restore)
        self.assertIn("writel(BIT(0) | BIT(1)", gate_restore)
        self.assertIn("sprd,ums9620-aon-gate", gate_restore)
        self.assertIn("writel(BIT(21)", gate_restore)
        self.assertLess(
            encoder.index("sprd_dpu_resume(dpu);"),
            encoder.index("mdelay(20);"),
        )
        self.assertLess(
            encoder.index("mdelay(20);"),
            encoder.index("sprd_dpu_run(crtc->priv);"),
        )
        global_dpu = (self.root / mod.GLOBAL_DPU).read_text(encoding="utf-8")
        self.assertIn(
            "NX302J-LTS: dispc0-dpi parent re-latched 384m -> 416m7",
            global_dpu,
        )
        relatch = global_dpu.split(
            "NX302J-LTS: force a real dispc0-dpi parent transition", 1
        )[1].split("div6_uboot_enable = false;", 1)[0]
        self.assertIn("clk_ctx->clk_src_384m", relatch)
        self.assertIn("udelay(10);", relatch)
        self.assertIn("clk_ctx->clk_src_416m7", relatch)
        self.assertIn(
            "clk_ctx->clk_src_384m);\n"
            "\t\t\tif (ret)\n"
            "\t\t\t\tpr_warn(\"NX302J: set temporary 384m dpi source failed: %d\\n\", ret);\n"
            "\t\t\tudelay(10);\n"
            "\t\t\tret = clk_set_parent(clk_ctx->clk_dpu_dpi,\n"
            "\t\t\t\t\t     clk_ctx->clk_src_416m7);",
            relatch,
        )
        check = next(
            item
            for item in mod.audit_sources(self.root)["checks"]
            if item["id"] == "td4160.dpu.dpi_parent_relatch"
        )
        self.assertEqual(check["status"], "present")

        crtc = (self.root / mod.CRTC).read_text(encoding="utf-8")
        self.assertIn("static bool sprd_crtc_first_enable_done;", crtc)
        self.assertIn(
            "if (sprd_crtc_first_enable_done &&\n"
            "\t    crtc->state->mode_changed && !crtc->state->active_changed)",
            crtc,
        )
        self.assertIn("sprd_crtc_first_enable_done = true;", crtc)
        disable = crtc.split("static void sprd_crtc_atomic_disable", 1)[1]
        self.assertIn(
            "if (crtc->state->mode_changed && !crtc->state->active_changed)",
            disable,
        )

        dpu = (self.root / mod.DPU).read_text(encoding="utf-8")
        self.assertIn("static bool sprd_dpu_enable_internal", dpu)
        self.assertNotIn("static bool is_enable = true;", dpu)
        atomic_enable = dpu.split("static void sprd_dpu_atomic_enable", 1)[1]
        atomic_enable = atomic_enable.split(
            "static void sprd_dpu_atomic_disable", 1
        )[0]
        self.assertIn(
            "pm_runtime_get_sync(dpu->dev.parent);\n"
            "\tif (strcmp(dpu->ctx.version, \"dpu-r6p0\"))\n"
            "\t\tsprd_dpu_resume(dpu);",
            atomic_enable,
        )
        context_init = dpu.split("static int sprd_dpu_context_init", 1)[1]
        context_init = context_init.split(
            "static int sprd_parse_vrr_config", 1
        )[0]
        self.assertIn(
            "if (of_property_read_bool(np, \"sprd,initial-stop-state\"))\n"
            "\t\tDRM_WARN(\"DPU is not initialized before entering kernel\\n\");",
            context_init,
        )
        self.assertIn("\tctx->stopped = true;", context_init)
        self.assertIn(
            "void sprd_dpu_enable(struct sprd_dpu *dpu)\n"
            "{\n"
            "\tsprd_dpu_enable_internal(dpu);\n"
            "}",
            dpu,
        )
        resume = dpu.split("void sprd_dpu_resume", 1)[1]
        resume = resume.split("void sprd_dpu_disable", 1)[0]
        self.assertIn(
            "if (sprd_dpu_enable_internal(dpu))\n"
            "\t\tenable_irq(dpu->ctx.irq);",
            resume,
        )
        self.assertNotIn("was_enabled", dpu)

        dphy = (self.root / mod.DPHY_API).read_text(encoding="utf-8")
        self.assertIn("NX302J-LTS: measured 7.2.8: rstz(0)", dphy)
        self.assertEqual(dphy.count(mod.DPHY_SKIP_PREAMBLE.old), 0)
        self.assertIn("\tdphy_hal_test_clr(dphy, 0);", dphy)
        self.assertIn("\tdphy_hal_rstz(dphy, 1);", dphy)

        dphy_ctrl = (self.root / mod.DPHY).read_text(encoding="utf-8")
        self.assertIn("#include <linux/delay.h>", dphy_ctrl)
        self.assertIn("static int sprd_dphy_init_retry", dphy_ctrl)
        self.assertIn("ret = sprd_dphy_init_retry(dphy);", dphy_ctrl)
        self.assertIn("usleep_range(1000, 2000);", dphy_ctrl)
        self.assertEqual(
            dphy_ctrl.count("sprd_dphy_init_retry(dphy);"),
            1,
        )

        panel = (self.root / mod.PANEL).read_text(encoding="utf-8")
        self.assertLess(
            panel.index("static int sprd_panel_phy_ready"),
            panel.index("static int sprd_panel_probe"),
        )
        probe = panel.split("static int sprd_panel_probe", 1)[1]
        probe = probe.split("static void sprd_panel_remove", 1)[0]
        self.assertLess(
            probe.index("sprd_panel_phy_ready(slave)"),
            probe.index("devm_kzalloc(&slave->dev"),
        )
        self.assertIn("put_device(phy_dev);", panel)
        self.assertEqual(
            panel.count("ret = regulator_enable(panel->supply);"),
            1,
        )
        self.assertNotIn("regulator_enable(", probe)
        self.assertNotIn("schedule_delayed_work", probe)
        self.assertIn("panel->base.prepared = false;", panel)
        self.assertIn("panel->base.enabled = false;", panel)
        self.assertIn("panel->enabled = false;", panel)
        self.assertEqual(panel.count("regulator_enable("), 1)
        self.assertEqual(mod.panel_handoff_violations(panel), [])

        bias = (self.root / mod.LCD_BIAS).read_text(encoding="utf-8")
        self.assertIn('{ .compatible = "tps,ti65132b" },', bias)
        self.assertIn("of_property_read_bool(client->dev.of_node,", bias)
        self.assertIn('"zte,lcd-bl-vsp-vsn-enhance-enable"', bias)
        self.assertIn("char enhancement[] = { 0x03, 0x43 };", bias)
        self.assertNotIn("i2c_unregister_device(client);", bias)

        self.assertIn('\tdefault "11"\n', self.kconfig.read_text(encoding="utf-8"))
        self.assertEqual(clock.read_bytes(), clock_before)

        after_apply = snapshot(self.root)
        second = mod.apply(self.root)
        self.assertTrue(second["ok"])
        self.assertEqual(second["changed"], [])
        self.assertIn(mod.DSI, second["unchanged"])
        self.assertIn(mod.KCONFIG, second["unchanged"])
        self.assertEqual(snapshot(self.root), after_apply)

        audited = mod.audit_sources(self.root)
        self.assertTrue(audited["ok"], audited["blockers"])
        self.assertEqual(audited["warnings"], [])
        self.assertTrue(
            all(item["status"] == "present" for item in audited["checks"])
        )
        invariant = next(
            item
            for item in audited["checks"]
            if item["id"] == mod.PANEL_HANDOFF_CHECK_ID
        )
        self.assertEqual(invariant["status"], "present")

    def test_common_bindings_must_precede_display_lts(self):
        common = runpy.run_path(
            str(HERE.parent / "common" / "display-bindings.py")
        )
        panel_path = self.root / mod.PANEL
        text = panel_path.read_text(encoding="utf-8")
        self.assertEqual(text.count(mod.PANEL_CLEAR_PROBE_STATE.old), 1)
        panel_path.write_text(
            text.replace(
                mod.PANEL_CLEAR_PROBE_STATE.old,
                "\tpanel->enabled = true;\n",
                1,
            ),
            encoding="utf-8",
        )

        with self.assertRaises(mod.PatchError):
            mod.apply(self.root)

        common["panel_handoff"](self.root)
        injected = panel_path.read_text(encoding="utf-8")
        self.assertEqual(injected.count("ret = regulator_enable(panel->supply);"), 2)

        result = mod.apply(self.root)
        self.assertIn(mod.PANEL, result["changed"])
        final = panel_path.read_text(encoding="utf-8")
        self.assertEqual(mod.panel_handoff_violations(final), [])
        self.assertEqual(final.count("regulator_enable("), 1)
        probe = final.split("static int sprd_panel_probe", 1)[1]
        probe = probe.split("static void sprd_panel_remove", 1)[0]
        self.assertNotIn("regulator_enable(", probe)
        self.assertNotIn("schedule_delayed_work", probe)
        self.assertIn("panel->base.prepared = false;", probe)
        self.assertIn("panel->base.enabled = false;", probe)
        self.assertIn("panel->enabled = false;", probe)

        with self.assertRaisesRegex(ValueError, "Unexpected DRM panel handoff"):
            common["panel_handoff"](self.root)

    def test_final_panel_assertion_rejects_handoff_regressions(self):
        mod.apply(self.root)
        panel_path = self.root / mod.PANEL
        applied = panel_path.read_text(encoding="utf-8")
        self.assertEqual(mod.panel_handoff_violations(applied), [])
        cases = [
            (
                "extra probe regulator enable",
                applied.replace(
                    "\tpanel->base.prepared = false;",
                    "\tret = regulator_enable(panel->supply);\n"
                    "\tpanel->base.prepared = false;",
                    1,
                ),
            ),
            (
                "probe prepared left true",
                applied.replace(
                    "\tpanel->base.prepared = false;",
                    "\tpanel->base.prepared = true;",
                    1,
                ),
            ),
            (
                "probe panel enabled left true",
                applied.replace(
                    "\tpanel->base.enabled = false;\n\tpanel->enabled = false;\n",
                    "\tpanel->base.enabled = false;\n\tpanel->enabled = true;\n",
                    1,
                ),
            ),
            (
                "extra regulator enable outside prepare",
                applied.replace(
                    "\tpanel->enabled = true;\n"
                    "\tpanel->info.vrefresh_cmd_changed = true;",
                    "\tregulator_enable(panel->supply);\n"
                    "\tpanel->enabled = true;\n"
                    "\tpanel->info.vrefresh_cmd_changed = true;",
                    1,
                ),
            ),
        ]
        for label, mutated in cases:
            with self.subTest(label=label):
                self.assertNotEqual(mutated, applied)
                panel_path.write_text(mutated, encoding="utf-8")
                self.assertTrue(mod.panel_handoff_violations(mutated))
                report = mod.audit_sources(self.root)
                self.assertFalse(report["ok"])
                check = next(
                    item
                    for item in report["checks"]
                    if item["id"] == mod.PANEL_HANDOFF_CHECK_ID
                )
                self.assertEqual(check["status"], "conflict")
                self.assertTrue(check["errors"])
                before = snapshot(self.root)
                with self.assertRaises(mod.PatchError) as caught:
                    mod.apply(self.root)
                self.assertEqual(caught.exception.path, mod.PANEL)
                self.assertEqual(snapshot(self.root), before)
        panel_path.write_text(applied, encoding="utf-8")

    def test_resume_balances_irq_across_repeated_enable_paths(self):
        result = mod.apply(self.root)
        self.assertIn(mod.DPU, result["changed"])

        dpu = (self.root / mod.DPU).read_text(encoding="utf-8")
        check = next(
            item
            for item in mod.audit_sources(self.root)["checks"]
            if item["id"] == "p0.dpu.resume_irq_balance"
        )
        self.assertEqual(check["status"], "present")
        self.assertNotIn("was_enabled", dpu)
        helper = dpu.split("static bool sprd_dpu_enable_internal", 1)[1]
        helper = helper.split("void sprd_dpu_enable", 1)[0]
        self.assertEqual(helper.count("down(&ctx->lock);"), 1)
        self.assertEqual(helper.count("up(&ctx->lock);"), 2)
        self.assertLess(
            helper.index("down(&ctx->lock);"),
            helper.index("if (ctx->enabled)"),
        )
        self.assertLess(
            helper.index("if (ctx->enabled)"),
            helper.index("return false;"),
        )
        self.assertLess(
            helper.index("return false;"),
            helper.index("ctx->enabled = true;"),
        )
        self.assertLess(
            helper.index("ctx->enabled = true;"),
            helper.rindex("up(&ctx->lock);"),
        )
        self.assertTrue(
            helper.rstrip().endswith(
                "up(&ctx->lock);\n"
                "\treturn true;\n"
                "}"
            )
        )

        wrapper = dpu.split("void sprd_dpu_enable(struct sprd_dpu *dpu)", 1)[1]
        wrapper = wrapper.split("void sprd_dpu_resume", 1)[0]
        self.assertEqual(
            wrapper.strip(),
            "{\n\tsprd_dpu_enable_internal(dpu);\n}",
        )

        resume = dpu.split("void sprd_dpu_resume", 1)[1]
        resume = resume.split("void sprd_dpu_disable", 1)[0]
        self.assertEqual(resume.count("enable_irq(dpu->ctx.irq);"), 1)
        self.assertIn(
            "if (sprd_dpu_enable_internal(dpu))\n"
            "\t\tenable_irq(dpu->ctx.irq);",
            resume,
        )
        self.assertNotIn("sprd_dpu_enable(dpu);", resume)

        applied = (self.root / mod.DPU).read_bytes()
        second = mod.apply(self.root)
        self.assertEqual(second["changed"], [])
        self.assertIn(mod.DPU, second["unchanged"])
        self.assertEqual((self.root / mod.DPU).read_bytes(), applied)

    def test_apply_conditional_4k_kconfig_default(self):
        self.kconfig.write_text(
            'config ARCH_FORCE_MAX_ORDER\n'
            '\tdefault "10" if ARM64_4K_PAGES\n'
            '\tdefault "9" if ARM64_16K_PAGES\n',
            encoding="utf-8",
        )
        mod.apply(self.root)
        text = self.kconfig.read_text(encoding="utf-8")
        self.assertIn('default "11" if ARM64_4K_PAGES', text)
        self.assertIn('default "9" if ARM64_16K_PAGES', text)

    def test_missing_kconfig_is_reported_but_driver_apply_succeeds(self):
        self.kconfig.unlink()
        result = mod.apply(self.root)
        self.assertEqual(result["missing_optional"], [mod.KCONFIG])
        audited = mod.audit_sources(self.root)
        self.assertTrue(audited["ok"], audited["blockers"])
        arch = next(
            c for c in audited["checks"] if c["id"] == "td4160.arch.max_order"
        )
        self.assertEqual(arch["status"], "missing")
        self.assertIsNone(arch["value"])
        self.assertTrue(
            any("arch/arm64/Kconfig" in warning for warning in audited["warnings"])
        )

    def test_missing_duplicate_and_half_applied_anchors_write_nothing(self):
        cases = []
        cases.append(
            (
                "missing",
                mod.CRTC,
                lambda text: text.replace(
                    "static void sprd_crtc_atomic_enable(",
                    "static void renamed_atomic_enable(",
                    1,
                ),
            )
        )
        cases.append(
            (
                "duplicate",
                mod.DSI,
                lambda text: text
                + "\nstatic void sprd_dsi_encoder_enable(struct drm_encoder *encoder)\n",
            )
        )
        cases.append(
            (
                "half-applied declaration",
                mod.CRTC,
                lambda text: text.replace(
                    "static void sprd_crtc_atomic_enable(",
                    "static bool sprd_crtc_first_enable_done;\n\n"
                    "static void sprd_crtc_atomic_enable(",
                    1,
                ),
            )
        )
        cases.append(
            (
                "half-applied PHY preflight",
                mod.PANEL,
                lambda text: text.replace(
                    "static int sprd_panel_probe(struct mipi_dsi_device *slave)",
                    "static int sprd_panel_phy_ready(struct mipi_dsi_device *slave);\n\n"
                    "static int sprd_panel_probe(struct mipi_dsi_device *slave)",
                    1,
                ),
            )
        )
        cases.append(
            (
                "ambiguous Kconfig",
                mod.KCONFIG,
                lambda text: text.replace(
                    '\tdefault "10"\n',
                    '\tdefault "10"\n\tdefault "10"\n',
                    1,
                ),
            )
        )

        for label, relative, mutate in cases:
            with self.subTest(label=label):
                self.reset_tree()
                path = self.root / relative
                original = path.read_text(encoding="utf-8")
                mutated = mutate(original)
                self.assertNotEqual(mutated, original)
                path.write_text(mutated, encoding="utf-8")
                before = snapshot(self.root)
                with self.assertRaises(mod.PatchError) as caught:
                    mod.apply(self.root)
                self.assertEqual(caught.exception.path, relative)
                self.assertEqual(snapshot(self.root), before)

    def test_clock_audit_reports_unconfirmed_3_3_and_never_rewrites(self):
        before = (FIXTURE_ROOT / mod.CLOCK).read_bytes()
        report = mod.audit_clock(FIXTURE_ROOT)
        self.assertTrue(report["ok"])
        self.assertEqual(report["status"], "unconfirmed")
        self.assertEqual((report["mux_width"], report["div_width"]), (3, 3))
        self.assertTrue(report["restore_callback"])
        self.assertFalse(report["confirmed_hardware_timing"])
        self.assertIsNone(report["matches"])

        matches = mod.audit_clock(FIXTURE_ROOT, "3/3")
        self.assertTrue(matches["ok"])
        self.assertTrue(matches["matches"])
        self.assertEqual(matches["status"], "matches_expectation")
        self.assertFalse(matches["confirmed_hardware_timing"])

        mismatch = mod.audit_clock(FIXTURE_ROOT, (3, 4))
        self.assertFalse(mismatch["ok"])
        self.assertFalse(mismatch["matches"])
        self.assertEqual(mismatch["status"], "mismatch")

        clock = self.root / mod.CLOCK
        text = clock.read_text(encoding="utf-8")
        changed = text.replace(
            "dispc0_dpi_parents, 0x7c, 0, 3, -0x4, 0, 3, 0);",
            "dispc0_dpi_parents, 0x7c, 0, 3, -0x4, 0, 4, 0);",
            1,
        )
        self.assertNotEqual(changed, text)
        clock.write_text(changed, encoding="utf-8")
        report_34 = mod.audit_clock(self.root, {"mux": 3, "div": 4})
        self.assertTrue(report_34["ok"])
        self.assertEqual((report_34["mux_width"], report_34["div_width"]), (3, 4))
        self.assertEqual(clock.read_text(encoding="utf-8"), changed)
        self.assertEqual(
            (FIXTURE_ROOT / mod.CLOCK).read_bytes(),
            before,
        )
        self.assertEqual(mod.audit_clock(FIXTURE_ROOT / "missing")["status"], "missing")

    def test_config_audit_candidate5_and_required_constraints(self):
        report = mod.audit_config(CANDIDATE_CONFIG)
        self.assertFalse(report["ok"])
        fb = report["framebuffer"]
        self.assertEqual(fb["raw_bytes"], 720 * 1612 * 4)
        self.assertEqual(fb["size"], 4644864)
        self.assertEqual(fb["pages"], 1134)
        self.assertEqual(fb["required_order"], 11)
        blocker_ids = [b.split(":", 1)[0] for b in report["blockers"]]
        self.assertIn("config.arch_force_max_order", blocker_ids)
        self.assertIn("config.cma_disabled", blocker_ids)
        self.assertTrue(any("CONFIG_UNISOC_IOMMU" in w for w in report["warnings"]))
        self.assertTrue(any("DPU1" in d for d in report["differences"]))

        good_path = self.root / "good.config"
        good_path.write_text(GOOD_CONFIG, encoding="utf-8")
        good = mod.audit_config(good_path)
        self.assertTrue(good["ok"], good["blockers"])
        self.assertEqual(good["blockers"], [])
        self.assertEqual(good["warnings"], [])
        self.assertEqual(good["framebuffer"]["required_order"], 11)

        bad_order = self.root / "bad-order.config"
        bad_order.write_text(
            GOOD_CONFIG.replace(
                "CONFIG_ARCH_FORCE_MAX_ORDER=11",
                "CONFIG_ARCH_FORCE_MAX_ORDER=10",
            ),
            encoding="utf-8",
        )
        order_report = mod.audit_config(bad_order)
        self.assertFalse(order_report["ok"])
        self.assertEqual(
            [b.split(":", 1)[0] for b in order_report["blockers"]],
            ["config.arch_force_max_order"],
        )

        bad_cma = self.root / "bad-cma.config"
        bad_cma.write_text(
            GOOD_CONFIG.replace(
                "# CONFIG_CMA is not set",
                "CONFIG_CMA=y",
            ).replace(
                "# CONFIG_DMA_CMA is not set",
                "CONFIG_DMA_CMA=y",
            ),
            encoding="utf-8",
        )
        cma_report = mod.audit_config(bad_cma)
        self.assertFalse(cma_report["ok"])
        self.assertEqual(
            [b.split(":", 1)[0] for b in cma_report["blockers"]],
            ["config.cma_disabled"],
        )

        no_dsi = self.root / "no-dsi.config"
        no_dsi.write_text(
            GOOD_CONFIG.replace("CONFIG_DRM_SPRD_DSI=y", "# CONFIG_DRM_SPRD_DSI is not set"),
            encoding="utf-8",
        )
        no_dsi_report = mod.audit_config(no_dsi)
        self.assertFalse(no_dsi_report["ok"])
        self.assertTrue(
            any("config.drm_sprd_dsi" in item for item in no_dsi_report["blockers"])
        )

        self.assertFalse(mod.audit_config(self.root / "absent.config")["ok"])

    def test_cli_check_apply_and_json_outputs(self):
        good_config = self.root / "good.config"
        good_config.write_text(GOOD_CONFIG, encoding="utf-8")
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

        before = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(SCRIPT),
                "--check",
                str(self.root),
                "--config",
                str(good_config),
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(before.returncode, 1, before.stderr)
        before_json = json.loads(before.stdout)
        self.assertEqual(before_json["mode"], "check")
        self.assertFalse(before_json["sources"]["ok"])
        self.assertTrue(before_json["config"]["ok"])
        self.assertEqual(before_json["clock"]["status"], "unconfirmed")

        applied = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(SCRIPT),
                str(self.root),
                "--config",
                str(good_config),
                "--clock-expect",
                "3/3",
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(applied.returncode, 0, applied.stderr + applied.stdout)
        applied_json = json.loads(applied.stdout)
        self.assertEqual(applied_json["mode"], "apply")
        self.assertTrue(applied_json["ok"])
        self.assertIn(mod.DSI, applied_json["apply"]["changed"])

        after = subprocess.run(
            [
                sys.executable,
                "-B",
                "-X",
                "utf8",
                str(SCRIPT),
                "--check",
                str(self.root),
                "--config",
                str(good_config),
                "--json",
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            env=env,
            check=False,
        )
        self.assertEqual(after.returncode, 0, after.stderr + after.stdout)
        after_json = json.loads(after.stdout)
        self.assertTrue(after_json["ok"])
        self.assertTrue(after_json["sources"]["ok"])


if __name__ == "__main__":
    unittest.main()
