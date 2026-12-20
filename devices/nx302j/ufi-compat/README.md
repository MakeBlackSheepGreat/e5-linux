# NX302J UFI-TOOLS 热点兼容层

本目录提供两项离线能力。`runtime-stage.py` 安装固定版本的 UFI-TOOLS Python 包、静态资源和 procd 服务。`stage.py` 在运行时之上安装 NX302J 热点路由与只读设备路由适配。

两个安装器只操作显式指定的离线根目录，不调用 adb、SSH、UCI、ubus、NetworkManager、hostapd CLI 或设备服务。协议测试只绑定本机回环地址并模拟所有者。

## UFI Panel 调用路径

上游前端代码位于 `e5-linux/rootfs/overlay/usr/share/ufi-tools/www/script/`。热点面板使用以下接口。

### 发现与读取

```text
GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo
```

调用链如下。

| 层 | 行为 |
|---|---|
| `Application.dispatch()` | 校验 `kano-t`、`kano-sign` 与 `authorization` |
| `ui_compat.get_cmd()` | 识别两个热点查询名 |
| `nx_ufi.hotspot_fields()` | 通过固定 argv 启动 `/usr/libexec/nx302j/ufi-hotspot.uc` |
| `nx-ufi-bridge.uc` | 调用 `/opt/nx-e5/nx-hotspot.uc` 的 `GET /snapshot` |
| `/wifi-key` | 仅在快照声明 `secured === true` 时读取 |

返回字段固定为顶层 `WiFiModuleSwitch` 与 `ResponseList`。`WiFiModuleSwitch` 和 `AccessPointSwitchStatus` 都来自快照中的 `wifi.up`，因此 hostapd 实际关闭时不会显示为开启。

### 热点开关与频段

```text
POST /api/ui/action
```

| `action` | 上游所有者调用 | 结果 |
|---|---|---|
| `switchWiFiModule` | `POST /wifi`，正文为 `{"on": true}` 或 `{"on": false}` | 所有者确认后才返回 `{"result":"success"}` |
| `switchWiFiChip` | 先读 `GET /snapshot`，频段匹配后调用 `POST /wifi {"on":true}` | 不匹配时返回“无线频段切换不受支持” |

### 修改 SSID 与密码

`setAccessPointInfo` 继续使用 UFI Panel 的表单字段。桥接层先读取真实快照和当前密钥，只有值发生变化时才写入。

| 请求变化 | 所有者调用 |
|---|---|
| SSID 改变 | `POST /settings/hotspot {"id":"ssid","value":"新名称"}` |
| 密码改变 | `POST /settings/hotspot {"id":"key","value":"明文新密码"}` |
| SSID 与密码同时改变 | 先写 `ssid`，后写 `key` |
| 值未改变 | 不写所有者，返回 `applied: []` |

UFI 表单中的 base64 密码随请求 JSON 写入 `ucode` 子进程 stdin。桥内解码后只把明文值传给所有者。命令参数、环境变量、HTTP 响应和错误文本都不包含明文密码。

如果密码写入失败且 SSID 已改，适配层会尝试把 SSID 回退到旧值。回退失败时返回“热点密码更新失败，名称回退未确认”，不会伪造成功。

认证方式切换、频段切换、隐藏 SSID、客户端隔离、最大客户端数和热点索引修改均被拒绝。开放热点不得携带密码。

## 只读设备路由

`stage.py` 同时安装 `ufi-device` 的只读聚合器、Python 适配器和 HTTP 路由模块。路由注册在 `ui_compat.register()` 末尾，因此会覆盖上游 `base.py` 的同名本地读取实现。

| 方法与路径 | 认证 | 响应来源 |
|---|---|---|
| `GET /api/baseDeviceInfo` | 三头鉴权 | `snapshot["ufi"]["baseDeviceInfo"]` |
| `GET /api/usb_status` | 三头鉴权 | `snapshot["ufi"]["usb_status"]` |
| `GET /api/SELinux` | 上游公开白名单 | `snapshot["ufi"]["selinux"]` |
| `GET /api/getOnlyRndisSwitch` | 三头鉴权 | `{"result":"true"}` 或 `{"result":"false"}` |

`getOnlyRndisSwitch` 当前按 `snapshot["ufi"]["fields"]["usb_network_protocal"] == "1"` 投影为字符串布尔结果。该路由的响应键名与类型尚未通过真实 UFI Panel 请求确认。

只读路由不注册 `adb_alive`、`adb_wifi_setting` 或其他未确认的 Panel 路由。Linux 侧没有 ADB 所有者，伪造就绪状态会误导客户端。新增模块只注册 GET 路由，不提供 shell、安装、位置、热点写入、USB 写入或启动写入入口。

## 强认证与 2333 服务

`runtime-stage.py` 生成的 `etc/ufi-tools/config.json` 必须满足以下条件。

| 键 | 要求 |
|---|---|
| `login_token_enabled` | 必须为 `true` |
| `login_token` | 64 位 SHA-256 十六进制摘要 |
| `kano_weak_token` | 不得为 `true` |
| 上游默认摘要 | 禁止使用 |
| `port` | 新建配置固定继承上游 `2333`，已有有效配置中的自定义值逐字节保留 |
| `bind` | 新建配置固定继承上游 `0.0.0.0`，已有有效配置中的自定义值逐字节保留 |

生成的 `/etc/init.d/ufi-tools` 使用 procd 调用
`/usr/libexec/nx302j/ufi-tools-launch.py`。预检会拒绝缺失、损坏、权限不是
0600、禁用认证或使用默认弱摘要的配置，然后设置 `umask 077` 并执行
`/usr/bin/python3 -m ufitools serve`。服务从上述配置读取端口，新建配置为
2333，自定义端口仅在已有有效配置中保留。

