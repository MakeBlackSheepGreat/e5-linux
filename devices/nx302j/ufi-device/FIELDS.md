# 字段定义与上游差异

本文件说明 `nx302j-ufi-device-v1` 的字段来源、类型与降级规则，并列出本候选相对仓库内 UFI 上游实现的差异。

上游基准有两份：

1. `artifacts/reference/UFI-TOOLS` 中的原始 UFI-TOOLS Android 参考源码。
2. `e5-linux/rootfs/overlay/usr/lib/ufi-tools/ufitools` 中的 Linux UFI-TOOLS 移植，包括 `sysinfo.py`、`api/base.py`、`uifields.py` 和 `api/ui_compat.py`。

本候选复用现有板级状态来源：`e5-charge`、`device-usb get`、标准 UCI
`hotspot.uc` 与 `nxboot.status`。因此它与 Android 原件的进程内 Android API 和
Linux 端口的单机默认实现均存在差异，以下逐项记录。

## 一、顶层合同

| 字段 | 类型 | 规则 |
|---|---|---|
| `schema` | string | 固定 `nx302j-ufi-device-v1`。 |
| `contract_version` | integer | 固定 `1`。 |
| `read_only` | boolean | 固定 `true`。 |
| `ok` | boolean | `errors` 为空时为 `true`。 |
| `partial` | boolean | 任一来源、合同或子采集失败时为 `true`。 |
| `device` | object | 本机设备信息。 |
| `usb` | object | USB 角色与能力状态。 |
| `hotspot` | object | 板级标准 UCI `hotspot-uci.uc` 的脱敏发现状态，合同字段 `source` 固定为 `hotspot.uc`。 |
| `charge` | object | 充电与限充状态。 |
| `boot` | object | 启动目标与约束。 |
| `selinux` | object | SELinux 状态。 |
| `ufi` | object | UFI 兼容字段投影。 |
| `sources` | object | 各来源读取结果。 |
| `errors` | array | 来源错误和合同错误。 |

`errors` 项固定为 `{source, code, message}`。单来源失败不会使整个聚合器退出非零；ucode 正常退出并返回带 `partial:true` 的 JSON。仅顶层不可恢复异常会输出最小失败对象 `{schema, contract_version, read_only, ok:false, partial:true, error:"aggregate_failed"}`。

## 二、设备信息

### `device`

| 字段 | 类型 | 来源与规则 |
|---|---|---|
| `model` | string | 依次读取设备树 `model`、DMI `product_name`、`/proc/device-tree/model`、`/proc/cpuinfo` 的 `Hardware`。全部缺失时为 `linux`。 |
| `battery.capacity` | integer 或 null | 充电 RPC 可用时取 `charge.capacity`，否则取 sysfs 首个 `type=Battery` 的 `capacity`。 |
| `battery.status` | string | 同上，取 `charge.status` 或 sysfs `status`，缺失为空串。 |
| `battery.charging` | boolean | 小写状态为 `charging` 或 `full` 时为真。 |
| `battery.online` | boolean | 仅充电 RPC 来源可用时取其 `online`，sysfs 回退时为 `false`。 |
| `battery.current_ma` | number 或 null | RPC 有值时取 `current_ma`，否则由 sysfs `current_now` 微安除以 1000。 |
| `battery.current_uA` | integer 或 null | 由选中的 `current_ma` 乘 1000 并取整，或直接使用 sysfs `current_now`。sysfs 回退时为原始整数。 |
| `battery.voltage_uV` | integer 或 null | 来自 sysfs `voltage_now`。 |
| `battery.source` | string | `e5-charge`、`sysfs-fallback` 或 `unavailable`。 |
| `thermal.max_c` | integer | 过滤后温区最大值，无温区时为 `-1`。 |
| `thermal.zones` | array | 每项 `{type, temp}`。温区名包含 `chg/front/frame/wcn/usb/bcl/interface/skin/back` 时排除，温度仅接受 `0..124000`。 |
| `cpu.usage_percent` | number 或 null | 由 `/proc/stat` 自启动累计值计算。 |
| `cpu.usage_basis` | string | 固定 `since_boot`。 |
| `cpu.usage_info` | object | `cpu` 与各 `cpuN` 的一位小数字符串。 |
| `cpu.freq` | object | 每核 `{cur,max}`，单位 MHz，由 `scaling_cur_freq` 与 `cpuinfo_max_freq` 除以 1000。 |
| `memory.usage_percent` | number | 由 `MemTotal` 和 `MemAvailable` 计算，保留一位小数。 |
| `memory.info` | object | 内存与交换分区的 KB 数值和一位小数字符串百分比。 |
| `storage` | object | `{available, used, total, ok}`，单位字节。`df -Pk` 失败时三个数值为 `null`、`ok:false`。 |
| `uptime_seconds` | integer | `/proc/uptime` 首字段向下取整，失败为 `-1`。 |

