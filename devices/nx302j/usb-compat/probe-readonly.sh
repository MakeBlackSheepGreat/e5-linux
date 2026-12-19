#!/bin/sh
# Read-only NX302J USB-role diagnostics. This script never writes sysfs,
# configfs, UCI, the RPC backend, or persistent state.
set -u

show_file() {
	printf '%s=' "$1"
	if [ -r "$1" ]; then
		tr '\n' ' ' <"$1"
		printf '\n'
	else
		printf '<missing-or-unreadable>\n'
	fi
}

printf '=== identity ===\n'
show_file /proc/sys/kernel/hostname
show_file /sys/firmware/devicetree/base/model
show_file /proc/sys/kernel/osrelease
show_file /proc/sys/kernel/random/boot_id

printf '=== RPC ===\n'
ubus -v list mu300dash 2>&1 || true
ubus -t 5 call mu300dash usb_get 2>&1 || true

printf '=== backend provenance ===\n'
for file in \
	/usr/libexec/rpcd/mu300dash \
	/usr/libexec/unisoc-modem/device-usb \
	/usr/libexec/unisoc-modem/usb-link.uc
do
	if [ -f "$file" ]; then
		printf '%s size=%s sha256=' "$file" "$(wc -c <"$file")"
		sha256sum "$file" 2>/dev/null | awk '{print $1}'
		grep -n -E 'NX302J_(MU300DASH_COMPAT|USB_COMPAT)_V[0-9]+' "$file" 2>/dev/null || true
	else
		printf '%s <missing>\n' "$file"
	fi
done

printf '=== device-usb role anchors ===\n'
grep -n -E \
	'ROLE_FILE|role_now|role_path|host_supported|role_supported|force_role_supported|role_target|role_pending|role_error|net_supported|net_next|net_policy_error|set-role|set-lan-auto|lan-auto|lan\)' \
	/usr/libexec/unisoc-modem/device-usb 2>/dev/null || true

printf '=== platform role interfaces ===\n'
for policy in /sys/bus/platform/devices/*/usb_role_policy
do
	[ -e "$policy" ] || continue
	printf 'device=%s\n' "${policy%/*}"
	printf 'device-real=%s\n' "$(readlink -f "${policy%/*}" 2>/dev/null)"
	printf 'driver=%s\n' "$(readlink -f "${policy%/*}/driver" 2>/dev/null)"
	show_file "${policy%/*}/compatible"
	printf 'policy=%s mode=' "$policy"
	stat -c '%A' "$policy" 2>/dev/null || true
	printf 'policy-value='
	tr '\n' ' ' <"$policy" 2>/dev/null || true
	printf '\nrole-path=%s\n' "${policy%/*}/usb_role"
	printf 'role-mode='
	stat -c '%A' "${policy%/*}/usb_role" 2>/dev/null || true
	printf 'role-value='
	tr '\n' ' ' <"${policy%/*}/usb_role" 2>/dev/null || true
	printf '\nhost-sink-supported='
	if [ -r "${policy%/*}/usb_host_sink_supported" ]; then
		tr '\n' ' ' <"${policy%/*}/usb_host_sink_supported"
	else
		printf '<missing>'
	fi
	printf '\n'
done

printf '=== dwc3 controller ===\n'
for controller in /sys/bus/platform/devices/*dwc3*
do
	[ -e "$controller" ] || continue
	printf 'controller=%s real=%s driver=%s\n' \
		"$controller" "$(readlink -f "$controller" 2>/dev/null)" \
		"$(readlink -f "$controller/driver" 2>/dev/null)"
	for name in role mode dr_mode maximum_speed current_speed
	do
		show_file "$controller/$name"
	done
done
for udc in /sys/class/udc/*
do
	[ -d "$udc" ] || continue
	printf 'udc=%s real=%s\n' "$udc" "$(readlink -f "$udc" 2>/dev/null)"
	for name in state current_speed maximum_speed is_otg is_a_peripheral
	do
		show_file "$udc/$name"
	done
	printf 'soft_connect-mode='
	stat -c '%A' "$udc/soft_connect" 2>/dev/null || true
done

printf '=== usb_role class ===\n'
find /sys/class/usb_role -maxdepth 2 -printf '%M %p -> %l\n' 2>/dev/null || true
for role in /sys/class/usb_role/*/role
do
	[ -e "$role" ] || continue
	printf '%s real=%s mode=' "$role" "$(readlink -f "$role" 2>/dev/null)"
	stat -c '%A' "$role" 2>/dev/null || true
	printf 'value='
	tr '\n' ' ' <"$role" 2>/dev/null || true
	printf '\n'
done

printf '=== Type-C class ===\n'
find /sys/class/typec -maxdepth 2 -printf '%y %p -> %l\n' 2>/dev/null || true
for port in /sys/class/typec/port*
do
	[ -d "$port" ] || continue
	for name in data_role power_role preferred_role port_type orientation
	do
		show_file "$port/$name"
	done
done

printf '=== extcon ===\n'
for state in /sys/class/extcon/*/state
do
	[ -e "$state" ] || continue
	printf '%s: ' "${state%/*}"
	tr '\n' ',' <"$state" 2>/dev/null
	printf '\n'
done

printf '=== charger ===\n'
for charger in /sys/class/power_supply/*
do
	[ -d "$charger" ] || continue
	case "$(cat "$charger/type" 2>/dev/null || true)" in
	USB|USB_PD|USB_DCP|USB_CDP|USB_ACA|USB_TYPE_C) ;;
	*) continue ;;
	esac
	printf 'charger=%s real=%s driver=%s\n' \
		"$charger" "$(readlink -f "$charger" 2>/dev/null)" \
		"$(readlink -f "$charger/device/driver" 2>/dev/null)"
	for name in type online status usb_type current_now voltage_now
	do
		show_file "$charger/$name"
	done
done

printf '=== configfs snapshot ===\n'
find /sys/kernel/config/usb_gadget -maxdepth 4 -printf '%y %p -> %l\n' 2>/dev/null || true
for name in UDC idVendor idProduct bDeviceClass bDeviceSubClass bDeviceProtocol
do
	show_file "/sys/kernel/config/usb_gadget/linux/$name"
done

printf '=== USB regulators ===\n'
for regulator in /sys/class/regulator/*
do
	[ -d "$regulator" ] || continue
	name=$(cat "$regulator/name" 2>/dev/null || true)
	case "$name" in
		*vddvbus*|*vbus*|*VBUS*|*otg*|*OTG*)
			printf '%s %s ' "${regulator##*/}" "$name"
			for attr in state status microvolts min_microvolts max_microvolts
			do
				value=$(cat "$regulator/$attr" 2>/dev/null || true)
				printf '%s=%s ' "$attr" "${value:-<missing>}"
			done
			printf '\n'
			;;
	esac
done

printf '=== kernel USB configuration ===\n'
if [ -r /proc/config.gz ]; then
	gzip -dc /proc/config.gz 2>/dev/null |
		grep -E 'CONFIG_(USB_DWC3|USB_ROLE_SWITCH|USB_GADGET|USB_CONFIGFS|TYPEC|EXTCON)' |
		sort
fi

printf '=== filtered kernel log ===\n'
dmesg 2>/dev/null |
	grep -Ei 'dwc3|usb role|role switch|typec|extcon|vddvbus|vbus|otg' |
	tail -n 200 || true

printf '=== done ===\n'
