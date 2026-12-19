#!/bin/sh
# NX302J_HOTSPOT_COMPAT_V1 read-only Linux evidence probe.
# Run only from a real Linux session when its serial/network endpoint is known.
# It never writes files, calls services, requests the Wi-Fi passphrase, or reads
# /run/mu300-hostapd.conf or /etc/mu300/hotspot.conf.

set -u

section() {
    printf '\n=== %s ===\n' "$1"
}

redact_json() {
    /usr/bin/ucode -e '
import * as fs from "fs";
let raw = fs.stdin.read("all") || "";
let value;
try { value = json(raw); } catch (error) { print("{}\n"); exit(0); }
function redact(item) {
    if (type(item) == "array") return map(item, redact);
    if (type(item) != "object") return item;
    let out = {};
    for (let key in keys(item)) {
        if (match(key, /(pass|psk|secret|private|wifi[-_]?key|^key$)/i))
            out[key] = "<redacted>";
        else
            out[key] = redact(item[key]);
    }
    return out;
}
print(sprintf("%J\n", redact(value)));
' 2>/dev/null || printf '{}\n'
}

section profile
if [ -r /etc/e5/device-profile ]; then
    cat /etc/e5/device-profile
else
    printf '%s\n' 'missing /etc/e5/device-profile'
fi

section ubus-wireless-objects
ubus list 2>&1 | grep -E '^(hostapd\.|network\.wireless$)' || true

section hostapd-methods
ubus -v list hostapd.wlan0 2>&1 || true

section network-wireless-methods
ubus -v list network.wireless 2>&1 || true

section hostapd-status-redacted
ubus call hostapd.wlan0 get_status 2>&1 | redact_json

section network-wireless-status-redacted
ubus call network.wireless status 2>&1 | redact_json

section hotspot-owner-and-files
pidof hostapd 2>/dev/null || true
ls -ld /etc/init.d/nx302j-wlan0 /run/mu300-hostapd.conf /etc/mu300/hotspot.conf 2>&1 || true
if command -v iw >/dev/null 2>&1; then
    iw dev wlan0 info 2>&1 || true
fi

section bridge
ls -l /sys/class/net/br-lan/brif/wlan0 2>&1 || true

section done
