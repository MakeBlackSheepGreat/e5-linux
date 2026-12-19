# NX302J 充电 RPC 兼容增量

## 基线与范围

- 对照基线为 `e5-linux` `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`，日期 2026-12-15。
- `mu300-charge` 对照基线为 `mu300-linux` `981ae59a53cfd1a8b2f9b60502170ec30dcff35f`。
- 本目录只提供可集成增量、离线测试和审计记录。
- 集成目标仍使用原 RPC 对象 `e5-charge`、`mu300-charge`，以及原五个文件路径。
- 现有 Web 卡片、屏幕充电策略、暂停、恢复、临时充满、阈值和 UCI 配置继续保留。

集成目标路径与权限保持如下。

| 路径 | 模式 | 生成的 SHA256 |
|---|---:|---|
| `opt/nx-e5/nx-charge.uc` | 0644 | `27a3827cc9716fdec886e180454d3f654e28b8fb1ec44971ad4456341e4ccf3a` |
| `usr/libexec/rpcd/e5-charge` | 0755 | `bd957c205a0c860f9d163e1a5b56235f8d50953c45b8bd752d5cfad3411e6512` |
| `usr/libexec/rpcd/mu300-charge` | 0755 | `37fa9a04e995014d54e312942d776cb31e97ff2774790992da9d5f529b2218ee` |
| `usr/share/rpcd/acl.d/luci-app-nx-charge.json` | 0644 | `b43efbac016aa828d7cf23f3b13bc04d339c80b35bf8ba94f1bd32955dc1e359` |
| `www/luci-static/resources/mu300/charge.js` | 0644 | `6175a4ecd9cda5b5fa01f4d2cb1600dea232a59e89463ffc68b11e5c220b0f01` |

原始 NX 策略 SHA256 为 `e80c14c129e3914cb28401e9076e1ca1f9920f8f4c6fd7c54b15bf4622189860`。

## 上游实际合同

| 对象 | 方法 | 读 ACL | 写 ACL |
|---|---|---|---|
| `e5-charge` | `get`, `configure`, `full_once` | `get` | `configure`, `full_once` |
| `mu300-charge` | `get`, `configure`, `full_once`, `pause`, `resume` | `get` | `configure`, `full_once`, `pause`, `resume` |

两个上游对象的 `configure` 均声明 `enabled`、`start`、`stop`、`power_on`。
`/usr/libexec/e5-charge status` 是守护进程诊断命令，ubus 对象没有声明 `status` 方法。

| 参数 | 上游语义 | NX 映射 |
|---|---|---|
| `enabled` | 0 或 1 | 原值使用 UCI `mu300-charge.main.enabled` |
| `start` | 20 至 95 | 原值使用 NX 恢复阈值 |
| `stop` | 50 至 100 | 原值使用 NX 停止阈值 |
| `start < stop` | 必须满足 | 不满足返回 `charge_threshold_order` |
| `power_on` | 可省略，值为 0 或 1 | 省略或与当前值相同时保留现有 NX 启动门控 |

`e5-charge.get` 的上游常见字段为 `ok`, `available`, `capacity`, `current_ma`, `status`, `online`, `stopped`, `enabled`, `power_on`, `start`, `stop`, `full_once`。

`mu300-charge.get` 额外提供 `supported`, `paused`, `reason`, `pending`。NX 当前响应包含两组字段，并继续提供 `nx_gate` 与 `charge_type`。

| 字段 | JSON 类型 | 说明 |
|---|---|---|
| `ok`, `available`, `online`, `enabled`, `power_on`, `full_once`, `stopped`, `paused`, `supported`, `pending`, `nx_gate` | boolean | 上游与 NX 读取字段 |
| `start`, `stop` | integer | 上游与 NX 阈值 |
| `capacity` | integer 或 null | 电量不可读时为 null |
| `current_ma` | number 或 null | 电流毫安值 |
| `status`, `reason`, `charge_type` | string | 硬件状态和 NX 策略附加信息 |

