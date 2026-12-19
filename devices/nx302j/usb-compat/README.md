# NX302J USB 角色兼容候选 V3

本目录保存 NX302J 的 USB 角色能力探测、角色写合同、离线生成器、离线测试和只读诊断脚本。全部修改限定在本目录。候选尚未部署，`stage.py` 和其他目录未修改。

## 上游与 NX302J 差异

- 上游基准为 `e5-linux` `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。
- 上游 `mu300dash` 直接转发 `device-usb get` 和 `set-role`，并要求 `policy`、`role_supported`、`net_boot`、`requested_role`、`last_error` 等 e5 字段。
- NX302J 的 `mu300-linux` 旧后端返回旧 JSON，旧 `usb_set` 只识别 `lan-auto`，上游 `kind=lan` 会报 `unknown USB setting`。
- 旧 `device-usb` 固定使用 `/sys/class/usb_role/25100000.dwc3-role-switch/role`。当前 NX302J 内核只创建该 `usb_role` 类设备目录，目录内没有 `role` 属性。
- NX302J 当前可写的角色策略位于 PMIC Type-C 平台设备的 `usb_role_policy`，同级 `usb_role` 只提供当前附件状态。

## 能力探测与角色合同

`usb_get` 每次都从真实 sysfs 重新探测，忽略旧后端上报的 `role_supported`、`host_supported`、`force_role_supported` 和 `role_override`。后端优先级如下。

| 优先级 | 节点 | 条件 | `role_supported` |
|---|---|---|---|
| 1 | `/sys/bus/platform/devices/*/usb_role_policy` | 仅存在一个候选；路径和设备名属于 Type-C；`realpath` 位于 `/sys/devices/`；同级 `usb_role` 位于同一设备目录且值属于 `host/device/none`；策略当前值属于 `auto/device/host`；节点有真实写权限位且 `fs.access(..., 'w')` 成功 | `["auto","device","host"]` |
| 2 | `/sys/class/usb_role/*/role` | 仅当系统不存在任何 `usb_role_policy` 时检查；仅接受唯一 DWC3 角色节点；`realpath` 位于 `/sys/devices/`；当前值属于 `host/device/none`；有真实写权限位且访问检查成功 | `["device","host"]` |
| 不可用 | 无 | 候选缺失、重复、越界、配对缺失、当前值异常、只读或访问失败 | `[]` |

权限判断同时要求 `fs.stat().mode & 0222` 和 `fs.access(..., 'w')`。只检查 root 的 `access('w')` 会把 `0444` 节点误判为可写，因此两者缺一不可。

如果存在 `usb_role_policy` 节点但没有通过校验，候选直接返回 `role_backend:"unavailable"`，不会退回原始 DWC3 `role` 节点。这样可避免绕过 PMIC Type-C 策略和供电管理。

`host_supported` 仅在 `role_supported` 包含 `host` 时为 `1`。`force_role_supported` 固定为 `0`，`role_override` 固定为空串。`usb_role_policy` 会改变 Type-C CC 方向及供电策略，不能当作独立的纯数据角色覆盖接口。

能力合同同时输出：

```json
{
  "role_backend": "pmic-usb-role-policy",
  "role_control": "/sys/bus/platform/devices/64400000.spi:pmic@0:typec@380/usb_role_policy",
  "role_probe_error": "",
  "role_contract": {
    "version": 1,
    "backend": "pmic-usb-role-policy",
    "control": "/sys/bus/platform/devices/64400000.spi:pmic@0:typec@380/usb_role_policy",
    "control_real": "/sys/devices/platform/soc/soc:aon/64400000.spi/spi_master/spi4/spi4.0/64400000.spi:pmic@0:typec@380/usb_role_policy",
    "status": "/sys/bus/platform/devices/64400000.spi:pmic@0:typec@380/usb_role",
    "supported": ["auto", "device", "host"],
    "roles": {"auto": 1, "device": 1, "host": 1},
    "boot_auto": 0,
    "ncm_priority": 1,
    "readback": 1,
    "rollback": 1,
    "error": ""
  }
}
```

### 诊断节点边界

- DWC3：`/sys/class/udc/25100000.dwc3/state` 与 `current_speed` 用于链路状态；`maximum_speed` 只表示控制器能力。
- `usb_role`：PMIC 同级 `usb_role` 只读，值表示当前附件状态，不能作为控制节点。
- Type-C：`/sys/class/typec/port0/data_role` 和 `power_role` 可写位存在，但接口无法表达 `auto`，还会绕过 PMIC CC 和供电策略，因此只用于诊断。
- extcon：`extcon0` 为 `extcon-gpio`，`extcon1` 为 PMIC Type-C extcon，只提供 `USB`、`USB-HOST` 附件事件，不提供角色控制。
- charger：`bq256xx-charger` 只提供充电类型、在线状态和 USB 电源类型，没有数据角色节点，充电属性不用于角色切换。
- configfs 与 UDC：只读取链路状态，不写 `UDC`、不重绑 gadget、不删除或重建函数。

## 角色写合同

写操作由同一 ucode helper 的 `set-role <value> <auto>` 完成，shell 包装层先做同样的语法拒绝。

1. `<value>` 必须精确等于 `auto`、`device` 或 `host`。`host-sink`、空值、大小写变体、前后空白、换行、控制字符和其他值全部拒绝。
2. `<auto>` 必须精确等于 `0`。`1` 明确拒绝并提示开机自动角色会破坏 USB NCM SSH 管理路径。空值和其他值返回 `Invalid boot-auto value`。
3. 写入前重新执行完整能力探测并重新读取当前值，不信任缓存状态。
4. 当前值与目标值相同时执行回读确认并返回 `changed:0`，不写入节点。
5. 变更时只向校验过的 `usb_role_policy` 或标准 DWC3 `role` 节点写入 `<value>\n`，随后立即读取同一节点校验控制值。
6. 写入失败或回读不匹配时，若当前值已偏离旧值，立即把旧值写回并再次回读。
7. 返回字段包含 `write_attempted`、`changed`、`readback`、`previous_value`、`restored`、`rolled_back`、`rollback_failed` 和 `error`。
8. 回滚成功时保持原始失败原因，例如 `USB role readback mismatch`，并给出 `rolled_back:1`。回滚失败时返回 `rollback_failed:1` 和带 `rollback failed` 的错误文本。

USB NCM SSH 优先级体现在以下约束：

- 不写 configfs、UDC、NCM 函数、网桥或 UCI。
- 不调用网络服务、rpcd、dropbear 或 systemd/init 重载。
- 不允许开机自动进入 host 模式。
- 显式切换 `host` 仍会在真实 Type-C CC 重新协商时中断当前 USB 管理连接，因此只应通过非 USB 管理路径操作并逐次验收。

## 候选文件

- `usb-compat.uc`：e5 schema 适配、后端探测、角色合同、写入回读和回滚。
- `generate.py`：离线根生成器，将已知 V1/V2 候选迁移到 V3，只替换 `mu300dash` 和安装 `usb-compat.uc`。
- `test_usb_compat.py`：Node ucode 子集 harness、离线生成器测试、POSIX `sh` 包装测试。
- `probe-readonly.sh`：只读采集 dwc3、usb_role、Type-C、extcon、charger、UDC、configfs 和内核配置证据。
- `README.md`：本说明与部署风险。

`generate.py` 只接受以下 LF 归一化 `mu300dash` 基线：

| 基线 | SHA-256 |
|---|---|
| `mu300-linux-981ae59a` | `a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c` |
| `dash-compat` V2 | `24780e9995c529326a34b6c2d05778188a08324b32de5b5f92fb1553191fd9f1` |
| c13 Wi-Fi 休眠增量 | `63ae0a69a86a7da94680383978ef7162c60bc6069b41c7210f59ef30f6cff778` |
| c13 已部署管理版 | `d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60` |

生成器兼容替换已登记的 V1/V2 helper：

- `f721864dc72b47cc1d376d459ff3b5033b035d6c9b56b025079e924ede07edb8`
- `f795843df04d3c6f3ca9f4c03b065a71f008c28282813d2576e0ee42083bf196`

当前 V3 模板的 LF 归一化 SHA-256 为：

```text
93d8bbb493f9666dd2aaa46802fcfcd0177e45721cd080b08ba8390df6c3d889
```

## 候选集成说明

现有 `e5-linux/devices/nx302j/stage.py` 中的 `stage_usb_compat()` 已调用本目录 `generate.py` 的 `stage()`，因此无需修改 `stage.py`。`stage.py` 在完成底层 e5、面板、电池、屏幕、触控、启动兼容等离线条目后，会自动执行 USB 兼容步骤。

集成顺序：

1. 先完成既有 `dash-compat` 等 `mu300dash` 增量。
2. 对离线根执行 `generate.py --check`，确认只待写入 `mu300dash` 与 `usb-compat.uc`。
3. 对同一离线根执行 `generate.py` 写入候选。
4. 再执行 `--check` 确认返回 0 且重复执行无变更。
5. 将离线候选交给现有镜像构建和试启动流程。本任务未执行部署、启动或在线切换。

```powershell
python -B e5-linux/devices/nx302j/usb-compat/generate.py --root <offline-root> --check
python -B e5-linux/devices/nx302j/usb-compat/generate.py --root <offline-root>
python -B e5-linux/devices/nx302j/usb-compat/generate.py --root <offline-root> --check
```

并行任务若改变了 `mu300dash` 布局，生成器会以未知哈希拒绝覆盖。合并后需要重新核对并显式登记新基线。`generate.py` 拒绝符号链接、非 `nx302j` 设备配置、e5/`t551m-sms` 后端和未知 helper。

## 离线测试

在工作区根目录运行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s e5-linux/devices/nx302j/usb-compat -p "test_usb_compat.py" -v
```