### 与上游设备信息差异

| 字段或行为 | 本候选 | UFI Android 原件 | Linux UFI-TOOLS 端口 |
|---|---|---|---|
| 电量、状态与电流 | 优先使用充电 RPC，再回退 sysfs。 | 电量来自 `BatteryManager`，电流与电压读取固定 sysfs 路径。 | 全部来自 sysfs 自动发现的 `type=Battery`。 |
| `battery.online` | 在 `device.battery` 中显式输出。 | 不输出该字段。 | 不输出该字段。 |
| 型号 | 只做硬件探测，缺失为 `linux`。 | `AppMeta.model`。 | 优先读取 UFI-TOOLS 配置 `model`，缺失才探测。 |
| `cpu.usage_percent` | 自启动以来的累计占比，并标注 `usage_basis:"since_boot"`。 | 100 ms 双点采样，后续使用缓存与基线差值。 | 与 Android 原件相同，采用 100 ms 双点采样和缓存。 |
| `cpuFreqInfo` | 输出原生对象 `device.cpu.freq`。 | 源码拼入 JSON 对象片段。 | 输出原生字典对象。 |
| `cpuUsageInfo` / `memInfo` | 输出原生对象。 | 源码拼入 JSON 对象片段。 | 输出原生字典对象。 |
| 温区读取 | 单次 glob 后读取。 | 有热区缓存与周期重发现。 | 单次枚举读取。 |
| 存储路径 | 根文件系统或 `UFI_DEVICE_STORAGE_PATH`，通过 `df -Pk`。 | 应用 `filesDir` 所在文件系统。 | UFI-TOOLS `config.data_dir`，通过 `shutil.disk_usage`。 |
| 存储失败 | 字段为 `null`，同时记录 `storage_*` 错误和 `storage.ok:false`。 | 相关字段为 `null`。 | 返回 `total/used/available=0`。 |
| `uptime` / `boot_time` | 秒级 `uptime_seconds`，投影为 `ufi.baseDeviceInfo.uptime`。 | 使用 `boot_time`，单位为毫秒的 `elapsedRealtime()`。 | 输出 `uptime` 秒级整数。 |

## 三、充电与限充

### `charge`

