#!/usr/bin/ucode
'use strict';
const fs = require('fs');
const methods = /* METHODS */{};
function reply(value) { print(sprintf('%J\n', value)); }
function dispatch() {
    let action = ARGV[1];
    if (ARGV[0] == 'list') return methods;
    if (ARGV[0] != 'call' || !exists(methods, action)) die('invalid');
    let data = json(fs.stdin.read('all') || '{}');
    if (type(data) != 'object') die('invalid');
    for (let key in keys(data)) if (!exists(methods[action], key)) die('invalid');
    let cmd = ({get:'get',pause:'set paused 1',resume:'set paused 0',full_once:'set full_once 1'})[action];
    if (action == 'configure') {
        cmd = 'configure';
        for (let key in ['enabled','start','stop','power_on']) {
            let v = data[key];
            if (key == 'power_on' && (v === null || v === '')) continue;
            if (!(type(v) in ['int','string']) || match(''+v, /^[0-9]{1,3}$/)?.[0] !== ''+v) die('invalid');
            cmd += ' '+int(v);
        }
    }
    let p = fs.popen('/usr/bin/flock -n /run/mu300-charge.lock /usr/bin/ucode /opt/nx-e5/nx-charge.uc '+cmd, 'r');
    if (!p) return {ok:false,error:'charge_unavailable'};
    let output = p.read('all'); p.close();
    if (!output) return {ok:false,error:'charge_busy'};
    return json(output);
}
try { reply(dispatch()); } catch (e) { reply({ok:false,error:'charge_invalid'}); }
