#!/bin/sh
# NX302J_WIFI_ALIGN_PROBE_V1
# Read-only capability probe for the NX302J Wi-Fi ownership slice.
#
# Default operation reads the live root (/). For offline tests only,
# NX_WIFI_ALIGN_ROOT may point at an explicitly prepared root. This script
# never writes files, changes permissions, starts/stops services, calls wifi
# reload/config, calls network.wireless retry, or loads/unloads kernel modules.
# It never reads or prints the contents of hotspot.conf or hostapd.conf.

set -u

R=${NX_WIFI_ALIGN_ROOT:-}
if [ -n "$R" ]; then
    case "$R" in
        */) R=${R%/} ;;
    esac
    if [ ! -d "$R" ]; then
        printf '%s\n' 'probe_result=error'
        printf '%s\n' 'probe_error=root_not_directory'
        exit 2
    fi
fi

UBUS_BIN=${WIFI_ALIGN_UBUS-ubus}
TIMEOUT_BIN=${WIFI_ALIGN_TIMEOUT-timeout}
SHA256SUM_BIN=${WIFI_ALIGN_SHA256SUM-sha256sum}
SS_BIN=${WIFI_ALIGN_SS-ss}
NETSTAT_BIN=${WIFI_ALIGN_NETSTAT-netstat}

SENTINEL_SHA=6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb
LEGACY_WIRELESS_SHA=4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508
UPSTREAM_HOTPLUG_SHA=0f8f0830ce3f7708505596b6b933e6ec6bc1156af26ae890ba4b69ae015abdfb
GUARD_HOTPLUG_SHA=d1d67fa040d3fc1d50d00bf4d85edc590ecb1548d72fadf57612136bfcbd9ef7
OWNER_MODULE_SHA=3b016c1156d35af196f72bfb0a257332da7891e49a0d95cd3a1972acd1b41c35

is_regular() {
    [ -f "$1" ] && [ ! -L "$1" ]
}

is_any() {
    [ -e "$1" ] || [ -L "$1" ]
}

sha_of() {
    [ -f "$1" ] && [ ! -L "$1" ] || return 0
    line=$("$SHA256SUM_BIN" "$1" 2>/dev/null) || return 0
    set -- $line
    printf '%s' "${1:-}"
}

has_marker() {
    is_regular "$1" && grep -q "$2" "$1" 2>/dev/null
}

run_ubus() {
    command -v "$UBUS_BIN" >/dev/null 2>&1 || return 1
    if [ -n "$TIMEOUT_BIN" ] && command -v "$TIMEOUT_BIN" >/dev/null 2>&1; then
        "$TIMEOUT_BIN" 3 "$UBUS_BIN" "$@" 2>/dev/null
    else
        "$UBUS_BIN" "$@" 2>/dev/null
    fi
}

if [ -n "$R" ]; then
    probe_root=offline-override
else
    probe_root=live
fi

profile_ok=0
if is_regular "$R/etc/e5/device-profile"; then
    profile_value=$(tr -d '\r\n' < "$R/etc/e5/device-profile" 2>/dev/null || :)
    [ "$profile_value" = "nx302j" ] && profile_ok=1
fi

wireless_sha=$(sha_of "$R/etc/config/wireless")
if [ ! -e "$R/etc/config/wireless" ]; then
    wireless_state=missing
elif [ "$wireless_sha" = "$SENTINEL_SHA" ]; then
    wireless_state=standalone-sentinel
elif [ "$wireless_sha" = "$LEGACY_WIRELESS_SHA" ]; then
    wireless_state=legacy-disabled-only
else
    wireless_state=other
fi

hotplug_sha=$(sha_of "$R/etc/hotplug.d/ieee80211/10-wifi-detect")
if [ ! -e "$R/etc/hotplug.d/ieee80211/10-wifi-detect" ]; then
    hotplug_state=missing
elif [ "$hotplug_sha" = "$GUARD_HOTPLUG_SHA" ]; then
    hotplug_state=standalone-guard
elif [ "$hotplug_sha" = "$UPSTREAM_HOTPLUG_SHA" ]; then
    hotplug_state=upstream-retry
else
    hotplug_state=other
fi