| 字段 | 类型 | 规则 |
|---|---|---|
| `ok` | boolean | 来源有效且 `raw.ok` 为真时为 `true`；均不可用或不可读时为 `false`。 |
| `source` | string | `e5-charge` 或 `unavailable`。 |
| `source_ok` | boolean | `e5-charge` 来源通过结构校验。 |
| `source_conflict` | boolean | 固定为 `false`；只存在 `e5-charge` 一个来源。 |
| `supported` | boolean | 来源 `supported`，缺省为 `false`。 |
| `available` | boolean | 来源 `available`。 |
| `capacity` | integer 或 null | `0..100` 电量百分比。 |
| `current_ma` | number 或 null | 充电电流毫安。 |
| `status` | string | 来源状态文本，最长 64 字节且不得包含控制字符。 |
| `online` | boolean | 外部供电在线状态。 |
| `enabled` | boolean | 限充策略启用状态。 |
| `start` / `stop` | integer 或 null | 充电阈值；有效来源要求为 `0..100` 整数，不可用组为 `null`。 |
| `power_on` | boolean | 插电启动门控。 |
| `full_once` | boolean | 临时充满一次。 |
| `paused` | boolean | 手动暂停；旧来源缺省为 `false`。 |
| `stopped` | boolean | 当前已停充。 |
| `reason` | string | 停充或限充原因。 |
| `pending` | boolean | 待生效状态，缺省为 `false`。 |
| `nx_gate` | boolean | NX 启动门控，缺省为 `false`。 |
| `charge_type` | string | 充电类型，缺省为空串。 |
| `limit.enabled` | boolean | 等于 `charge.enabled`。 |
| `limit.stopped` | boolean | 等于 `charge.stopped`。 |
| `limit.paused` | boolean | 等于 `charge.paused`。 |
| `limit.full_once` | boolean | 等于 `charge.full_once`。 |
| `limit.active` | boolean | `available && (stopped || paused)`。 |
| `limit.policy_permits_charge` | boolean | `available && (enabled || full_once) && !stopped && !paused`。 |
| `limit.reason` / `start` / `stop` | 混合 | 对应顶层 `reason`、`start`、`stop`。 |

### 充电合同与上游差异

| 项目 | 本候选规则 | 现有充电来源与上游差异 |
|---|---|---|
| 来源 | 只读取 `e5-charge.get`，失败时输出 `unavailable`，电池信息可回退 sysfs。 | UFI 上游没有统一的充电 RPC 聚合器。 |
| 缺失布尔字段 | 必需布尔字段为 `available/online/enabled/power_on/full_once/stopped`。缺失或类型无效时该来源合同失败。 | `e5-charge.get` 常见公共字段不含 `supported/paused/pending/reason/nx_gate/charge_type`；本候选对附加字段使用保守缺省值。 |
| 阈值缺失 | 有效来源要求 `start`、`stop` 为 `0..100` 整数。 | `charge-rpc` 文档记录两个上游 `get` 均提供阈值，NX 附加字段另算。 |
| `sources` 键 | 只输出 `e5-charge`，不接受旧来源别名。 | 上游没有该聚合对象。 |
| `limit` 对象 | 聚合器计算并输出。 | 上游 RPC 输出平铺字段，无 `limit` 子对象。 |
| `reason` 枚举 | 文本透传并限长。 | 上游仅记录 `limit`、`manual` 等策略原因，聚合器不绑定固定枚举。 |
| 错误码 | 来源失败保留 `ubus_*`、`source_too_large`、`invalid_json`、`invalid_object`、`source_contract_invalid` 或 `source_rejected`。 | `charge-rpc` 的 RPC 写错误码保持原语义，本候选只读，不执行写方法。 |

## 四、USB 与角色能力

### `usb`

| 字段 | 类型 | 规则 |
|---|---|---|
| `ok` / `source_ok` | boolean | 来源有效且通过合同校验时为真。 |
| `source` | string | 固定 `device-usb.get`。 |
| `role` | string | 允许 `auto/device/host/none`。失败时为 `none`。 |
| `policy` | string | 允许 `auto/device/host`。 |
| `usb_link` | object | `{state, links}`；`state` 为 `connected/disconnected/unavailable`，链路项仅保留数值 `mbps` 与非空 `speed`。 |
| `role_auto` | boolean | 来源值，缺省为 `false`。 |
| `host_supported` | boolean | 仅在 `role_supported` 含 `host` 且来源声明为真时为真。 |
| `force_role_supported` | boolean | 固定 `false`。 |
| `role_override` | string | 固定空串。 |
| `role_backend` | string | PMIC 策略或 DWC3 后端名，不可用时为 `unavailable`。 |
| `role_control` | string | 只读返回控制节点路径，不写入。 |
| `role_probe_error` | string | 来源探测错误，限长 160 字节。 |
| `role_contract` | object | `version`、`backend`、`control`、`control_real`、`status`、`supported`、`roles`、`boot_auto`、`ncm_priority`、`readback`、`rollback`、`error`。 |
| `role_contract.boot_auto` | boolean | 固定 `false`。来源为真时清为 `false` 并记录合同错误。 |
| `role_supported` | array | 去重后的 `auto/device/host` 能力列表。 |
| `role_target` | string | 合法目标，非法值置空。 |
| `role_pending` / `role_error` | boolean | 来源值，缺省为 `false`。 |
| `net_mode` / `net_scope` / `net_current` / `net_next` | string | 来源网络模式字段，清洗后透传。 |
| `net_auto` / `net_available` / `net_policy_error` / `lan_auto` / `pending` | boolean | 来源值，缺省为 `false`。 |
| `net_supported` | array | 去重后的非空模式文本。 |
| `net_boot` | object | `{mode,error}`。 |
| `requested_role` | string | 合法目标，否则回退 `role_target`。 |
| `last_error` / `error` | string | 来源错误文本，限长 200 字节。 |