当前共 31 项测试，覆盖：

- PMIC 策略后端对 `auto/device/host` 的能力报告、`role_contract` 和旧字段兼容。
- 真实 mode 写位、root `access('w')`、只读节点、配对缺失、异常当前值、路径越界、非 Type-C 设备、重复候选。
- 存在 `usb_role_policy` 时禁止回退到标准 DWC3 `role` 节点。
- 无策略节点时标准 DWC3 角色仅报告 `device/host`，`auto` 明确不可用。
- `host-sink`、空值、大小写变体、空白、换行、控制字符、缺失或非零 boot-auto 值在写入前拒绝。
- 三种 policy 角色切换、同值无操作、写入成功回读、写入失败、回读不匹配、回滚成功和回滚失败。
- 写入操作只修改目标角色控制节点，NCM gadget、UDC、configfs 和配对只读状态保持不变。
- V1/V2 候选迁移到 V3、幂等、原子写、未知源拒绝、CRLF 归一化、符号链接拒绝。
- POSIX `sh` 桩验证 `usb_get`、`lan|lan-auto`、`net`、角色 helper 分派、危险值 shell 拦截和 helper 缺失回退。

测试环境为 Windows PowerShell、Python 3.11.1、Node.js v24.11.1 和 Git POSIX `sh`。本机没有真实 OpenWrt `ucode` 与 `rpcd`，Node harness 验证 helper 使用的 ucode 子集，不能替代目标机 ucode 解析器和 sysfs 行为验收。

