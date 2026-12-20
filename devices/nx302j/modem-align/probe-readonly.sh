#!/bin/sh
set -u

R=${NX_MODEM_ALIGN_ROOT:-}
if [ -n "$R" ]; then
    R=${R%/}
fi

is_file() {
    [ -f "$R$1" ] && [ ! -L "$R$1" ]
}

is_any() {
    [ -e "$R$1" ] || [ -L "$R$1" ]
}

pkg_version() {
    is_file /lib/apk/db/installed || return 0
    awk -v want="$1" '
        BEGIN { RS = ""; FS = "\n" }
        {
            p = ""; v = ""
            for (i = 1; i <= NF; i++) {
                if ($i ~ /^P:/) p = substr($i, 3)
                if ($i ~ /^V:/) v = substr($i, 3)
            }
            if (p == want) { print v; exit }
        }
    ' "$R/lib/apk/db/installed" 2>/dev/null
}

sha_of() {
    is_file "$1" || return 0
    sha256sum "$R$1" 2>/dev/null | awk '{ print $1 }'
}

first_line() {
    is_file "$1" || return 0
    sed -n '1p' "$R$1" 2>/dev/null
}

profile=unknown
if is_file /etc/e5/device-profile; then
    profile=$(tr -d '\r\n' < "$R/etc/e5/device-profile" 2>/dev/null || printf unknown)
fi

kernel=$(uname -r 2>/dev/null || printf unknown)
if is_file /proc/sys/kernel/osrelease; then
    kernel=$(tr -d '\r\n' < "$R/proc/sys/kernel/osrelease")
fi