### USB 投影差异

| 字段或行为 | 本候选 | UFI Android 原件 | Linux UFI-TOOLS 端口 |
|---|---|---|---|
| `usb_status.maxSpeed` | 从 `/sys/bus/usb/devices/*/product` 与 `speed` 枚举，排除 `usb*` 根集线器、`host controller` 与 `hdrc`，速度取 `int(float(speed))`，结果按设备路径排序。 | 同样枚举并排除，但按目录枚举顺序，速度使用 `toIntOrNull()`。 | 同样枚举、排除，速度取 `int(float(speed))`，按排序后的目录遍历。 |
| `usb_status.details.typec_mode` | 由 `usb.role` 映射：`device→gadget`、`host→host`，`auto/none/失败→unknown`。 | 仅读取 `/sys/class/android_usb/android0/state`，按 `DISCONNECTED` 或其他判定 host/gadget，否则 unknown。 | 依次检查 Android state、`/sys/class/udc` 存在与 `/sys/bus/usb/devices/usb1`。 |
| `gadget_speed` | 仅角色为 `device` 时读取 UDC `current_speed` 并映射标签。 | 仅 Android state 判为 gadget 时读取 UDC。 | 端口自身判为 gadget 时读取 UDC。 |
| `usb_port_switch` | 当前角色为 `device` 时 `"1"`，否则 `"0"`。 | 表示“有线 adb/USB 调试”开关状态，与 Type-C 角色语义不同。 | 以端口是否 gadget 投影为 `"1"`/`"0"`。 |
| `usb_network_protocal` | 从 USB 配置模式投影为前端选项 `"0"`、`"1"`、`"2"` 或空串。优先 `usb.net_mode`，缺失才用 `usb.net_next`。 | 前端 `#USB_TYPE` 选项为 `0=自动`、`1=RNDIS`、`2=CDC-ECM`。 | `uifields.py` 默认返回配置文本 `"auto"`，与前端数字选项存在实现差异。 |
| 当前角色与能力 | 保留 `usb-compat` 的 `role`、`policy`、`role_supported`、`role_contract` 与 Host 能力。 | `/api/usb_status` 不提供这些字段。 | `/api/usb_status` 不提供这些字段。 |
| `force_role_supported` / `role_override` | 强制为 `false` 与空串，并拒绝来源覆盖声明。 | 无该字段。 | 无该字段。 |
| 失败降级 | `role:none`、`typec_mode:unknown`、`host_supported:false`、`usb_network_protocal:""`。 | `/api/usb_status` 异常时返回错误 JSON；字段缺失时由前端显示无列表。 | 采集失败或空节点时部分字段保持 `unknown`/`0` 默认。 |

### 与 `usb-compat` 原始来源的差异

1. `usb-compat` 输出数字布尔值 `0/1`，聚合器统一转成 JSON 布尔值。
2. `usb-compat` 可返回 `role_contract.supported`、`roles` 与顶层 `role_supported`，聚合器以顶层能力列表重新计算 `host_supported`、角色映射与 `role_contract.supported`。
3. `usb-compat` 的 `net_supported` 与 `net_boot` 等字段被清洗并保守降级，未知或控制字符不会进入 UFI 输出。
4. 聚合器不调用 `set-role`、不写 `usb_role_policy`、不重绑 UDC、不修改 configfs。

