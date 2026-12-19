#!/bin/sh
# NX302J_WIRELESS_UCI_ALIGN_PROBE_V1
# Read-only evidence probe for NX302J UCI wireless compatibility alignment.
#
# Default operation samples the live root. Offline tests may set
# NX_WLAN_UCI_ALIGN_ROOT to an explicitly prepared fixture root.
#
# This script never writes files, changes permissions, starts/stops services,
# changes bridge membership, invokes uci mutations, calls wifi reload/config,
# calls network.wireless retry, signals processes, or loads/unloads modules.
# Wi-Fi keys are never printed. Only a fixed hostapd whitelist is emitted.

set -u

R=${NX_WLAN_UCI_ALIGN_ROOT:-}
if [ -n "$R" ]; then
    case "$R" in
        */) R=${R%/} ;;
    esac
    if [ ! -d "$R" ]; then
        printf '%s\n' 'schema=nx302j-wireless-uci-align-probe/v1'
        printf '%s\n' 'probe_error=root_not_directory'
        exit 2
    fi
fi

UBUS_BIN=${NX_WLAN_UCI_UBUS-ubus}
UCI_BIN=${NX_WLAN_UCI_UCI-uci}
IW_BIN=${NX_WLAN_UCI_IW-iw}
IP_BIN=${NX_WLAN_UCI_IP-ip}
BRCTL_BIN=${NX_WLAN_UCI_BRCTL-brctl}
UCODE_BIN=${NX_WLAN_UCI_UCODE-/usr/bin/ucode}
SHA256SUM_BIN=${NX_WLAN_UCI_SHA256SUM-sha256sum}
PIDOF_BIN=${NX_WLAN_UCI_PIDOF-pidof}
LOGREAD_BIN=${NX_WLAN_UCI_LOGREAD-logread}
TIMEOUT_BIN=${NX_WLAN_UCI_TIMEOUT-timeout}

can_run() {
    command -v "$1" >/dev/null 2>&1
}

is_regular_abs() {
    [ -f "$R$1" ] && [ ! -L "$R$1" ]
}

read_regular_abs() {
    if is_regular_abs "$1"; then
        cat "$R$1" 2>/dev/null || :
    fi
}

read_sys_abs() {
    if [ -r "$R$1" ]; then
        cat "$R$1" 2>/dev/null || :
    fi
}

trim_value() {
    tr -d '\r\n' 2>/dev/null || :
}

sha_abs() {
    if is_regular_abs "$1" && can_run "$SHA256SUM_BIN"; then
        "$SHA256SUM_BIN" "$R$1" 2>/dev/null | awk '{print $1}'
    fi
}

run_uci() {
    can_run "$UCI_BIN" || return 127
    "$UCI_BIN" "$@"
}

run_iw() {
    can_run "$IW_BIN" || return 127
    "$IW_BIN" "$@"
}

run_ubus() {
    can_run "$UBUS_BIN" || return 127
    if [ -n "$TIMEOUT_BIN" ] && can_run "$TIMEOUT_BIN"; then
        "$TIMEOUT_BIN" 3 "$UBUS_BIN" "$@" 2>/dev/null
    else
        "$UBUS_BIN" "$@" 2>/dev/null
    fi
}

redact_uci() {
    sed -E \
        -e "s/(\.(key|auth_secret|private_key|passphrase|password))='[^']*'/\1='<redacted>'/g" \
        -e "s/(\.(key|auth_secret|private_key|passphrase|password))=\"[^\"]*\"/\1=\"<redacted>\"/g" \
        -e "s/(\.(psk|sae|sae_password))='[^']*'/\1='<redacted>'/g" \
        -e "s/(\.(psk|sae|sae_password))=\"[^\"]*\"/\1=\"<redacted>\"/g" \
        2>/dev/null || :
}

redact_json() {
    if can_run "$UCODE_BIN"; then
        "$UCODE_BIN" -e '
import * as fs from "fs";
let raw = fs.stdin.read("all") || "";
let value;
try { value = json(raw); } catch (error) {
    print("{\"_invalid_json\":true}\n");
    exit(0);
}
function redact(item) {
    if (type(item) == "array") return map(item, redact);
    if (type(item) != "object") return item;
    let out = {};
    for (let key in keys(item)) {
        if (match(key, /(pass|psk|secret|private|wifi[-_]?key|^key$|bssid|^mac$|macaddr)/i))
            out[key] = "<redacted>";
        else
            out[key] = redact(item[key]);
    }
    return out;
}
print(sprintf("%J\n", redact(value)));
' 2>/dev/null || printf '%s\n' '{"_redaction_failed":true}'
    else
        printf '%s\n' '{"_redaction_unavailable":true}'
    fi
}