standalone_complete=0
if [ "$(sha_of "$R/etc/nx-ap-session3/standalone")" = "$SENTINEL_SHA" ] &&
   [ "$(sha_of "$R/etc/nx-ap-session3/wireless")" = "$LEGACY_WIRELESS_SHA" ] &&
   [ "$(sha_of "$R/etc/nx-ap-session3/10-wifi-detect")" = "$UPSTREAM_HOTPLUG_SHA" ]; then
    standalone_complete=1
fi

owner_module_sha=$(sha_of "$R/opt/nx-e5/nx-hotspot.uc")
owner_module_ok=0
[ "$owner_module_sha" = "$OWNER_MODULE_SHA" ] && owner_module_ok=1

owner_service_ok=0
is_regular "$R/etc/init.d/nx302j-wlan0" && [ -x "$R/etc/init.d/nx302j-wlan0" ] && owner_service_ok=1
owner_supervisor_ok=0
is_regular "$R/usr/sbin/nx302j-ap" && [ -x "$R/usr/sbin/nx302j-ap" ] && owner_supervisor_ok=1

persistent_config_present=0
is_regular "$R/etc/mu300/hotspot.conf" && persistent_config_present=1
runtime_config_present=0
is_regular "$R/run/mu300-hostapd.conf" && runtime_config_present=1

network_config_present=0
is_regular "$R/etc/config/network" && network_config_present=1
br_lan_configured=0
if [ "$network_config_present" -eq 1 ] && grep -q 'br-lan' "$R/etc/config/network" 2>/dev/null; then
    br_lan_configured=1
fi

board_wlan_claim=0
if is_regular "$R/etc/board.json" && grep -q '"wlan"' "$R/etc/board.json" 2>/dev/null; then
    board_wlan_claim=1
fi

firstboot_script=0
is_regular "$R/etc/uci-defaults/91-e5-wireless" && firstboot_script=1
firstboot_stamp=0
is_any "$R/etc/e5/configured.wireless" && firstboot_stamp=1
firstboot_hotplug=0
is_regular "$R/etc/hotplug.d/ieee80211/20-e5-first-wireless" && firstboot_hotplug=1
firstboot_hazard=0
if [ "$firstboot_script" -eq 1 ] && [ "$firstboot_stamp" -eq 0 ]; then
    firstboot_hazard=1
fi
if [ "$firstboot_script" -eq 1 ] && [ "$firstboot_hotplug" -eq 1 ]; then
    firstboot_hazard=1
fi

nm_hotspot_conflict=0
if is_any "$R/etc/NetworkManager/system-connections/Hotspot.nmconnection"; then
    nm_hotspot_conflict=1
fi
nmcli_present=0
is_any "$R/usr/bin/nmcli" && nmcli_present=1

hotspot_compat_ready=0
if has_marker "$R/usr/lib/ufi-tools/ufitools/api/ui_compat.py" 'NX302J_HOTSPOT_UFI_OVERLAY_V1' &&
   has_marker "$R/usr/lib/ufi-tools/ufitools/api/ui_compat.py" 'nx_hotspot' &&
   { has_marker "$R/usr/libexec/unisoc-modem/hotspot.uc" 'NX302J_STANDARD_UCI_HOTSPOT_V1' ||
     has_marker "$R/usr/libexec/unisoc-modem/hotspot.uc" 'NX302J_HOTSPOT_COMPAT_V1'; } &&
   has_marker "$R/usr/libexec/unisoc-modem/hotspot-bridge.uc" 'NX302J_UFI_HOTSPOT_BRIDGE_V1' &&
   has_marker "$R/usr/libexec/unisoc-modem/hotspot-bridge.uc" 'hotspot.ufi_fields' &&
   has_marker "$R/usr/lib/ufi-tools/ufitools/api/nx_hotspot.py" 'NX302J_HOTSPOT_UFI_OVERLAY_V1'; then
    hotspot_compat_ready=1
fi

ufi_compat_ready=0
if has_marker "$R/usr/lib/ufi-tools/ufitools/api/ui_compat.py" 'NX302J_UFI_COMPAT_V1' &&
   has_marker "$R/usr/lib/ufi-tools/ufitools/api/ui_compat.py" 'nx_ufi' &&
   has_marker "$R/usr/libexec/nx302j/ufi-hotspot.uc" 'NX302J_UFI_COMPAT_BRIDGE_V1' &&
   has_marker "$R/usr/lib/ufi-tools/ufitools/api/nx_ufi.py" 'NX302J_UFI_COMPAT_V1'; then
    ufi_compat_ready=1