## 五、热点发现

### `hotspot`

| 字段 | 类型 | 规则 |
|---|---|---|
| `ok` / `source_ok` | boolean | 板级 `hotspot-uci.uc` 标准 UCI 快照通过读取和字段校验时为真。 |
| `source` | string | 固定 `hotspot.uc`。 |
| `available` / `configured` | boolean | 来自板级模块的标准 UCI 快照；不可读时为假。 |
| `enabled` / `up` | boolean | 来自标准快照且必须一致；失败时均为假。 |
| `iface` / `radio` | string | 固定 `default_radio0` / `radio0`。 |
| `owner` | string | 固定 `hostapd.wlan0`。 |
| `manager` | string | 固定 `netifd`。 |
| `ssid` | string | 标准 UCI SSID，最长 32 字节且无控制字符；失败时为空串。 |
| `secured` | boolean | 来自标准快照；失败时为假。 |
| `hidden` | boolean | 来自标准快照；失败时为假。 |
| `encryption` | string | `secured=true` 时为 `psk2`，否则可读状态为 `none`，失败时为空串。 |
| `auth_mode` | string | `secured=true` 时为 `WPA2PSK`，否则可读状态为 `OPEN`，失败时为空串。 |
| `channel` | string 或 null | 规范化后的信道数字字符串，例如 `"36"`；不可读为 `null`。 |
| `band` | string | `2G`、`5G` 或空串。所有者缺失 band 时按信道或频率推导。 |
| `freq` | number 或 null | 正频率，上限 100000；不可读为 `null`。 |
| `qr_revision` | string 或 null | 所有者二维码版本，最长 128 字节；不可读为 `null`。 |
| `clients_known` | boolean | 仅当标准快照的 `clients_known=true`、`up=true` 且客户端数组全部合法时为真。 |
| `client_count` | integer 或 null | 去重后的 Wi-Fi 客户端数量；`clients_known=false` 时为 `null`。 |
| `error` / `detail` | string | 稳定错误码或所有者错误详情，均受长度与控制字符约束。失败时 `error` 非空。 |

聚合器固定导入 `/usr/libexec/nx302j/hotspot-uci.uc` 并调用
`hotspot.snapshot(cursor())`。该板级模块由 `hotspot-compat/stage.py` 从
`hotspot-standard-uci.uc` 安装，读取标准 `wireless` UCI 与
`network.wireless` 运行时状态。上游 `/usr/libexec/unisoc-modem/hotspot.uc`
保持 `e5-linux@e12e6b0` 原字节，只导出 `config/set`。聚合器只使用快照字段，
不输出客户端 MAC 列表或密码，也不调用任何热点写入接口。

标准快照包含以下已消费字段：

```json
{
  "available": true,
  "configured": true,
  "enabled": true,
  "up": true,
  "iface": "default_radio0",
  "radio": "radio0",
  "owner": "hostapd.wlan0",
  "manager": "netifd",
  "ssid": "...",
  "encryption": "psk2+ccmp",
  "channel": "36",
  "freq": 5180,
  "band": "5g",
  "secured": true,
  "hidden": false,
  "qr_revision": "...",
  "error": null,
  "clients_known": true,
  "clients": []
}
```

上例省略真实 SSID 与二维码版本。聚合器会校验已使用的字段类型和范围，允许标准快照附加向前兼容字段。快照不可读或 `available=false` 时返回 `hotspot_unavailable`；顶层字段类型或范围无效，或 `clients` 不是数组时返回 `hotspot_contract_invalid`，两种情况下热点组都降级为不可用。客户端数组内存在非法条目时，热点状态保持可读，`clients_known` 变为 `false`，`client_count` 为 `null`。

### 与热点兼容路由的关系

`ufi.fields.WiFiModuleSwitch` 是聚合器提供的只读模块状态投影。UFI-TOOLS 前端实际发出的 `queryWiFiModuleSwitch` 与 `queryAccessPointInfo` 由 `ufi-compat/x_ufi.py` 和 `hotspot-compat` 路由处理，其中 `queryAccessPointInfo` 的 `Password` 字段需要读取受保护密钥。聚合器不重复读取该密钥，也不在设备管理快照中构造完整 `ResponseList`。

