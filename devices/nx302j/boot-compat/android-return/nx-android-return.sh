#!/system/bin/sh
# NX302J_ANDROID_RETURN_V1
#
# Android-side half of the NX302J one-shot return handoff.
#
# The OpenWrt handoff-sync service mirrors /run/e5linux/android-once onto the
# persistent Linux root. This script runs on Android B, mounts that root
# read-only, validates the request and persistent default, then changes only
# the 32-byte Android boot-control record in a preserved 4096-byte misc page.
#
# Safety:
#   * no Linux boot image or filesystem write;
#   * no default-intent change and never marks Linux A successful;
#   * request_id is recorded in Android data before reboot, preventing a loop
#     if the returned OpenWrt boot fails the 180-second health gate;
#   * unknown control records or a failed readback restore the original page
#     and do not reboot.
set -u

TEST_MODE=${NX_ANDROID_RETURN_TEST:-0}
TAG=nx302j-boot-return
LINUX_HEX=5f61000042434142010200002f009e00000000000000000000000000fea6e768
LINUX_CONSUMED_HEX=5f61000042434142010200001f009e000000000000000000000000001de3ff99
LINUX_LEGACY_HEX=5f61000042434142010200002f001e000000000000000000000000001c4994eb
LINUX_LEGACY_CONSUMED_HEX=5f61000042434142010200001f001e00000000000000000000000000ff0c8c1a
ANDROID_HEX=5f62000042434142010200001e009f0000000000000000000000000039be0c19
ANDROID_CONSUMED_HEX=5f62000042434142010200001e008f000000000000000000000000005582be7f
ANDROID_LEGACY_HEX=5f62000042434142010200009e009f00000000000000000000000000cd53f145
LINUX_OCTAL='\137\141\000\000\102\103\101\102\001\002\000\000\057\000\236\000\000\000\000\000\000\000\000\000\000\000\000\000\376\246\347\150'

log() {
    if [ "$TEST_MODE" = 1 ]; then
        printf '%s: %s\n' "$TAG" "$*" >&2
        return 0
    fi
    if [ -x /system/bin/log ]; then
        /system/bin/log -t "$TAG" -- "$*" 2>/dev/null || true
    fi
}

fail() {
    log "$*"
    write_last_result "failed:$1"
    exit 1
}

write_last_result() {
    [ -n "${STATE_DIR:-}" ] && [ ! -L "$STATE_DIR" ] && [ -d "$STATE_DIR" ] || return 0
    temp="$STATE_DIR/last-result.tmp.$$"
    printf '%s\n' "$1" > "$temp" 2>/dev/null || return 0
    chmod 600 "$temp" 2>/dev/null || true
    mv -f "$temp" "$STATE_DIR/last-result" 2>/dev/null || true
    sync 2>/dev/null || true
}

mark_consumed() {
    request_id=$1
    temp="$STATE_DIR/consumed.tmp.$$"
    printf '%s\n' "$request_id" > "$temp" || return 1
    chmod 600 "$temp" 2>/dev/null || true
    sync 2>/dev/null || true
    mv -f "$temp" "$STATE_DIR/consumed" || {
        rm -f "$temp" 2>/dev/null || true
        return 1
    }
    sync 2>/dev/null || true
    [ ! -L "$STATE_DIR/consumed" ] &&
        [ "$(tr -d '\r\n' < "$STATE_DIR/consumed" 2>/dev/null || true)" = "$request_id" ]
}

valid_request_id() {
    case "${1:-}" in
        ''|*[!A-Za-z0-9._-]*) return 1 ;;
    esac
    [ "${#1}" -ge 8 ] && [ "${#1}" -le 64 ]
}

if [ "$TEST_MODE" = 1 ]; then
    STATE_DIR=${NX_ANDROID_RETURN_TEST_STATE:?}
    MISC=${NX_ANDROID_RETURN_TEST_MISC:?}
    E5ROOT_DIR=${NX_ANDROID_RETURN_TEST_E5ROOT:?}
    REBOOT_LOG=${NX_ANDROID_RETURN_TEST_REBOOT_LOG:-}
    SLOT=${NX_ANDROID_RETURN_TEST_SLOT:-_b}
    MODEL=${NX_ANDROID_RETURN_TEST_MODEL:-NX302J}
    BOARD=${NX_ANDROID_RETURN_TEST_BOARD:-ums9620_2h10}
    BOOT_COMPLETED=${NX_ANDROID_RETURN_TEST_BOOT_COMPLETED:-1}
    DELAY=${NX_ANDROID_RETURN_TEST_DELAY:-0}
