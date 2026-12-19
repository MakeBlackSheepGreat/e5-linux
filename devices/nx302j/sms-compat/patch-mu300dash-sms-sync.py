#!/usr/bin/env python3
"""Route mu300dash.sms_sync to the ModemManager SMS importer on NX302J."""

from __future__ import annotations

import argparse
from pathlib import Path


OLD = """m_sms_sync() {
    setsid "$SMS" sync >/dev/null 2>&1 &
    printf '{"ok":1,"started":1}\\n'
}
"""

NEW = """m_sms_sync() {
    if [ -x /opt/nx-e5/nx-sms-sync.py ]; then
        setsid /usr/bin/python3 /opt/nx-e5/nx-sms-sync.py --once >/tmp/nx-sms-sync.manual.log 2>&1 &
        printf '{"ok":1,"started":1,"backend":"modemmanager"}\\n'
        return 0
    fi
    setsid "$SMS" sync >/dev/null 2>&1 &
    printf '{"ok":1,"started":1}\\n'
}
"""

MARKER = "# NX302J_MM_SMS_SYNC_V1"


def patch(text: str) -> str:
    if MARKER in text:
        return text
    if text.count(OLD) != 1:
        raise ValueError("unrecognized mu300dash sms_sync layout")
    return text.replace(OLD, MARKER + "\n" + NEW, 1)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("source")
    parser.add_argument("-o", "--output")
    args = parser.parse_args()
    source = Path(args.source)
    target = Path(args.output) if args.output else source
    data = source.read_text(encoding="utf-8")
    patched = patch(data)
    if target != source:
        target.write_text(patched, encoding="utf-8")
    elif patched != data:
        source.write_text(patched, encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
