# NX302J UFI 只读设备聚合器

本目录实现 `nx302j-ufi-device-v1` 只读快照，供 UFI Panel 的设备管理路由使用。

## 文件

| 文件 | 作用 |
|---|---|
| `ufi-device.uc` | 规范实现。只读采集并校验状态，输出单一 `nx302j-ufi-device-v1` 快照。 |
| `nx_ufi_device.py` | Python 兼容桥接器。固定启动 `/usr/bin/ucode /usr/libexec/nx302j/ufi-device.uc`，限制超时与输出大小，并验证完整输出合同。 |
| `test_ufi_device.py` | 离线聚合、错误降级和适配器合同测试。 |
| `ucode_harness.cjs` | Node.js 状态桩，模拟只读 ubus、sysfs 和板级 `hotspot-uci.uc` 快照。 |
| `FIELDS.md` | 字段定义、降级规则及与 UFI 上游实现的差异。 |

## 状态来源

| 类别 | 固定来源 |
|---|---|
| 充电 | `ubus -t 4 call e5-charge get '{}'`，不保留旧 RPC 来源别名 |
| USB | `/usr/libexec/unisoc-modem/device-usb get` |
| 热点发现 | `import * as hotspot from '/usr/libexec/nx302j/hotspot-uci.uc'`，调用 `hotspot.snapshot(cursor())` |
| 启动 | `ubus -t 4 call nxboot status '{}'` |
| SELinux / 存储 / CPU / 温度 | sysfs、`/proc` 与只读 `df -Pk` |

板级模块由 `hotspot-compat/hotspot-standard-uci.uc` 安装为
`/usr/libexec/nx302j/hotspot-uci.uc`，提供标准 UCI/netifd 扩展。上游
`/usr/libexec/unisoc-modem/hotspot.uc` 保持 `e5-linux@e12e6b0` 原字节，只包含
`config/set`。聚合器只读取脱敏快照，不读取 Wi-Fi 密钥，不输出客户端 MAC 列表，
也不调用热点写入接口。

## 快照合同

顶层输出固定为 `nx302j-ufi-device-v1`：

- `sources` 固定包含 `e5-charge`、`device-usb`、`nx-boot`、`hotspot-owner`、
  `selinux`、`storage` 和 `device`，不接受额外旧来源键。
- `charge.source` 只允许 `e5-charge`、`unavailable`。
- `hotspot.source` 字段合同固定 `hotspot.uc`，`iface=default_radio0`、`radio=radio0`、
  `owner=hostapd.wlan0`、`manager=netifd`。
- `ufi.fields.WiFiModuleSwitch` 与 `hotspot.up` 保持一致。
- 单个来源失败时保持只读 JSON 输出，`ok:false`、`partial:true`，并在 `errors`
  中给出稳定错误码和经过清理的说明。

详细字段见 `FIELDS.md`。

## 离线验证

```powershell
python -B -X utf8 -m unittest discover -s devices/nx302j/ufi-device -p "test_*.py" -v
node --check devices/nx302j/ufi-device/ucode_harness.cjs
```

Node.js 逻辑桩验证字段投影、来源合同、错误脱敏和 Python 适配器。它不能替代
目标机上的真实 `ucode`、ubus ACL、sysfs 布局或 UFI Panel 端到端验收。
