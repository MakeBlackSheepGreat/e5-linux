#!/bin/sh
# NX302J_SCREEN_USB_ROLE_WRAPPER_V1
set -u

DASH=${NX302J_SCREEN_USB_ROLE_DASH:-/usr/libexec/unisoc-modem}
BASE=${NX302J_SCREEN_USB_ROLE_BASE:-$DASH/device-usb.nx302j-base}
HELPER=${NX302J_SCREEN_USB_ROLE_HELPER:-$DASH/screen-usb-role}
PYTHON=${NX302J_SCREEN_USB_ROLE_PYTHON:-python3}

case ${1:-get} in
    get)
        raw=$("$BASE" get 2>/dev/null) || :
        printf '%s' "$raw" | "$PYTHON" "$HELPER" get
        ;;
    set-role)
        shift
        exec "$PYTHON" "$HELPER" set-role "$@"
        ;;
    boot)
        intent=$("$PYTHON" "$HELPER" intent 2>/dev/null) || intent=
        if [ "$intent" = 1 ]; then
            result=$("$PYTHON" "$HELPER" boot)
            case $result in
                *'"ok":1'*)
                    "$BASE" net-sync >/dev/null 2>&1 || :
                    ;;
            esac
        else
            "$BASE" boot >/dev/null 2>&1 || {
                printf '{"ok":0,"error":"USB base boot failed"}\n'
                exit 1
            }
            result=$("$PYTHON" "$HELPER" boot)
        fi
        printf '%s\n' "$result"
        ;;
    *)
        exec "$BASE" "$@"
        ;;
esac