## 离线安装顺序

```powershell
$env:UFI_TOOLS_TOKEN_SHA256 = '<64 位测试摘要>'
try {
    python -B -X utf8 `
        .\e5-linux\devices\nx302j\ufi-compat\runtime-stage.py `
        --root '<nx302j-offline-root>'
}
finally {
    Remove-Item Env:UFI_TOOLS_TOKEN_SHA256 -ErrorAction SilentlyContinue
}

python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\stage.py `
    --root '<nx302j-offline-root>'

python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\stage.py `
    --root '<nx302j-offline-root>' `
    --check
```

安装后新增以下热点路由与只读设备路由文件。

```text
usr/libexec/nx302j/ufi-hotspot.uc
usr/libexec/nx302j/ufi-device.uc
usr/lib/ufi-tools/ufitools/api/nx_ufi.py
usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py
usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py
usr/lib/ufi-tools/ufitools/api/ui_compat.py
```

## 离线协议测试

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\protocol-test.py

python -B -X utf8 -m unittest discover `
    -s .\e5-linux\devices\nx302j\ufi-compat `
    -p 'test_*.py' `
    -v

node --check `
    .\e5-linux\devices\nx302j\ufi-compat\ucode_harness.cjs
```

`protocol-test.py` 在临时 NX302J 离线根中依次运行 `runtime-stage.py` 和 `stage.py`，随后导入真实 UFI-TOOLS 包并在 `127.0.0.1:2333` 启动 HTTP 服务。测试覆盖强认证、401、热点读取、hostapd 关闭状态、开关、频段检查、SSID 修改、密码修改、错误语义、密码脱敏，以及四个只读设备路由的认证边界、聚合器投影、SELinux 公开白名单和失败脱敏。

测试输出固定包含 `hardware_verified=false`。Node.js 逻辑桩验证真实 `nx-ufi-bridge.uc` 与 `ufi-device.uc` 的控制流，并模拟 `/opt/nx-e5/nx-hotspot.uc` 与只读 ubus 响应。该测试不能证明 libucode 解析、OpenWrt ABI、真实 hostapd 重载、真实 ubus ACL、sysfs 布局或无线接口生效。

## 2026-12-18 只读设备证据

通过 `.\tools\nx302j-ssh.ps1` 只读核对以下项目。

| 项目 | 结果 |
|---|---|
| profile / hostname | `nx302j` / `nx302j` |
| OpenWrt | `25.12.5 r33051-f5dae5ece4` |
| kernel | `6.18.54-nx302j-lts3` |
| boot ID | `a809bbfa-1843-4c2f-b964-a0dc7219577d` |
| hostapd 对象 | `hostapd.wlan0`，`ENABLED` |
| 无线状态 | `5180 MHz`，信道 `36`，SSID `NX302J-4BDC` |
| ucode 与所有者 | 均存在 |
| UFI-TOOLS 包与配置 | 均未安装 |
| 2333 监听 | `0` |
| UFI init 脚本 | 不存在 |

本次没有读取热点密码，没有写入设备，没有启停服务，没有修改网络。

## 集成注意项

| 项目 | 当前状态 |
|---|---|
| 根目录 staging | `e5-linux/devices/nx302j/stage.py` 调用的 `hotspot-compat/stage_ufi.py` 现为本目录 `stage.py` 的兼容入口，两者安装同一组六个文件 |
| 统一标记 | `ui_compat.py` 只写 `NX302J_UFI_COMPAT_V1`，补丁后 SHA256 为 `6503df63b7bcd427a7a35dc6bea93c4e064f76162213eccc0ce00963a6f78ee1` |
| 旧标记迁移 | 只接受完整匹配 `NX302J_HOTSPOT_UFI_OVERLAY_V1` 旧补丁哈希 `e6d64933831899dfbdd4ea44693504de7ec2e1e20e89b9f3aa1cbfa3031ad70a` 的 `ui_compat.py`，迁移为新标记并安装统一覆盖层；已校验的旧 `hotspot-bridge.uc` 与 `nx_hotspot.py` 随同一事务移除 |
| 迁移安全 | 旧标记或旧桥接、适配文件只要有一处未知改动即拒绝写入，不覆盖也不删除未知文件 |
| 原子写入 | 临时文件由 `tempfile.mkstemp` 在目标目录唯一命名，写入后执行 `os.fsync`，提交和回滚后同步父目录；不创建固定的 `.ufi-compat.tmp` 或 `.backup` |
| 真机部署 | UFI-TOOLS 尚未安装，2333 端口当前无监听，真实 UFI Panel 端到端测试尚未完成 |
| 客户端证据 | 当前已验证上游 UFI-TOOLS 路由合同，尚未取得 UFI Panel APK 抓包或真实客户端请求日志 |
| 硬件写入 | 离线测试全部使用模拟所有者，真实热点启停、改名和改密仍需独立实机验收 |
| 前端超时 | `requests.js` 的字段读取使用 5000 ms，动作请求默认 10000 ms。所有者启停最长约 20 秒，SSID 切换和生效确认最长约 28 秒，客户端可能先中止请求 |

部署后需要单独确认 UFI-TOOLS 服务账号可执行 `/usr/bin/ucode`，并可读取
`/usr/libexec/nx302j/ufi-hotspot.uc`、`/usr/libexec/nx302j/ufi-device.uc` 与
`/usr/libexec/unisoc-modem/hotspot-ufi.uc`。设备聚合器需要只读 ubus 权限
`e5-charge.get`、`nxboot.status`，以及执行上游 `device-usb get` 的权限。