## 六、启动目标

### `boot`

| 字段 | 类型 | 规则 |
|---|---|---|
| `ok` / `source_ok` | boolean | `nxboot.status` 通过身份、模板和能力合同校验时为真。 |
| `source` | string | 固定 `nxboot.status`。 |
| `helper_schema` / `profile` | string | 有效时固定 `nx302j-boot-helper-v1` / `nx302j`。 |
| `capabilities` | object | `default_openwrt/android_switch/android_once_handoff/rearm/auto_default` 有效时为真；`android_once_automatic_return/reboot_scheduling/linux_success_marking` 必须为假。失败时全部为假。 |
| `default` / `next_boot` | string | `openwrt`、`android`；失败时为 `unknown`。 |
| `default_intent` | string | `linux` 或 `android`；失败时为空串。 |
| `control_hex` | string | 来源的 64 位小写十六进制固定控制记录，失败时为空串。 |
| `warning` | string | `none`、`linux_trial_consumed`、`legacy_android_a_success_bit`，失败时为空串。 |
| `linux_slot` / `android_slot` | string | 固定 `a` / `b`。 |
| `linux_successful` | boolean | 固定 `false`。来源声明 `true` 时拒绝整份启动状态。 |
| `android_b_preserved` | boolean | 有效状态为 `true`；失败或来源声明丢失回退时为 `false`。 |
| `bounded_trial_required` | boolean | 固定 `true`。 |
| `pending_android_once` | boolean | 来源的待执行 Android 单次请求。 |
| `automatic_return` | boolean | 固定 `false`。 |
| `return_contract` | string | `android_handoff_required` 或 `not_applicable`；失败时为 `not_applicable`。 |
| `android_once_upstream_equivalent` | string | 有效时固定 `android_switch`。 |
| `reboot_required` | boolean | 来源值，必须等于合同推导结果。 |
| `reboot_scheduled` | boolean | 固定 `false`。 |
| `error` / `detail` | string | 不可用时提供稳定错误码与经过清理的原因。 |

### 启动合同与上游差异

| 项目 | 本候选 | `nx-boot` 与 UFI 上游关系 |
|---|---|---|
| 来源 | 只读取 `nxboot.status`。 | UFI 上游无 NX302J 专属启动字段。 |
| 成功位 | 强制 `linux_successful:false`。 | `nx-next-boot` 保持 Linux A 不置成功位。 |
| Android 回退 | 有效时 `android_b_preserved:true`，并校验固定模板。 | `nx-next-boot` 保留 Android B。 |
| 自动返回 | 固定 `automatic_return:false`。 | 原 UFI 上游未实现 Android 到 OpenWrt 的自动交接，现有 `nx-boot` 标记 `android_handoff_required`。 |
| 重启调度 | 固定 `reboot_scheduled:false`。 | `nx-boot` 明确禁止主动安排重启；`reboot_required` 仅提示调用方。 |
| 无效来源 | 所有目标为 `unknown`，能力关闭，写入 `boot_contract_invalid` 或 `boot_unexpected_control`。 | `nxboot.uc` 对异常模板同样拒绝并给出失败对象。 |

## 七、SELinux

| 字段 | 类型 | 规则 |
|---|---|---|
| `selinux.status` | string | `Enforcing`、`Permissive` 或 `Disabled`。 |
| `selinux.state` | string | `enforcing`、`permissive` 或 `disabled`。 |
| `selinux.available` | boolean | `/sys/fs/selinux/enforce` 可读时为 `true`，仅 `Disabled` 为 `false`。 |
| `selinux.source` | string | 固定 `/sys/fs/selinux/enforce`。 |
| `ufi.selinux.selinux` | string | 与 `selinux.status` 严格一致。 |

差异如下。

