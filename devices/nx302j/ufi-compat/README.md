# NX302J UFI-TOOLS 兼容层

本目录提供两项离线能力。`runtime-stage.py` 安装固定版本的 UFI-TOOLS Python
包、静态资源和 procd 服务。`stage.py` 在运行时之上安装 NX302J 热点路由、
充电/设备只读路由适配和 `ui_compat.py` 覆盖层。

两个安装器只操作显式指定的离线根目录，不调用 adb、SSH、UCI、ubus、
NetworkManager、hostapd CLI 或设备服务。协议测试只绑定本机回环地址并模拟
标准 UCI `hotspot.uc` 与只读 ubus。

## 热点兼容路径

`nx_ufi.py` 通过固定 argv 启动 `/usr/bin/ucode /usr/libexec/nx302j/ufi-hotspot.uc`。
桥接脚本只负责输入校验和错误脱敏，热点投影与操作委托给
`/usr/libexec/nx302j/hotspot-uci.uc` 的板级标准 UCI 扩展：

- `hotspot.ufi_fields(cursor())`
- `hotspot.ufi_action(cursor(), form)`

`hotspot-standard-uci.uc` 由 `hotspot-compat/stage.py` 安装到独立板级路径
`/usr/libexec/nx302j/hotspot-uci.uc`，使用 `wireless.radio0` /
`wireless.default_radio0`、`network.wireless status` 和 `wifi reload` 管理热点。
上游 `/usr/libexec/unisoc-modem/hotspot.uc` 保持 `e5-linux@e12e6b0` 原字节，只
导出 `config/set`，不再承载 NX302J 扩展；上游信息屏 `api.uc` 与 `dash.uc`
继续导入上游路径。旧的独立 hostapd 桥、`hotspot-ufi.uc`、
`/opt/nx-e5/nx-hotspot.uc` 和 `mu300-charge` 来源别名已无运行消费者。

UFI Panel 的热点接口保持如下。

```text
GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo
POST /api/ui/action
```

支持的 `action` 为 `switchWiFiModule`、`switchWiFiChip` 和
`setAccessPointInfo`。OpenSSID、认证方式切换、频段切换、隐藏 SSID、客户端隔离、
最大客户端数和热点索引仍按 `hotspot.uc` 的标准合同校验。

## 只读设备路由

`stage.py` 同时安装 `ufi-device` 的只读聚合器、Python 适配器和 HTTP 路由模块。
路由注册在 `ui_compat.register()` 末尾。

| 方法与路径 | 认证 | 响应来源 |
|---|---|---|
| `GET /api/baseDeviceInfo` | 三头鉴权 | `snapshot["ufi"]["baseDeviceInfo"]` |
| `GET /api/usb_status` | 三头鉴权 | `snapshot["ufi"]["usb_status"]` |
| `GET /api/SELinux` | 上游公开白名单 | `snapshot["ufi"]["selinux"]` |
| `GET /api/getOnlyRndisSwitch` | 三头鉴权 | `snapshot["ufi"]["fields"]["usb_network_protocal"]` |

只读路由不注册 ADB、shell、安装、位置、热点写入、USB 写入或启动写入入口。

## 强认证与服务

`runtime-stage.py` 生成的 `etc/ufi-tools/config.json` 必须满足：

| 键 | 要求 |
|---|---|
| `login_token_enabled` | `true` |
| `login_token` | 64 位 SHA-256 十六进制摘要 |
| `kano_weak_token` | 不得为 `true` |
| 上游默认摘要 | 禁止使用 |
| `port` | 新建配置继承上游 `2333`，已有有效配置保留 |
| `bind` | 新建配置继承上游 `0.0.0.0`，已有有效配置保留 |

生成的 `/etc/init.d/ufi-tools` 使用 procd 调用
`/usr/libexec/nx302j/ufi-tools-launch.py`。预检拒绝缺失、损坏、权限不是 `0600`
或使用弱认证的配置，然后设置 `umask 077` 并执行
`/usr/bin/python3 -m ufitools serve`。

## 安装文件

`stage.py` 安装以下文件：

```text
usr/libexec/nx302j/ufi-hotspot.uc
usr/libexec/nx302j/ufi-device.uc
usr/lib/ufi-tools/ufitools/api/nx_ufi.py
usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py
usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py
usr/lib/ufi-tools/ufitools/api/ui_compat.py
```

单独运行 `ufi-compat/stage.py` 时，离线根应先由 `hotspot-compat/stage.py`
安装上游热点原文件及带 UFI 投影的板级模块；否则桥接层按读取失败关闭，不伪造热点状态。

已有旧根中的已校验 `hotspot-bridge.uc`、`nx_hotspot.py` 和
`hotspot-ufi.uc` 会在同一事务中移除；未知改动拒绝删除。

## 离线验证

```powershell
python -B -X utf8 -m unittest discover -s devices/nx302j/ufi-compat -p "test_*.py" -v
python -B -X utf8 devices/nx302j/ufi-compat/protocol-test.py
node --check devices/nx302j/ufi-compat/ucode_harness.cjs
```

测试覆盖强认证、401、标准 UCI 热点字段和动作委托、错误脱敏、密码不回显、
四个只读设备路由的认证边界，以及离线 HTTP 协议烟雾测试。测试输出固定包含
`hardware_verified=false`，不能替代目标机 `libucode`、ubus ACL、无线接口与
真实 UFI Panel 验收。