## 2026-12-18 真机只读证据

通过 `tools/nx302j-ssh.ps1` 仅执行读取命令，未切换角色、未写 sysfs/configfs/UCI、未重载服务。

- 系统：OpenWrt 25.12.5，内核 `6.18.54-nx302j-lts3`，`boot_id=a809bbfa-1843-4c2f-b964-a0dc7219577d`。
- PMIC 策略节点：`/sys/bus/platform/devices/64400000.spi:pmic@0:typec@380/usb_role_policy`，mode `-rw-r--r--`，值 `auto`。
- 真实路径：`/sys/devices/platform/soc/soc:aon/64400000.spi/spi_master/spi4/spi4.0/64400000.spi:pmic@0:typec@380/usb_role_policy`。
- PMIC 驱动：`sc27xx-typec`；同目录 `usb_role` mode `-r--r--r--`，值 `device`。
- DWC3：`25100000.dwc3` 绑定 `dwc3` 驱动；UDC 状态 `configured`，当前 `high-speed`，最大 `super-speed-plus`。`/sys/class/udc/25100000.dwc3/role` 不存在。
- `usb_role` 类：`/sys/class/usb_role/25100000.dwc3-role-switch` 符号链接存在，但目录下没有 `role` 文件。
- Type-C：`port0/data_role` 为 `host [device]`，`power_role` 为 `source [sink]`，`preferred_role` 为空；该接口只作诊断。
- extcon：`extcon0` 为 `extcon-gpio`，`USB=1`、`USB-HOST=0`；`extcon1` 为 PMIC Type-C extcon，`USB=1`、`USB-HOST=0`。
- charger：`bq256xx-charger` 驱动 `bq256xx-charger`，`type=USB`、`online=1`、`status=Not charging`、`usb_type=Unknown [SDP] DCP CDP ACA`。
- 当前 gadget：configfs UDC 绑定 `25100000.dwc3`，`f1 -> functions/ncm.usb0`，`f2 -> functions/acm.GS0`。候选不会改动该配置。
- 内核配置：`CONFIG_USB_DWC3=y`、`CONFIG_USB_DWC3_DUAL_ROLE=y`、`CONFIG_USB_ROLE_SWITCH=y`、`CONFIG_TYPEC=y`、`CONFIG_TYPEC_TCPM=y`、`CONFIG_EXTCON=y`、`CONFIG_CHARGER_BQ256XX=y`；未观察到 `CONFIG_SPRD_TYPEC_TCPM=y`。

