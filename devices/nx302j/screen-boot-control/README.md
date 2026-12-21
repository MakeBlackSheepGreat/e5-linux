# NX302J 信息屏启动控制 API 适配

本目录实现信息屏“系统”分类中的两项后端合同：

| 屏幕项 | API 类型 | 请求 | helper 命令 |
|---|---|---|---|
| 默认启动系统 | `choice` | `{"id":"default_boot","value":"openwrt"}` | `default-openwrt` |
| 默认启动系统 | `choice` | `{"id":"default_boot","value":"linux"}` | `default-openwrt`（旧客户端别名，归一化为 `openwrt`） |
| 默认启动系统 | `choice` | `{"id":"default_boot","value":"android"}` | `android-switch` |
| 单次启动 Android | `action` | `{"id":"android_once"}` | `android-once` |

所有设备状态变更继续由 `boot-compat/root/usr/libexec/nx-boot-compat/nx-next-boot` 实现，适配器默认通过规范命令入口 `/opt/e5/e5-next-boot` 调用它。适配器只执行 `status --json` 与表中三个固定命令，不直接访问 `misc`，不选择启动槽，不调用关机、重启或 fastboot。Linux 固定为 A 槽，Android 固定为 B 槽，Linux A 的 `successful` 始终为 `false`。

## 读取合同

`ScreenBootControl.read_view()` 调用：

```sh
/opt/e5/e5-next-boot status --json
```

读取结果通过完整安全合同校验后，返回两个信息屏项：

```json
[
  {
    "id": "default_boot",
    "type": "choice",
    "label": "默认启动系统",
    "value": "openwrt",
    "options": [
      {"value": "openwrt", "label": "OpenWrt（Linux A 有界试启动）"},
      {"value": "android", "label": "Android（B 槽回退）"}
    ]
  },
  {
    "id": "android_once",
    "type": "action",
    "label": "单次启动 Android",
    "one_shot": true,
    "automatic_return": false,
    "return_contract": "android_handoff_required"
  }
]
```

`android_once` 仅在持久默认系统为 OpenWrt 且没有待执行请求时可用。默认系统为 Android 时返回 `android_once_requires_openwrt_default`。已有待执行请求时返回 `android_once_already_pending`。
不可用或待执行时该项保持 `type:"info"` 并带有不可用说明，前端不会把它渲染为可再次执行的 `action`；可执行时才是 `type:"action"`。

读取失败时仍返回这两个 ID，类型改为 `info`，设置 `available:false` 并给出稳定错误码。helper 缺失、非零退出、非单个 JSON 对象、缺少字段、槽位错误、安全能力错误、未知控制块或警告不一致都会失败关闭。

## 写入与回读合同

每次写入顺序固定为：

1. 从 body 精确读取 `id` 和允许的 `value`，拒绝额外字段、空值、大小写变体和 shell 片段。
2. 执行一次 `status --json` 并校验写前状态。
3. 执行表中的一个固定 helper 命令。
4. 校验 helper 写操作回复中的 schema、操作名、槽位、Linux 成功位、Android B 保留、返回边界和重启字段。
5. 立即重新执行 `status --json`。
6. 核对目标默认意图、下次启动目标和单次请求标记。
7. 只有回读一致才返回 `ok:true`。

固定回读目标：

| 请求 | 持久默认 | 下次启动 | 单次标记 |
|---|---|---|---|
| `default_boot=openwrt` | `openwrt` | `openwrt` | `false` |
| `default_boot=android` | `android` | `android` | `false` |
| `android_once` | `openwrt` | `android` | `true` |

所有成功和失败回复都固定报告：

```json
{
  "automatic_return": false,
  "reboot_scheduled": false
}
```

单次 Android 的成功回复同时报告：

```json
{
  "return_contract": "android_handoff_required"
}
```

这只表示请求已经写入并回读成功。进入 Android 后不会自动返回 OpenWrt，也没有安排重启。用户需要另行决定是否以及何时重启。

## 恢复合同

`restore_default("openwrt")`、`restore_default("android")` 和 `restore_default(previous_status)` 复用同一组固定写入、校验和回读路径：

| 恢复目标 | helper 命令 | 附带结果 |
|---|---|---|
| OpenWrt | `default-openwrt` | 同时取消待执行的 Android 单次请求 |
| Android | `android-switch` | 持久默认系统改为 Android B |

