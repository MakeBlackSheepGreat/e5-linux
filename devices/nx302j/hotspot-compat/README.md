# NX302J 热点兼容层（标准 UCI/netifd 迁移版）

本目录当前安装标准 UCI/netifd 热点后端，不再把 NX302J 独立 `hostapd.wlan0` 作为活动所有者。

## 当前设计

- `hotspot-standard-uci.uc` 安装为 `/usr/libexec/unisoc-modem/hotspot.uc`，读取标准 `wireless.radio0` 与 `wireless.default_radio0`，保留目标离线根现有 SSID、信道、频宽、国家码、加密和密钥。
- 读写路径使用标准 UCI 与 `network.wireless status`，启停和编辑通过 `uci commit wireless` 加 `wifi reload` 完成；不写 `hostapd` 运行文件。
- 复用同一 ubus 连接，错误路径调用 `bus.disconnect()` 释放。
- Wi-Fi 休眠由上游事件驱动 `unisoc-wifi-sleep` 拥有；本目录的 `hotspot.uc` 只保留为明确弃用、失败关闭的兼容模板，不执行任何 ubus、UCI 或服务操作。
- 旧 `/opt/nx-e5/nx-hotspot.uc` 与 `nx-wifi-watch.uc` 仅作为旧运行时兼容输入保留，活动启动链不再拉起轮询 watcher。

## 关键文件

| 文件 | 作用 |
|---|---|
| `hotspot-standard-uci.uc` | 活动标准 UCI/netifd 热点后端模板 |
| `hotspot.uc` | 已弃用的独立 hostapd 兼容模板，失败关闭 |
| `hotspot-rpc.uc`、`nxhotspot` | rpcd 脱敏状态与受控 set/update 适配 |
| `stage.py` | 安装标准后端及可选 LuCI 补丁 |
| `test_hotspot_compat.py` | 标准 UCI 合同、ubus 连接复用与错误释放、UFI 映射测试 |
| `test_stage.py` | 离线根安全、幂等、LuCI 补丁与迁移测试 |
| `ucode_harness.cjs` | Node 离线逻辑桩，支持 UCI get_all/delete 与 ubus 计数 |

## 运行边界

- `wifi_sleep_get/set` 由 `mu300dash` 直接转发到 `/usr/libexec/unisoc-modem/wifi-sleep`。
- `nx-wifi-watch.uc` 不再启动，`nx-launch-session` 和 `nxpages.py` 已移除旧 watcher 分支。
- 真实设备验收仍需在授权后完成：冷启动、热点启停、改名改密、DHCP、自动回退与 Wi-Fi 休眠唤醒。