按上述证据，本候选在当前实机会选择 `pmic-usb-role-policy` 后端并报告 `role_supported=["auto","device","host"]`、`host_supported=1`。该结论表示真实 PMIC 策略节点可写，不能证明 host 模式下 VBUS 供电、外设枚举或扩展坞行为已经验证。

本次只读检查中，实机运行版本返回的 `role_supported` 为 `["auto","device"]`、`host_supported` 为 `0`，说明 V3 候选尚未部署。该实机状态只代表本次只读快照。

## 部署风险

- 写入 `usb_role_policy` 会清空 CC 电流方向、断开已连接伙伴并重新发起 Type-C 协商，USB NCM SSH 可能在 RPC 回复到达前中断。验收时应准备 Wi-Fi 或串口管理路径。
- 失联后无法确认 RPC 结果。重新连接后必须通过新的 `usb_get` 核对 `policy`、`role` 和回退状态，不能仅凭超时判断成功或失败。
- 回读校验只确认内核控制属性接受新值。`usb_role` 附件状态和主机枚举变化存在延迟，需在独立验收阶段观察。
- 回滚是软件尽力恢复。若内核拒绝旧值或节点权限同时变化，返回 `rollback_failed:1`，设备可能停留在非预期策略，需通过备用管理路径处理。
- 当前没有 host 模式 VBUS、OTG 外设枚举、充电和休眠回归数据。`host` 能力由真实可写节点推导，硬件效果仍待真机有界验收。
- 真机 `ucode` 运行时尚未执行本模板。部署前宜在离线 OpenWrt 或备用启动槽中用实际 `ucode` 运行只读 `usb_get`，确认 `fs.glob`、`fs.realpath`、`fs.stat` 和 `fs.access` 行为与 Node harness 一致。
- 外部程序可能同时写入角色节点。内核 store 自身串行化，但外部策略仍可能在本次写入后覆盖结果。候选在提交后立即回读，窗口内仍存在并发竞争。
- 生成器严格控制已知源哈希。若并行工作产生新的 `mu300dash`，离线集成会停止并要求人工核对，避免覆盖未验证脚本。
