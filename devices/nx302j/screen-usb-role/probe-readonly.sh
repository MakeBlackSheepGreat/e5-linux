#!/bin/sh
# One read-only snapshot for the NX302J screen USB role contract.
set -u

echo "=== identity ==="
cat /proc/sys/kernel/random/boot_id
uname -a
cat /etc/os-release 2>/dev/null || :
echo "=== role ==="
for p in /sys/bus/platform/devices/*/usb_role_policy; do
    [ -e "$p" ] || continue
    echo "policy=$p real=$(readlink -f "$p")"
    ls -l "$p"
    printf 'value=%s\n' "$(cat "$p")"
    for name in usb_role usb_host_sink_supported; do
        f=${p%/*}/$name
        if [ -e "$f" ]; then
            echo "$name=$f"
            ls -l "$f"
            printf 'value=%s\n' "$(cat "$f")"
        else
            echo "$name=<absent>"
        fi
    done
done
echo "=== udc ==="
for u in /sys/class/udc/*; do
    [ -e "$u" ] || continue
    echo "udc=$u real=$(readlink -f "$u")"
    for name in state current_speed function soft_connect maximum_speed; do
        [ -r "$u/$name" ] && echo "$name=$(cat "$u/$name")"
    done
done
echo "=== rpc ==="
/usr/libexec/unisoc-modem/device-usb get 2>&1 || :
echo "=== persistent state ==="
uci -q show unisoc_modem.usb 2>&1 || :
echo "=== ncm ==="
for g in /sys/kernel/config/usb_gadget/*; do
    [ -d "$g" ] || continue
    echo "gadget=$g udc=$(cat "$g/UDC" 2>/dev/null)"
    for link in "$g"/configs/*/*; do
        [ -L "$link" ] || continue
        echo "link=$link target=$(readlink "$link")"
    done
    for f in "$g"/functions/*; do
        [ -d "$f" ] || continue
        echo "function=$f ifname=$(cat "$f/ifname" 2>/dev/null)"
    done
done
ip -o link show 2>/dev/null | grep -E 'usb|br-lan' || :
