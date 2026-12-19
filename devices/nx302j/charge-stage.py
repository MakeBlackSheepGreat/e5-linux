"""Wire both rpcd entry points to the single NX charge policy."""
import json
import runpy
from pathlib import Path

HERE = Path(__file__).resolve().parent


def files(policy):
    if b"action == 'configure'" not in policy:
        raise ValueError('Requires atomic threshold configuration')
    view = runpy.run_path(str(HERE / 'charge-view.py'))
    acl = {'luci-app-nx-charge': {
        'description': 'NX302J battery controls',
        'read': {'ubus': {'e5-charge': ['get']}},
        'write': {'ubus': {'e5-charge': ['configure', 'full_once'],
                           'mu300-charge': ['pause', 'resume']}}}}
    items = {view['VIEW']: (view['render'](), 0o644),
             'opt/nx-e5/nx-charge.uc': (policy, 0o644),
             'usr/share/rpcd/acl.d/luci-app-nx-charge.json': (json.dumps(acl).encode(), 0o644)}
    methods = {'get': {}, 'configure': dict.fromkeys(('enabled', 'start', 'stop', 'power_on'), ''),
               'full_once': {}}
    for name in ('e5-charge', 'mu300-charge'):
        if name == 'mu300-charge':
            methods.update(pause={}, resume={})
        script = (HERE / 'charge-dispatch.uc').read_text(encoding='utf8')
        script = script.replace('/* METHODS */{}', json.dumps(methods))
        items['usr/libexec/rpcd/' + name] = (script.encode(), 0o755)
    return items
