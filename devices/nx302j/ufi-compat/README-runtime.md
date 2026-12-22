# NX302J UFI-TOOLS runtime staging

`runtime-stage.py` 是一个纯 Python 标准库工具，用来把当前仓库中固定版本的
UFI-TOOLS Python 包和静态资源安装到一个已经存在的 NX302J OpenWrt 离线根目录。
工具只读写文件，不调用 WSL、Linux shell、网络服务或手机。

## 固定输入

有效源根默认为仓库内的 `e5-linux/rootfs/overlay`。只读取以下内容：

- `usr/lib/ufi-tools/ufitools`
- `usr/share/ufi-tools/www`
- `usr/share/ufi-tools/www-linux`
- `usr/bin/ufi-tools`
- `var/lib/ufi-tools/config.json`

源清单固定为 57 个文件，其中 Python 包 29 个、`www` 25 个、
`www-linux` 1 个、启动器 1 个、源配置 1 个。完整逐文件 SHA-256 清单位于
`runtime-stage.py` 的 `SOURCE_SHA256`。文本文件按 UTF-8 读取并把换行规范化为
LF 后校验。WebP、JPEG、PNG、GIF、ICO 和字体文件按原始字节校验。缺失文件、
额外文件、未知哈希、不合格文件类型和任何源符号链接或 Windows reparse point
都会终止 staging。

## 离线根约束

`--root` 必须指向已经存在的目录，并包含：

```text
etc/e5/device-profile
```

该文件去除首尾空白后的内容必须严格等于 `nx302j`。工具拒绝文件系统根目录、E5
源码树及其父目录、源码覆盖目录、helper 所在目录以及离线根路径或输出路径中的
符号链接。仓库内的 `e5-linux/out/...` 可以作为隔离的离线测试根。

## 生成安全配置

新建目标配置时，工具以固定源配置为基础，强制写入以下认证不变量：

```json
{
  "kano_weak_token": false,
  "login_token_enabled": true
}
```

`login_token` 只接受 64 位 SHA-256 十六进制摘要，并拒绝上游默认弱口令摘要。
离线根中已经存在且通过校验的配置会逐字节保留，因此后续 staging 不会覆盖用户
修改的端口、绑定地址或扩展字段。

全新 staging 需要以下任一项：

- 调用 Python API 时传入 `token_hash=...`
- 当前 PowerShell 进程设置 `UFI_TOOLS_TOKEN_SHA256`
- 离线根中已经存在一份有效配置

可用内置的隐藏输入模式生成摘要。该模式要求输入两次，终端不回显，成功时只输出
64 位 SHA-256 摘要；空值、长度不在 8 到 128 位、缺少字母或数字、两次不一致及
上游默认弱口令都会被拒绝，失败信息不包含输入内容：

```powershell
python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\runtime-stage.py `
    --hash-token
```

也可以直接在 PowerShell 中从隐藏输入计算摘要。以下示例只保留摘要，不把口令
写入命令行、仓库或日志：

```powershell
$secure = Read-Host 'UFI-TOOLS strong token' -AsSecureString
$bstr = [Runtime.InteropServices.Marshal]::SecureStringToBSTR($secure)
$chars = [char[]]::new($secure.Length)
try {
    [Runtime.InteropServices.Marshal]::Copy($bstr, $chars, 0, $chars.Length)
    $bytes = [Text.Encoding]::UTF8.GetBytes($chars)
    $sha256 = [Security.Cryptography.SHA256]::Create()
    try {
        $tokenHash = -join ($sha256.ComputeHash($bytes) | ForEach-Object {
            $_.ToString('x2')
        })
    }
    finally {
        $sha256.Dispose()
        [Array]::Clear($bytes, 0, $bytes.Length)
    }
}
finally {
    [Runtime.InteropServices.Marshal]::ZeroFreeBSTR($bstr)
    [Array]::Clear($chars, 0, $chars.Length)
}

$env:UFI_TOOLS_TOKEN_SHA256 = $tokenHash
try {
    python -B -X utf8 `
        .\e5-linux\devices\nx302j\ufi-compat\runtime-stage.py `
        --root 'D:\openwrt-nx302j-root'
}
finally {
    Remove-Item Env:UFI_TOOLS_TOKEN_SHA256 -ErrorAction SilentlyContinue
}
```

## Staging

本地离线根执行一次 staging：

```powershell
$env:UFI_TOOLS_TOKEN_SHA256 = '<64 位测试摘要>'
python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\runtime-stage.py `
    --root 'D:\openwrt-nx302j-root'
Remove-Item Env:UFI_TOOLS_TOKEN_SHA256
```

后续只读检查不需要 token 环境变量：

