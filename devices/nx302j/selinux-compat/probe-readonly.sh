#!/bin/sh
# Read-only SELinux inventory for a booted NX302J Linux root.
# Run this only from a verified NX302J Linux session (USB NCM or console).
# It never mounts filesystems, loads policy, changes modes, or writes to sysfs.
set -u

section() {
	printf '\n=== %s ===\n' "$1"
}

show_file() {
	printf '%s=' "$1"
	if [ -r "$1" ]; then
		tr '\n' ' ' <"$1" 2>/dev/null || true
	else
		printf '<missing-or-unreadable>'
	fi
	printf '\n'
}

show_tool() {
	if command -v "$1" >/dev/null 2>&1; then
		printf '%s=%s\n' "$1" "$(command -v "$1" 2>/dev/null)"
	else
		printf '%s=<missing>\n' "$1"
	fi
}

section identity
show_file /proc/sys/kernel/hostname
show_file /proc/sys/kernel/osrelease
show_file /proc/sys/kernel/random/boot_id
show_file /etc/e5/device-profile
show_file /etc/openwrt_release
show_file /etc/e5/build.json
uname -a 2>&1 || true
cat /proc/version 2>&1 || true
cat /proc/cmdline 2>&1 || true

section filesystems_and_mounts
grep -Ei 'selinux|securityfs' /proc/filesystems 2>/dev/null || true
grep -Ei 'selinux|securityfs' /proc/mounts 2>/dev/null || true

section selinuxfs
if [ -e /sys/fs/selinux ]; then
	ls -ld /sys/fs/selinux 2>&1 || true
	ls -la /sys/fs/selinux 2>&1 || true
else
	printf '/sys/fs/selinux=<missing>\n'
fi
show_file /sys/fs/selinux/enforce
show_file /sys/fs/selinux/policyvers
show_file /sys/fs/selinux/status
show_file /sys/fs/selinux/checkreqprot
if [ -e /sys/fs/selinux/policy ]; then
	printf '/sys/fs/selinux/policy=present\n'
	ls -l /sys/fs/selinux/policy 2>&1 || true
else
	printf '/sys/fs/selinux/policy=<missing>\n'
fi

section securityfs_and_lsm
if [ -e /sys/kernel/security ]; then
	ls -ld /sys/kernel/security 2>&1 || true
else
	printf '/sys/kernel/security=<missing>\n'
fi
show_file /sys/kernel/security/lsm
if [ -d /sys/module/selinux ]; then
	printf '/sys/module/selinux=present\n'
	if [ -d /sys/module/selinux/parameters ]; then
		ls -la /sys/module/selinux/parameters 2>&1 || true
		for parameter in /sys/module/selinux/parameters/*
		do
			[ -e "$parameter" ] || continue
			show_file "$parameter"
		done
	fi
else
	printf '/sys/module/selinux=<missing>\n'
fi

section selinux_userspace
for tool in getenforce setenforce sestatus selinuxenabled semodule semodule_package checkpolicy restorecon load_policy setfiles matchpathcon auditctl ausearch aureport
do
	show_tool "$tool"
done
if command -v getenforce >/dev/null 2>&1; then
	printf 'getenforce-output='
	getenforce 2>&1 || true
fi
if command -v sestatus >/dev/null 2>&1; then
	sestatus 2>&1 || true
fi
if command -v busybox >/dev/null 2>&1; then
	busybox --list 2>/dev/null | grep -Ei 'selinux|getenforce|setenforce|restorecon' || true
fi
for file in /usr/sbin/getenforce /usr/bin/getenforce /sbin/getenforce /bin/getenforce \
	/usr/sbin/setenforce /usr/sbin/semodule /usr/sbin/checkpolicy /usr/sbin/restorecon
do
	if [ -e "$file" ]; then
		ls -l "$file" 2>&1 || true
	fi
done
for pattern in libselinux.so\* libsepol.so\* libaudit.so\*
do
	find /lib /usr/lib -maxdepth 3 -name "$pattern" -print 2>/dev/null || true
done

section kernel_config
config_source=
if [ -r /proc/config.gz ]; then
	config_source=/proc/config.gz
elif [ -r "/lib/modules/$(uname -r 2>/dev/null)/config" ]; then
	config_source="/lib/modules/$(uname -r 2>/dev/null)/config"
elif [ -r "/boot/config-$(uname -r 2>/dev/null)" ]; then
	config_source="/boot/config-$(uname -r 2>/dev/null)"
fi
if [ -n "$config_source" ]; then
	printf 'config-source=%s\n' "$config_source"
	if [ "$config_source" = /proc/config.gz ]; then
		gzip -dc /proc/config.gz 2>/dev/null
	else
		cat "$config_source" 2>/dev/null
	fi | grep -E '^(# )?CONFIG_(SECURITY|AUDIT|LSM|DEFAULT_SECURITY|NETWORK_SECMARK|SECCOMP)' |
		sort
else
	printf 'config-source=<missing>\n'
fi

section packages
if [ -r /lib/apk/db/installed ]; then
	sed -n 's/^P://p' /lib/apk/db/installed 2>/dev/null |
		grep -Ei 'selinux|sepol|policycoreutils|audit|checkpolicy|restorecond' ||
		printf '<no matching apk packages>\n'
else
	printf '/lib/apk/db/installed=<missing>\n'
fi
show_file /etc/apk/world
if command -v apk >/dev/null 2>&1; then
	apk info 2>/dev/null | grep -Ei 'selinux|sepol|policycoreutils|audit' ||
		printf '<apk info: no matching package>\n'
fi
if [ -r /var/lib/dpkg/status ]; then
	awk '/^Package:/{name=$2} /^Status: install ok installed/{print name}' \
		/var/lib/dpkg/status 2>/dev/null |
		grep -Ei 'selinux|sepol|policycoreutils|audit' ||
		printf '<no matching dpkg packages>\n'
fi

section policy_and_labels
for file in /etc/selinux /etc/selinux/config /etc/selinux/targeted \
	/usr/share/selinux /sys/fs/selinux/policy
do
	if [ -e "$file" ]; then
		ls -ld "$file" 2>&1 || true
	else
		printf '%s=<missing>\n' "$file"
	fi
done
if command -v getfattr >/dev/null 2>&1; then
	getfattr -n security.selinux /bin/busybox 2>&1 || true
fi

section boot_hooks
grep -R -n -Ei 'selinux|setenforce|getenforce|restorecon' \
	/etc/init.d /etc/rc.d /etc/profile /etc/profile.d 2>/dev/null |
	head -n 200 || true

section logs
if command -v dmesg >/dev/null 2>&1; then
	dmesg 2>/dev/null |
		grep -Ei 'selinux|avc|lsm|audit|securityfs|selinuxfs' |
		tail -n 200 || true
fi
if command -v logread >/dev/null 2>&1; then
	logread 2>/dev/null |
		grep -Ei 'selinux|avc|lsm|audit|securityfs|selinuxfs' |
		tail -n 200 || true
fi
if [ -d /var/log ]; then
	grep -R -n -Ei 'selinux|avc|lsm|audit|securityfs|selinuxfs' /var/log 2>/dev/null |
		tail -n 200 || true
fi

printf '\n=== done ===\n'
