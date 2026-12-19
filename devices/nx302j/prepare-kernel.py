#!/usr/bin/env python3
"""Prepare the NX302J linux-lts-e5 tree with the pinned touchscreen driver."""
from pathlib import Path
import runpy


def apply(kernel, vendor=None):
    prepare = runpy.run_path(str(Path(__file__).with_name('prepare-lts.py')))['prepare']
    prepare(kernel, vendor)


if __name__ == '__main__':
    import argparse
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('kernel', type=Path)
    parser.add_argument('--vendor-kernel', type=Path, required=True)
    args = parser.parse_args()
    apply(args.kernel, args.vendor_kernel)
