// NX302J_PANEL_PIN_V1
// Board adapter for the unmodified upstream sim-pin.uc interface and checks.
//
// t551m-atd owns the command channel through /run/t551m-at2/cmd.sock. A
// credential is sent only from this ucode process to that root-only socket in
// a bounded plain request. The old mu300cell daemon writes raw echoes to
// answer files and its client takes the command in argv, so that owner may
// serve status reads only. PIN/PUK writes are rejected explicitly there.

import * as fs from 'fs';
import * as socket from 'socket';
import { cursor } from 'uci';
import { handle } from './sim-pin.uc';

const T551M_SOCKET = '/run/t551m-at2/cmd.sock';
const T551M_DIRECTORY = '/run/t551m-at2';
const MU300_AT = '/opt/mu300/bin/mu300-at';
const MM_CONTROL = '/opt/nx-e5/nx-mm-control.py';
const QUERIES = [
    'AT+CPIN?',
    'AT+CLCK="SC",2',
    'AT+CPINR="SIM PIN"',
    'AT+CPINR="SIM PUK"'
];

function text(path) {
    let value=null;
    try { value=fs.readfile(path); } catch(e) { value=null; }
    return type(value)=='string'?value:'';
}

function stat(path) {
    try { return fs.stat(path); } catch(e) { return null; }
}

function basename(path) {
    let parts=split(path,'/');
    return length(parts)>0?parts[length(parts)-1]:'';
}

function isQuery(cmd) {
    if (type(cmd)!='string') return false;
    for (let i=0;i<length(QUERIES);i++)
        if (cmd==QUERIES[i]) return true;
    return false;
}

// Defense in depth: only the exact commands built by upstream sim-pin.uc.
function allowed(cmd) {
    if (isQuery(cmd)) return true;
    if (type(cmd)!='string') return false;
    if (match(cmd,/^AT\+CPIN="[0-9]{4,8}"$/)) return true;
    if (match(cmd,/^AT\+CPIN="[0-9]{8}","[0-9]{4,8}"$/)) return true;
    if (match(cmd,/^AT\+CLCK="SC",[01],"[0-9]{4,8}"$/)) return true;
    if (match(cmd,/^AT\+CPWD="SC","[0-9]{4,8}","[0-9]{4,8}"$/)) return true;
    return false;
}

function slotConfigured(slot) {
    if (slot=='0') return true;
    let configured=null;
    try { configured=cursor().get('unisoc_modem','main','sim_slots'); }
    catch(e) { configured=null; }
    return configured=='2' || configured==2;
}

function t551mActive() {
    let directory=stat(T551M_DIRECTORY);
    if (!directory || directory.type!='directory' || !directory.mode ||
        (directory.mode & 0077)) return false;
    let state=stat(T551M_SOCKET);
    if (!state || state.type!='socket' || !state.mode ||
        (state.mode & 0077)) return false;
    let lines=split(text('/proc/net/unix'),'\n');
    for (let i=0;i<length(lines);i++) {
        let columns=split(trim(lines[i]),/\s+/);
        if (length(columns)>0 && columns[length(columns)-1]==T551M_SOCKET)
            return true;
    }
    return false;
}

function processOwner(pid) {
    if (!match(pid,/^[1-9][0-9]*$/)) return false;
    if (!stat('/proc/'+pid)) return false;
    let argv=split(text('/proc/'+pid+'/cmdline'),'\x00');
    for (let i=0;i<length(argv);i++) {
        let name=basename(argv[i]);
        if (name=='mu300-atd' || name=='mu300-modemd') return true;
    }
    return false;
}

function legacyActive(slot) {
    let directory=slot=='1'?'/run/mu300-at4':'/run/mu300-at';
    let fifo=stat(directory+'/cmd');
    if (!fifo || fifo.type!='fifo') return false;
    let pid=trim(text(directory+'/owner/pid'));
    return processOwner(pid);
}

function modemmanagerActive() {
    if (!stat('/usr/sbin/ModemManager') || !stat('/usr/bin/mmcli')) return false;
    for (let entry in fs.lsdir('/proc') || []) {
        if (!match(entry,/^[1-9][0-9]*$/)) continue;
        let argv=split(text('/proc/'+entry+'/cmdline'),'\x00');
        for (let i=0;i<length(argv);i++)
            if (basename(argv[i])=='ModemManager') return true;
    }
    return false;
}

function selectRoute(slot) {
    let t551m=t551mActive();
    let legacy0=legacyActive('0');
    let legacy1=legacyActive('1');
    let modemmanager=modemmanagerActive();
    if ((t551m?1:0)+(legacy0||legacy1?1:0)+(modemmanager?1:0)>1)
        return {kind:'ambiguous',error:'多个 AT 所有者同时运行，拒绝 SIM PIN 操作'};
    if (t551m) return {kind:'t551m',error:''};
    if ((slot=='0' && legacy0) || (slot=='1' && legacy1))
        return {kind:'legacy',error:''};
    if (modemmanager) return {kind:'modemmanager',error:''};
    return {kind:'none',error:'当前没有可安全使用的 AT 所有者'};
}

function ownerStillValid(route,slot) {
    let t551m=t551mActive();
    if (route.kind=='t551m')
        return t551m && !legacyActive('0') && !legacyActive('1');
    if (route.kind=='legacy')
        return !t551m && legacyActive(slot);
    if (route.kind=='modemmanager')
        return !t551m && !legacyActive('0') && !legacyActive('1') &&
            modemmanagerActive();
    return false;
}

