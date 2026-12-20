#!/bin/sh
# Read-only NX302J audit for the four screen USB network controls.
set -u

show() {
    printf '%s=' "$1"
    if [ -r "$1" ]; then
        tr '\n' ' ' <"$1"
        printf '\n'
    else
        printf '<missing-or-unreadable>\n'
    fi
}

echo "=== identity ==="
show /proc/sys/kernel/random/boot_id
uname -a
echo "=== dwc3 ==="
for udc in /sys/class/udc/*; do
    [ -e "$udc" ] || continue
    echo "udc=$udc real=$(readlink -f "$udc")"
    for name in state current_speed maximum_speed is_otg; do show "$udc/$name"; done
done
echo "=== configfs ==="
find /sys/kernel/config/usb_gadget -maxdepth 4 -printf '%y %M %p -> %l\n' 2>/dev/null || :
for gadget in /sys/kernel/config/usb_gadget/*; do
    [ -d "$gadget" ] || continue
    for name in UDC idVendor idProduct bDeviceClass bDeviceSubClass bDeviceProtocol; do
        show "$gadget/$name"
    done
    for function in "$gadget"/functions/*; do
        [ -d "$function" ] || continue
        echo "function=$function"
        for name in ifname dev_addr host_addr; do show "$function/$name"; done
    done
done
echo "=== ncm-ecm-rndis ==="
gzip -dc /proc/config.gz 2>/dev/null |
    grep -E '^CONFIG_USB_CONFIGFS_(NCM|ECM|RNDIS)|^CONFIG_USB_F_(NCM|ECM|RNDIS)|^CONFIG_USB_U_ETHER' |
    sort || :
for driver in cdc_ncm cdc_ether rndis_host; do
    [ -d "/sys/bus/usb/drivers/$driver" ] && echo "host_driver=$driver" || :
done
echo "=== network uci ==="
uci -q show network 2>&1 || :
echo "=== unisoc usb uci ==="
uci -q show unisoc_modem.usb 2>&1 || :
echo "=== pending uci ==="
uci -q changes unisoc_modem 2>&1 || :
uci -q changes network 2>&1 || :
echo "=== links ==="
ip -o link show 2>/dev/null | grep -E 'usb|rndis|br-lan' || :
for master in /sys/class/net/*/master; do
    [ -L "$master" ] && echo "$master -> $(readlink -f "$master")"
done
echo "=== rpc ==="
ubus -t 5 call mu300dash usb_get '{}' 2>&1 || :
echo "=== backend ==="
for file in \
    /usr/libexec/rpcd/mu300dash \
    /usr/libexec/unisoc-modem/device-usb \
    /usr/libexec/unisoc-modem/device-usb.nx302j-base \
    /usr/libexec/unisoc-modem/device-usb.nx302j-network-base \
    /usr/libexec/unisoc-modem/hotspot-ufi.uc \
    /usr/libexec/unisoc-modem/screen-usb-role \
    /usr/libexec/unisoc-modem/screen-usb-network
do
    if [ -e "$file" ]; then
        printf '%s bytes=%s sha256=' "$file" "$(wc -c <"$file")"
        sha256sum "$file" 2>/dev/null | awk '{print $1}'
        grep -n -E 'NX302J_[A-Z0-9_]+' "$file" 2>/dev/null || :
    else
        printf '%s <missing>\n' "$file"
    fi
done
echo "=== dry-run would require installed helper; audit made no write ==="
