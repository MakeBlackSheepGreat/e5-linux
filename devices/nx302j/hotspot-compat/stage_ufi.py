#!/usr/bin/env python3
"""Compatibility entry point for the unified NX302J UFI overlay installer.

The older hotspot-only overlay used a separate ui_compat.py patch and marker.
Both staging entry points now converge on ufi-compat/stage.py, which migrates
that recognized legacy patch in place before installing the unified overlay.
"""
from __future__ import annotations

import importlib.util
from pathlib import Path
import sys


HERE = Path(__file__).resolve().parent
_CANONICAL_STAGE = HERE.parent / "ufi-compat" / "stage.py"


def _load_canonical_stage():
    module_name = "_nx302j_ufi_compat_stage"
    module = sys.modules.get(module_name)
    if (
        module is not None
        and Path(getattr(module, "__file__", "")).resolve()
        == _CANONICAL_STAGE.resolve()
    ):
        return module
    spec = importlib.util.spec_from_file_location(module_name, _CANONICAL_STAGE)
    if spec is None or spec.loader is None:
        raise ImportError("missing unified NX302J UFI overlay installer")
    module = importlib.util.module_from_spec(spec)
    sys.modules[module_name] = module
    spec.loader.exec_module(module)
    return module


_stage = _load_canonical_stage()

MARKER = _stage.MARKER
BRIDGE_MARKER = _stage.BRIDGE_MARKER
LEGACY_MARKER = _stage.LEGACY_MARKER
UI_COMPAT = _stage.UI_COMPAT
UI_INIT = _stage.UI_INIT
APP = _stage.APP
AUTH = _stage.AUTH
CONTROL = _stage.CONTROL
PROFILE = _stage.PROFILE
HOTSPOT = "usr/libexec/unisoc-modem/hotspot.uc"
HOTSPOT_BRIDGE = _stage.BRIDGE
NX_ADAPTER = _stage.ADAPTER
BRIDGE = _stage.BRIDGE
ADAPTER = _stage.ADAPTER
DEVICE_AGGREGATOR = _stage.DEVICE_AGGREGATOR
DEVICE_ADAPTER = _stage.DEVICE_ADAPTER
DEVICE_ROUTES = _stage.DEVICE_ROUTES
HOTSPOT_UFI = _stage.HOTSPOT_UFI
PATCHED_UI_COMPAT_SHA256 = _stage.PATCHED_UI_SHA256
LEGACY_PATCHED_UI_COMPAT_SHA256 = _stage.LEGACY_PATCHED_UI_SHA256
UPSTREAM_UI_COMPAT_SHA256 = {
    _stage.UPSTREAM_UI_SHA256: "e5-linux-e12e6b0",
}
UPSTREAM_BASELINE_SHA256 = dict(_stage.REQUIRED_UPSTREAM_SHA256)
IMPORT_PATCH = _stage.IMPORT_PATCH
FIELDS_PATCH = _stage.FIELDS_PATCH
ACTION_PATCH = _stage.ACTION_PATCH
REGISTER_PATCH = _stage.REGISTER_PATCH
LEGACY_IMPORT_PATCH = _stage.LEGACY_IMPORT_PATCH
LEGACY_FIELDS_PATCH = _stage.LEGACY_FIELDS_PATCH
LEGACY_STATUS_PATCH = _stage.LEGACY_STATUS_PATCH
LEGACY_ACTION_PATCH = _stage.LEGACY_ACTION_PATCH

patch_ui_compat = _stage.patch_ui_compat
_pinned_baseline = _stage._pinned_baseline
_write_outputs = _stage._write
stage = _stage.stage
check = _stage.check
main = _stage.main


if __name__ == "__main__":
    raise SystemExit(main())
