# NX302J 热点板级扩展（标准 UCI/netifd 迁移版）

本目录区分上游热点合同与 NX302J 私有扩展，避免覆盖上游模块。

## 所有权边界

- `/usr/libexec/unisoc-modem/hotspot.uc` 与 `e5-linux@e12e6b0` 的上游 Git blob 逐字节一致，仅包含 23 行 `config(c)` 与 `set(c,on,run)`。上游 `dash.uc`、信息屏 `api.uc` 和 `hotspot` 可执行继续导入该路径。
- `hotspot-standard-uci.uc` 安装为独立板级模块 `/usr/libexec/nx302j/hotspot-uci.uc`，权限 `0644`。它保留 NX302J 的 `snapshot`、`update`、`ufi_fields`、`ufi_action`、`runtime`、`status`、`sleep_status`、`sleep_set` 以及输入校验，并读取标准 `wireless.radio0` 与 `wireless.default_radio0`。
- 板级读写路径使用标准 UCI 与 `network.wireless status`，启停和编辑通过 `uci commit wireless` 加 `wifi reload` 完成；不写 `hostapd` 运行文件。
- `stage.py` 不再输出或补丁 `/usr/share/e5-infoscreen/api.uc`，并校验 `/usr/share/ucode/e5/dash.uc` 保持上游原字节。离线根若包含可精确识别的旧 NX 补丁，会恢复为上游字节，其他内容拒绝。
- 上游 LuCI 无线页面 `www/luci-static/resources/view/network/wireless.js`、`luci-mod-network.json` 菜单和 ACL 保持干净根原字节，不再注入 `nxhotspot` 伪造设备或额外管理页。
- 旧 `nxhotspot` rpcd 入口、`hotspot-rpc.uc`、`nx-hotspot.js` 与 `luci-app-nx-hotspot.json` 已删除；离线 staging 遇到带精确旧标记的残留会清理，遇到未知内容会在写入前拒绝。
- 已有离线根中位于上游路径的旧 NX `hotspot-standard-uci.uc` 模板只有在命中已知模板哈希时才迁移为上游 23 行原文件；未知内容在写入前拒绝。
- 复用同一 ubus 连接，错误路径调用 `bus.disconnect()` 释放。
- Wi-Fi 休眠由上游事件驱动 `unisoc-wifi-sleep` 拥有。
- 旧 `/opt/nx-e5/nx-hotspot.uc` 已无 LuCI、UFI 或 rpc 运行消费者，保留在 `tools/nx-display/` 仅作历史测试；`build_native_ui.py` 不再打包它。

## 关键文件

| 文件 | 作用 |
|---|---|
| `hotspot-standard-uci.uc` | 安装到 `/usr/libexec/nx302j/hotspot-uci.uc` 的板级标准 UCI/netifd 扩展模板 |
| `stage.py` | 安装上游 `hotspot.uc` 原字节、独立板级模块并清理旧 NX LuCI/rpcd 残留 |
| `test_hotspot_compat.py` | 标准 UCI 合同、ubus 连接复用与错误释放、UFI 映射测试 |
| `test_stage.py` | 上游字节、所有权隔离、旧模板/旧 API 补丁迁移与离线根安全测试 |
| `ucode_harness.cjs` | Node 离线逻辑桩，支持 UCI get_all/delete 与 ubus 计数 |

## 运行边界

- `wifi_sleep_get/set` 由 `mu300dash` 直接转发到 `/usr/libexec/unisoc-modem/wifi-sleep`。
- `nx-wifi-watch.uc` 不再启动，`nx-launch-session` 和 `nxpages.py` 已移除旧 watcher 分支。
- 真实设备验收仍需在授权后完成：冷启动、热点启停、改名改密、DHCP、自动回退与 Wi-Fi 休眠唤醒。
