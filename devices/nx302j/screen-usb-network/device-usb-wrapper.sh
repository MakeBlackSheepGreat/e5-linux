#!/bin/sh
# NX302J_SCREEN_USB_NETWORK_WRAPPER_V1
set -u

DASH=${NX302J_SCREEN_USB_NETWORK_DASH:-/usr/libexec/unisoc-modem}
BASE=${NX302J_SCREEN_USB_NETWORK_BASE:-$DASH/device-usb.nx302j-network-base}
HELPER=${NX302J_SCREEN_USB_NETWORK_HELPER:-$DASH/screen-usb-network}
PYTHON=${NX302J_SCREEN_USB_NETWORK_PYTHON:-python3}
BOOT_FILE=${NX302J_SCREEN_USB_NETWORK_BOOT_FILE:-/etc/unisoc-modem/usb-boot.conf}
APPLIED_FILE=${NX302J_SCREEN_USB_NETWORK_APPLIED_FILE:-/run/unisoc-usb-net-applied}

consume_once() {
    [ "$(uci -q get unisoc_modem.usb.net_auto 2>/dev/null)" = 1 ] || return 0
    [ "$(uci -q get unisoc_modem.usb.net_scope 2>/dev/null)" = once ] || return 0
    mode=$(uci -q get unisoc_modem.usb.net_mode 2>/dev/null)
    case $mode in ncm|ecm|rndis) ;; *) return 0 ;; esac
    [ -r "$BOOT_FILE" ] || return 0

    raw_get=$("$BASE" get 2>/dev/null) || return 0
    current=$(printf '%s' "$raw_get" | jsonfilter -e '@.net_current' 2>/dev/null)
    [ "$current" = "$mode" ] || return 0

    boot_raw=$(cat "$BOOT_FILE" 2>/dev/null) || return 0
    rm -f "$BOOT_FILE" || return 0
    if uci -q set unisoc_modem.usb.net_auto=0 &&
       uci -q commit unisoc_modem &&
       [ ! -e "$BOOT_FILE" ]; then
        printf '%s\n' "$mode" > "$APPLIED_FILE" 2>/dev/null || :
        sync
        logger -t nx-usb-once "consumed actual gadget mode=$mode" 2>/dev/null || :
        return 0
    fi

    printf '%s\n' "$boot_raw" > "$BOOT_FILE" 2>/dev/null || :
    sync
    logger -t nx-usb-once "consume failed mode=$mode; policy restored" 2>/dev/null || :
}

case ${1:-get} in
    get)
        raw=$("$BASE" get 2>/dev/null) || :
        printf '%s' "$raw" | "$PYTHON" "$HELPER" get
        ;;
    set-net)
        shift
        exec "$PYTHON" "$HELPER" set-net "$@"
        ;;
    set-lan-auto)
        shift
        exec "$PYTHON" "$HELPER" set-lan-auto "$@"
        ;;
    dry-run)
        shift
        exec "$PYTHON" "$HELPER" dry-run "$@"
        ;;
    boot)
        boot_rc=0
        boot_result=$("$BASE" boot 2>/dev/null) || boot_rc=$?
        consume_once
        [ -z "$boot_result" ] || printf '%s\n' "$boot_result"
        exit "$boot_rc"
        ;;
    *)
        exec "$BASE" "$@"
        ;;
esac