else
    [ "$(id -u 2>/dev/null || echo 1)" = 0 ] || exit 1
    STATE_DIR=/data/adb/nx302j-boot-return
    MISC=/dev/block/by-name/misc
    E5ROOT_DIR=
    REBOOT_LOG=
    SLOT=$(getprop ro.boot.slot_suffix 2>/dev/null || true)
    MODEL=$(getprop ro.product.model 2>/dev/null || true)
    BOARD=$(getprop ro.product.board 2>/dev/null || true)
    BOOT_COMPLETED=$(getprop sys.boot_completed 2>/dev/null || true)
    DELAY=$(cat "$STATE_DIR/delay" 2>/dev/null || echo 20)
fi

[ "$SLOT" = _b ] || exit 0
[ "$MODEL" = NX302J ] || exit 0
[ "$BOARD" = ums9620_2h10 ] || exit 0

case "$DELAY" in
    ''|*[!0-9]*) DELAY=20 ;;
esac
[ "$DELAY" -le 120 ] || DELAY=120

if [ -L "$STATE_DIR" ]; then
    exit 1
fi
mkdir -p "$STATE_DIR" || exit 1
chmod 700 "$STATE_DIR" 2>/dev/null || true
[ -d "$STATE_DIR" ] && [ ! -L "$STATE_DIR" ] || exit 1
[ ! -e "$STATE_DIR/disable" ] || exit 0

if [ "$TEST_MODE" != 1 ]; then
    wait_count=0
    while [ "$(getprop sys.boot_completed 2>/dev/null || true)" != 1 ]; do
        [ "$wait_count" -lt 120 ] || exit 0
        sleep 1
        wait_count=$((wait_count + 1))
    done
fi

while [ "$DELAY" -gt 0 ]; do
    [ ! -e "$STATE_DIR/disable" ] || exit 0
    sleep 1
    DELAY=$((DELAY - 1))
done
[ ! -e "$STATE_DIR/disable" ] || exit 0

MOUNTED=0
ROOT_FS=
WORK=
cleanup() {
    [ -z "${WORK:-}" ] || rm -rf "$WORK" 2>/dev/null || true
    if [ "${MOUNTED:-0}" = 1 ] && [ -n "${ROOT_FS:-}" ]; then
        umount "$ROOT_FS" 2>/dev/null || true
    fi
}
trap 'cleanup' EXIT
trap 'cleanup; exit 129' HUP
trap 'cleanup; exit 130' INT
trap 'cleanup; exit 143' TERM

if [ "$TEST_MODE" = 1 ]; then
    ROOT_FS=$E5ROOT_DIR
else
    ROOT_FS=$STATE_DIR/e5root-view
    if [ -L "$ROOT_FS" ] || { [ -e "$ROOT_FS" ] && [ ! -d "$ROOT_FS" ]; }; then
        fail "unsafe e5root mount path"
    fi
    mkdir -p "$ROOT_FS" || fail "cannot create e5root mount point"
    mounted=0
    for dev in /dev/block/by-name/e5root /dev/block/by-name/linux_root /dev/block/sda77; do
        [ -b "$dev" ] || continue
        if mount -t ext4 -o ro,noload,nodev,noexec,nosuid "$dev" "$ROOT_FS" 2>/dev/null; then
            MOUNTED=1
            mounted=1
            break
        fi
    done
    [ "$mounted" = 1 ] || {
        log "Linux root block device unavailable"
        exit 0
    }
fi

MARKER="$ROOT_FS/etc/e5linux/android-once"
CONF="$ROOT_FS/etc/e5linux/default-boot"

[ ! -L "$CONF" ] && [ -f "$CONF" ] || exit 0
[ "$(tr -d '\r\n' < "$CONF" 2>/dev/null || true)" = linux ] || exit 0

[ ! -L "$MARKER" ] && [ -f "$MARKER" ] || exit 0
size=$(wc -c < "$MARKER" 2>/dev/null | tr -d ' \r')
case "$size" in
    ''|*[!0-9]*) exit 0 ;;
esac
[ "$size" -gt 0 ] && [ "$size" -le 512 ] || {
    log "android-once marker size invalid"
    exit 0
}

content=$(tr -d '\r' < "$MARKER" 2>/dev/null || true)
first=$(printf '%s\n' "$content" | sed -n '1,3p')
expected='destination=android
persistent_default=linux
automatic_return=agent'
[ "$first" = "$expected" ] || {
    log "android-once marker content invalid"
    exit 0
}
request_id=$(printf '%s\n' "$content" | sed -n 's/^request_id=//p')
valid_request_id "$request_id" || {
    log "android-once request id invalid"
    exit 0
}
line_count=$(printf '%s\n' "$content" | wc -l | tr -d ' \r')
[ "$line_count" -eq 4 ] || exit 0

consumed=
if [ ! -L "$STATE_DIR/consumed" ] && [ -f "$STATE_DIR/consumed" ]; then
    consumed=$(tr -d '\r\n' < "$STATE_DIR/consumed" 2>/dev/null || true)