| 错误码 | 上游含义 | NX 增量语义 |
|---|---|---|
| `charge_invalid` | 类型、缺失参数、范围或未知方法不合法 | RPC helper 在持锁和写入前拒绝 |
| `charge_threshold_order` | `start >= stop` | 与上游一致 |
| `charge_unavailable` | 硬件、服务或启动门控不可用 | 写操作继续失败关闭，`get` 改为返回状态 |
| `charge_busy` | 另一个写操作持锁 | 仅写操作在 `flock` 冲突时返回 |
| `charge_save_failed` | UCI 保存或提交失败 | 原策略保留 |
| `charge_reload_failed` | 上游服务重载失败 | NX 同步执行策略，没有独立重载阶段 |
| `charge_apply_failed` | 驱动应用或回读失败 | 原策略保留，提交后失败带 `saved: true` |
| `charge_state_failed` | 运行状态文件写入失败 | 原策略保留 |
| `charge_readback_failed` | 配置回读不一致 | 原策略保留 |

## 实际 NX 差异

| 项目 | 已部署 NX 行为 | 兼容增量 |
|---|---|---|
| ACL | 读仅授予 `e5-charge.get`。写授予 `e5-charge.configure/full_once` 和 `mu300-charge.pause/resume` | 增加 `mu300-charge.get/configure/full_once`，同时保留原 `e5-charge` 权限 |
| 不可用时 `get` | 策略在动作分支前执行 `if (!available()) die('charge_unavailable')` | `get` 返回 `ok: true`, `available: false`，与两个上游读取路径一致 |
| `get` 并发 | 原 helper 对 `get` 也使用非阻塞写锁，屏幕或保存持锁时可能得到 `charge_busy` | `get` 直接只读执行，写操作继续使用 `/run/mu300-charge.lock` |
| 附加字段 | helper 拒绝任何未声明字段 | `configure` 只消费四个合同字段，其他字段安全忽略，与上游实现一致 |
| 参数错误 | 部分类型错误先进入策略，锁被占用时可能先返回忙 | helper 在持锁前验证类型、缺失字段、范围和阈值顺序 |
| `configure.power_on` | 发送不同值固定返回 `charge_unavailable` | 启动门控存在时写入 `power_on` 并设置 `nx_gate=1`，门控缺失时失败关闭 |
| 临时充满 | 使用 `set full_once 1` | 保留，并继续清除手动暂停 |
| 暂停和恢复 | 分别使用 `set paused 1/0` | 保留 |

`power_on` 变化只在明确不同时认领 `nx_gate`。现有 Web 卡片保存阈值时会重发当前 `power_on`，该值相同，不会改变原来的插电启动行为。

畸形 JSON 或非对象请求继续统一返回 `charge_invalid`，保留现有 NX 入口防护。上游 `e5-charge` 会把 JSON 解析异常归到 `charge_unavailable`，原 `mu300-charge` shell 包装对 `get` 不读取标准输入。

## UFI Panel 报错的可能链路

本轮没有取得 UFI Panel APK、请求抓包或已认证的实机 `ubus` 调用，无法证明用户看到的错误对应哪一条请求。本地代码给出以下可直接核验的差异。

1. UFI Panel 若读取 `mu300-charge.get`，已部署 ACL 没有读权限，rpcd 可能在进入 helper 前拒绝。
2. UFI Panel 若调用 `mu300-charge.configure` 或 `mu300-charge.full_once`，已部署 ACL 没有写权限。
3. 充电节点未就绪、设备文件暂时缺失或板型判断失败时，原 NX `get` 返回错误，上游 `get` 返回 `available: false` 的状态对象。
4. 屏幕、周期策略或保存请求持锁时，原 NX `get` 可能返回 `charge_busy`，两个上游的 `get` 均不取写锁。
5. App 若附带版本、卡槽、缓存或其他额外字段，原 NX helper 返回 `charge_invalid`，上游实现忽略这些字段。
6. App 若在 `configure` 中发送不同的 `power_on`，原 NX 策略固定返回 `charge_unavailable`。

ACL 是否触发 rpcd 拒绝取决于 UFI Panel 实际建立的会话权限。root 或通配权限会话可能绕过该差异，后续必须用 App 原始请求或受限只读会话确认。

## 文件与集成