fi

ufi_runtime_any=0
if is_any "$R/usr/lib/ufi-tools" ||
   is_regular "$R/usr/libexec/unisoc-modem/hotspot.uc" ||
   is_regular "$R/usr/libexec/unisoc-modem/hotspot-bridge.uc" ||
   is_regular "$R/usr/libexec/nx302j/ufi-hotspot.uc"; then
    ufi_runtime_any=1
fi

adapter_detected=none
ufi_discovery_prerequisites=0
if [ "$hotspot_compat_ready" -eq 1 ] && [ "$ufi_compat_ready" -eq 0 ]; then
    adapter_detected=hotspot-compat
    ufi_discovery_prerequisites=$owner_module_ok
elif [ "$ufi_compat_ready" -eq 1 ] && [ "$hotspot_compat_ready" -eq 0 ]; then
    adapter_detected=ufi-compat
    ufi_discovery_prerequisites=$owner_module_ok
elif [ "$hotspot_compat_ready" -eq 1 ] && [ "$ufi_compat_ready" -eq 1 ]; then
    adapter_detected=conflict
elif [ "$ufi_runtime_any" -eq 1 ]; then
    adapter_detected=partial
fi

ubus_available=0
hostapd_object_present=0
network_wireless_object_present=0
hostapd_enabled=0
hostapd_status_state=unknown
network_wireless_owner_state=unknown
if command -v "$UBUS_BIN" >/dev/null 2>&1; then
    if objects=$(run_ubus list); then
        ubus_available=1
        if printf '%s\n' "$objects" | grep -qx 'hostapd.wlan0'; then
            hostapd_object_present=1
            status_out=$(run_ubus call hostapd.wlan0 get_status '{}' || :)
            status_value=$(printf '%s\n' "$status_out" |
                sed -n 's/.*"status"[[:space:]]*:[[:space:]]*"\([A-Za-z_-]*\)".*/\1/p' |
                sed -n '1p')
            if [ -n "$status_value" ]; then
                hostapd_status_state=$status_value
                [ "$status_value" = "ENABLED" ] && hostapd_enabled=1
            fi
        fi
        if printf '%s\n' "$objects" | grep -qx 'network.wireless'; then
            network_wireless_object_present=1
            nw_out=$(run_ubus call network.wireless status '{}' || :)
            nw_compact=$(printf '%s' "$nw_out" | tr -d ' \t\r\n')
            if [ "$nw_compact" = "{}" ]; then
                network_wireless_owner_state=empty
            elif [ -n "$nw_compact" ]; then
                network_wireless_owner_state=nonempty
            fi
        fi
    fi
fi

net_wlan0_present=0
is_any "$R/sys/class/net/wlan0" && net_wlan0_present=1
bridge_member=0
is_any "$R/sys/class/net/br-lan/brif/wlan0" && bridge_member=1
module_sprd_present=0
is_any "$R/sys/module/sprd_wlan_combo" && module_sprd_present=1
module_wcn_present=0
is_any "$R/sys/module/wcn_bsp" && module_wcn_present=1

hostapd_instances=0
for cmdline in "$R"/proc/[0-9]*/cmdline; do
    [ -f "$cmdline" ] || continue
    comm_file=${cmdline%/cmdline}/comm
    [ -r "$comm_file" ] || continue
    comm=$(tr -d '\r\n' < "$comm_file" 2>/dev/null || :)
    [ "$comm" = "hostapd" ] || continue
    arg1=$(tr '\0' '\n' < "$cmdline" 2>/dev/null | sed -n '1p')
    arg2=$(tr '\0' '\n' < "$cmdline" 2>/dev/null | sed -n '2p')
    if [ "${arg1##*/}" = "hostapd" ] && [ "$arg2" = "/run/mu300-hostapd.conf" ]; then
        hostapd_instances=$((hostapd_instances + 1))
    fi
done

port_2333_listening=0
if command -v "$SS_BIN" >/dev/null 2>&1; then
    if "$SS_BIN" -ltn 2>/dev/null | awk '
        NR > 1 {
            for (i = 1; i <= NF; i++)
                if ($i ~ /(^|[:.])2333$/) found = 1
        }
        END { exit(found ? 0 : 1) }
    '; then
        port_2333_listening=1
    fi