function monotonic() {
    let value=clock(true);
    return value[0]+value[1]/1000000000.0;
}

function atT551m(slot,cmd) {
    let command='AT+SPACTCARD='+slot+';'+substr(cmd,2);
    let request=sprintf('%J\n',{
        command:command,
        timeout:4,
        deadline:monotonic()+12,
        plain:true
    });
    let peer=null;
    try { peer=socket.connect({path:T551M_SOCKET},null,null,250); }
    catch(e) { peer=null; }
    if (!peer) return '';
    let failed=false;
    try {
        if (peer.send(request,socket.MSG_NOSIGNAL)!=length(request))
            failed=true;
    }
    catch(e) { failed=true; }
    if (failed) {
        try { peer.close(); } catch(e) {}
        return '';
    }
    let raw='', closed=false, until=monotonic()+17;
    while (!closed && monotonic()<until) {
        let events=null;
        try { events=socket.poll(100,peer); }
        catch(e) { break; }
        if (events==null || length(events)<1) continue;
        let mask=events[0][1];
        let chunk=null;
        try { chunk=peer.recv(16384,socket.MSG_DONTWAIT); }
        catch(e) { break; }
        if (chunk==null) {
            if (mask & (socket.POLLERR|socket.POLLHUP)) break;
            continue;
        }
        if (length(chunk)==0) {
            closed=true;
            break;
        }
        raw+=chunk;
        if (length(raw)>262144) break;
    }
    try { peer.close(); } catch(e) {}
    if (!closed || index(raw,'\n')!=1 || substr(raw,0,1)!='0')
        return '';
    return substr(raw,2);
}

function legacyClientSafe() {
    let state=stat(MU300_AT);
    if (!state || state.type!='file') return false;
    if (!state.mode || !(state.mode & 0111) || (state.mode & 0022)) return false;
    let source=text(MU300_AT);
    return index(source,'MU300_AT_DIR')>=0 &&
        index(source,'MU300_AT_DAEMON_ONLY')>=0 &&
        index(source,'MU300_AT_LOCK_WAIT')>=0;
}

function atLegacy(slot,cmd) {
    if (!isQuery(cmd) || !legacyClientSafe()) return '';
    let command='AT+SPACTCARD='+slot+';'+substr(cmd,2);
    let directory=slot=='1'?'/run/mu300-at4':'/run/mu300-at';
    let shell='MU300_SIM_SLOT='+slot+
        ' MU300_AT_DIR='+directory+
        ' MU300_AT_DAEMON_ONLY=1 MU300_AT_LOCK_WAIT=1 '+
        MU300_AT+' -t 4 '+"'"+command+"'"+' 2>/dev/null';
    let pipe=null;
    try { pipe=fs.popen(shell,'r'); } catch(e) { pipe=null; }
    if (!pipe) return '';
    let reply='';
    try { reply=pipe.read('all') || ''; } catch(e) { reply=''; }
    try { pipe.close(); } catch(e) {}
    return type(reply)=='string'?reply:'';
}

function unsupported(message) {
    return {ok:0,unsupported:1,error:message};
}

function atModemManager(method,args) {
    if (!ownerStillValid({kind:'modemmanager'},args.slot)) return '';
    let tick=clock(true);
    let path='/run/nx-sim-pin-control.'+tick[0]+'.'+tick[1];
    let file=fs.open(path,'w',0600);
    if (!file) return '';
    let request={action:method};
    for (let key in args) request[key]=args[key];
    file.write(sprintf('%J',request));
    file.close();
    let pipe=fs.popen(MM_CONTROL+' '+path,'r');
    if (!pipe) {
        try { fs.unlink(path); } catch(e) {}
        return '';
    }
    let raw=pipe.read('all') || '';
    pipe.close();
    let value=null;
    try { value=json(raw); } catch(e) { value=null; }
    try { fs.unlink(path); } catch(e) {}
    return type(value)=='object'?value:'';
}

export function run(method,args) {
    let slot=args.slot;
    if (!(slot in ['0','1']))
        return handle(method,args,function(cmd) { return ''; });

    let route=null, reason='';
    if (!slotConfigured(slot))
        reason='当前机型未配置该 SIM 卡槽';
    else {
        route=selectRoute(slot);
        if (route.kind=='ambiguous' || route.kind=='none')
            reason=route.error;
        else if (route.kind=='legacy' && method!='sim_pin_get')
            reason='旧 mu300cell AT 后端不能安全传递 PIN/PUK 写操作，已拒绝';
    }

    if (reason!='') {
        // Run the upstream validator without touching any owner. If validation
        // rejects the request first, preserve its exact error; otherwise say
        // explicitly that this route does not support the operation.
        let reached=false;
        let checked=handle(method,args,function(cmd) {
            reached=true;
            return '';
        });
        return reached?unsupported(reason):checked;
    }

    if (route.kind=='modemmanager')
        return atModemManager(method,args) ||
            {ok:0,error:'ModemManager SIM PIN 操作失败'};

    return handle(method,args,function(cmd) {
        if (!allowed(cmd)) return '';
        if (route.kind=='t551m') {
            if (!ownerStillValid(route,slot)) return '';
            return atT551m(slot,cmd);
        }
        if (route.kind=='legacy' && isQuery(cmd)) {
            if (!ownerStillValid(route,slot)) return '';
            return atLegacy(slot,cmd);
        }
        return '';
    });
};
