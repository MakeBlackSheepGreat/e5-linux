# NX302J overlay

本目录只保留上游公共实现无法直接覆盖的 NX302J 板级差异。

- `etc/hotplug.d/iface/10-e5-usb0`：基于上游
  `openwrt/overlay/etc/hotplug.d/iface/10-e5-usb0`，在
  `ip link set usb0 master br-lan` 前无条件增加
  `ip link set dev usb0 up`。这是 NX302J 安装版本相对 `e5-linux@e12e6b0`
  该脚本的唯一差异；脚本没有 `down` 路径，也不通过 netifd `ports` 接管
  `usb0`。
- `e5-sms-receive`：基于上游 `openwrt/overlay/usr/libexec/e5-sms-receive`，
  仅增加 ModemManager/Unisoc 无卡错误归一化。NX302J 的 `mmcli` 会返回
  `MobileEquipment.SimNotInserted` 或 `SIM not inserted` 文本，该覆盖将其转成
  `+CME ERROR: 10`，使 `read_card()` 将空槽位标记为 absent。文件不包含旧运行栈路径。
- 私有 `call-notify`、`usr/libexec/rpcd/e5-cpu` 和 `e5-sms-send` 已删除，分别复用
  上游 `openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/call-notify`、
  `openwrt/luci-app-t551m/root/usr/libexec/rpcd/e5-cpu` 及其
  `cpu-control`、`openwrt/overlay/usr/libexec/e5-sms-send`。