fi
if [ "$consumed" = "$request_id" ]; then
    write_last_result "already_consumed"
    exit 0
fi

WORK=$(mktemp -d "$STATE_DIR/work.XXXXXX") || fail "temporary directory unavailable"
PAGE="$WORK/original.page"
NEW="$WORK/linux.page"
VERIFY="$WORK/verify.page"
BLOCK="$WORK/block.bin"
restore_page() {
    dd if="$PAGE" of="$MISC" bs=4096 count=1 conv=notrunc,fsync 2>/dev/null || return 1
    sync 2>/dev/null || return 1
    dd if="$MISC" of="$VERIFY" bs=4096 count=1 2>/dev/null || return 1
    [ "$(wc -c < "$VERIFY" 2>/dev/null)" = 4096 ] && cmp -s "$PAGE" "$VERIFY"
}

[ -f "$MISC" ] && [ ! -L "$MISC" ] || {
    [ -b "$MISC" ] || fail "misc unavailable"
}

dd if="$MISC" of="$PAGE" bs=4096 count=1 2>/dev/null ||
    fail "misc page read failed"
[ "$(wc -c < "$PAGE" 2>/dev/null)" = 4096 ] || fail "short misc page"
dd if="$PAGE" of="$BLOCK" bs=1 skip=2048 count=32 2>/dev/null ||
    fail "boot control extraction failed"
raw=$(od -An -tx1 -v "$BLOCK" 2>/dev/null | tr -d ' \n\r' || true)
[ -n "$raw" ] || fail "boot control od failed"

need_write=0
case "$raw" in
    "$ANDROID_HEX"|"$ANDROID_CONSUMED_HEX"|"$ANDROID_LEGACY_HEX")
        need_write=1
        ;;
    "$LINUX_HEX"|"$LINUX_LEGACY_HEX")
        need_write=0
        ;;
    "$LINUX_CONSUMED_HEX"|"$LINUX_LEGACY_CONSUMED_HEX")
        mark_consumed "$request_id" || true
        write_last_result "linux_trial_consumed"
        log "Linux A trial is already consumed; refusing to re-arm"
        exit 1
        ;;
    *)
        write_last_result "unexpected_control:$raw"
        log "unexpected boot control; no write"
        exit 1
        ;;
esac

if [ "$need_write" = 1 ]; then
    [ -b /dev/block/by-name/boot_a ] || [ "$TEST_MODE" = 1 ] ||
        fail "boot_a partition unavailable"
    cp "$PAGE" "$NEW" || fail "page copy failed"
    printf '%b' "$LINUX_OCTAL" |
        dd of="$NEW" bs=1 seek=2048 count=32 conv=notrunc 2>/dev/null ||
        fail "page patch failed"
    [ "$(wc -c < "$NEW" 2>/dev/null)" = 4096 ] || fail "patched page size invalid"
    dd if="$NEW" of="$BLOCK" bs=1 skip=2048 count=32 conv=notrunc 2>/dev/null ||
        fail "patched control extraction failed"
    [ "$(od -An -tx1 -v "$BLOCK" 2>/dev/null | tr -d ' \n\r')" = "$LINUX_HEX" ] ||
        fail "patched control verification failed"

    backup="$STATE_DIR/misc-before-$request_id.page"
    cp "$PAGE" "$backup" || fail "misc backup failed"
    chmod 600 "$backup" 2>/dev/null || true
    sync 2>/dev/null || true

    dd if="$NEW" of="$MISC" bs=4096 count=1 conv=notrunc,fsync 2>/dev/null || {
        restore_page || log "CRITICAL: original misc page rollback failed"
        fail "misc write failed"
    }
    sync 2>/dev/null || true
    dd if="$MISC" of="$VERIFY" bs=4096 count=1 2>/dev/null || {
        restore_page || log "CRITICAL: original misc page rollback failed"
        fail "misc readback failed"
    }
    if [ "$(wc -c < "$VERIFY" 2>/dev/null)" != 4096 ] ||
        ! cmp -s "$NEW" "$VERIFY"; then
        restore_page || log "CRITICAL: original misc page rollback failed"
        fail "misc readback mismatch; original page restored"
    fi
fi

mark_consumed "$request_id" || {
    if [ "$need_write" = 1 ] && [ -f "$PAGE" ]; then
        restore_page || log "CRITICAL: original misc page rollback failed"
    fi
    fail "request consumption persistence failed"
}
write_last_result "rearm_linux_a"
log "android-once request $request_id: Linux A armed, rebooting"

if [ "$TEST_MODE" = 1 ]; then
    if [ -n "$REBOOT_LOG" ]; then
        printf 'reboot request_id=%s\n' "$request_id" >> "$REBOOT_LOG"
    fi
    exit 0
fi

sync
if [ -x /system/bin/reboot ]; then
    /system/bin/reboot
else
    reboot
fi
exit 1
