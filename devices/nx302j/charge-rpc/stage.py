"""Integrable NX302J charge RPC compatibility overlay.

The public ``files(policy)`` entry point returns the same five target paths and
modes as ``devices/nx302j/charge-stage.py``. Existing RPC object names, policy
path, Web card and user controls stay unchanged.
"""
import json
import re
import runpy
from pathlib import Path

HERE = Path(__file__).resolve().parent
BASE_STAGE = HERE.parent / 'charge-stage.py'
DISPATCH_TEMPLATE = HERE / 'charge-dispatch.uc'

ACL_PATH = 'usr/share/rpcd/acl.d/luci-app-nx-charge.json'
POLICY_PATH = 'opt/nx-e5/nx-charge.uc'

OLD_AVAILABILITY = """    if (c.start >= c.stop) die('charge_threshold_order');
    if (!available()) die('charge_unavailable');
"""
NEW_AVAILABILITY = """    if (c.start >= c.stop) die('charge_threshold_order');
    if (action != 'get' && !available()) die('charge_unavailable');
"""

OLD_CONFIGURE = """    if (action == 'configure') {
        // Validate both bounds before committing either. The caller holds
        // the same lock as the screen and the periodic charge worker.
        if (length(ARGV) < 4 || length(ARGV) > 5) die('charge_invalid');
        let values = { enabled: integer(ARGV[1],0,1), start: integer(ARGV[2],20,95),
            stop: integer(ARGV[3],50,100) };
        if (values.start >= values.stop) die('charge_threshold_order');
        if (length(ARGV) == 5 && integer(ARGV[4],0,1) != c.power_on)
            die('charge_unavailable');
        if (!values.enabled) values.full_once=0;
        if (c.start != values.start || c.stop != values.stop || c.enabled != values.enabled ||
            (!values.enabled && c.full_once)) {
            store(values);
            let check=uci.cursor(getenv('MU300_CHARGE_CONFIG') || '/etc/config');
            for (let k, v in values) {
                if (check.get(PKG,'main',k) !== ''+v) die('charge_readback_failed');
                c[k]=v;
            }
        }
        action='apply';
    }
"""
NEW_CONFIGURE = """    if (action == 'configure') {
        // Validate both bounds before committing either. The caller holds
        // the same lock as the screen and the periodic charge worker.
        if (length(ARGV) < 4 || length(ARGV) > 5) die('charge_invalid');
        let values = { enabled: integer(ARGV[1],0,1), start: integer(ARGV[2],20,95),
            stop: integer(ARGV[3],50,100) };
        if (values.start >= values.stop) die('charge_threshold_order');
        let power_on = null;
        if (length(ARGV) == 5) {
            power_on = integer(ARGV[4],0,1);
            if (power_on != c.power_on && !fs.access('/etc/rc.d/S08nx-charge-mode','x'))
                die('charge_unavailable');
        }
        // Old Web clients resend the current value. Only an explicit change
        // claims the NX boot gate, matching set power_on.
        let write_power_on = power_on != null && power_on != c.power_on;
        if (write_power_on) {
            values.power_on = power_on;
            values.nx_gate = 1;
        }
        if (!values.enabled) values.full_once=0;
        if (c.start != values.start || c.stop != values.stop || c.enabled != values.enabled ||
            (!values.enabled && c.full_once) || write_power_on) {
            store(values);
            let check=uci.cursor(getenv('MU300_CHARGE_CONFIG') || '/etc/config');
            for (let k, v in values) {
                if (check.get(PKG,'main',k) !== ''+v) die('charge_readback_failed');
                c[k]=v;
            }
        }
        action='apply';
    }
"""


def replace_once(text, old, new, label):
    count = text.count(old)
    if count != 1:
        raise ValueError(f'Expected one {label} block, found {count}')
    return text.replace(old, new, 1)


def render_policy(policy):
    text = policy.decode('utf8')
    text = replace_once(text, OLD_AVAILABILITY, NEW_AVAILABILITY, 'availability')
    text = replace_once(text, OLD_CONFIGURE, NEW_CONFIGURE, 'configure')
    return text.encode('utf8')


def acl():
    return {'luci-app-nx-charge': {
        'description': 'NX302J battery controls',
        'read': {'ubus': {
            'e5-charge': ['get'],
            'mu300-charge': ['get'],
        }},
        'write': {'ubus': {
            'e5-charge': ['configure', 'full_once'],
            'mu300-charge': ['configure', 'full_once', 'pause', 'resume'],
        }},
    }}


def _methods_json(script):
    match = re.search(r'^const methods = (.+);$', script, re.MULTILINE)
    if not match:
        raise ValueError('Base rpcd helper does not declare const methods')
    value = match.group(1)
    if not isinstance(json.loads(value), dict):
        raise ValueError('Base rpcd methods must be a JSON object')
    return value


def _render_dispatch(methods):
    template = DISPATCH_TEMPLATE.read_text(encoding='utf8')
    marker = '/* METHODS */{}'
    if template.count(marker) != 1:
        raise ValueError('Dispatch template must contain one methods marker')
    return template.replace(marker, methods, 1).encode('utf8')


def files(policy):
    """Return target path -> (bytes, mode) for the five existing charge files."""
    base = runpy.run_path(str(BASE_STAGE))['files'](policy)
    items = dict(base)
    items[POLICY_PATH] = (render_policy(items[POLICY_PATH][0]), 0o644)
    items[ACL_PATH] = (json.dumps(acl()).encode('utf8'), 0o644)
    for name in ('e5-charge', 'mu300-charge'):
        target = 'usr/libexec/rpcd/' + name
        methods = _methods_json(base[target][0].decode('utf8'))
        items[target] = (_render_dispatch(methods), 0o755)
    return items