at_owner_pids=
at_owner_names=
at_channels_raw=
if [ -z "$R" ]; then
    for proc in /proc/[0-9]*; do
        [ -d "$proc/fd" ] || continue
        pid=${proc#/proc/}
        [ "$pid" = "$$" ] && continue
        channels_for_pid=
        for link in "$proc"/fd/*; do
            [ -L "$link" ] || continue
            target=$(readlink "$link" 2>/dev/null || true)
            case "$target" in
                /dev/stty_nr[0-9]|/dev/stty_nr[0-9][0-9])
                    channels_for_pid="${channels_for_pid}${channels_for_pid:+ }${target#/dev/stty_nr}"
                    ;;
            esac
        done
        [ -n "$channels_for_pid" ] || continue
        name=$(tr -d '\r\n' < "$proc/comm" 2>/dev/null || true)
        if [ -z "$name" ]; then
            name=$(basename "$(readlink "$proc/exe" 2>/dev/null || true)")
        fi
        at_owner_pids="${at_owner_pids}${at_owner_pids:+,}$pid"
        at_owner_names="${at_owner_names}${at_owner_names:+,}${name:-unknown}"
        at_channels_raw="${at_channels_raw}${at_channels_raw:+ }$channels_for_pid"
    done
fi

at_channels=
if [ -n "$at_channels_raw" ]; then
    at_channels=$(
        printf '%s\n' $at_channels_raw | sort -n -u |
            tr '\n' ',' | sed 's/,$//'
    )
fi

module_loaded() {
    if is_file /proc/modules && grep -q "^$1 " "$R/proc/modules" 2>/dev/null; then
        printf 1
    else
        printf 0
    fi
}

sipc_wwan_loaded=$(module_loaded sipc_wwan)
spipe_loaded=$(module_loaded spipe)
sipa_eth_loaded=$(module_loaded sipa_eth)

wwan_at_ports=0
for port in "$R"/sys/class/wwan/wwan*at*; do
    [ -e "$port" ] || [ -L "$port" ] || continue
    wwan_at_ports=$((wwan_at_ports + 1))
done

wan_proto=$(uci -q get network.wan.proto 2>/dev/null || true)
if [ -n "$R" ]; then
    wan_proto=$(awk '
        $1 == "config" && $2 == "interface" && $3 ~ /wan/ { inwan = 1; next }
        $1 == "config" { inwan = 0 }
        inwan && $1 == "option" && $2 == "proto" { gsub(/\047/, "", $3); print $3; exit }
    ' "$R/etc/config/network" 2>/dev/null || true)
fi

wan_up=unknown
ipv4=
default_route_dev=
if [ -z "$R" ]; then
    status=$(timeout 3 ubus call network.interface.wan status 2>/dev/null | tr -d '\r\n\t ' || true)
    case "$status" in
        *'"up":true'*) wan_up=1 ;;
        *'"up":false'*) wan_up=0 ;;
    esac
    ipv4=$(ip -o -4 addr show dev sipa_eth0 2>/dev/null | awk '{ for (i = 1; i <= NF; i++) if ($i == "inet") { print $(i + 1); exit } }')
    default_route_dev=$(ip -4 route show default 2>/dev/null | awk 'NR == 1 { for (i = 1; i <= NF; i++) if ($i == "dev") { print $(i + 1); exit } }')
else
    wan_up=$(grep -q '"up":true' "$R/run/wan.status" 2>/dev/null && printf 1 || printf 0)
fi

profile_ok=0
[ "$profile" = nx302j ] && profile_ok=1
current_network_healthy=0
if [ "$profile_ok" -eq 1 ] && [ -n "$wan_proto" ] && [ "$wan_proto" != none ] &&
   [ "$wan_up" = 1 ] &&
   [ -n "$ipv4" ] && [ "$default_route_dev" = sipa_eth0 ]; then
    current_network_healthy=1
fi

activation_blocked=1
if [ "$sipc_wwan_loaded" = 0 ] && [ -z "$at_owner_pids" ] &&
   [ -z "$at_channels" ] && [ "$wwan_at_ports" -eq 0 ]; then
    activation_blocked=0
fi

printf '%s\n' 'schema=nx302j-modem-align-probe/v1'
printf '%s\n' 'hardware_verified=0'
printf 'profile=%s\n' "$profile"
printf 'profile_ok=%s\n' "$profile_ok"
printf 'kernel_release=%s\n' "$kernel"
printf 'at_owner_pids=%s\n' "$at_owner_pids"
printf 'at_owner_names=%s\n' "$at_owner_names"
printf 'at_owner_channels=%s\n' "$at_channels"
printf 'sipc_wwan_loaded=%s\n' "$sipc_wwan_loaded"
printf 'spipe_loaded=%s\n' "$spipe_loaded"
printf 'sipa_eth_loaded=%s\n' "$sipa_eth_loaded"
printf 'wwan_at_ports=%s\n' "$wwan_at_ports"
printf 'wan_proto=%s\n' "$wan_proto"
printf 'wan_up=%s\n' "$wan_up"
printf 'sipa_eth0_ipv4=%s\n' "$ipv4"
printf 'default_route_dev=%s\n' "$default_route_dev"
printf 'current_network_healthy=%s\n' "$current_network_healthy"
printf 'activation_blocked=%s\n' "$activation_blocked"
printf 'sipc_wwan_module_file=%s\n' "$(is_file /lib/modules/"$kernel"/sipc_wwan.ko && printf 1 || printf 0)"
printf 'modemmanager_binary=%s\n' "$(is_any /usr/sbin/ModemManager && printf 1 || printf 0)"
printf 'mmcli_binary=%s\n' "$(is_any /usr/bin/mmcli && printf 1 || printf 0)"
printf 'netifd_mm_proto=%s\n' "$(is_any /lib/netifd/proto/modemmanager.sh && printf 1 || printf 0)"
printf 'unisoc_rule=%s\n' "$(is_any /lib/udev/rules.d/77-mm-unisoc-sipc.rules && printf 1 || printf 0)"
printf 'allowlist_rule=%s\n' "$(is_any /lib/udev/rules.d/78-mm-e5-sipc.rules && printf 1 || printf 0)"
printf 'e5_sipc_wwan_init=%s\n' "$(is_any /etc/init.d/e5-sipc-wwan && printf 1 || printf 0)"
printf 'e5_modemd_init=%s\n' "$(is_any /etc/init.d/e5-modemd && printf 1 || printf 0)"
printf 'dbus_socket=%s\n' "$(is_any /var/run/dbus/system_bus_socket && printf 1 || printf 0)"
printf 'dbus_monitor=%s\n' "$(is_any /usr/bin/dbus-monitor && printf 1 || printf 0)"
printf 'dbus_pkg=%s\n' "$(pkg_version dbus)"
printf 'dbus_utils_pkg=%s\n' "$(pkg_version dbus-utils)"
printf 'glib2_pkg=%s\n' "$(pkg_version glib2)"
printf 'ppp_pkg=%s\n' "$(pkg_version ppp)"
printf 'python3_pkg=%s\n' "$(pkg_version python3)"
printf 'lua_cjson_pkg=%s\n' "$(pkg_version lua-cjson)"
printf 'libgcc1_pkg=%s\n' "$(pkg_version libgcc1)"
printf 'apn_helper_line=%s\n' "$(first_line /usr/libexec/unisoc-modem/apn)"
printf 'roaming_helper_line=%s\n' "$(first_line /usr/libexec/unisoc-modem/roaming)"
printf 'apn_helper_sha256=%s\n' "$(sha_of /usr/libexec/unisoc-modem/apn)"
printf 'roaming_helper_sha256=%s\n' "$(sha_of /usr/libexec/unisoc-modem/roaming)"
printf 'apn_uc_sha256=%s\n' "$(sha_of /usr/libexec/unisoc-modem/apn.uc)"
printf 'at_backend=%s\n' "$(uci -q get unisoc_modem.main.at_backend 2>/dev/null || true)"
printf 'at_command=%s\n' "$(uci -q get unisoc_modem.main.at_command 2>/dev/null || true)"
printf 'replay_timeout=%s\n' "$(uci -q get unisoc_modem.main.replay_timeout 2>/dev/null || true)"
printf '%s\n' 'probe_result=ok'
