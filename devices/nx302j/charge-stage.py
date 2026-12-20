"""Compatibility entry point for the native NX302J e5-charge staging files."""
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent


def files(policy):
    component = runpy.run_path(str(HERE / "charge-rpc" / "stage.py"))
    return component["files"](policy)