profile_value=$(read_regular_abs /etc/e5/device-profile | tr -d '\r\n')
kernel_value=$(read_sys_abs /proc/sys/kernel/osrelease | trim_value)
boot_id_value=$(read_sys_abs /proc/sys/kernel/random/boot_id | trim_value)
uptime_value=$(read_sys_abs /proc/uptime | awk '{print $1}' 2>/dev/null || :)
captured_at=$(date -u '+%Y-%m-%dT%H:%M:%SZ' 2>/dev/null || :)

wifi_config_present=0
wifi_config_size=0
wifi_config_section_count=0
wifi_config_sha256=
if is_regular_abs /etc/config/wireless; then
    wifi_config_present=1
    wifi_config_size=$(wc -c < "$R/etc/config/wireless" 2>/dev/null | tr -d ' ')
    wifi_config_section_count=$(grep -c '^[[:space:]]*config[[:space:]]' "$R/etc/config/wireless" 2>/dev/null || :)
    wifi_config_section_count=${wifi_config_section_count:-0}
    wifi_config_sha256=$(sha_abs /etc/config/wireless)
fi

hotplug_guard_sha256=$(sha_abs /etc/hotplug.d/ieee80211/10-wifi-detect)
standalone_copy_sha256=$(sha_abs /etc/nx-ap-session3/standalone)
legacy_wireless_sha256=$(sha_abs /etc/nx-ap-session3/wireless)
legacy_hotplug_sha256=$(sha_abs /etc/nx-ap-session3/10-wifi-detect)
owner_module_sha256=$(sha_abs /opt/nx-e5/nx-hotspot.uc)
runtime_hostapd_sha256=$(sha_abs /run/mu300-hostapd.conf)
persistent_hotspot_sha256=$(sha_abs /etc/mu300/hotspot.conf)

owner_service_present=0
if is_regular_abs /etc/init.d/nx302j-wlan0 && [ -x "$R/etc/init.d/nx302j-wlan0" ]; then
    owner_service_present=1
fi
owner_supervisor_present=0
if is_regular_abs /usr/sbin/nx302j-ap && [ -x "$R/usr/sbin/nx302j-ap" ]; then
    owner_supervisor_present=1
fi

board_wlan_claim=0
if is_regular_abs /etc/board.json && grep -q '"wlan"' "$R/etc/board.json" 2>/dev/null; then
    board_wlan_claim=1
fi

firstboot_script_present=0
firstboot_stamp_present=0
firstboot_hotplug_present=0
[ -e "$R/etc/uci-defaults/91-e5-wireless" ] && firstboot_script_present=1
[ -e "$R/etc/e5/configured.wireless" ] && firstboot_stamp_present=1
[ -e "$R/etc/hotplug.d/ieee80211/20-e5-first-wireless" ] && firstboot_hotplug_present=1
firstboot_hazard=0
if [ "$firstboot_script_present" -eq 1 ] && [ "$firstboot_stamp_present" -eq 0 ]; then
    firstboot_hazard=1
fi
if [ "$firstboot_script_present" -eq 1 ] && [ "$firstboot_hotplug_present" -eq 1 ]; then
    firstboot_hazard=1
fi

nm_hotspot_present=0
if [ -e "$R/etc/NetworkManager/system-connections/Hotspot.nmconnection" ] ||
   [ -L "$R/etc/NetworkManager/system-connections/Hotspot.nmconnection" ]; then
    nm_hotspot_present=1
fi
nmcli_present=0
if [ -e "$R/usr/bin/nmcli" ] || [ -L "$R/usr/bin/nmcli" ]; then
    nmcli_present=1
fi

ubus_available=0
ubus_objects=
if can_run "$UBUS_BIN"; then
    if ubus_objects=$(run_ubus list 2>/dev/null); then
        ubus_available=1
    fi
fi

