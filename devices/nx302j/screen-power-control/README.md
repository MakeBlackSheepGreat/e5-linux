# NX302J 屏幕“充电·插电自动启动”后端适配

本目录只提供屏幕设置项的后端增量，复用原生 `e5-charge` RPC 与启动门控
`/etc/rc.d/S08nx-charge-mode`。本模块只查询和写入唯一的 `e5-charge` 对象。

## 合同

屏幕设置项使用以下固定合同。

| 字段 | 值 |
|---|---|
| `id` | `charge_auto_start` |
| 兼容 id | `power_on` |
| 类型 | JSON boolean |
| 标签 | `充电·插电自动启动` |
| 语义 | 充电启动时跳过等待，直接进入正常系统 |

读取时只查询 `e5-charge.get`。模块要求返回合法的充电阈值、`power_on`、
`nx_gate`、`supported` 和 `available`，字段缺失或类型错误时失败关闭。

写入前重新读取 `enabled/start/stop/power_on`，再通过
`e5-charge.configure` 原样提交当前阈值和目标
`power_on`。该字段沿用 `charge-rpc` 的规则：值发生变化时写入
`power_on` 并认领 `nx_gate=1`。

写入后通过 `e5-charge.get` 回读。任一项不一致时执行失败回滚：

1. 以原 `enabled/start/stop/power_on` 再次调用同一 `configure`。
2. 通过 `uci set e5-charge.main.nx_gate=0|1` 和 `uci commit
   e5-charge` 恢复 `configure` 没有直接暴露的原启动门控归属。
3. 再次通过 `e5-charge.get` 回读，要求字段、目标值和 `nx_gate` 全部恢复。

回滚结果单独放在 `rollback` 中。原始错误保留在顶层 `error`，回滚失败不会
被覆盖。

## 读取结果

成功读取返回 `ok: true`。启动门控缺失或充电策略不可用时继续返回可显示的
当前值，同时给出 `available: false` 和稳定错误码。界面应当将该项显示为
只读或禁用，不能把不可用状态显示成可写开关。

可用性必须同时满足 `supported=true`、`available=true` 与可执行启动门控。
读取与写入采用相同的错误优先级：启动门控缺失先报告
`screen_power_boot_gate_missing`；门控在位但充电后端不可用时仍报告
`screen_power_unavailable` 并拒绝写入。

主要错误码：

| 错误码 | 含义 |
|---|---|
| `screen_power_invalid` | POST 字段或布尔类型无效 |
| `screen_power_unsupported` | 当前 RPC 策略不支持该板型 |
| `screen_power_unavailable` | `e5-charge` 不可用 |
| `screen_power_boot_gate_missing` | 启动门控缺失，写入失败关闭 |
| `screen_power_source_conflict` | 配置多个兼容对象时返回状态不一致（默认不启用） |
| `screen_power_policy_invalid` | 阈值、布尔字段或状态类型不符合合同 |
| `screen_power_write_failed` | RPC 异常或结果不是合法成功对象 |
| `screen_power_readback_failed` | 写入后无法读取 |
| `screen_power_readback_mismatch` | 写入后目标值或 `nx_gate` 不一致 |
| `screen_power_rollback_failed` | 原策略回写失败 |
| `screen_power_gate_restore_failed` | 启动门控归属恢复失败 |

## Python 接口

```python
from screen_power_control import (
    ScreenPowerControl,
    UbusChargeRpc,
    post_settings,
)

control = ScreenPowerControl(UbusChargeRpc())
read = control.read()
result = control.write(True)
status, payload = post_settings({"id": "charge_auto_start", "value": True}, control)
```

`UbusChargeRpc` 使用固定 argv，并将紧凑 JSON 作为 `ubus call` 的最后一个
参数传入，不经过 shell。`ScreenPowerControl` 支持注入 RPC、门控检查函数和
门控恢复函数，测试不需要访问真机。

设备端也可直接执行只读检查：

```sh
python3 /opt/nx-e5/screen-power-control.py --read
```

受控写入命令为：

```sh
python3 /opt/nx-e5/screen-power-control.py --set 1
python3 /opt/nx-e5/screen-power-control.py --set 0
```

本次没有部署或执行上述写入命令。

## 主会话集成点

1. 在 `tools/nx-display/nx-api.uc` 的 `/settings/screen` GET 分支追加
   `control.read()["item"]`。建议通过固定 helper 路径调用本模块的 JSON CLI，
   避免 ucode 重复实现事务和回滚。
2. 在 POST 分支将 `charge_auto_start` 交给
   `post_settings({"id":..., "value":...}, control)`，保留现有 `lang` 到上游
   `nxupstream.py` 的路径和 `/settings/charge` 的其他充电设置。
3. 将本模块加入 `tools/nx-display/build_native_ui.py` 的产物清单，可安装为
   `/opt/nx-e5/screen-power-control.py`，权限 `0755`。
4. 部署后先只读核对 GET，再在独立受控会话中分别测试开、关、失败回滚和重启
   后的 `nx_gate`/`power_on` 持久化。

## 离线测试

在仓库根目录执行：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/screen-power-control -p 'test_*.py' -v
```

测试使用内存 RPC 与临时门控回调，不连接设备，不执行 `ubus`、`uci`、服务重载、
重启或设备写入。

## 真机只读证据

2026-12-18 经 `tools/nx302j-ssh.ps1` 只读检查：

| 项目 | 当前值 |
|---|---|
| `boot_id` | `26b05348-7e51-49d7-9f9a-f196e75a1a30` |
| 内核 | `6.18.54-nx302j-lts3` |
| `/etc/rc.d/S08nx-charge-mode` | 不存在 |
| UCI `e5-charge.main.power_on` | `0` |
| UCI `e5-charge.main.nx_gate` | 未设置 |
| RPC `power_on` | `false` |
| RPC `nx_gate` | `false` |
| RPC 阈值 | `70/80` |
| 电池 | `92%`，`Not charging`，`stopped=true`，原因 `limit` |

`e5-charge.get` 是唯一充电 RPC 入口。该只读检查没有执行写入、
重启或服务重载。

## 剩余风险

- 当前设备没有启动门控，因此模块会正确返回
  `screen_power_boot_gate_missing`。在门控服务和充电启动检测未部署、未实机
  验收前，该设置不可写。
- 正常写入和失败回滚只有离线测试，没有在真机执行。启动门控是否真的改变
  LK/内核接收到的 charger boot 行为仍需重启级验收。
- 快照读取发生在 `charge-rpc` 写锁之外。其他进程若在快照与 `configure`
  之间修改阈值，本模块可能以快照值覆盖该并发修改。后续可增加设备端
  compare-and-configure 接口。
- `charge-rpc` 没有暴露清除 `nx_gate` 的 configure 字段，因此故障回滚使用
  受限 UCI 写入恢复归属。必须保留该写入的两步回读，不能把 `configure`
  成功响应当成完整持久化成功。
- 本次未部署、未重载设备服务、未提交代码；候选包与离线测试见
  `charge-boot-gate/` 和 `charge-rpc/`。