```powershell
python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\runtime-stage.py `
    --root 'D:\openwrt-nx302j-root' `
    --check
```

`--check` 不写文件，也不导入目标 Python 包。它会报告缺失文件、内容漂移、权限
漂移和无效认证配置。重复执行 staging 是幂等的，有效的现有配置不会被覆盖。

写入流程先校验全部源文件和目标路径，再在目标文件同目录创建临时文件。提交阶段
使用 `os.replace` 逐文件原子替换，任一提交或临时写入失败时恢复已替换文件并删除
新建文件与目录。

## 输出

成功后离线根包含 59 个文件：

```text
/usr/lib/ufi-tools/ufitools/...          完整 Python 包，29 个文件
/usr/share/ufi-tools/www/...             完整静态资源，25 个文件
/usr/share/ufi-tools/www-linux/...       浏览器兼容 shim，1 个文件
/usr/bin/ufi-tools                       启动器，1 个文件
/etc/ufi-tools/config.json               强认证配置，权限 0600
/usr/libexec/nx302j/ufi-tools-launch.py 强认证启动预检，权限 0644
/etc/init.d/ufi-tools                    procd 服务，权限 0755
```

配置放在 `/etc/ufi-tools`，使用持久化配置位置。服务显式设置：

```text
PYTHONPATH=/usr/lib/ufi-tools
UFI_TOOLS_DATA=/etc/ufi-tools
UFI_TOOLS_WWW=/usr/share/ufi-tools/www
UFI_TOOLS_SHIM=/usr/share/ufi-tools/www-linux
PYTHONDONTWRITEBYTECODE=1
```

`/etc/init.d/ufi-tools` 仅使用 OpenWrt procd，入口为：

```text
/usr/bin/python3 /usr/libexec/nx302j/ufi-tools-launch.py
```

启动预检在任何情况下都要求配置为普通文件、权限 0600，且
`login_token_enabled` 为 `true`、摘要合法且不是上游默认弱摘要、
`kano_weak_token` 不为 `true`。缺失、损坏或认证被关闭的配置会拒绝启动，
避免上游 `Config` 在文件缺失时回退到默认 `admin` 摘要。预检通过后设置
`umask 077`，再执行 `/usr/bin/python3 -m ufitools serve`，使运行期令牌轮换
写出的配置仍保持仅属主可读写。服务使用 `procd_set_param term_timeout 5` 和
`procd_set_param respawn`，失败后交由 procd 处理。脚本没有
`reboot`、`systemctl`、NetworkManager、ModemManager 或 `nmcli` 调用。
staging 不创建 `/etc/rc.d/S95ufi-tools` 自启链接，部署后需由验收人员显式
选择是否启用服务。

staging 不复制以下内容：

- systemd unit
- NetworkManager profile 或插件
- ModemManager unit
- Debian 包元数据和依赖声明
- 上游的 `/var/lib/ufi-tools/config.json` 目标路径

兼容层文件来自固定源包，helper 不伪造暂未适配的 UFI API 操作。例如锁频、锁小区、
短信和厂商登录操作仍由上游兼容层抛出 `ApiError`，不会返回伪成功。

## 单元测试

只使用本机 Python 和 PowerShell，不访问设备：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover `
    -s .\e5-linux\devices\nx302j\ufi-compat `
    -p 'test_runtime_stage.py' `
    -v
```

测试覆盖固定 57 文件源清单、逐文件哈希、陌生哈希、额外文件、缺失文件、源与目标
符号链接、profile 和根目录约束、完整输出清单、配置认证不变量、procd 脚本安全
约束、幂等、用户配置保留、`--check` 只读、漂移检测、提交失败回滚、临时写入失败、
上游 `ApiError` 语义和 CLI 环境变量流程。测试使用固定测试口令并只把其 SHA-256
写入临时配置，不包含真实凭据。

## 完整兼容组合与协议测试

本目录的完整安装顺序为：

```text
runtime-stage.py
stage.py
stage.py --check
```

运行后，UFI Panel 的热点发现链为：

```text
GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo
Application.dispatch()
ui_compat.get_cmd()
nx_ufi.hotspot_fields()
/usr/libexec/nx302j/ufi-hotspot.uc
/usr/libexec/nx302j/hotspot-uci.uc ufi_fields(cursor())
  -> wireless.radio0 / wireless.default_radio0
  -> network.wireless status
```

