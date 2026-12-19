#!/usr/bin/ucode
// Standalone hostapd is managed by the same board handler as the screen.
import * as policy from './wifi-sleep.uc';
const wifi = loadfile('/opt/nx-e5/nx-hotspot.uc',{raw_mode:true})();
function dispatch() {
    if (ARGV[0] == 'set') {
        let minutes = policy.minutes(ARGV[1]);
        if (length(ARGV) != 2 || !length(ARGV[1] ?? '') || minutes == null)
            return {ok:false,error:'invalid_timeout'};
        let update = wifi('POST','/settings/wifi_sleep',{id:'minutes',value:minutes});
        if (!update?.ok) return {ok:false,error:'save_failed'};
    } else if (ARGV[0] != 'get' || length(ARGV) != 1) return {ok:false,error:'invalid_request'};
    let s = wifi('GET','/settings/wifi_sleep',{});
    if (!s?.available) return {ok:true,supported:false};
    return {ok:true,supported:true,minutes:s.minutes,sleeping:s.sleeping,state:s.state,
        clients:s.clients,remaining:s.remaining,error:s.error};
}
try { printf('%J\n',dispatch()); }
catch(e) { print('{"ok":false,"error":"service_unavailable"}\n'); }
