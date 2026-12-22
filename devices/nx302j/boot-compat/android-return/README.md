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

正式 NX302J 安装包会把本目录打包为 `files/nx302j-boot-return.zip`。通过
`OpenWrt-Installer.py --part` 或 `--reinstall-part` 安装时，安装器在 Android
root 阶段调用 Magisk 的 `--install-module` 自动安装返回模块，后续 Android B
启动会自动执行 `service.sh`。更新 Linux 根不会修改 Android 用户数据中的模块。

调试时仍可在 Android root shell 中手工安装模块目录后重启：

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
- 真机：安装模块后从 OpenWrt 执行 `arm android-once`，确认持久请求存在，再受控重启并同时保存 Android B `sys.boot_completed=1`、代理 `consumed`、新 OpenWrt boot ID 和最终 `2f/9e` 页面。
