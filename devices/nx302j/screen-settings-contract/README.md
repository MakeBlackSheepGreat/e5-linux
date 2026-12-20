# NX302J 屏幕设置（非音频/非蓝牙）合同与运行时桥

本目录是 11 项屏幕设置缺口的统一合同、离线测试和 `/opt/nx-e5` 集成入口。它不访问设备，不修改主 `stage.py`。

## 当前实现

| 屏幕控件 | 状态 | 实现 |
|---|---|---|
| `charge.power_on` | 条件可用 | 要求 `e5-charge.get` 报告 `supported=true`、`available=true`，且 `/etc/rc.d/S08nx-charge-mode` 可执行；缺门控返回 `screen_power_boot_gate_missing`，后端不可用返回 `screen_power_unavailable`，POST 必须取得完整 `power_on/nx_gate` 回读 |
| `system.default_boot` | 可读写（离线合同） | `screen-boot-control` → `nx-next-boot default-openwrt/android-switch`，支持 `linux` 兼容别名，写后读回 |
| `system.android_once` | 条件可用，可读写（离线合同） | 仅默认 OpenWrt 且无待执行请求时显示 `action`；否则降级 `info`；不自动返回、不安排重启 |
| `system.update_check` | 条件可用 | `VERSION`、`update`、`update-job` 已由共享 infoscreen 1.6.7 staging 提供；未配置 NX302J 专用 `update_url` 时仍安全返回 `update_source_missing`，不伪造更新源 |
| `notify.test` | 条件可用 | `screen-notify-control` 门控通道、真实音频/振动硬件和服务；不可用时保持 `info`，成功不声明物理出声/体感 |
| `usb.usb_role` | 可读写（离线合同，Host 需备用管理） | `screen-usb-role` 写 PMIC `usb_role_policy`，写后 GET 回读和失败回滚 |
| `usb.usb_host_boot` | 可读写（离线合同，Host 需备用管理） | 持久 `role_auto`；仅在后端报告主机能力、持久状态和回滚时开放 |
| `usb.usb_net_mode` | 可读写（有条件） | `screen-usb-network` 单所有者写 `set-net`；主机角色、策略冲突或无启动消费者时只读 |
| `usb.usb_net_scope` | 可读写（有条件） | 同上，完整 `mode/scope/auto` 三元组写后回读，失败恢复 |
| `usb.usb_net_auto` | 可读写（有条件） | 同上；`net_next` 与启动文件不一致时失败回滚 |
| `usb.usb_lan_auto` | 条件可写，其余只读 | 仅主机角色或已启用时开放；自动/设备角色且关闭时显示 `info` 和 `lan_auto_requires_host_role` |

`nx_screen_settings.py` 是实际 API 桥：

- 接管 `/api/settings/usb`、`/api/settings/system`、`/api/settings/notify`、`/api/settings/charge` 的 GET/POST。
- 读写前后都用 `contracts.py` 校验；主机/网络写回失败时核对恢复路径，不能证明恢复就返回失败和 `rollback_failed`。
- 将后端不支持的项转换成 `type=info`、`available=false`、`readonly=true`，避免上游前端把不可用项渲染成可点击开关。
- `system.android_switch` 旧入口只返回 `unsupported_setting`，避免与 `default_boot` 形成两条写入路径。

`source_audit.py` 对当前 `tools/nx-display` 与充电路由做只读静态审计，确认
`settings/charge` 经 `nx-charge-ui.uc` 进入单一 `e5-charge` 控制器；当前集成
状态同时由本表和 `runtime_adapter` 测试核对。

## 集成与部署顺序

所有生成器只操作离线 root，不刷写设备。构建根必须先包含 `stage.py` 产物和 `/opt/nx-e5` 原生运行时，然后依次执行：

```sh
python3 e5-linux/devices/nx302j/screen-usb-role/generate.py --root ROOT
python3 e5-linux/devices/nx302j/screen-usb-network/generate.py --root ROOT
python3 e5-linux/devices/nx302j/screen-settings-contract/generate.py --root ROOT
```

`screen-settings-contract/generate.py` 安装 `nx_screen_settings.py`、合同副本、boot/notify/power 适配模块，并只做两处增量补丁：

- `opt/nx-e5/nxpages.py`：导入 `nx_screen_settings` 并置于 `MODULES` 首位。
- `opt/nx-e5/nx-api.uc`：充电 GET 和 `power_on` POST 转发到 Python 桥，其他充电 POST 继续走原 native 路由。

部署前提：

- 主 staging 与原生运行时文件已就绪；三个生成器 `--check` 均为 0 退出码。
- USB 角色/主机切换会重新协商 Type-C 并中断当前 USB NCM SSH，只能在已准备 Wi-Fi 或串口管理通道的维护窗口验证；本轮未在真机切换。
- USB 网络模式/作用域写入需确认启动 initramfs 读取 `usb-boot.conf`，且验收时准备备用管理通道。
- `charge.power_on` 需先安装并验证可执行的 `/etc/rc.d/S08nx-charge-mode`，确认充电启动门控后才会从只读变为可写。
- `charge.power_on` 的 GET 仅在 `e5-charge` 报告 `supported/available` 且门控存在时显示为开关；写入成功必须包含完整回读，缺少回读、`power_on` 或 `nx_gate` 不等于目标值时按 `screen_contract_failed` 失败关闭。
- CPU 三项 `policy*_voltage_next` 属于上游 `e5-cpu` 合同，不经过本桥；显示条件为 `voltage_boot_writable=true` 且上游依赖已部署，`tools/nx-display/nx-voltage.uc` 的适配回归单独验证。

## 离线测试

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/screen-settings-contract -p "test_*.py" -v
```

测试覆盖 11 项请求/响应合同、未知错误、读回、恢复、USB 失败回滚、只读降级、boot 别名与单次 Android、通知门控、充电门缺省只读及生成器幂等和拒绝未知输入。
