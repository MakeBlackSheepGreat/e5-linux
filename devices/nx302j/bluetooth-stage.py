"""Build an offline NX302J Marlin3Lite firmware pair using the upstream packer."""
from pathlib import Path
import os
import runpy
import tempfile

HERE = Path(__file__).resolve().parent
BT = runpy.run_path(str(HERE.parents[1] / 'tools/sprd-bt-config.py'))
ADDRESS = runpy.run_path(str(HERE.parent / 'm8' / 'bluetooth-address.py'))


def payloads(pskey, rf, btmac):
    # Both variants on the handset have this layout. Never guess the variant.
    suffix = Path(pskey).name.removeprefix('bt_configure_pskey')
    if (not Path(pskey).name.startswith('bt_configure_pskey') or suffix not in ('.ini', '_aa.ini')
            or Path(rf).name != 'bt_configure_rf' + suffix):
        raise ValueError('Select a matching NX302J PSKEY and RF variant')
    addr = ADDRESS['parse_address'](Path(btmac).read_text('ascii').strip())[::-1]
    pair = {}
    for source, name, length, count in [(pskey, 'pskey', 160, 44), (rf, 'rf', 252, 20)]:
        try:
            fields = BT['parse'](source)
        except (ValueError, SystemExit):
            raise ValueError('Malformed NX302J ' + name) from None
        offset, addresses = 0, []
        for key, width, values in fields:
            if key == 'device_addr':
                addresses.append((offset, width, len(values)))
            if width not in (1, 2, 4) or not values or any(
                    not -(1 << (8 * width - 1)) <= n < (1 << (8 * width)) for n in values):
                raise ValueError('Invalid NX302J field in ' + name)
            offset += width * len(values)
        if len(fields) != count or offset != length or addresses != ([(20, 1, 6)] if name == 'pskey' else []):
            raise ValueError('Unexpected NX302J layout in ' + name)
        pair['marlin3lite_' + name + '.bin'] = BT['pack'](fields, BT[name.upper() + '_LEN'], addr)
    return pair


def stage_bt(root, pskey, rf, btmac):
    root = Path(root).resolve()
    if root == Path(root.anchor) or (root/'etc/e5/device-profile').read_text().strip() != 'nx302j':
        raise ValueError('Expected offline NX302J root')
    pair = payloads(pskey, rf, btmac)
    dest = (root/'lib/firmware/sprd').resolve()
    if not dest.is_relative_to(root):
        raise ValueError('Firmware directory escapes root')
    dest.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=dest) as folder:
        for name, data in pair.items():
            path = Path(folder)/name
            path.write_bytes(data)
            path.chmod(0o600)
        for name in pair:
            src = Path(folder)/name; dst = dest/name
            try:
                src.replace(dst)
            except OSError:
                if os.name != 'nt':
                    raise
                dst.write_bytes(src.read_bytes())
    ADDRESS['prepare'](root)

