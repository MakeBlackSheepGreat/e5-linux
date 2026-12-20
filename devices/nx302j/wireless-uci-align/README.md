# NX302J 标准 UCI wireless 状态对齐（迁移说明）

本目录保留离线只读投影、桥接模块和测试，用于核对目标根现有无线字段。活动实现已迁移到标准 UCI/netifd 热点后端和上游 `unisoc-wifi-sleep`。

## 当前行为

- `wireless_uci_align.py` 仍只解析只读探针、评估风险并生成非运行审计投影；不调用 ubus、UCI、`wifi reload` 或任何设备命令。
- 本目录的旧探针评估仍用于历史样本核对；活动标准后端和自己的 UCI 合同由 `hotspot-compat/hotspot-standard-uci.uc` 与 `hotspot-compat` 测试验证。
- 现有字段投影继续保留目标根的 SSID、信道、频宽、国家码和加密值，不把上游默认信道 149 强行覆盖到当前信道 36。
- `nx_wireless_uci_bridge.uc` 仍是只读兼容桥接候选，不注册或替换真实 `network.wireless`，不伪造 UCI 写入。

## 注意

真实部署后应以 `ubus call network.wireless status '{}'`、`uci show wireless` 和 `hostapd.wlan0 get_status` 为准。离线投影只用于审计与测试，不能替代真实冷启动、回退和 DHCP 验收。