| 实现 | 判定方式 |
|---|---|
| 本候选 | 直接读取 `/sys/fs/selinux/enforce`。`1` 为 `Enforcing`，其他可读值为 `Permissive`，不可读为 `Disabled`。 |
| Linux UFI-TOOLS 端口 | `_selinux_status()` 采用相同的文件读取与三态规则。 |
| UFI-TOOLS Android 原件 | 执行 `getenforce` 并读取首行，异常时返回 `Unknown`。本候选不执行该命令，也不输出 `Unknown`。 |

## 八、UFI 兼容投影

### `ufi.baseDeviceInfo`

| 字段 | 本候选输出 | 与 Linux UFI-TOOLS 端口差异 |
|---|---|---|
| `app_ver` / `app_ver_code` | 空串 | 上游来自包常量，默认 `4.1.5` / `20260919`；候选未读取 UFI-TOOLS 包版本。 |
| `model` | `device.model` | 上游优先使用配置 `model`。 |
| `battery` | 十进制字符串或 `"-1"` | 上游固定取 sysfs 电量；候选优先充电 RPC。 |
| `daily_data` / `monthly_data` | `null` | 上游读取流量统计并返回字节数；候选未复用流量数据库。 |
| `internal_available_storage` / `internal_used_storage` / `internal_total_storage` | 字节数或 `null` | 采集挂载对象不同，失败值不同。 |
| `external_total_storage` / `external_used_storage` / `external_available_storage` | 固定 `0` | 与 Linux 端口一致；Android 原件可读可移动存储。 |
| `cpu_temp_list` | 原生温区数组 | 与 Linux 端口原生对象一致；Android 参考文档把它列为字符串，源码实际把数组片段拼入 JSON。 |
| `cpu_temp` | 最高温或 `-1` | 两端一致。 |
| `client_ip` | 空串 | 上游来自 HTTP 请求上下文；候选未绑定 HTTP 会话，不虚构客户端 IP。 |
| `cpu_usage` | 自启动累计占比或 `null` | 上游为短间隔差分采样；语义不同。 |
| `mem_usage` | 一位小数百分比 | 与上游计算一致。 |
| `cpuFreqInfo` / `cpuUsageInfo` / `memInfo` | 原生对象 | Android 参考文档列为字符串，实际 JSON 源码输出对象片段；Linux 端口输出字典。 |
| `current_now` / `voltage_now` | 微安/微伏整数，不可读为 `-1` | 电流可能先来自充电 RPC；上游只取 sysfs。Android 原件允许负电流。 |
| `is_reached_data_flow_limit` | `null` | 上游为布尔值，候选未读取流量阈值状态。 |
| `uptime` | 秒级整数或 `-1` | 与 Linux 端口一致；Android 原件输出毫秒级 `boot_time`。 |
| `modem` | `null` | Linux 端口输出 modem 字典；候选未采集基带状态。 |

Android 原件额外输出的 `billing_cycle_data`、`billing_cycle_start`、`billing_cycle_end`、`boot_time` 不在本候选中构造。Linux 端口未输出的部分 NX302J 启动与限充字段位于顶层 `boot`、`charge`、`usb` 组。

### `ufi.usb_status`

| 字段 | 类型 | 规则 |
|---|---|---|
| `maxSpeed` | integer | 已枚举 USB 从设备最大 Mbps，无设备为 `0`。 |
| `details.typec_mode` | string | `gadget/host/unknown`。 |
| `details.gadget_speed` | string | UDC 标签或原始非 `UNKNOWN` 文本，未知为 `unknown`。 |
| `details.devices` | array | 每项 `{path,product,speed}`，按 `path` 升序。 |

### `ufi.fields`

| 字段 | 类型 | 规则 |
|---|---|---|
| `battery_value` | integer | `device.battery.capacity`，缺失为 `-1`。 |
| `battery_vol_percent` | integer | 与 `battery_value` 相同。 |
| `battery_charging` | string | 充电中或已充满为 `"1"`，否则 `"0"`。 |
| `battery_status` | string | 电池状态文本。 |
| `usb_port_switch` | string | 设备角色为 `"1"`，否则 `"0"`。 |
| `usb_network_protocal` | string | `"0"`、`"1"`、`"2"` 或空串；规则见 USB 投影表。 |
| `WiFiModuleSwitch` | string | `hotspot.up=true` 时为 `"1"`，否则为 `"0"`。 |