elif command -v "$NETSTAT_BIN" >/dev/null 2>&1; then
    if "$NETSTAT_BIN" -ltn 2>/dev/null | awk '
        NR > 1 {
            for (i = 1; i <= NF; i++)
                if ($i ~ /(^|[:.])2333$/) found = 1
        }
        END { exit(found ? 0 : 1) }
    '; then
        port_2333_listening=1
    fi
fi

safe_standalone_files=0
if [ "$profile_ok" -eq 1 ] &&
   [ "$wireless_state" = "standalone-sentinel" ] &&
   [ "$hotplug_state" = "standalone-guard" ] &&
   [ "$standalone_complete" -eq 1 ] &&
   [ "$owner_module_ok" -eq 1 ] &&
   [ "$owner_service_ok" -eq 1 ] &&
   [ "$owner_supervisor_ok" -eq 1 ] &&
   [ "$network_config_present" -eq 1 ] &&
   [ "$br_lan_configured" -eq 1 ] &&
   [ "$firstboot_hazard" -eq 0 ] &&
   [ "$nm_hotspot_conflict" -eq 0 ]; then
    safe_standalone_files=1
fi

if [ "$wireless_state" = "standalone-sentinel" ] &&
   [ "$hotplug_state" = "standalone-guard" ]; then
    file_owner_risk=0
else
    file_owner_risk=1
fi

if [ "$network_wireless_owner_state" = "nonempty" ]; then
    dual_owner_risk=1
elif [ "$nm_hotspot_conflict" -eq 1 ]; then
    dual_owner_risk=1
elif [ "$ubus_available" -eq 0 ] ||
     [ "$network_wireless_owner_state" = "unknown" ]; then
    dual_owner_risk=unknown
else
    dual_owner_risk=0
fi

printf '%s\n' 'schema=nx302j-wifi-align-probe/v1'
printf 'probe_root=%s\n' "$probe_root"
printf '%s\n' 'hardware_verified=0'
printf 'profile_ok=%s\n' "$profile_ok"
printf 'wireless_state=%s\n' "$wireless_state"
printf 'hotplug_state=%s\n' "$hotplug_state"
printf 'standalone_state_complete=%s\n' "$standalone_complete"
printf 'owner_module_ok=%s\n' "$owner_module_ok"
printf 'owner_service_ok=%s\n' "$owner_service_ok"
printf 'owner_supervisor_ok=%s\n' "$owner_supervisor_ok"
printf 'persistent_config_present=%s\n' "$persistent_config_present"
printf 'runtime_config_present=%s\n' "$runtime_config_present"
printf 'network_config_present=%s\n' "$network_config_present"
printf 'br_lan_configured=%s\n' "$br_lan_configured"
printf 'board_wlan_claim=%s\n' "$board_wlan_claim"
printf 'firstboot_hazard=%s\n' "$firstboot_hazard"
printf 'networkmanager_hotspot_conflict=%s\n' "$nm_hotspot_conflict"
printf 'nmcli_present=%s\n' "$nmcli_present"
printf 'ufi_runtime_present=%s\n' "$ufi_runtime_any"
printf 'ufi_adapter_detected=%s\n' "$adapter_detected"
printf 'ufi_discovery_prerequisites=%s\n' "$ufi_discovery_prerequisites"
printf 'ubus_available=%s\n' "$ubus_available"
printf 'hostapd_object_present=%s\n' "$hostapd_object_present"
printf 'hostapd_status=%s\n' "$hostapd_status_state"
printf 'network_wireless_object_present=%s\n' "$network_wireless_object_present"
printf 'network_wireless_owner_state=%s\n' "$network_wireless_owner_state"
printf 'wlan0_present=%s\n' "$net_wlan0_present"
printf 'bridge_member=%s\n' "$bridge_member"
printf 'module_sprd_wlan_combo_present=%s\n' "$module_sprd_present"
printf 'module_wcn_bsp_present=%s\n' "$module_wcn_present"
printf 'hostapd_instances=%s\n' "$hostapd_instances"
printf 'port_2333_listening=%s\n' "$port_2333_listening"
printf 'file_owner_risk=%s\n' "$file_owner_risk"
printf 'dual_owner_risk=%s\n' "$dual_owner_risk"
printf 'safe_standalone_files=%s\n' "$safe_standalone_files"
printf '%s\n' 'probe_result=ok'
