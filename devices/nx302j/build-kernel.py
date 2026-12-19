#!/usr/bin/env python3
"""Reuse the 41S complete Image/module builder, with this board's preparation.

The 41S builder is the only path in this repository that produces a matching
Image + modules + Image.lk from one source tree; principle 4 (do not replace
an existing verification path with a home-grown one) is why this delegates
instead of re-implementing the build.
"""
from pathlib import Path
import runpy

if __name__ == '__main__':
    here = Path(__file__).resolve().parent
    runpy.run_path(str(here.parent / 'yuanhang41s/build-kernel.py'))['main'](
        profile='nx302j', here=here)