上表七个字段是 UFI Panel 设备管理所需的子集投影，不包含终端身份、短信、WiFi 客户端 MAC 列表、APN、锁频或流量统计字段。`queryWiFiModuleSwitch` 与 `queryAccessPointInfo` 的完整 UFI 响应仍由热点兼容路由提供。读取其他字段时返回空值比伪造状态更安全。

## 九、来源错误与降级

| 场景 | 输出 |
|---|---|
| `e5-charge.get` 失败 | `charge.source:"unavailable"`、`source_ok:false`、`available:false`，电池可回退 sysfs；`ok:false`、`partial:true`。 |
| 充电源返回非法 JSON | 来源错误为 `invalid_json`。 |
| 充电源 JSON 合法但不是对象 | 来源错误为 `invalid_object`。 |
| 来源输出超过 256 KiB | 来源错误为 `source_too_large`。 |
| ubus 退出码 7、-7 或 249 | 归类为 `ubus_timeout`。libubus 的 `UBUS_STATUS_TIMEOUT` 为 7，部分实现以负返回值或 249 退出。`NOT_FOUND` 的 4 不再误报超时。 |
| 其他非零退出 | `ubus_call_failed`。 |
| 无法启动只读子进程 | `ubus_unavailable`。 |
| 读取或关闭管道异常 | `ubus_read_failed` / `ubus_close_failed`。 |
| USB 来源失败或合同错误 | `usb.source_ok:false`、`role:"none"`、`host_supported:false`、`typec_mode:"unknown"`。 |
| USB 能力矛盾或强制覆盖 | 保留可审计来源，关闭危险能力，`ok:false`，记录 `usb_contract_invalid`。 |
| 启动来源失败或模板异常 | `boot.source_ok:false`、目标 `unknown`、能力全关，记录稳定错误码。 |
| 标准热点快照缺失、调用失败或 `available=false` | `hotspot.source_ok:false`、`available:false`、`up:false`、`WiFiModuleSwitch:"0"`，记录 `hotspot_unavailable`。 |
| 热点快照顶层字段类型、范围无效或 `clients` 不是数组 | `hotspot.source_ok:false`、`available:false`、`up:false`，记录 `hotspot_contract_invalid`。 |
| 客户端数组含非法 MAC 或 `via` 字段 | 热点仍可用，`clients_known:false`、`client_count:null`，不输出客户端列表。 |
| 热点所有者返回非空安全错误文本 | 保留合法快照并记录 `hotspot_reported_error`，顶层 `ok:false`、`partial:true`。 |
| SELinux 文件不可读 | `status:"Disabled"`、`available:false`。 |
| 存储命令失败 | 存储数值 `null`、`ok:false`，记录 `storage_*` 错误。 |

所有来源输出限长 256 KiB，所有文件读取限长 256 KiB。来源管道读取失败时关闭句柄；返回文本不包含子进程 stderr 或模拟异常文本。

## 十、未覆盖范围

本候选没有实际 UFI Panel APK、已认证的 UFI HTTP 会话、真实请求抓包或目标机 `libucode` 运行证据。它也没有实现 `/api/ui/action` 写接口，不修改充电阈值、USB 角色、SELinux、启动意图、`misc`、任何分区或 Android B。

聚合器不读取热点 PSK，因此完整的 `queryAccessPointInfo` 仍依赖 `ufi-compat` 的热点适配层。Android 切换只读取 `nxboot.status`，不提供写动作，也不调度重启。USB host 切换涉及 Type-C 重新协商和管理通道中断，不在本候选的只读路径中执行。

以上差异表基于仓库当前源码和 2026-12-18 实机只读证据核对。部署前仍须在目标环境验证真实 ubus ACL、ucode 版本支持的 `fs.glob`、板级 `hotspot-uci.uc` 导入与 pipe 行为、sysfs 实际布局和 UFI Panel 客户端请求字段。
