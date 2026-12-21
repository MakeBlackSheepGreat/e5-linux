#!/system/bin/sh
MODDIR=${0%/*}
if [ -x /data/adb/magisk/busybox ]; then
    export PATH="/data/adb/magisk:/system/bin:/system/xbin:$PATH"
    exec /data/adb/magisk/busybox sh "$MODDIR/nx-android-return.sh"
fi
exec /system/bin/sh "$MODDIR/nx-android-return.sh"
