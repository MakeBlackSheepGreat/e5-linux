# NX302J Android 单次自动返回模块

本模块是 `android_once` 的 Android B 侧返回代理。OpenWrt 的 `nx-handoff-sync` 会把 `/run/e5linux/android-once` 镜像到 Linux 根的 `/etc/e5linux/android-once`。本模块在 Android B 完成启动后只读检查该请求，再把 32 字节 Linux A 试启动模板写入 `misc[0x800:0x820]` 并重启。

## 行为边界

- 仅接受 Android B、型号 `NX302J`、板型 `ums9620_2h10`。
- 仅在 Linux 根 `default-boot=linux` 且持久 `android-once` 请求有效时动作。
- 只读挂载候选设备 `/dev/block/by-name/e5root`、`/dev/block/by-name/linux_root` 或 `/dev/block/sda77`。
- 只改 `misc` 首页的 32 字节控制记录；同页其余 4064 字节保持不变。读写分区使用 `dd bs=4096`。
- 不写 `boot_b`、不修改默认意图、不标记 Linux A `successful=1`。
- `request_id` 写入 `/data/adb/nx302j-boot-return/consumed` 后才重启，因此 Linux 启动失败回退 Android 时不会重复抢启动。
- 默认在 `sys.boot_completed=1` 后等待 20 秒。可在 root shell 写入 `/data/adb/nx302j-boot-return/delay` 调整，最大 120 秒；创建 `disable` 可停止本次自动返回。

## 安装

当前共享安装器尚未包含此模块。离线候选集成后，可在 Android root shell 中把模块目录复制到 Magisk 模块路径后重启：

```sh
dest=/data/adb/modules/nx302j_boot_return
mkdir -p "$dest"
cp module.prop customize.sh service.sh nx-android-return.sh "$dest/"
chmod 0755 "$dest/customize.sh" "$dest/service.sh" "$dest/nx-android-return.sh"
chmod 0644 "$dest/module.prop"
```

正式发行前应把本目录接入 NX302J 安装器和 Magisk 模块打包流程，不能依赖手工复制。

## 验证

- 离线：`python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/boot-compat -p "test_boot_return.py" -v`
- 真机：安装模块后从 OpenWrt 执行 `arm android-once`，确认持久请求存在，再受控重启并同时保存 Android B `sys.boot_completed=1`、代理 `consumed`、新 OpenWrt boot ID 和最终 `2f/1e` 页面。