- `charge-dispatch.uc` 是新的共享 rpcd helper 模板，方法表仍从原 `charge-stage.py` 生成结果继承。
- `stage.py` 提供与现有 `charge-stage.py` 相同的 `files(policy)` 接口，返回原五个目标路径。
- `test_charge_rpc.py` 直接读取本地上游源码、已部署归档和当前 NX 生成逻辑，执行 helper 与策略的离线兼容测试。

主会话可在生成管理中委托本模块。

```python
import runpy

native = runpy.run_path(str(ROOT / "tools/nx-display/build_native_ui.py"))
charge_rpc = runpy.run_path(
    str(ROOT / "e5-linux/devices/nx302j/charge-rpc/stage.py")
)
include(charge_rpc["files"](native["charge_policy"]()))
```

当前 `tools/nx-display/build_c13_management.py` 第 73 行仍调用原 `charge-stage.py`。本分工没有修改该文件，也没有修改 `charge-stage.py`、`charge-dispatch.uc` 或旧归档。

`stage.py` 对原策略执行两处精确文本替换，找不到唯一匹配时直接报错。上游策略变化会停止生成，避免静默套用旧假设。

## 离线验证

环境为 Windows PowerShell、Python `3.11.15`、Node `24.11.1`。Windows 当前没有 `ucode` 可执行文件，测试使用现有 NX Node 策略 harness 和新增 helper harness。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s e5-linux/devices/nx302j/charge-rpc -p "test_*.py" -v
python -B tools/nx-display/test_nx_charge_main.py -q
```

结果如下。

| 测试集 | 结果 |
|---|---|
| `charge-rpc` 兼容测试 | 23/23 通过 |
| 原 NX 策略回归测试 | 12/12 通过 |

新增测试覆盖以下内容。

- 上游 ACL 并集、RPC 方法表和现有五文件路径。
- Web 卡片与已部署 `charge-rpc` 归档逐字节一致。
- `e5-charge` 与 `mu300-charge` 的 `list` 响应。
- 无锁 `get`、附加字段、可选 `power_on`、规范参数顺序。
- 布尔值、浮点值、缺失字段、越界、命令注入文本和阈值顺序。
- `charge_unavailable`, `charge_busy`, `charge_apply_failed` 与 `saved: true`。
- 不可用硬件上的 `get` 与写操作错误分离。
- `power_on` 映射、启动门控缺失、暂停、恢复和临时充满。
- helper 生成命令到 NX 策略的端到端回读。

## 实机只读状态

当前 Android 可读证据来自主会话的 ADB 只读确认。确认时手机运行 Android NX302J，槽位 `_b`，uptime 为 733 秒，USB 状态为 `charging,adb`。当前主机没有 COM9，也没有 USB NCM。

`192.168.77.1` 经 Tailscale 路由，不能作为 USB NCM 手机地址。此前把该地址当作手机 OpenWrt 得到的主机密钥和认证观察不构成手机身份证据。本回合没有连接该地址，也没有执行任何设备写入。

Linux OpenWrt 侧证据仍待复验。

- `ubus list e5-charge`
- `ubus call e5-charge get`
- `ubus call mu300-charge get`
- 当前 rpcd 会话 ACL
- `/etc/config/mu300-charge` 配置回读
- UFI Panel 调用时的 rpcd 日志

历史日志 `artifacts/logs/c13v3-session6-1217/cx60-recheck-1218.json` 和 `usb-bound-audit.txt` 只记录早期 Linux 试启动状态，不能证明当前 Android 状态，也不能证明当前 OpenWrt RPC 状态。

## 风险

- Node harness 验证生成语义，不能替代真实 `ucode`、rpcd JSON 协议、ubus ACL 和 UFI Panel 会话测试。
- ACL 缺项对实际错误的影响取决于 UFI Panel 是否使用受限会话。
- 每次 `configure.power_on` 变化要求 `/etc/rc.d/S08nx-charge-mode` 可执行。门控缺失时返回 `charge_unavailable`，避免假报启动策略已生效。
- 无锁 `get` 依赖 NX 现有 UCI commit 和状态文件原子替换。写操作仍由同一 `/run/mu300-charge.lock` 串行化。
- 当前 Android 状态可读，Linux OpenWrt 待复验。集成后先在 Linux 会话中执行只读 `ubus list/get` 和 ACL 回读，再进行受控的充电参数写入验收。