`/usr/libexec/unisoc-modem/hotspot.uc` 保持上游 `e12e6b0` 的 23 行原字节，只导出
`config/set`。NX302J 的 `snapshot`、`update`、`ufi_fields`、`ufi_action`、
`runtime`、`status`、`sleep_status` 和 `sleep_set` 位于独立板级模块
`/usr/libexec/nx302j/hotspot-uci.uc`。
`hotspot.ufi_fields()` 只在标准快照声明 `secured === true` 时读取受保护密钥。
`WiFiModuleSwitch` 与 `AccessPointSwitchStatus` 都以标准 UCI 运行时的 `up`
为准。

`POST /api/ui/action` 的写入路径如下：

```text
switchWiFiModule
  hotspot.ufi_action(cursor(), form)
  hotspot.set(cursor(), on)

switchWiFiChip
  hotspot.ufi_action(cursor(), form)
  hotspot.snapshot(cursor())
  hotspot.set(cursor(), true)

setAccessPointInfo SSID
  hotspot.ufi_action(cursor(), form)
  hotspot.set_access_point(cursor(), form)

setAccessPointInfo 密码
  hotspot.ufi_action(cursor(), form)
  hotspot.set_access_point(cursor(), form)

setAccessPointInfo 安全/广播/客户端数/隔离
  OPEN / WPA2PSK / WPA3PSK / WPA2PSKWPA3PSK
  hidden / maxassoc / isolate

SET_USB_NETWORK_PROTOCAL
  ui_compat POST dispatch
  nx_ufi.usb_network_action(form)
  /usr/libexec/unisoc-modem/device-usb set-net <ncm|rndis|ecm> permanent 1
  device-usb get 回读并校验，失败时恢复原值
```

频段不匹配、索引修改、非法认证组合或超出 1–64 的客户端上限会被拒绝。
标准 UCI 重载未确认时返回 HTTP 500 JSON 错误，不返回 `result=success`。
当标准 UCI 条目没有 `maxassoc` 时，读侧保持 UFI 的默认值 `8`，写入后才生成该项。

`GET /api/ui/fields` 对电池电量、充电状态、当前电压电流、USB 网络协议等字段统一
投影自 `/usr/libexec/nx302j/ufi-device.uc`，避免与 `/api/baseDeviceInfo` 两套
数据源不一致。USB 协议 `0/1/2` 分别对应 NCM、RNDIS、ECM。

只读设备路由链如下：

```text
GET /api/baseDeviceInfo
GET /api/usb_status
GET /api/SELinux
GET /api/getOnlyRndisSwitch
Application.dispatch()
ui_compat.register()
nx_ufi_device_routes.register()
nx_ufi_device.snapshot()
/usr/bin/ucode /usr/libexec/nx302j/ufi-device.uc
```

前三个路径分别回放聚合器的 `ufi.baseDeviceInfo`、`ufi.usb_status` 和
`ufi.selinux`。`/api/SELinux` 保持上游公开白名单，其余三个路径继续经过
UFI-TOOLS 三头鉴权。`/api/getOnlyRndisSwitch` 将
`ufi.fields.usb_network_protocal == "1"` 投影为 `{"result":"true"}`，其余合法
网络模式投影为 `{"result":"false"}`。该响应结构仍需真实 APK 抓包确认。

NX302J 的 `ui_compat.py` 补丁不再调用完整 `UiFields.snapshot()`。热点字段由
`nx_ufi.hotspot_fields()` 提供，电池、电流、电压与 USB 网络字段由
`nx_ufi.device_fields()` 提供，网络、信号、流量和电源展示字段由
`nx_ufi.web_fields()` 从上游 `mu300dash status` 只读映射并短时缓存。读取失败时
对应字段返回空字符串，避免单个字段阻塞整个 `/api/ui/fields` 请求。真实 UFI Panel
APK 会话与写操作合同仍需抓包验收。

只读路由模块只注册 GET 路径，不包含 shell、安装、位置、热点写入、USB 写入或
启动写入入口。`/api/ui/action` 的 `SET_USB_NETWORK_PROTOCAL` 单点映射到现有
`device-usb` 所有者；Linux 侧没有 ADB 所有者，因此不注册 `adb_alive` 与
`adb_wifi_setting`。

离线 HTTP 协议入口：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 `
    .\e5-linux\devices\nx302j\ufi-compat\protocol-test.py
```

该入口在临时离线根中运行两个 installer，加载真实 UFI-TOOLS 包，在
`127.0.0.1:2333` 启动真实 HTTP 服务，并验证强认证、401、200、500、热点字段、
hostapd 关闭状态、SSID 修改、密码修改、密码脱敏，以及只读设备路由的认证边界、
聚合器投影、SELinux 公开白名单和失败脱敏。热点所有者由本目录
`ucode_harness.cjs` 模拟，设备聚合器由 `ufi-device/ucode_harness.cjs` 运行
已安装的 `ufi-device.uc`。热点模块由 `ucode_harness.cjs` 模拟板级
`/usr/libexec/nx302j/hotspot-uci.uc` 的 `ufi_fields` 与 `ufi_action`。输出固定为
`hardware_verified=false`。