这里的恢复是“恢复到已知持久默认意图”。helper 自己的事务回滚负责处理写入中断、页回读失败、意图替换失败和单次标记失败。本适配器不保存或整写 `misc` 页，不建立第二个回滚状态机。

## 文件

| 路径 | 作用 |
|---|---|
| `screen_boot_control.py` | 可导入的读取、写入、回读和恢复适配器 |
| `test_screen_boot_control.py` | 离线 `unittest` |
| `fixtures/status-*.json` | OpenWrt、Android、待执行单次请求、Linux 消耗态和异常控制块夹具 |
| `fixtures/action-*.json` | 三个固定 helper 写操作回复夹具 |
| `fixtures/contract.json` | 机器可读合同 |

## 离线测试

在仓库根目录执行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/screen-boot-control -p "test_*.py" -v
```

测试使用脚本化 runner，不执行设备命令。覆盖规范默认 helper 入口、固定命令映射、额外字段拒绝、前置门控、写后回读、回读不一致、helper 非零退出、超时、非 JSON、缺字段、异常控制块、消费态、重复请求、恢复和单次 Android 的交接限制。

## 集成点

### `tools/nx-display/nxoverview.py`

将 `screen_boot_control.py` 与 `nxoverview.py` 放在同一 Python 模块目录，在 `nxoverview.py` 顶部增加：

```python
from screen_boot_control import ScreenBootControl

SCREEN_BOOT = ScreenBootControl()
```

在 `_system_view()` 的 `items` 中加入：

```python
screen_boot = SCREEN_BOOT.read_view()
items.extend(screen_boot["items"])
```

现有 `_boot_control_items()` 中与 `default_boot`、`android_switch`、`android_once` 对应的写入入口应由这一适配器替代，避免同一个动作存在两条 API 路径。是否保留只读的 `boot_status` 和模板检查属于界面呈现选择，不属于本适配器范围。

在 `_post_system()` 的参数校验之后、旧 `default_boot` / `android_once` 分支之前增加：

```python
if item_id in ("default_boot", "android_once"):
    return SCREEN_BOOT.handle_post(body)
```

当前本地源码的 `_BOOT_ACTIONS` 与 `_boot_action()` 只允许 `default-openwrt` 和 `android-switch`，`android_once` 分支固定返回 `409 automatic_return_unsupported`。现有 `tools/nx-display/test_nxoverview.py` 也断言了旧行为。正式集成时需要同时替换这些分支并更新旧断言，部署后的实机 GET 才会出现这两个设置项。

### `tools/nx-display/nx-api.uc`

当前 `POST /settings/system` 已把 `reboot`、`poweroff` 留在 ucode，其余 system POST 通过 loopback 转发到 Python 后端。这两个新增 ID 不需要在 ucode 中增加第二套命令映射，继续走该转发路径即可。

### 信息屏前端

上游 `settings.uc` 和 `app.js` 已支持 `choice` 与 `action`。本适配器保持上游请求形状，因此前端无需增加 shell、RPC 或重启调用。成功写入后前端重新读取 `/api/settings/system` 即可显示回读值。

## 实机只读证据

2026-12-18 的只读复核对应：

```text
boot_id=26b05348-7e51-49d7-9f9a-f196e75a1a30
profile=nx302j
default=openwrt
default_intent=linux
next_boot=openwrt
control_hex=5f61000042434142010200002f001e000000000000000000000000001c4994eb
linux_successful=false
android_b_preserved=true
pending_android_once=false
automatic_return=false
reboot_scheduled=false
```

同一会话只读读取 `GET http://127.0.0.1:8088/api/settings/system` 时，部署中的 Python 后端只返回旧的启动模板检查、重启和关机，没有这两个启动设置。该结果说明本轮离线适配尚未部署到真机，不能据此声明屏幕链路已完成实机验收。

## 未验证项

- 尚未修改主 staging 或部署到真机，部署后的 Python import 路径待集成时验证。
- 未发送真实 POST。三个固定写操作、写后回读和恢复只在离线 runner 上验证。
- 未验证 uhttpd、`nx-api.uc`、Python 后端和 WebKit 页面之间的完整浏览器链路。
- 未验证 Android 单次请求进入 Android 后的人工交接。当前合同明确没有自动返回。
- 未验证跨重启、Linux A tries 消耗、Android B 回退和异常断电恢复。
