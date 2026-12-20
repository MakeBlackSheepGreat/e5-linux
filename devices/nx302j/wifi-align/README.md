# NX302J Wi-Fi / 热点 OpenWrt 配置对齐（迁移说明）

本目录的离线检查和投影仍可运行，活动热点实现已迁移到标准 UCI/netifd 后端，Wi-Fi 休眠由上游 `unisoc-wifi-sleep` 服务拥有。

## 当前状态

- 活动热点模板为 `e5-linux/devices/nx302j/hotspot-compat/hotspot-standard-uci.uc`，读取并保留标准 `wireless.radio0` / `wireless.default_radio0` 当前值。
- `wifi_align.py` 仍只操作显式离线根并生成 `/etc/nx-wifi-align/` 审计文件；不访问设备、网络或服务。
- `wifi_align.py` 与 `probe-readonly.sh` 接受新的标准 UCI 热点标记 `NX302J_STANDARD_UCI_HOTSPOT_V1`，同时识别历史兼容标记。
- `/opt/nx-e5/nx-hotspot.uc` 只作为旧根兼容输入保留并已标记弃用；`nx-wifi-watch.uc` 不再启动。
- `wifi_sleep_get/set` 由 `mu300dash` 转发到上游 `$DASH/wifi-sleep`，由 `unisoc-wifi-sleep` 管理休眠与唤醒。

## 验收提示

离线测试通过后仍需在授权设备上验证标准 UCI/netifd 冷启动、热点启停、改名改密、DHCP、自动回退和休眠唤醒。不要把离线投影直接写入 `/etc/config/wireless`。