`test_protocol_runtime.py` 会再次执行上述 CLI 入口，并在独立临时根中直接核验
配置、procd 启动命令、HTTP 401/200/500 语义以及导入后不留下 `__pycache__` 或
`.pyc` 文件。

## 统一覆盖层与调用方边界

`hotspot-compat/stage_ufi.py` 是 `ufi-compat/stage.py` 的兼容入口。两个入口都安装
同一组文件，并只向 `usr/lib/ufi-tools/ufitools/api/ui_compat.py` 写入
`NX302J_UFI_COMPAT_V1` 标记和固定哈希
`9c7aa6267b4658a46f078c280b7c4702f764a6eed5700607cec0c479d5643455`。
上一版 `9f90caa8...` 会迁移字段聚合与 USB 动作补丁，更早的 `6503df63...`
会先迁移到标准 UCI 注释后再升级。

旧版 `NX302J_HOTSPOT_UFI_OVERLAY_V1` 补丁只有在字节哈希精确等于
`e6d64933831899dfbdd4ea44693504de7ec2e1e20e89b9f3aa1cbfa3031ad70a` 时才作为可迁移
状态接受。迁移会在同一事务中安装统一覆盖层的六个文件，并移除哈希已核对的旧
`usr/libexec/unisoc-modem/hotspot-bridge.uc`、`hotspot-ufi.uc` 与
`usr/lib/ufi-tools/ufitools/api/nx_hotspot.py`。旧标记被改动、旧产物缺失哈希依据或
新目标已有未知内容时，在写入前失败。源目录已删除这些旧模板，新 staging 不再安装它们。

当前 `e5-linux/devices/nx302j/stage.py` 的 `_stage_ufi_overlay()` 依次调用：

```text
ufi-compat/runtime-stage.py
hotspot-compat/stage.py
hotspot-compat/stage_ufi.py
```

父级调用的 `hotspot-compat/stage_ufi.py` 会把 `stage`、`check`、`main` 与
`_pinned_baseline` 转交给本目录的 `ufi-compat/stage.py`。因此父级规划根中安装的
是 `nx_ufi.py`、`nx-ufi-bridge.uc`、只读设备聚合器与统一 `ui_compat.py` 补丁。
`hotspot-compat/stage.py` 同时安装上游 `hotspot.uc` 原字节与板级
`/usr/libexec/nx302j/hotspot-uci.uc`，并停止改写上游 `api.uc` / `dash.uc`。

三个写入器都在目标目录使用唯一临时文件，写满后 `fsync` 文件，替换或删除后同步
父目录；提交失败会恢复原文件与旧标记状态。固定路径的临时文件和备份文件不再使用，
预先存在的同名普通文件也不会被删除。

UFI 前端的 `requests.js` 对字段读取设置 5000 ms 超时，对动作请求使用默认
10000 ms 超时。NX302J 所有者的热点启停最长约 20 秒，SSID 切换和无线接口确认
最长约 28 秒。真实部署后需要关注客户端提前中止动作请求的行为。

## 未验证的目标机步骤

本 helper 的测试全部在 Windows 离线目录完成。以下行为仍需在目标机或有代表性的
OpenWrt 根环境中验收：

- `/usr/bin/python3` 的确切版本和标准库模块可用性
- `/etc/rc.common` 与 procd 对生成脚本的实际解析
- `/usr/bin/python3 -m ufitools serve` 是否成功监听
- `/etc/ufi-tools/config.json` 的 0600 权限和运行用户可读性
- `/usr/bin/ufi-tools` 启动器的解释器和可执行行为
- 静态资源路径、浏览器缓存和 `www-linux` shim 的实际加载
- procd 自动重启、手动停止和开机启动
- UFI-TOOLS API 与当前 NX302J AT、网络和系统控制面的接口兼容性
- 目标机持久化分区是否保留 `/etc/ufi-tools/config.json`
- UFI Panel APK 或真实客户端发起的认证、发现、改名和改密流程
- 真实 libucode、OpenWrt Python ABI 与标准 UCI `hotspot.uc` 交互
- 真实 UFI Panel 对 `/api/baseDeviceInfo`、`/api/usb_status`、
  `/api/SELinux` 与 `/api/getOnlyRndisSwitch` 的完整字段、参数、响应键和错误码
- 真实 `e5-charge.get`、`device-usb get`、`nxboot.status`
  只读 ubus ACL，以及目标机 sysfs 与 SELinux 路径
