"""Archived UFS-only helper for the original 7.2.8 source tree."""
from pathlib import Path
import runpy

HERE = Path(__file__).resolve().parent


def apply(kernel):
    kernel = Path(kernel)
    runpy.run_path(str(HERE.parent / 'common/ufs.py'))['apply'](kernel)


if __name__ == '__main__':
    import sys
    apply(sys.argv[1])
