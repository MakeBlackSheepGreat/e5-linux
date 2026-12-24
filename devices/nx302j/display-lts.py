#!/usr/bin/env python3
"""Apply and audit evidence-backed NX302J TD4160 display fixes for Linux 6.18.

The source patches come from the 7.2.8 NX302J bring-up record and the
changxing60 PHY preflight.  Clock values are audited without being rewritten:
no TD4160 clock-width or timing change has been verified for this board.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import re
import stat
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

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



DISP = "drivers/unisoc_platform/sprd_disp"
DSI = f"{DISP}/sprd_dsi.c"
CRTC = f"{DISP}/sprd_crtc.c"
PANEL = f"{DISP}/sprd_dsi_panel.c"
LCD_BIAS = f"{DISP}/lcd_bias/ocp2131.c"
DPHY_API = f"{DISP}/dphy/sprd_dphy_api.c"
DPHY = f"{DISP}/sprd_dphy.c"
DSI_API = f"{DISP}/dsi/sprd_dsi_api.c"
DRM = f"{DISP}/sprd_drm.c"
DPU = f"{DISP}/sprd_dpu.c"
GEM = f"{DISP}/sprd_gem.c"
PLANE = f"{DISP}/sprd_plane.c"
RESET = f"{DISP}/qogirn6pro/display-reset.h"
GLOBAL_DSI = f"{DISP}/qogirn6pro/global_dsi.c"
GLOBAL_DPU = f"{DISP}/qogirn6pro/global_dpu.c"
CLOCK = "drivers/clk/sprd/ums9620-clk.c"
KCONFIG = "arch/arm64/Kconfig"

PANEL_WIDTH = 720
PANEL_HEIGHT = 1612
PANEL_BPP = 32
REQUIRED_MAX_ORDER_4K = 11


class PatchError(ValueError):
    """A source patch could not be applied without ambiguity."""

    def __init__(self, path: str, reason: str):
        self.path = path
        self.reason = reason
        super().__init__(f"{path}: {reason}")


@dataclass(frozen=True)
class TextPatch:
    file: str
    old: str
    new: str
    fragment: str | None = None


@dataclass(frozen=True)
class CheckSpec:
    check_id: str
    kind: str
    description: str
    file: str
    parts: tuple[TextPatch, ...] = ()

    def status(self, sources: dict[str, str]) -> str:
        if self.parts:
            text = sources.get(self.file)
            if text is None:
                return "missing"
            states = [_part_state(text, part) for part in self.parts]
            if all(state == "present" for state in states):
                return "present"
            if all(state == "missing" for state in states):
                return "missing"
            return "conflict"
        return self._upstream_status(sources)

    def _upstream_status(self, sources: dict[str, str]) -> str:
        text = sources.get(self.file)
        if text is None:
            return "missing"
        predicate = UPSTREAM_CHECKS[self.check_id]
        return "present" if predicate(text) else "missing"


def _part_state(text: str, patch: TextPatch) -> str:
    if patch.new in text:
        return "present"
    if text.count(patch.old) == 1:
        if patch.fragment and patch.fragment in text:
            return "conflict"
        return "missing"
    return "conflict"


DSI_SKIP_RESET = TextPatch(
    DSI,
    r"""static void sprd_dsi_enable(struct sprd_dsi *dsi)
{
	if (dsi->glb->power)
		dsi->glb->power(&dsi->ctx, true);
	if (dsi->glb->enable)
		dsi->glb->enable(&dsi->ctx);
	if (dsi->glb->reset)
		dsi->glb->reset(&dsi->ctx);

	sprd_dsi_init(dsi);
""",
    r"""static bool sprd_dsi_system_resume_pending;

void sprd_dsi_mark_system_resume(void)
{
	sprd_dsi_system_resume_pending = true;
}

static void sprd_dsi_prepare_glb(struct sprd_dsi *dsi)
{
	if (dsi->glb->power)
		dsi->glb->power(&dsi->ctx, true);
	if (dsi->glb->enable)
		dsi->glb->enable(&dsi->ctx);
}

/*
 * NX302J-LTS: system suspend clears the display hardware gates while CCF
 * keeps non-zero reference counts for the shared DSI/DPU gates.  Toggling
 * through CCF therefore does not write the gate set registers.  Restore the
 * three UMS9620 display gates explicitly so DPU register access is valid.
 */
static void sprd_dsi_force_hw_gate_restore(void)
{
	struct device_node *np;
	void __iomem *base;

	np = of_find_compatible_node(NULL, NULL, "sprd,ums9620-dpu-vsp-gate");
	if (np) {
		base = of_iomap(np, 0);
		if (base) {
			writel(BIT(0) | BIT(1), base + 0x1000);
			(void)readl(base + 0x1000);
			iounmap(base);
		}
		of_node_put(np);
	}

	np = of_find_compatible_node(NULL, NULL, "sprd,ums9620-aon-gate");
	if (np) {
		base = of_iomap(np, 0);
		if (base) {
			writel(BIT(21), base + 0x1000);
			(void)readl(base + 0x1000);
			iounmap(base);
		}
		of_node_put(np);
	}
}

static void sprd_dsi_enable(struct sprd_dsi *dsi, bool clock_prepared)
{
	if (!clock_prepared)
		sprd_dsi_prepare_glb(dsi);
	/*
	 * NX302J-LTS: skip dsi->glb->reset().  On the measured NX302J path,
	 * reset-syscon 0x04 bit1 pulses the DPHY reset and leaves its AHB port
	 * inaccessible.  The explicit DPHY enable below owns that hardware.
	 */
	sprd_dsi_init(dsi);
""",
)

DSI_DPHY_FIRST = TextPatch(
    DSI,
    r"""	umb9230s_enable(dsi->umb9230s);
	sprd_dsi_enable(dsi);
	sprd_dphy_enable(dsi->phy);
""",
    r"""	umb9230s_enable(dsi->umb9230s);
	/*
	 * NX302J-LTS: record whether the system-resume pre-enable path
	 * already restored the DSI/DPU clock gates.
	 */
	bool clock_prepared = false;
	/*
	 * NX302J-LTS: only the system-resume path restores the DSI/DPU clock
	 * gates before DPHY access. Cold boot and runtime screen-off keep the
	 * measured DPHY-before-DSI order to avoid a first-frame underflow.
	 */
	if (sprd_dsi_system_resume_pending) {
		/*
		 * NX302J-LTS: system suspend clears the display gate hardware.
		 * Restore the three gate bits directly, then restore the normal
		 * CCF references so a subsequent runtime screen-off/on cycle is
		 * balanced.  Do not disable/unprepare here: those calls would
		 * consume probe or consumer references.
		 */
		sprd_dsi_force_hw_gate_restore();
		sprd_dsi_prepare_glb(dsi);
		if (dsi->dsi_slave)
			sprd_dsi_prepare_glb(dsi->dsi_slave);
		sprd_dsi_system_resume_pending = false;
		clock_prepared = true;
	}
	/* measured 7.2.8 order; the powered core needs live DPHY. */
	sprd_dphy_enable(dsi->phy);
	sprd_dsi_enable(dsi, clock_prepared);
""",
)

DSI_RECURSIVE_CLOCK_PREPARED = TextPatch(
    DSI,
    r"""	if (dsi->dsi_slave)
		sprd_dsi_enable(dsi->dsi_slave);
""",
    r"""	if (dsi->dsi_slave)
		sprd_dsi_enable(dsi->dsi_slave, clock_prepared);
""",
    "sprd_dsi_enable(dsi->dsi_slave, clock_prepared)",
)

DRM_SYSTEM_RESUME_DECL = TextPatch(
    DRM,
    r"""static int sprd_drm_pm_resume(struct device *dev)
{
""",
    r"""extern void sprd_dsi_mark_system_resume(void);

static int sprd_drm_pm_resume(struct device *dev)
{
""",
    "extern void sprd_dsi_mark_system_resume",
)

DRM_SYSTEM_RESUME_CALL = TextPatch(
    DRM,
    r"""	if (sprd->state) {
		drm_atomic_helper_resume(drm, sprd->state);
""",
    r"""	if (sprd->state) {
		/* NX302J-LTS: the next panel enable must restore clock gates. */
		sprd_dsi_mark_system_resume();
		drm_atomic_helper_resume(drm, sprd->state);
""",
    "sprd_dsi_mark_system_resume();",
)

DSI_DELAY_INCLUDE = TextPatch(
    DSI,
    r"""#include <linux/pm_runtime.h>
""",
    r"""#include <linux/delay.h>
#include <linux/io.h>
#include <linux/pm_runtime.h>
""",
    "#include <linux/delay.h>",
)

DSI_SETTLE_BEFORE_RUN = TextPatch(
    DSI,
    r"""		if (!panel->is_esd_rst) {
			sprd_dpu_resume(dpu);
		} else {
""",
    r"""		if (!panel->is_esd_rst) {
			sprd_dpu_resume(dpu);
			/*
			 * NX302J-LTS: let the DPU core and DPI clock settle
			 * before the first RUN trigger.
			 */
			mdelay(20);
		} else {
""",
    "NX302J-LTS: let the DPU core and DPI clock settle",
)

DPU_DPI_PARENT_RELATCH = TextPatch(
    GLOBAL_DPU,
    r"""	if (dpu->dsi->ctx.dpi_clk_div) {
		if (div6_uboot_enable) {
			div6_uboot_enable = false;
			return 0;
		}
""",
    r"""	if (dpu->dsi->ctx.dpi_clk_div) {
		if (div6_uboot_enable) {
			/*
			 * NX302J-LTS: force a real dispc0-dpi parent transition on the
			 * first enable. The ESD recovery path re-latches the mux by
			 * switching 384 MHz -> 416.7 MHz and restores scanout even when
			 * the cold-boot mux value already reads 416.7 MHz.
			 */
			ret = clk_set_parent(clk_ctx->clk_dpu_dpi,
					     clk_ctx->clk_src_384m);
			if (ret)
				pr_warn("NX302J: set temporary 384m dpi source failed: %d\n", ret);
			udelay(10);
			ret = clk_set_parent(clk_ctx->clk_dpu_dpi,
					     clk_ctx->clk_src_416m7);
			if (ret)
				pr_warn("NX302J: restore 416m7 dpi source failed: %d\n", ret);
			else
				pr_info("NX302J-LTS: dispc0-dpi parent re-latched 384m -> 416m7\n");
			div6_uboot_enable = false;
			return 0;
		}
""",
    "NX302J-LTS: dispc0-dpi parent re-latched",
)

DSI_GUARD_DECL = TextPatch(
    DSI,
    r"""static void sprd_dsi_encoder_enable(struct drm_encoder *encoder)
""",
    r"""/*
 * NX302J-LTS: let the first real enable pass the SR/VRR mode-change guard.
 */
static bool sprd_dsi_first_enable_done;

static void sprd_dsi_encoder_enable(struct drm_encoder *encoder)
""",
    "sprd_dsi_first_enable_done",
)

DSI_GUARD_COND = TextPatch(
    DSI,
    r"""	if (!encoder->crtc || !encoder->crtc->state->active ||
	    (encoder->crtc->state->mode_changed &&
	     !encoder->crtc->state->active_changed)) {
""",
    r"""	if (!encoder->crtc || !encoder->crtc->state->active ||
	    (sprd_dsi_first_enable_done &&
	     encoder->crtc->state->mode_changed &&
	     !encoder->crtc->state->active_changed)) {
""",
)

DSI_GUARD_CTX = TextPatch(
    DSI,
    r"""	if (dsi->ctx.enabled) {
		DRM_INFO("dsi is initialized\n");
""",
    r"""	/* NX302J-LTS: ctx.enabled is a probe default until the first enable. */
	if (dsi->ctx.enabled && sprd_dsi_first_enable_done) {
		DRM_INFO("dsi is initialized\n");
""",
)

DSI_GUARD_SET = TextPatch(
    DSI,
    r"""	sprd_dsi_state_reset(dsi);

	if ((dsi->ctx.work_mode == DSI_MODE_VIDEO)
""",
    r"""	sprd_dsi_state_reset(dsi);
	sprd_dsi_first_enable_done = true;

	if ((dsi->ctx.work_mode == DSI_MODE_VIDEO)
""",
)

CRTC_GUARD_DECL = TextPatch(
    CRTC,
    r"""static void sprd_crtc_atomic_enable(struct drm_crtc *crtc,
""",
    r"""/*
 * NX302J-LTS: let the first real modeset pass the SR/VRR mode-change guard.
 */
static bool sprd_crtc_first_enable_done;

static void sprd_crtc_atomic_enable(struct drm_crtc *crtc,
""",
    "sprd_crtc_first_enable_done",
)

CRTC_GUARD_COND = TextPatch(
    CRTC,
    r"""	if (crtc->state->mode_changed && !crtc->state->active_changed) {
		drm_crtc_vblank_on(crtc);
		return;
	}
""",
    r"""	if (sprd_crtc_first_enable_done &&
	    crtc->state->mode_changed && !crtc->state->active_changed) {
		drm_crtc_vblank_on(crtc);
		return;
	}
""",
)

CRTC_GUARD_SET = TextPatch(
    CRTC,
    r"""	if (sprd_crtc->ops->atomic_enable)
		sprd_crtc->ops->atomic_enable(sprd_crtc);

	drm_crtc_vblank_on(crtc);
""",
    r"""	if (sprd_crtc->ops->atomic_enable)
		sprd_crtc->ops->atomic_enable(sprd_crtc);

	sprd_crtc_first_enable_done = true;

	drm_crtc_vblank_on(crtc);
""",
)

DPU_IRQ_TRANSITION = TextPatch(
    DPU,
    r"""void sprd_dpu_enable(struct sprd_dpu *dpu)
{
	struct dpu_context *ctx = &dpu->ctx;

	down(&ctx->lock);

	if (ctx->enabled) {
		up(&ctx->lock);
		return;
	}

	if (dpu->glb->power)
		dpu->glb->power(ctx, true);
	if (dpu->glb->enable)
		dpu->glb->enable(ctx);

	if (ctx->stopped && dpu->glb->reset)
		dpu->glb->reset(ctx);

	if (dpu->clk->init)
		dpu->clk->init(ctx);
	if (dpu->clk->enable)
		dpu->clk->enable(ctx);

	if (dpu->core->init)
		dpu->core->init(ctx);
	if (dpu->core->ifconfig)
		dpu->core->ifconfig(ctx);

	int_cnt_timer_init(ctx);

	ctx->enabled = true;
	ctx->flip_pending = false;

	up(&ctx->lock);
}

void sprd_dpu_resume(struct sprd_dpu *dpu)
{
	sprd_dpu_enable(dpu);
	enable_irq(dpu->ctx.irq);
	sprd_iommu_restore(&dpu->dev);
	DRM_INFO("dpu resume OK\n");
}
""",
    r"""static bool sprd_dpu_enable_internal(struct sprd_dpu *dpu)
{
	struct dpu_context *ctx = &dpu->ctx;

	down(&ctx->lock);

	if (ctx->enabled) {
		up(&ctx->lock);
		return false;
	}

	if (dpu->glb->power)
		dpu->glb->power(ctx, true);
	if (dpu->glb->enable)
		dpu->glb->enable(ctx);

	if (ctx->stopped && dpu->glb->reset)
		dpu->glb->reset(ctx);

	if (dpu->clk->init)
		dpu->clk->init(ctx);
	if (dpu->clk->enable)
		dpu->clk->enable(ctx);

	if (dpu->core->init)
		dpu->core->init(ctx);
	if (dpu->core->ifconfig)
		dpu->core->ifconfig(ctx);

	int_cnt_timer_init(ctx);

	ctx->enabled = true;
	ctx->flip_pending = false;

	up(&ctx->lock);
	return true;
}

void sprd_dpu_enable(struct sprd_dpu *dpu)
{
	sprd_dpu_enable_internal(dpu);
}

void sprd_dpu_resume(struct sprd_dpu *dpu)
{
	/*
	 * NX302J-LTS: CRTC and DSI enable can both call resume in one atomic
	 * commit. IRQ_NOAUTOEN leaves the requested IRQ initially inactive, so
	 * only the locked transition from disabled to enabled may enable it.
	 */
	if (sprd_dpu_enable_internal(dpu))
		enable_irq(dpu->ctx.irq);
	sprd_iommu_restore(&dpu->dev);
	DRM_INFO("dpu resume OK\n");
}
""",
    "static bool sprd_dpu_enable_internal",
)

DPU_DEFER_RESUME = TextPatch(
    DPU,
    r"""static void sprd_dpu_atomic_enable(struct sprd_crtc *crtc)
{
	struct sprd_dpu *dpu = crtc->priv;
	static bool is_enable = true;

	DRM_INFO("%s()\n", __func__);
	if (is_enable) {
		/* workaround:
		 * dpu r6p0 need resume after dsi resume on div6 scences
		 * for dsi core and dpi clk depends on dphy clk
		 */
		if (!strcmp(dpu->ctx.version, "dpu-r6p0")) {
			sprd_dpu_resume(dpu);
		}
		is_enable = false;
	}
	else
		pm_runtime_get_sync(dpu->dev.parent);

	if (strcmp(dpu->ctx.version, "dpu-r6p0")) {
		sprd_dpu_resume(dpu);
	}
}
""",
    r"""static void sprd_dpu_atomic_enable(struct sprd_crtc *crtc)
{
	struct sprd_dpu *dpu = crtc->priv;

	DRM_INFO("%s()\n", __func__);

	/*
	 * NX302J-LTS: the first modeset powers DPHY and DSI in
	 * sprd_dsi_encoder_enable(). Keep the parent domain live here and let
	 * that path resume the DPU after its clock suppliers are ready.
	 * Resuming the DPU before DPHY/DSI caused a first-frame underflow,
	 * register-update timeout and false TE ESD recovery.
	 */
	pm_runtime_get_sync(dpu->dev.parent);
	if (strcmp(dpu->ctx.version, "dpu-r6p0"))
		sprd_dpu_resume(dpu);
}
""",
    "NX302J-LTS: the first modeset powers DPHY and DSI",
)

DPU_INITIAL_STOP = TextPatch(
    DPU,
    r"""	if (of_property_read_bool(np, "sprd,initial-stop-state")) {
		DRM_WARN("DPU is not initialized before entering kernel\n");
		ctx->stopped = true;
	}
""",
    r"""	if (of_property_read_bool(np, "sprd,initial-stop-state"))
		DRM_WARN("DPU is not initialized before entering kernel\n");

	/*
	 * NX302J-LTS: the stock DT omits initial-stop-state on the primary
	 * dpu@31000000 node, while Linux owns the first panel enable and the
	 * bootloader does not guarantee a live DPU. Always start from stopped
	 * so enable resets/cleans the pipeline and the following run sets RUN.
	 */
	ctx->stopped = true;
""",
    "NX302J-LTS: the stock DT omits initial-stop-state",
)

DPHY_SKIP_PREAMBLE = TextPatch(
    DPHY_API,
    r"""	dphy_hal_rstz(dphy, 0);
	dphy_hal_shutdownz(dphy, 0);
	dphy_hal_clklane_en(dphy, 0);

	dphy_hal_test_clr(dphy, 0);
""",
    r"""	/*
	 * NX302J-LTS: measured 7.2.8: rstz(0) removed the live DPHY AHB slave
	 * port and hard-locked the next register access.  Keep the PHY out of
	 * reset and start directly with the vendor test-clear sequence.
	 */
	dphy_hal_test_clr(dphy, 0);
""",
)

DPHY_DELAY_INCLUDE = TextPatch(
    DPHY,
    r"""#include <linux/err.h>
#include <linux/io.h>
""",
    r"""#include <linux/delay.h>
#include <linux/err.h>
#include <linux/io.h>
""",
    "#include <linux/delay.h>",
)

DPHY_PLL_RETRY = TextPatch(
    DPHY,
    r"""int sprd_dphy_enable(struct sprd_dphy *dphy)
{
	int ret;

	mutex_lock(&dphy->ctx.lock);
	if (dphy->glb->power)
		dphy->glb->power(&dphy->ctx, true);
	if (dphy->glb->enable)
		dphy->glb->enable(&dphy->ctx);

	ret = sprd_dphy_init(dphy);
	if (ret) {
		mutex_unlock(&dphy->ctx.lock);
		DRM_ERROR("sprd dphy init failed\n");
		return -EINVAL;
	}

	if (dphy->slave) {
""",
    r"""static int sprd_dphy_init_retry(struct sprd_dphy *dphy)
{
	int attempt;
	int ret;

	for (attempt = 0; attempt < 3; attempt++) {
		if (dphy->glb->power)
			dphy->glb->power(&dphy->ctx, true);
		if (dphy->glb->enable)
			dphy->glb->enable(&dphy->ctx);

		ret = sprd_dphy_init(dphy);
		if (!ret)
			return 0;
		if (attempt >= 2)
			break;
		DRM_ERROR("sprd dphy init failed, power-cycle retry %d\n",
			  attempt + 1);
		if (dphy->glb->disable)
			dphy->glb->disable(&dphy->ctx);
		if (dphy->glb->power) {
			dphy->glb->power(&dphy->ctx, false);
			usleep_range(1000, 2000);
		}
	}
	return ret;
}

int sprd_dphy_enable(struct sprd_dphy *dphy)
{
	int ret;

	mutex_lock(&dphy->ctx.lock);
	ret = sprd_dphy_init_retry(dphy);
	if (ret) {
		mutex_unlock(&dphy->ctx.lock);
		DRM_ERROR("sprd dphy init failed\n");
		return -EINVAL;
	}

	if (dphy->slave) {
""",
    "sprd_dphy_init_retry",
)

PANEL_PHY_PREFLIGHT_FUNC = TextPatch(
    PANEL,
    r"""static int sprd_panel_probe(struct mipi_dsi_device *slave)
""",
    r"""static int sprd_panel_phy_ready(struct mipi_dsi_device *slave)
{
	struct device *phy_dev;
	bool ready;

	phy_dev = sprd_disp_pipe_get_output(slave->host->dev);
	if (!phy_dev)
		return -EPROBE_DEFER;
	ready = dev_get_drvdata(phy_dev) != NULL;
	put_device(phy_dev);
	return ready ? 0 : -EPROBE_DEFER;
}

static int sprd_panel_probe(struct mipi_dsi_device *slave)
""",
    "sprd_panel_phy_ready",
)

PANEL_PHY_PREFLIGHT_CALL = TextPatch(
    PANEL,
    r"""	panel = devm_kzalloc(&slave->dev, sizeof(*panel), GFP_KERNEL);
""",
    r"""	/* A deferred PHY must not leave a freed panel0 class device. */
	ret = sprd_panel_phy_ready(slave);
	if (ret)
		return ret;

	panel = devm_kzalloc(&slave->dev, sizeof(*panel), GFP_KERNEL);
""",
    "sprd_panel_phy_ready(slave)",
)

PANEL_CLEAR_PROBE_STATE = TextPatch(
    PANEL,
    r"""	/* Linux DRM tracks the same live LK handoff as panel->enabled. */
	ret = regulator_enable(panel->supply);
	if (ret)
		return ret;
	panel->base.prepared = true;
	panel->base.enabled = true;
	panel->enabled = true;
""",
    r"""	/*
	 * NX302J-LTS: sprd_panel_prepare owns the only regulator reference.
	 * First modeset must run prepare/enable before scheduling ESD work.
	 */
	panel->base.prepared = false;
	panel->base.enabled = false;
	panel->enabled = false;
""",
    "panel->base.prepared = false;",
)

OCP_TI65132B_BIND = TextPatch(
    LCD_BIAS,
    '\t{ .compatible = "sprd,i2c_lcd_bias" },',
    '\t{ .compatible = "sprd,i2c_lcd_bias" },\n'
    '\t{ .compatible = "tps,ti65132b" },',
    '"tps,ti65132b"',
)

OCP_TI65132B_ENHANCE = TextPatch(
    LCD_BIAS,
    '\tret = i2c_master_send(client, write_data, 2);',
    '''\tret = i2c_master_send(client, write_data, 2);
\t/* NX302J TD4160: the stock TI65132B node carries the vendor enable
\t * property; program its factory 80 mA enhancement after both rails. */
\tif (ret == 2 && addr == 1 &&
\t    of_device_is_compatible(client->dev.of_node, "tps,ti65132b") &&
\t    of_property_read_bool(client->dev.of_node,
\t\t"zte,lcd-bl-vsp-vsn-enhance-enable")) {
\t\tchar enhancement[] = { 0x03, 0x43 };
\t\tret = i2c_master_send(client, enhancement, sizeof(enhancement));
\t}''',
    'TI65132B',
)

OCP_REMOVE_RECURSION = TextPatch(
    LCD_BIAS,
    '\ti2c_unregister_device(client);',
    '\t/* i2c_unregister_device() here would recurse into remove. */',
    'i2c_unregister_device() here would recurse',
)

PANEL_HANDOFF_CHECK_ID = "td4160.panel.handoff_invariant"
PANEL_HANDOFF_CHECK = {
    "id": PANEL_HANDOFF_CHECK_ID,
    "kind": "td4160",
    "file": PANEL,
    "description": (
        "Final panel has one regulator_enable in prepare and probe clears "
        "prepared/enabled without scheduling ESD work"
    ),
}


def _strip_c_non_code(text: str) -> str:
    """Blank comments and literals without shifting source offsets."""

    out = list(text)
    index = 0
    length = len(text)
    state = "code"
    while index < length:
        char = text[index]
        following = text[index + 1] if index + 1 < length else ""
        if state == "code":
            if char == "/" and following == "/":
                out[index] = out[index + 1] = " "
                index += 2
                state = "line_comment"
                continue
            if char == "/" and following == "*":
                out[index] = out[index + 1] = " "
                index += 2
                state = "block_comment"
                continue
            if char == '"':
                out[index] = " "
                index += 1
                state = "string"
                continue
            if char == "'":
                out[index] = " "
                index += 1
                state = "char"
                continue
            index += 1
            continue
        if state == "line_comment":
            if char == "\n":
                state = "code"
            else:
                out[index] = " "
            index += 1
            continue
        if state == "block_comment":
            if char == "*" and following == "/":
                out[index] = out[index + 1] = " "
                index += 2
                state = "code"
            else:
                if char != "\n":
                    out[index] = " "
                index += 1
            continue
        if char == "\\" and following:
            out[index] = " "
            if following != "\n":
                out[index + 1] = " "
                index += 2
            else:
                index += 1
            continue
        if (state == "string" and char == '"') or (
            state == "char" and char == "'"
        ):
            out[index] = " "
            index += 1
            state = "code"
            continue
        if char != "\n":
            out[index] = " "
        index += 1
    return "".join(out)


def _c_function_span(code: str, name: str) -> tuple[int, int] | None:
    pattern = re.compile(
        rf"(?m)^[ \t]*(?:static[ \t]+)?(?:int|void)[ \t]+{re.escape(name)}[ \t]*\("
    )
    for match in pattern.finditer(code):
        brace = code.find("{", match.end())
        semicolon = code.find(";", match.end())
        if brace < 0 or (semicolon >= 0 and semicolon < brace):
            continue
        depth = 0
        for index in range(brace, len(code)):
            if code[index] == "{":
                depth += 1
            elif code[index] == "}":
                depth -= 1
                if depth == 0:
                    return brace, index + 1
    return None


def panel_handoff_violations(text: str) -> list[str]:
    """Return final-source violations of the NX302J panel handoff invariant."""

    code = _strip_c_non_code(text.replace("\r\n", "\n"))
    errors: list[str] = []
    prepare_span = _c_function_span(code, "sprd_panel_prepare")
    probe_span = _c_function_span(code, "sprd_panel_probe")
    prepare = code[slice(*prepare_span)] if prepare_span else ""
    probe = code[slice(*probe_span)] if probe_span else ""
    if prepare_span is None:
        errors.append("sprd_panel_prepare body is missing")
    if probe_span is None:
        errors.append("sprd_panel_probe body is missing")

    all_enables = re.findall(r"\bregulator_enable\s*\(", code)
    if len(all_enables) != 1:
        errors.append(
            f"expected exactly one regulator_enable() call, found {len(all_enables)}"
        )
    if prepare_span is not None:
        prepare_enables = re.findall(r"\bregulator_enable\s*\(", prepare)
        if len(prepare_enables) != 1:
            errors.append(
                "sprd_panel_prepare must contain exactly one regulator_enable() call, "
                f"found {len(prepare_enables)}"
            )
        if not re.search(
            r"\bregulator_enable\s*\(\s*panel->supply\s*\)", prepare
        ):
            errors.append("sprd_panel_prepare does not enable panel->supply")
        outside_prepare = len(all_enables) - len(prepare_enables)
        if outside_prepare:
            errors.append(
                "unexpected regulator_enable() outside sprd_panel_prepare: "
                f"{outside_prepare}"
            )
    if probe_span is not None:
        if re.search(r"\bregulator_enable\s*\(", probe):
            errors.append("sprd_panel_probe must not call regulator_enable()")
        if re.search(r"\bschedule_delayed_work\s*\(", probe):
            errors.append("sprd_panel_probe must not schedule ESD work")
        for pattern, label in (
            (r"\bpanel->base\.prepared\s*=\s*(true|false)\b", "panel->base.prepared"),
            (r"\bpanel->base\.enabled\s*=\s*(true|false)\b", "panel->base.enabled"),
            (r"\bpanel->enabled\s*=\s*(true|false)\b", "panel->enabled"),
        ):
            values = re.findall(pattern, probe)
            if values != ["false"]:
                errors.append(
                    f"sprd_panel_probe must end with {label} = false "
                    f"(found {values or 'no assignment'})"
                )
    if re.search(r"\bpanel->base\.prepared\s*=\s*true\b", code):
        errors.append("vendor code must not set panel->base.prepared = true")
    if re.search(r"\bpanel->base\.enabled\s*=\s*true\b", code):
        errors.append("vendor code must not set panel->base.enabled = true")
    return errors


TD4160_CHECKS: tuple[CheckSpec, ...] = (
    CheckSpec(
        "td4160.dsi.dphy_before_core",
        "td4160",
        "Enable DPHY before the DSI core (7.2.8 measured order)",
        DSI,
        (DSI_DPHY_FIRST,),
    ),
    CheckSpec(
        "td4160.dsi.global_clocks_before_dphy",
        "td4160",
        "Restore DSI/DPU hardware clock gates before DPHY access after system resume",
        DSI,
        (DSI_SKIP_RESET, DSI_DPHY_FIRST, DSI_RECURSIVE_CLOCK_PREPARED),
    ),
    CheckSpec(
        "td4160.drm.system_resume_clock_restore",
        "td4160",
        "Mark the next panel enable for clock restore after system resume",
        DRM,
        (DRM_SYSTEM_RESUME_DECL, DRM_SYSTEM_RESUME_CALL),
    ),
    CheckSpec(
        "td4160.dsi.skip_glb_reset",
        "td4160",
        "Do not pulse reset-syscon bit1, which resets DPHY",
        DSI,
        (DSI_SKIP_RESET,),
    ),
    CheckSpec(
        "td4160.dsi.first_enable_guard",
        "td4160",
        "Allow the first DSI encoder enable through both static guards",
        DSI,
        (DSI_GUARD_DECL, DSI_GUARD_COND, DSI_GUARD_CTX, DSI_GUARD_SET),
    ),
    CheckSpec(
        "td4160.crtc.first_enable_guard",
        "td4160",
        "Allow the first CRTC atomic enable through the SR/VRR guard",
        CRTC,
        (CRTC_GUARD_DECL, CRTC_GUARD_COND, CRTC_GUARD_SET),
    ),
    CheckSpec(
        "p0.dpu.resume_irq_balance",
        "p0",
        "Enable the DPU IRQ only on a disabled-to-enabled resume transition",
        DPU,
        (DPU_IRQ_TRANSITION,),
    ),
    CheckSpec(
        "td4160.dpu.resume_after_dsi",
        "td4160",
        "Resume the dpu-r6p0 pipeline after DPHY and DSI are enabled",
        DPU,
        (DPU_DEFER_RESUME,),
    ),
    CheckSpec(
        "td4160.dsi.dpu_settle_before_run",
        "td4160",
        "Wait 20 ms after DPU resume before the first RUN trigger",
        DSI,
        (DSI_DELAY_INCLUDE, DSI_SETTLE_BEFORE_RUN),
    ),
    CheckSpec(
        "td4160.dpu.dpi_parent_relatch",
        "td4160",
        "Force a real dispc0-dpi parent transition on the first enable",
        GLOBAL_DPU,
        (DPU_DPI_PARENT_RELATCH,),
    ),
    CheckSpec(
        "td4160.dpu.initial_stopped",
        "td4160",
        "Start the primary DPU from stopped when DT omits initial-stop-state",
        DPU,
        (DPU_INITIAL_STOP,),
    ),
    CheckSpec(
        "td4160.dphy.skip_reset_preamble",
        "td4160",
        "Keep the live DPHY AHB port accessible during enable",
        DPHY_API,
        (DPHY_SKIP_PREAMBLE,),
    ),
    CheckSpec(
        "td4160.dphy.pll_retry",
        "td4160",
        "Retry DPHY init after a power-domain cycle when PLL lock times out",
        DPHY,
        (DPHY_DELAY_INCLUDE, DPHY_PLL_RETRY),
    ),
    CheckSpec(
        "td4160.panel.defer_until_phy",
        "td4160",
        "Check the DPHY supplier before allocating/registering panel0",
        PANEL,
        (PANEL_PHY_PREFLIGHT_FUNC, PANEL_PHY_PREFLIGHT_CALL),
    ),
    CheckSpec(
        "td4160.panel.clear_probe_state",
        "td4160",
        "Run prepare/enable for the first real modeset",
        PANEL,
        (PANEL_CLEAR_PROBE_STATE,),
    ),
    CheckSpec(
        "td4160.lcd_bias.ti65132b_bind",
        "td4160",
        "Bind the stock TI65132B bias controller to the panel provider",
        LCD_BIAS,
        (OCP_TI65132B_BIND,),
    ),
    CheckSpec(
        "td4160.lcd_bias.ti65132b_enhance",
        "td4160",
        "Apply the DT-selected TI65132B 80 mA enhancement and safe remove",
        LCD_BIAS,
        (OCP_TI65132B_ENHANCE, OCP_REMOVE_RECURSION),
    ),
)

TD4160_KCONFIG_CHECK = {
    "id": "td4160.arch.max_order",
    "kind": "td4160",
    "file": KCONFIG,
    "description": "Raise arm64 4K ARCH_FORCE_MAX_ORDER default to 11",
}


def _has_all(text: str, needles: Iterable[str]) -> bool:
    return all(needle in text for needle in needles)


def _some(text: str, needles: Iterable[str]) -> bool:
    return any(needle in text for needle in needles)


def _upstream_dsi_probe_defers_dsi(text: str) -> bool:
    return bool(
        re.search(
            r"dsi\s*=\s*dev_get_drvdata\(dsi_dev\);\s*"
            r"if\s*\(!dsi\)\s*return\s+-EPROBE_DEFER;",
            text,
        )
    )


UPSTREAM_CHECKS = {
    "upstream.drm.dma_mask_32": lambda t: (
        "dma_set_mask_and_coherent(&pdev->dev, DMA_BIT_MASK(32))" in t
    ),
    "upstream.drm.dpu1_optional_guard": lambda t: (
        t.count("!IS_ENABLED(CONFIG_DRM_SPRD_DPU1)") >= 2
        and t.count('"sprd,qogirn6pro-dpu1"') >= 2
    ),
    "upstream.gem.dma_helpers": lambda t: _has_all(
        t,
        (
            "#include <drm/drm_gem_dma_helper.h>",
            ".vm_ops = &drm_gem_dma_vm_ops",
            "dma_alloc_wc(",
            "dma_free_wc(",
            "%pad",
        ),
    ),
    "upstream.dphy.defer_missing_dsi": _upstream_dsi_probe_defers_dsi,
    "upstream.dsi.fifo_wait_errors": lambda t: _has_all(
        t,
        (
            "ret = dsi_wait_tx_payload_fifo_empty(dsi);\n\tif (ret)\n\t\treturn ret;",
            "ret = dsi_wait_tx_cmd_fifo_empty(dsi);\n\tif (ret)\n\t\treturn ret;",
        ),
    ),
    "upstream.reset.syscon_helper": lambda t: _has_all(
        t,
        (
            "sprd_display_reset_get",
            "sprd_display_reset_assert",
            "reset_control_assert(reset->control)",
            "regmap_update_bits(reset->syscon",
        ),
    ),
    "upstream.global_dsi.slave_parse": lambda t: _has_all(
        t,
        (
            "of_find_device_by_node(np)",
            "dsi_s_glb_parse_dt",
            "sprd_display_reset_get",
            '"reset-syscon"',
        ),
    ),
    "upstream.global_dpu.reset_parse": lambda t: _has_all(
        t,
        (
            "of_find_device_by_node(np)",
            "sprd_display_reset_get",
            '"reset-syscon"',
            '"vau_reset-syscon"',
        ),
    ),
    "upstream.panel.drm_panel_init": lambda t: (
        "drm_panel_init(&panel->base, &panel->dev, "
        "&sprd_panel_funcs, DRM_MODE_CONNECTOR_DSI);" in t
    ),
    "upstream.plane.active_restore": lambda t: (
        "/* Restore the current framebuffer when scanout becomes active. */\n"
        "\tif (!drm_state->crtc->state->active)\n\t\treturn;" in t
    ),
}

UPSTREAM_SPECS: tuple[CheckSpec, ...] = (
    CheckSpec(
        "upstream.drm.dma_mask_32",
        "upstream",
        "Set the 32-bit DMA mask required by the display device",
        DRM,
    ),
    CheckSpec(
        "upstream.drm.dpu1_optional_guard",
        "upstream",
        "6.18 skips qogirn6pro-dpu1 when CONFIG_DRM_SPRD_DPU1 is disabled",
        DRM,
    ),
    CheckSpec(
        "upstream.gem.dma_helpers",
        "upstream",
        "Use DRM GEM DMA helpers, write-combining DMA memory and %pad",
        GEM,
    ),
    CheckSpec(
        "upstream.dphy.defer_missing_dsi",
        "upstream",
        "Return -EPROBE_DEFER until the DPHY's DSI supplier is bound",
        DPHY,
    ),
    CheckSpec(
        "upstream.dsi.fifo_wait_errors",
        "upstream",
        "Propagate both DSI command/payload FIFO wait timeouts",
        DSI_API,
    ),
    CheckSpec(
        "upstream.reset.syscon_helper",
        "upstream",
        "Accept stock DT syscon reset properties as well as reset controls",
        RESET,
    ),
    CheckSpec(
        "upstream.global_dsi.slave_parse",
        "upstream",
        "Use the real platform device while parsing the slave DSI context",
        GLOBAL_DSI,
    ),
    CheckSpec(
        "upstream.global_dpu.reset_parse",
        "upstream",
        "Use the real platform device for DPU reset lookup",
        GLOBAL_DPU,
    ),
    CheckSpec(
        "upstream.panel.drm_panel_init",
        "upstream",
        "Initialize the DRM panel including its followers list",
        PANEL,
    ),
    CheckSpec(
        "upstream.plane.active_restore",
        "upstream",
        "Restore active scanout planes after DPU get_plane/set_plane",
        PLANE,
    ),
)


def _read_text(path: Path) -> tuple[str, str]:
    try:
        raw = path.read_bytes()
    except FileNotFoundError as exc:
        raise PatchError(str(path), "file is missing") from exc
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError as exc:
        raise PatchError(str(path), "file is not valid UTF-8") from exc
    newline = "\r\n" if "\r\n" in text else "\n"
    normalized = text.replace("\r\n", "\n") if newline == "\r\n" else text
    return normalized, newline


def _encode_text(text: str, newline: str) -> bytes:
    if newline == "\r\n":
        text = text.replace("\n", "\r\n")
    return text.encode("utf-8")


def _apply_part(text: str, patch: TextPatch) -> tuple[str, bool]:
    if patch.new in text:
        return text, False
    if patch.fragment and patch.fragment in text:
        raise PatchError(patch.file, "partially applied or conflicting source")
    count = text.count(patch.old)
    if count != 1:
        detail = "anchor missing" if count == 0 else f"anchor found {count} times"
        raise PatchError(patch.file, f"unexpected source ({detail})")
    return text.replace(patch.old, patch.new, 1), True


def _kconfig_block(text: str) -> tuple[int, int] | None:
    match = re.search(
        r"(?ms)^config[ \t]+ARCH_FORCE_MAX_ORDER[ \t]*\n"
        r".*?(?=^config[ \t]+|\Z)",
        text,
    )
    if not match:
        return None
    return match.span()


def _kconfig_default_line(block: str) -> re.Match[str] | None:
    defaults = list(
        re.finditer(
            r"(?m)^(?P<indent>[ \t]*)default[ \t]+"
            r'(?P<quote>"?)(?P<value>\d+)(?P=quote)'
            r"(?P<tail>[ \t]*(?:if[ \t]+[^\n]+)?)[ \t]*$",
            block,
        )
    )
    arm64_4k = [m for m in defaults if "ARM64_4K_PAGES" in m.group("tail")]
    unconditional = [m for m in defaults if not m.group("tail").strip()]
    candidates = arm64_4k or unconditional
    if len(candidates) == 1:
        return candidates[0]
    return None


def _kconfig_state(text: str) -> tuple[str, int | None]:
    span = _kconfig_block(text)
    if span is None:
        return "conflict", None
    block = text[span[0] : span[1]]
    default = _kconfig_default_line(block)
    if default is None:
        return "conflict", None
    value = int(default.group("value"))
    return ("present" if value >= REQUIRED_MAX_ORDER_4K else "missing"), value


def _patch_kconfig(text: str) -> tuple[str, bool]:
    span = _kconfig_block(text)
    if span is None:
        raise PatchError(KCONFIG, "ARCH_FORCE_MAX_ORDER block missing or repeated")
    block = text[span[0] : span[1]]
    default = _kconfig_default_line(block)
    if default is None:
        raise PatchError(KCONFIG, "ambiguous ARCH_FORCE_MAX_ORDER default")
    value = int(default.group("value"))
    if value >= REQUIRED_MAX_ORDER_4K:
        return text, False
    replacement = (
        f"{default.group('indent')}default {default.group('quote')}"
        f"{REQUIRED_MAX_ORDER_4K}{default.group('quote')}{default.group('tail')}"
    )
    new_block = block[: default.start()] + replacement + block[default.end() :]
    return text[: span[0]] + new_block + text[span[1] :], True


def _stage_and_replace(changes: list[tuple[Path, bytes]]) -> None:
    staged: list[tuple[str, Path]] = []
    try:
        for path, data in changes:
            mode = stat.S_IMODE(path.stat().st_mode)
            fd, temp_name = tempfile.mkstemp(
                prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent)
            )
            try:
                with os.fdopen(fd, "wb") as handle:
                    handle.write(data)
                    handle.flush()
                    os.fsync(handle.fileno())
                os.chmod(temp_name, mode)
            except Exception:
                try:
                    os.unlink(temp_name)
                except FileNotFoundError:
                    pass
                raise
            staged.append((temp_name, path))
        for temp_name, path in staged:
            _replace_file(temp_name, path)
        staged.clear()
    finally:
        for temp_name, _ in staged:
            try:
                os.unlink(temp_name)
            except FileNotFoundError:
                pass


def apply(kernel: str | os.PathLike[str]) -> dict:
    """Apply all NX302J driver fixes transactionally and idempotently.

    Every file is read and transformed in memory before any write starts.
    A missing or ambiguous anchor raises PatchError and leaves all files
    untouched.  Kconfig is patched when present; the synchronized driver-only
    snapshot omits it and reports that as a non-fatal missing prerequisite.
    """

    root = Path(kernel).resolve()
    files = [
        DSI,
        DRM,
        CRTC,
        DPU,
        GLOBAL_DPU,
        DPHY,
        PANEL,
        LCD_BIAS,
        DPHY_API,
        KCONFIG,
    ]
    originals: dict[str, tuple[str, str]] = {}
    for relative in files:
        path = root / relative
        if relative == KCONFIG and not path.exists():
            continue
        if not path.is_file():
            raise PatchError(relative, "required source file is missing")
        originals[relative] = _read_text(path)

    transformed = {name: value[0] for name, value in originals.items()}
    changed: list[str] = []
    unchanged: list[str] = []

    def apply_parts(relative: str, parts: Iterable[TextPatch]) -> None:
        parts = tuple(parts)
        text = transformed[relative]
        states = [_part_state(text, part) for part in parts]
        if all(state == "present" for state in states):
            unchanged.append(relative)
            return
        if not all(state == "missing" for state in states):
            raise PatchError(relative, "partially applied or conflicting source")
        modified = False
        for part in parts:
            text, part_changed = _apply_part(text, part)
            modified = modified or part_changed
        transformed[relative] = text
        (changed if modified else unchanged).append(relative)

    apply_parts(
        DSI,
        (
            DSI_SKIP_RESET,
            DSI_DPHY_FIRST,
            DSI_RECURSIVE_CLOCK_PREPARED,
            DSI_GUARD_DECL,
            DSI_GUARD_COND,
            DSI_GUARD_CTX,
            DSI_GUARD_SET,
            DSI_DELAY_INCLUDE,
            DSI_SETTLE_BEFORE_RUN,
        ),
    )
    apply_parts(
        DRM,
        (DRM_SYSTEM_RESUME_DECL, DRM_SYSTEM_RESUME_CALL),
    )
    apply_parts(CRTC, (CRTC_GUARD_DECL, CRTC_GUARD_COND, CRTC_GUARD_SET))
    apply_parts(
        DPU,
        (DPU_IRQ_TRANSITION, DPU_DEFER_RESUME, DPU_INITIAL_STOP),
    )
    apply_parts(GLOBAL_DPU, (DPU_DPI_PARENT_RELATCH,))
    apply_parts(DPHY, (DPHY_DELAY_INCLUDE, DPHY_PLL_RETRY))
    apply_parts(DPHY_API, (DPHY_SKIP_PREAMBLE,))
    apply_parts(
        LCD_BIAS,
        (OCP_TI65132B_BIND, OCP_TI65132B_ENHANCE, OCP_REMOVE_RECURSION),
    )
    apply_parts(
        PANEL,
        (
            PANEL_PHY_PREFLIGHT_FUNC,
            PANEL_PHY_PREFLIGHT_CALL,
            PANEL_CLEAR_PROBE_STATE,
        ),
    )

    missing_optional: list[str] = []
    panel = transformed[PANEL]
    marker = panel.index('NX302J-LTS: sprd_panel_prepare owns')
    probe = panel.rfind('mipi_dsi_set_drvdata', 0, marker)
    start = panel.rfind('\t/*\n\t * FIXME:', max(probe, 0), marker)
    end = panel.rfind('\t/*', 0, marker)
    if start >= 0 and 'schedule_delayed_work(&panel->esd_work' in panel[start:end]:
        if 'mipi_dsi_set_drvdata' in panel[start:end] or end - start > 700:
            raise PatchError(PANEL, 'unexpected probe ESD block')
        transformed[PANEL] = panel[:start] + panel[end:]
    panel_errors = panel_handoff_violations(transformed[PANEL])
    if panel_errors:
        raise PatchError(
            PANEL,
            "final panel handoff invariant failed: " + "; ".join(panel_errors),
        )
    if KCONFIG in transformed:
        new_kconfig, kconfig_changed = _patch_kconfig(transformed[KCONFIG])
        transformed[KCONFIG] = new_kconfig
        (changed if kconfig_changed else unchanged).append(KCONFIG)
    else:
        missing_optional.append(KCONFIG)

    writes: list[tuple[Path, bytes]] = []
    for relative, text in transformed.items():
        original_text, newline = originals[relative]
        if text != original_text:
            writes.append((root / relative, _encode_text(text, newline)))

    _stage_and_replace(writes)
    return {
        "ok": True,
        "kernel": str(root),
        "changed": sorted(set(changed)),
        "unchanged": sorted(set(unchanged)),
        "missing_optional": missing_optional,
    }


def _collect_sources(root: Path, files: Iterable[str]) -> dict[str, str]:
    sources: dict[str, str] = {}
    for relative in sorted(set(files)):
        path = root / relative
        if path.is_file():
            sources[relative] = _read_text(path)[0]
    return sources


def audit_sources(kernel: str | os.PathLike[str]) -> dict:
    """Read-only audit of TD4160 fixes and already-present 6.18 fixes."""

    root = Path(kernel).resolve()
    all_files = [spec.file for spec in TD4160_CHECKS + UPSTREAM_SPECS]
    all_files.append(KCONFIG)
    sources = _collect_sources(root, all_files)
    checks: list[dict] = []
    blockers: list[str] = []
    warnings: list[str] = []

    for spec in TD4160_CHECKS + UPSTREAM_SPECS:
        status = spec.status(sources)
        checks.append(
            {
                "id": spec.check_id,
                "kind": spec.kind,
                "file": spec.file,
                "status": status,
                "description": spec.description,
            }
        )
        if status != "present":
            blockers.append(f"{spec.check_id}: {status} ({spec.file})")

    panel_text = sources.get(PANEL)
    if panel_text is None:
        panel_errors = ["file is missing"]
        panel_status = "missing"
    else:
        panel_errors = panel_handoff_violations(panel_text)
        if not panel_errors:
            panel_status = "present"
        elif "NX302J-LTS: sprd_panel_prepare owns" in panel_text:
            panel_status = "conflict"
        else:
            panel_status = "missing"
    panel_check = {**PANEL_HANDOFF_CHECK, "status": panel_status}
    if panel_errors:
        panel_check["errors"] = panel_errors
    checks.append(panel_check)
    if panel_status != "present":
        blockers.append(
            f"{PANEL_HANDOFF_CHECK_ID}: {panel_status} ({PANEL}); "
            + "; ".join(panel_errors)
        )

    kconfig_path = root / KCONFIG
    if not kconfig_path.is_file():
        kconfig_status = "missing"
        kconfig_value = None
        warnings.append(
            f"{TD4160_KCONFIG_CHECK['id']}: {KCONFIG} unavailable in this snapshot"
        )
    else:
        kconfig_text = _read_text(kconfig_path)[0]
        kconfig_status, kconfig_value = _kconfig_state(kconfig_text)
        if kconfig_status != "present":
            blockers.append(
                f"{TD4160_KCONFIG_CHECK['id']}: {kconfig_status} "
                f"(ARCH_FORCE_MAX_ORDER default={kconfig_value})"
            )

    checks.append(
        {
            **TD4160_KCONFIG_CHECK,
            "status": kconfig_status,
            "value": kconfig_value,
            "required_for_real_tree": True,
            "blocking_in_driver_snapshot": kconfig_status != "present"
            and kconfig_path.is_file(),
        }
    )
    return {
        "ok": not blockers,
        "kernel": str(root),
        "blockers": blockers,
        "warnings": warnings,
        "checks": checks,
    }


def _expected_pair(expected: object) -> tuple[int, int] | None:
    if expected is None:
        return None
    if isinstance(expected, str):
        match = re.fullmatch(r"\s*(\d+)\s*/\s*(\d+)\s*", expected)
        if not match:
            raise ValueError("clock expectation must look like MUX/DIV, e.g. 3/3")
        return int(match.group(1)), int(match.group(2))
    if isinstance(expected, dict):
        return int(expected["mux"]), int(expected["div"])
    values = tuple(expected)  # type: ignore[arg-type]
    if len(values) != 2:
        raise ValueError("clock expectation needs mux and divider widths")
    return int(values[0]), int(values[1])


def audit_clock(
    kernel: str | os.PathLike[str], expected: object = None
) -> dict:
    """Parse the DISPC0 DPI mux/divider widths without changing the clock."""

    root = Path(kernel).resolve()
    path = root / CLOCK
    wanted = _expected_pair(expected)
    base = {
        "kernel": str(root),
        "file": CLOCK,
        "expected": list(wanted) if wanted is not None else None,
        "confirmed_hardware_timing": False,
    }
    if not path.is_file():
        return {
            **base,
            "ok": False,
            "status": "missing",
            "matches": None,
            "message": "UMS9620 clock source is missing",
        }
    text = _read_text(path)[0]
    pattern = re.compile(
        r"SPRD_COMP_CLK_DATA_OFFSET(?P<restore>_RESTORE)?\("
        r"\s*dispc0_dpi\s*,\s*\"dispc0-dpi\"\s*,\s*dispc0_dpi_parents\s*,\s*"
        r"(?P<reg>0x[0-9a-fA-F]+|\d+)\s*,\s*"
        r"(?P<mux_shift>-?\d+)\s*,\s*(?P<mux_width>\d+)\s*,\s*"
        r"(?P<div_offset>-?0x[0-9a-fA-F]+|-?\d+)\s*,\s*"
        r"(?P<div_shift>\d+)\s*,\s*(?P<div_width>\d+)\s*,\s*"
        r"(?P<flags>[^)]+)\)\s*;",
        re.S,
    )
    matches = list(pattern.finditer(text))
    if len(matches) != 1:
        return {
            **base,
            "ok": False,
            "status": "conflict",
            "matches": None,
            "message": f"expected one dispc0_dpi definition, found {len(matches)}",
        }
    match = matches[0]
    widths = (int(match.group("mux_width")), int(match.group("div_width")))
    mismatches = None if wanted is None else widths != wanted
    if wanted is None:
        status = "unconfirmed"
        ok = True
        message = (
            f"Source uses mux/div {widths[0]}/{widths[1]}; TD4160 timing "
            "is unverified, so this script preserves both widths."
        )
    elif mismatches:
        status = "mismatch"
        ok = False
        message = (
            f"Source uses mux/div {widths[0]}/{widths[1]}, expected "
            f"{wanted[0]}/{wanted[1]}; no automatic rewrite was made."
        )
    else:
        status = "matches_expectation"
        ok = True
        message = (
            f"Source uses expected mux/div {widths[0]}/{widths[1]}; this "
            "comparison does not establish TD4160 clock timing."
        )
    return {
        **base,
        "ok": ok,
        "status": status,
        "macro": "SPRD_COMP_CLK_DATA_OFFSET_RESTORE"
        if match.group("restore")
        else "SPRD_COMP_CLK_DATA_OFFSET",
        "restore_callback": bool(match.group("restore")),
        "register": match.group("reg"),
        "mux_shift": int(match.group("mux_shift")),
        "mux_width": widths[0],
        "div_offset": match.group("div_offset"),
        "div_shift": int(match.group("div_shift")),
        "div_width": widths[1],
        "flags": match.group("flags").strip(),
        "matches": None if wanted is None else not mismatches,
        "message": message,
    }


def _parse_config(text: str) -> dict[str, str]:
    values: dict[str, str] = {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        if key.startswith("CONFIG_"):
            values[key] = value.strip().strip('"')
    return values


def _enabled(values: dict[str, str], key: str) -> bool:
    return values.get(key) in {"y", "m"}


def _round_up(value: int, alignment: int) -> int:
    return (value + alignment - 1) // alignment * alignment


def _page_size(values: dict[str, str]) -> tuple[int | None, str]:
    if _enabled(values, "CONFIG_ARM64_4K_PAGES"):
        return 4096, "CONFIG_ARM64_4K_PAGES=y"
    if _enabled(values, "CONFIG_ARM64_16K_PAGES"):
        return 16384, "CONFIG_ARM64_16K_PAGES=y"
    if _enabled(values, "CONFIG_ARM64_64K_PAGES"):
        return 65536, "CONFIG_ARM64_64K_PAGES=y"
    return None, "no arm64 page size selected"


def audit_config(config: str | os.PathLike[str]) -> dict:
    """Audit candidate .config facts that gate the TD4160 framebuffer path."""

    path = Path(config).resolve()
    if path.is_dir():
        path = path / ".config"
    if not path.is_file():
        return {
            "ok": False,
            "config": str(path),
            "blockers": [f"config file missing: {path}"],
            "warnings": [],
            "checks": [],
        }
    values = _parse_config(path.read_text(encoding="utf-8", errors="replace"))
    checks: list[dict] = []
    blockers: list[str] = []
    warnings: list[str] = []
    differences: list[str] = []

    def record(
        check_id: str,
        symbol: str,
        actual: object,
        expected: str,
        ok: bool,
        severity: str,
        message: str,
    ) -> None:
        checks.append(
            {
                "id": check_id,
                "symbol": symbol,
                "actual": actual,
                "expected": expected,
                "ok": ok,
                "severity": severity,
                "message": message,
            }
        )
        if not ok and severity == "blocker":
            blockers.append(f"{check_id}: {message}")
        elif not ok and severity == "warning":
            warnings.append(f"{check_id}: {message}")

    page_size, page_reason = _page_size(values)
    raw_bytes = PANEL_WIDTH * PANEL_HEIGHT * PANEL_BPP // 8
    if page_size is None:
        framebuffer = {
            "width": PANEL_WIDTH,
            "height": PANEL_HEIGHT,
            "bpp": PANEL_BPP,
            "raw_bytes": raw_bytes,
            "page_size": None,
            "size": None,
            "pages": None,
            "required_order": None,
        }
        record(
            "config.page_size",
            "CONFIG_ARM64_*_PAGES",
            page_reason,
            "one page-size symbol selected",
            False,
            "blocker",
            page_reason,
        )
        required_order = None
    else:
        size = _round_up(raw_bytes, page_size)
        pages = size // page_size
        required_order = 0 if pages <= 1 else math.ceil(math.log2(pages))
        framebuffer = {
            "width": PANEL_WIDTH,
            "height": PANEL_HEIGHT,
            "bpp": PANEL_BPP,
            "raw_bytes": raw_bytes,
            "page_size": page_size,
            "size": size,
            "pages": pages,
            "required_order": required_order,
        }

    order_text = values.get("CONFIG_ARCH_FORCE_MAX_ORDER")
    try:
        order_value = int(order_text) if order_text is not None else None
    except ValueError:
        order_value = None
    order_ok = (
        required_order is not None
        and order_value is not None
        and order_value >= required_order
    )
    record(
        "config.arch_force_max_order",
        "CONFIG_ARCH_FORCE_MAX_ORDER",
        order_text,
        f">= {required_order}" if required_order is not None else "unknown",
        order_ok,
        "blocker",
        (
            f"CREATE_DUMB needs order {required_order}; "
            f"CONFIG_ARCH_FORCE_MAX_ORDER={order_text}"
        ),
    )

    cma_y = _enabled(values, "CONFIG_CMA")
    dma_cma_y = _enabled(values, "CONFIG_DMA_CMA")
    record(
        "config.cma_disabled",
        "CONFIG_CMA",
        values.get("CONFIG_CMA", "n"),
        "y/m disabled",
        not (cma_y or dma_cma_y),
        "blocker",
        (
            "7.2.8 single-variable cma6 with CONFIG_CMA=y hung with no USB; "
            "do not ship CMA=y until 6.18 is separately verified"
            if (cma_y or dma_cma_y)
            else "CONFIG_CMA and CONFIG_DMA_CMA are disabled"
        ),
    )
    if "CONFIG_CMA_SIZE_MBYTES" in values:
        differences.append(
            f"CMA reserve CONFIG_CMA_SIZE_MBYTES={values['CONFIG_CMA_SIZE_MBYTES']}"
        )

    required_display = (
        ("CONFIG_UNISOC_DISP", "m"),
        ("CONFIG_DRM_SPRD_DPU0", "y"),
        ("CONFIG_DRM_SPRD_DSI", "y"),
    )
    for symbol, expected_value in required_display:
        actual = values.get(symbol, "n")
        ok = actual in {"y", "m"}
        record(
            f"config.{symbol.removeprefix('CONFIG_').lower()}",
            symbol,
            actual,
            f"{expected_value} (y or m)",
            ok,
            "blocker",
            f"{symbol}={actual}",
        )

    iommu_on = _enabled(values, "CONFIG_UNISOC_IOMMU")
    iommu_support = _enabled(values, "CONFIG_IOMMU_SUPPORT")
    record(
        "config.iommu_route",
        "CONFIG_UNISOC_IOMMU",
        values.get("CONFIG_UNISOC_IOMMU", "n"),
        "verify against 6.18 source",
        not (iommu_on or (iommu_support and iommu_on)),
        "warning",
        (
            "CONFIG_UNISOC_IOMMU is enabled; this differs from the verified "
            "7.2.8 no-IOMMU route and needs source/DT verification"
            if iommu_on
            else "No Unisoc IOMMU consumer in this configuration"
        ),
    )
    if iommu_on or iommu_support:
        differences.append(
            "IOMMU config: CONFIG_IOMMU_SUPPORT="
            f"{values.get('CONFIG_IOMMU_SUPPORT', 'n')}, "
            "CONFIG_UNISOC_IOMMU="
            f"{values.get('CONFIG_UNISOC_IOMMU', 'n')}"
        )

    dpu1 = _enabled(values, "CONFIG_DRM_SPRD_DPU1")
    if not dpu1:
        differences.append(
            "DPU1 is disabled; synced 6.18 sprd_drm.c skips qogirn6pro-dpu1 "
            "via upstream.drm.dpu1_optional_guard (7.2.8 required DPU1=y)"
        )
        record(
            "config.dpu1_618_difference",
            "CONFIG_DRM_SPRD_DPU1",
            values.get("CONFIG_DRM_SPRD_DPU1", "n"),
            "handled by audited 6.18 optional-port guard",
            True,
            "info",
            "candidate5 has no DPU1; verify upstream.drm.dpu1_optional_guard",
        )

    return {
        "ok": not blockers,
        "config": str(path),
        "framebuffer": framebuffer,
        "options": {
            key: values.get(key)
            for key in (
                "CONFIG_ARM64_4K_PAGES",
                "CONFIG_ARCH_FORCE_MAX_ORDER",
                "CONFIG_CMA",
                "CONFIG_DMA_CMA",
                "CONFIG_CMA_SIZE_MBYTES",
                "CONFIG_IOMMU_SUPPORT",
                "CONFIG_UNISOC_IOMMU",
                "CONFIG_UNISOC_DISP",
                "CONFIG_DRM_SPRD_DPU0",
                "CONFIG_DRM_SPRD_DPU1",
                "CONFIG_DRM_SPRD_DSI",
            )
        },
        "checks": checks,
        "blockers": blockers,
        "warnings": warnings,
        "differences": differences,
    }


def _format_source_report(report: dict) -> str:
    lines = [f"source audit: {'PASS' if report['ok'] else 'BLOCKED'} ({report['kernel']})"]
    for check in report["checks"]:
        lines.append(
            f"  [{check['status']:8}] {check['id']} ({check['file']})"
        )
    for item in report["warnings"]:
        lines.append(f"  warning: {item}")
    for item in report["blockers"]:
        lines.append(f"  blocker: {item}")
    return "\n".join(lines)


def _format_clock_report(report: dict) -> str:
    if "mux_width" not in report:
        return f"clock audit: {report['status']} - {report['message']}"
    return (
        "clock audit: "
        f"{report['status']} - mux/div {report['mux_width']}/{report['div_width']} "
        f"({report['file']}); {report['message']}"
    )


def _format_config_report(report: dict) -> str:
    lines = [f"config audit: {'PASS' if report['ok'] else 'BLOCKED'} ({report['config']})"]
    fb = report.get("framebuffer", {})
    if fb.get("size") is not None:
        lines.append(
            f"  framebuffer: {fb['width']}x{fb['height']}x{fb['bpp']} raw={fb['raw_bytes']} "
            f"aligned={fb['size']} pages={fb['pages']} order={fb['required_order']}"
        )
    for item in report.get("warnings", []):
        lines.append(f"  warning: {item}")
    for item in report.get("differences", []):
        lines.append(f"  difference: {item}")
    for item in report.get("blockers", []):
        lines.append(f"  blocker: {item}")
    return "\n".join(lines)


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description=(
            "Apply or audit NX302J TD4160 display fixes for Linux 6.18. "
            "Pass --check for a read-only audit."
        )
    )
    parser.add_argument("kernel", nargs="?", help="kernel source tree")
    parser.add_argument(
        "--check",
        action="store_true",
        help="read-only audit; do not modify source files",
    )
    parser.add_argument("--config", help="optional kernel .config to audit")
    parser.add_argument(
        "--clock-expect",
        metavar="MUX/DIV",
        help="compare DISPC0 DPI widths without rewriting them, e.g. 3/3",
    )
    parser.add_argument("--json", action="store_true", help="emit JSON")
    args = parser.parse_args(argv)
    if not args.kernel:
        parser.error("kernel source tree is required")
    if args.check and args.clock_expect is None:
        clock_expect = None
    else:
        clock_expect = args.clock_expect

    try:
        if not args.check:
            apply_report = apply(args.kernel)
            source_report = audit_sources(args.kernel)
            result = {
                "mode": "apply",
                "ok": bool(apply_report["ok"] and source_report["ok"]),
                "apply": apply_report,
                "sources": source_report,
            }
        else:
            result = {"mode": "check"}
            source_report = audit_sources(args.kernel)
            result["sources"] = source_report
            result["ok"] = source_report["ok"]

        clock_report = audit_clock(args.kernel, clock_expect)
        result["clock"] = clock_report
        result["ok"] = bool(result["ok"] and clock_report["ok"])
        if args.config:
            config_report = audit_config(args.config)
            result["config"] = config_report
            result["ok"] = bool(result["ok"] and config_report["ok"])

        if args.json:
            print(json.dumps(result, ensure_ascii=False, indent=2, sort_keys=True))
        else:
            if "apply" in result:
                applied = result["apply"]
                print(
                    f"apply: changed={applied['changed']} "
                    f"unchanged={applied['unchanged']} "
                    f"missing_optional={applied['missing_optional']}"
                )
            print(_format_source_report(result["sources"]))
            print(_format_clock_report(clock_report))
            if "config" in result:
                print(_format_config_report(result["config"]))
            print(f"result: {'PASS' if result['ok'] else 'BLOCKED'}")
        return 0 if result["ok"] else 1
    except (PatchError, OSError, ValueError) as exc:
        if args.json:
            print(json.dumps({"ok": False, "error": str(exc)}, ensure_ascii=False))
        else:
            print(f"error: {exc}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
