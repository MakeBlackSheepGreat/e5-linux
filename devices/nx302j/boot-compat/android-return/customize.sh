#!/system/bin/sh
# Magisk installer hook. Installing the module never changes boot control.

[ "$BOOTMODE" = true ] || abort '请在 Android 的 Magisk 应用内安装'
[ "$ARCH" = arm64 ] || abort '此模块仅支持 NX302J arm64'
[ "$(getprop ro.product.model)" = NX302J ] || abort '此模块仅适用于 NX302J'
[ "$(getprop ro.product.board)" = ums9620_2h10 ] || abort 'NX302J 主板不匹配'
[ "$(getprop ro.boot.slot_suffix)" = _b ] || abort 'NX302J 必须从 Android B 启动'

set_perm "$MODPATH/service.sh" 0 0 0755
set_perm "$MODPATH/nx-android-return.sh" 0 0 0755
ui_print '安装完成。仅在 Linux 根存在 android-once 持久请求时自动返回 OpenWrt。'