hostapd_object_present=0
network_wireless_object_present=0
nxhotspot_object_present=0
if [ "$ubus_available" -eq 1 ]; then
    printf '%s\n' "$ubus_objects" | grep -qx 'hostapd.wlan0' && hostapd_object_present=1
    printf '%s\n' "$ubus_objects" | grep -qx 'network.wireless' && network_wireless_object_present=1
    printf '%s\n' "$ubus_objects" | grep -qx 'nxhotspot' && nxhotspot_object_present=1
fi
hostapd_objects=$(printf '%s\n' "$ubus_objects" | grep '^hostapd\.' | sort 2>/dev/null | tr '\n' ' ' || :)

hostapd_process_count=0
hostapd_managed_process_count=0
for proc_dir in "$R"/proc/[0-9]*; do
    [ -d "$proc_dir" ] || continue
    [ -r "$proc_dir/cmdline" ] || continue
    comm_value=$(cat "$proc_dir/comm" 2>/dev/null | tr -d '\r\n' || :)
    [ "$comm_value" = "hostapd" ] || continue
    argv0=$(tr '\000' '\n' < "$proc_dir/cmdline" 2>/dev/null | sed -n '1p')
    argv1=$(tr '\000' '\n' < "$proc_dir/cmdline" 2>/dev/null | sed -n '2p')
    if [ "${argv0##*/}" = "hostapd" ]; then
        hostapd_process_count=$((hostapd_process_count + 1))
        if [ "$argv1" = "/run/mu300-hostapd.conf" ]; then
            hostapd_managed_process_count=$((hostapd_managed_process_count + 1))
        fi
    fi
done

dnsmasq_process_count=0
if can_run "$PIDOF_BIN"; then
    dnsmasq_pids=$("$PIDOF_BIN" dnsmasq 2>/dev/null || :)
    for pid_value in $dnsmasq_pids; do
        dnsmasq_process_count=$((dnsmasq_process_count + 1))
    done
fi

dhcp_lease_file_present=0
dhcp_lease_count=0
if is_regular_abs /tmp/dhcp.leases; then
    dhcp_lease_file_present=1
    dhcp_lease_count=$(wc -l < "$R/tmp/dhcp.leases" 2>/dev/null | tr -d ' ')
    dhcp_lease_count=${dhcp_lease_count:-0}
fi

phy0_present=0
if [ -e "$R/sys/class/ieee80211/phy0" ] || [ -L "$R/sys/class/ieee80211/phy0" ]; then
    phy0_present=1
fi
phy0_link=$(readlink "$R/sys/class/ieee80211/phy0" 2>/dev/null || :)
phy0_path=$(printf '%s' "$phy0_link" | sed -n 's#.*/devices/##; s#/ieee80211/phy0$##p' 2>/dev/null || :)
sysfs_wlan_driver=
if [ -L "$R/sys/class/ieee80211/phy0/device/driver" ]; then
    sysfs_wlan_driver=$(readlink "$R/sys/class/ieee80211/phy0/device/driver" 2>/dev/null | sed -n 's#.*/##p' || :)
fi

wlan0_present=0
if [ -e "$R/sys/class/net/wlan0" ] || [ -L "$R/sys/class/net/wlan0" ]; then
    wlan0_present=1
fi
wlan0_operstate=$(read_sys_abs /sys/class/net/wlan0/operstate | trim_value)
wlan0_master=
if can_run "$IP_BIN"; then
    wlan0_link_line=$("$IP_BIN" -o link show wlan0 2>/dev/null | sed -n '1p' || :)
    wlan0_master=$(printf '%s' "$wlan0_link_line" | sed -n 's/.* master \([^ ]*\).*/\1/p' 2>/dev/null || :)
fi
bridge_member=0
if [ -e "$R/sys/class/net/br-lan/brif/wlan0" ] || [ -L "$R/sys/class/net/br-lan/brif/wlan0" ]; then
    bridge_member=1
fi
brlan_members=
for member in "$R"/sys/class/net/br-lan/brif/*; do
    [ -e "$member" ] || [ -L "$member" ] || continue
    member_name=${member##*/}
    if [ -z "$brlan_members" ]; then
        brlan_members=$member_name
    else
        brlan_members="$brlan_members $member_name"
    fi
done

iw_reg_country=
iw_info_sanitized=
if can_run "$IW_BIN"; then
    iw_reg_country=$(run_iw reg get 2>/dev/null | sed -n 's/^country \([A-Z][A-Z]\):.*/\1/p' | sed -n '1p' || :)
    iw_info_sanitized=$(run_iw dev wlan0 info 2>/dev/null | grep -v '^[[:space:]]*addr ' || :)
fi

hostapd_config_whitelist=
if is_regular_abs /run/mu300-hostapd.conf; then
    hostapd_config_whitelist=$(tr -d '\r' < "$R/run/mu300-hostapd.conf" 2>/dev/null | awk -F= '
        $1 ~ /^(interface|driver|ssid|country_code|bridge|hw_mode|channel|ieee80211d)$/ ||
        $1 ~ /^(ht_capab|ieee80211n|ieee80211ac|vht_oper_chwidth)$/ ||
        $1 ~ /^(vht_oper_centr_freq_seg0_idx|wmm_enabled|auth_algs|wpa)$/ ||
        $1 ~ /^(wpa_key_mgmt|wpa_pairwise|rsn_pairwise|ignore_broadcast_ssid|beacon_int)$/ {
            print
        }' 2>/dev/null || :)
fi

brctl_view=
if can_run "$BRCTL_BIN"; then
    brctl_view=$("$BRCTL_BIN" show br-lan 2>/dev/null | sed -E 's/^br-lan[[:space:]]+[^[:space:]]+/br-lan <bridge-id>/' || :)
fi

uci_available=0
uci_wireless_text=
uci_wireless_changes=
network_subset=
dhcp_subset=
if run_uci -q show wireless >/dev/null 2>&1; then
    uci_available=1
    uci_wireless_text=$(run_uci -q show wireless 2>/dev/null | redact_uci)
    uci_wireless_changes=$(run_uci -q changes wireless 2>/dev/null | redact_uci)
    network_subset=$(run_uci -q show network 2>/dev/null |
        grep -E '^network\.lan(\.(device|proto|ipaddr|netmask))?=|^network\.@device\[[0-9]+\](\.(name|type|bridge_empty|ports|macaddr))?=' || :)
    dhcp_subset=$(run_uci -q show dhcp 2>/dev/null |
        grep -E '^dhcp\.lan(\.(interface|start|limit|leasetime|dhcpv4|dhcpv6|ra|ndp))?=|^dhcp\.@dnsmasq\[[0-9]+\]\.(leasefile|domain|authoritative|logdhcp)=' || :)
fi

network_wireless_json='{"_unavailable":true}'
if [ "$network_wireless_object_present" -eq 1 ]; then
    network_wireless_raw=$(run_ubus call network.wireless status '{}' 2>/dev/null || :)
    if [ -n "$network_wireless_raw" ]; then
        network_wireless_json=$(printf '%s' "$network_wireless_raw" | redact_json)
    fi
fi

hostapd_status_json='{"_unavailable":true}'
if [ "$hostapd_object_present" -eq 1 ]; then
    hostapd_raw=$(run_ubus call hostapd.wlan0 get_status '{}' 2>/dev/null || :)
    if [ -n "$hostapd_raw" ]; then
        hostapd_status_json=$(printf '%s' "$hostapd_raw" | redact_json)
    fi
fi

netifd_teardown_log_count=0
if can_run "$LOGREAD_BIN"; then
    netifd_teardown_log_count=$("$LOGREAD_BIN" 2>/dev/null |
        grep -c 'netifd: radio0: wifi-scripts:' 2>/dev/null || :)
    netifd_teardown_log_count=${netifd_teardown_log_count:-0}
fi

if [ -z "$R" ]; then
    probe_root=live
else
    probe_root=offline-override
fi

printf '%s\n' 'schema=nx302j-wireless-uci-align-probe/v1'
printf 'captured_at_utc=%s\n' "$captured_at"
printf 'probe_root=%s\n' "$probe_root"
printf 'profile=%s\n' "$profile_value"
printf 'kernel=%s\n' "$kernel_value"
printf 'boot_id=%s\n' "$boot_id_value"
printf 'uptime_seconds=%s\n' "$uptime_value"
printf 'uci_available=%s\n' "$uci_available"
printf 'ubus_available=%s\n' "$ubus_available"
printf 'hostapd_object_present=%s\n' "$hostapd_object_present"
printf 'network_wireless_object_present=%s\n' "$network_wireless_object_present"
printf 'nxhotspot_object_present=%s\n' "$nxhotspot_object_present"
printf 'hostapd_objects=%s\n' "$hostapd_objects"
printf 'wifi_config_present=%s\n' "$wifi_config_present"
printf 'wifi_config_size=%s\n' "$wifi_config_size"
printf 'wifi_config_section_count=%s\n' "$wifi_config_section_count"
printf 'wifi_config_sha256=%s\n' "$wifi_config_sha256"
printf 'hotplug_guard_sha256=%s\n' "$hotplug_guard_sha256"
printf 'standalone_copy_sha256=%s\n' "$standalone_copy_sha256"
printf 'legacy_wireless_sha256=%s\n' "$legacy_wireless_sha256"
printf 'legacy_hotplug_sha256=%s\n' "$legacy_hotplug_sha256"
printf 'owner_module_sha256=%s\n' "$owner_module_sha256"
printf 'runtime_hostapd_sha256=%s\n' "$runtime_hostapd_sha256"
printf 'persistent_hotspot_sha256=%s\n' "$persistent_hotspot_sha256"
printf 'owner_service_present=%s\n' "$owner_service_present"
printf 'owner_supervisor_present=%s\n' "$owner_supervisor_present"
printf 'board_wlan_claim=%s\n' "$board_wlan_claim"
printf 'firstboot_script_present=%s\n' "$firstboot_script_present"
printf 'firstboot_stamp_present=%s\n' "$firstboot_stamp_present"
printf 'firstboot_hotplug_present=%s\n' "$firstboot_hotplug_present"
printf 'firstboot_hazard=%s\n' "$firstboot_hazard"
printf 'network_manager_hotspot_present=%s\n' "$nm_hotspot_present"
printf 'nmcli_present=%s\n' "$nmcli_present"
printf 'hostapd_process_count=%s\n' "$hostapd_process_count"
printf 'hostapd_managed_process_count=%s\n' "$hostapd_managed_process_count"
printf 'dnsmasq_process_count=%s\n' "$dnsmasq_process_count"
printf 'dhcp_lease_file_present=%s\n' "$dhcp_lease_file_present"
printf 'dhcp_lease_count=%s\n' "$dhcp_lease_count"
printf 'phy0_present=%s\n' "$phy0_present"
printf 'phy0_path=%s\n' "$phy0_path"
printf 'sysfs_wlan_driver=%s\n' "$sysfs_wlan_driver"
printf 'wlan0_present=%s\n' "$wlan0_present"
printf 'wlan0_operstate=%s\n' "$wlan0_operstate"
printf 'wlan0_master=%s\n' "$wlan0_master"
printf 'bridge_member=%s\n' "$bridge_member"
printf 'brlan_members=%s\n' "$brlan_members"
printf 'iw_reg_country=%s\n' "$iw_reg_country"
printf 'netifd_teardown_log_count=%s\n' "$netifd_teardown_log_count"

printf '%s\n' '=== UCI_WIRELESS ==='
printf '%s\n' "$uci_wireless_text"
printf '%s\n' '=== UCI_WIRELESS_CHANGES ==='
printf '%s\n' "$uci_wireless_changes"
printf '%s\n' '=== UBUS_NETWORK_WIRELESS_STATUS ==='
printf '%s\n' "$network_wireless_json"
printf '%s\n' '=== UBUS_HOSTAPD_WLAN0_STATUS ==='
printf '%s\n' "$hostapd_status_json"
printf '%s\n' '=== IW_DEV_WLAN0_INFO ==='
printf '%s\n' "$iw_info_sanitized"
printf '%s\n' '=== UCI_NETWORK_SUBSET ==='
printf '%s\n' "$network_subset"
printf '%s\n' '=== UCI_DHCP_SUBSET ==='
printf '%s\n' "$dhcp_subset"
printf '%s\n' '=== HOSTAPD_CONFIG_WHITELIST ==='
printf '%s\n' "$hostapd_config_whitelist"
printf '%s\n' '=== BRCTL_SHOW_BR_LAN ==='
printf '%s\n' "$brctl_view"
printf '%s\n' '=== END ==='
