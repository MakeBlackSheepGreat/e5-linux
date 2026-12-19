# NX302J 热点兼容层与 UFI-TOOLS 路由覆盖层

本目录是离线兼容包，当前尚未部署到手机，也没有执行任何设备写操作。包内包含三层适配。`hotspot.uc` 把 e5、mu300、UFI-TOOLS 与本地 rpcd 的热点合同投影到 NX302J 独立 `hostapd.wlan0` 所有者。`stage_ufi.py` 现为 `ufi-compat/stage.py` 的兼容入口，两个入口统一安装 `nx_ufi.py`、`nx-ufi-bridge.uc`、只读设备路由与同一 `NX302J_UFI_COMPAT_V1` 路由补丁。LuCI 层只从 `nxhotspot` rpcd 读取同一状态，并在标准 wireless 视图中加入只读发现行与统一热点管理入口。

## 2026-12-18 Linux c13 只读实机证据

主会话通过项目已有 USB 直连 SSH 脚本核对了路由、项目专用主机密钥、主机密钥严格校验、设备身份和启动标识，未输出任何凭据。

| 项目 | 只读观测 |
|---|---|
| 型号与 profile | `努比亚小牛 NX302J`，`nx302j` |
| 主机名 | `nx302j` |
| OpenWrt | `25.12.5 r33051-f5dae5ece4` |
| 内核 | `6.18.54-nx302j-lts3` |
| `boot_id` | `a809bbfa-1843-4c2f-b964-a0dc7219577d` |
| 无线对象 | 仅见 `hostapd.wlan0`，`get_status` 为 `ENABLED`，`freq=5180`，`channel=36`，SSID 为 `NX302J-4BDC` |
| `network.wireless` | 对象和方法存在，`ubus call network.wireless status '{}'` 返回 `{}` |
| UCI `wireless` | 没有无线设备、接口或 AP 配置节，`/etc/config/wireless` 仅 33 字节 |
| 设备状态命令 | `/usr/libexec/unisoc-modem/hotspot status` 返回 `{"available": false, "up": false, "error": "没有配置热点"}` |
| UFI-TOOLS | 未安装 `/usr/lib/ufi-tools`，没有发现 UFI-TOOLS ubus/rpcd 对象，也没有 2333 端口监听 |

本次只读核验没有读取任何 Wi-Fi 密码，没有读取或输出设备凭据，没有写设备、改 UCI、重载 `hostapd`/`netifd` 或断开客户端。

设备文件哈希补充如下。

| 设备路径 | 大小 | SHA256 | 说明 |
|---|---:|---|---|
| `/opt/nx-e5/nx-hotspot.uc` | 37,385 | `8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80` | 与仓库 `tools/nx-display/nx-hotspot.uc` 及本包固定哈希一致 |
| `/usr/libexec/unisoc-modem/hotspot.uc` | 3,558 | `a677852ee2f62e893de1f22d988f277472c51923dbc89047d63057abc9c832de` | 对应 `mu300-u30pro-verified-runtime-base`，位于 `stage.py` 的允许哈希表中；部署前仍必须先备份，禁止跳过哈希核对 |

## UFI-TOOLS 真实入口与代码缺口

公开 UFI-TOOLS 前端的真实请求位于 `e5-linux/rootfs/overlay/usr/share/ufi-tools/www/script/`。

- `requests.js` 第 4 行固定 `KANO_baseURL = '/api'`。第 94 至 97 行用 `GET /api/ui/fields` 读取字段。第 102 至 113 行用 `application/x-www-form-urlencoded` 提交 `POST /api/ui/action`。
- `main.js` 第 1348 至 1358 行和第 2279 至 2287 行请求 `cmd=queryWiFiModuleSwitch,queryAccessPointInfo`，读取顶层 `WiFiModuleSwitch` 与 `ResponseList`。只有 `WiFiModuleSwitch == "1"` 且 `ResponseList.length > 0` 时，表单才会填充。
- `index.html` 第 911 至 915 行与 `main.js` 第 1376 至 1404 行显示，`WIFI_SWITCH` 下拉框只有 `0`（关闭）、`chip1`（2.4G）、`chip2`（5G）。关闭时发送 `switchWiFiModule` 且 `SwitchOption=0`；从关闭切到 `chip1` 或 `chip2` 时发送 `switchWiFiChip` 且 `ChipEnum=chip1|chip2`。因此 `switchWiFiChip` 是标准 UFI-TOOLS 前端开启热点的实际入口，不能留给 NetworkManager。
- `main.js` 第 2377 至 2425 行提交 `action=setAccessPointInfo`，字段包括 `SSID`、`AuthMode`、`EncrypType`、base64 `Password`、`ApMaxStationNumber`、`ApBroadcastDisabled`、`ApIsolate`、`ChipIndex`、`AccessPointIndex`。第 2307 行会请求 `KANO_baseURL + item.QrImageUrl` 获取二维码占位图。

后端入口位于 `e5-linux/rootfs/overlay/usr/lib/ufi-tools/ufitools/`。`api/__init__.py` 注册 `ui_compat`。`api/ui_compat.py` 注册 `GET /api/ui/fields`、`POST /api/ui/action`、`GET /api/linux/placeholder.svg` 与 `GET /api/linux/ui_compat`。

上游 `ui_compat.py` 存在三处 NX302J 不兼容点。

1. 热点查询把结果放在查询名键下，例如 `{"queryWiFiModuleSwitch": "1", "queryAccessPointInfo": [...]}`。前端读取顶层 `WiFiModuleSwitch` 与 `ResponseList`，因此无法填充表单。
2. 上游 `switchWiFiModule`、`switchWiFiChip` 与 `setAccessPointInfo` 会进入 `control.set_hotspot()` 与 `control.configure_hotspot()`。`control.py` 使用 NetworkManager 和 `nmcli` 管理 `Hotspot` 连接，NX302J 的实际所有者是独立 hostapd 配置模块。
3. `switchWiFiChip` 是前端从关闭切到开启的实际动作。它必须由 NX302J 独立所有者启动热点；若请求的频段与当前配置不一致，应明确拒绝，不能静默切换或调用 NetworkManager。

当前没有找到 UFI Panel 的 APK、源码、解包结果或真实请求抓包。上述证据证明 UFI-TOOLS 前端的路由合同，尚不能证明 UFI Panel 使用相同入口、相同认证流程或相同字段。

## 兼容调用链与最小路由补丁

`stage_ufi.py` 转交 `ufi-compat/stage.py`。统一入口只修改离线根中的 `usr/lib/ufi-tools/ufitools/api/ui_compat.py`，并安装 `nx_ufi.py`、`nx-ufi-bridge.uc`、设备聚合器及其两个 Python 模块。上游其余模块保持不变。下文旧 `nx_hotspot.py` 与 `hotspot-bridge.uc` 链仅作为历史模块测试和旧根迁移依据保留，新 staging 不再安装。

| 步骤 | 行为 |
|---|---|
| 1 | `GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo` 经 `Application.dispatch()` 完成鉴权后进入 `ui_compat.get_cmd()` |
| 2 | 补丁识别两个热点查询名，调用 `nx_hotspot.hotspot_fields()`，返回顶层 `WiFiModuleSwitch` 与 `ResponseList`，其余字段继续走原 `UiFields` 路径 |
| 3 | `nx_hotspot.py` 用固定参数 `[/usr/bin/ucode, /usr/libexec/unisoc-modem/hotspot-bridge.uc]` 启动本地进程，`shell=False`，请求 JSON 只经 stdin 传递；字段查询有 3 秒上限，动作由单并发工作线程执行，HTTP 最多同步等待 1 秒后返回已受理合同 |
| 4 | `hotspot-bridge.uc` 调用 `hotspot.ufi_fields(null)` 或 `hotspot.ufi_action(null, form)`，输出带 `ok` 与 `data` 的 JSON |
| 5 | `hotspot.uc` 只访问 `/opt/nx-e5/nx-hotspot.uc` 的 `GET /snapshot`、`GET /wifi-key`、`POST /wifi`、`GET/POST /settings/hotspot` |

`POST /api/ui/action` 的 `switchWiFiModule`、`switchWiFiChip` 与 `setAccessPointInfo` 只进入桥接链。动作在 UFI Web 的 10 秒超时前返回已受理结果，快速完成或快速拒绝时直接返回终态；慢动作通过 `job_id` 与 `GET /api/linux/hotspot-status` 查询进度。动作失败转为 HTTP 错误，不会回退到 NetworkManager 的 `control.set_hotspot()` 或 `control.configure_hotspot()`。`switchWiFiChip` 在 `ChipEnum` 与当前频段一致时启动独立 hostapd；请求另一频段时返回“无线频段切换不受支持”，不切换频段，也不产生副作用。其他 UFI 动作保持上游原行为。

base64 形式的 Wi-Fi `Password` 只进入桥接进程的 stdin。`nx_hotspot.py` 检查参数长度、返回字段形状和 base64 合法性，并对包含原始密码、base64 密码、控制字符或异常长文本的错误信息做通用错误替换。命令参数、环境变量、日志和响应均不回显密码。桥接输出不合法时返回通用错误，不产生空热点成功状态。

## 路由、认证与 ACL 要求

### HTTP 路由

本覆盖层只接入现有路由。

| 路由 | 用途 | 补丁后的行为 |
|---|---|---|
| `GET /api/ui/fields` | 读取字段 | 热点查询返回顶层 `WiFiModuleSwitch`、`ResponseList`，其他字段保持不变 |
| `POST /api/ui/action` | 提交动作 | 三个热点动作进入单并发异步桥接合同，其他动作保持原 `_dispatch()` 路径 |
| `GET /api/linux/hotspot-status` | 查询动作进度 | 返回脱敏的 `job_id`、`state`、`completed`、`retryable` 与轮询间隔 |
| `GET /api/linux/placeholder.svg` | 二维码占位图 | 保持原实现，前端通过 `/api` 前缀请求 `/api/linux/placeholder.svg` |
| `GET /api/linux/ui_compat` | 诊断 | 保持原实现 |
| `GET/POST /api/linux/hotspot` 等 | 原生控制 API | 本补丁不改 `control_api.py` |

### 认证

UFI-TOOLS 认证由 `Application.dispatch()` 在路由匹配前统一执行，入口为 `AuthChecker.check()`。默认启用时，`/api/ui/fields`、`/api/ui/action`、`/api/linux/hotspot-status` 与 `/api/linux/placeholder.svg` 都在受保护路径中，请求必须包含以下三个请求头。

| 请求头 | 要求 |
|---|---|
| `kano-t` | 毫秒时间戳 |
| `kano-sign` | 使用 UFI-TOOLS 请求密钥对 `"minikano" + METHOD + PATH + kano-t` 计算 HMAC-MD5，再按 `auth.py` 规则计算 SHA256 签名 |
| `authorization` | UFI-TOOLS 口令的 SHA-256 十六进制值 |

认证失败由 `Application.dispatch()` 返回 HTTP 401，处理器与桥接进程都不会被调用。认证没有厂商后台会话、AD 签名或第二套凭据。现有配置项 `login_token_enabled` 可关闭 token 校验，这是 UFI-TOOLS 上游配置行为。本覆盖层没有绕过认证、公开热点路由或新增无需认证的入口。生产部署应保持 `login_token_enabled = true` 并更换默认口令。

### ACL 与本地执行边界

UFI-TOOLS 在 e5-linux 中是独立 Python HTTP 服务。当前 NX302J 上没有 UFI-TOOLS rpcd/ubus 对象，也没有可直接套用的 UFI-TOOLS 热点 ACL。`luci-app-e5-infoscreen.json` 只管理信息屏 API，不能作为 UFI-TOOLS 授权依据。

`hotspot-bridge.uc` 是本机子进程，不是 HTTP 路由、ubus 对象或 rpcd 对象，不需要开放新的网络端口。它应保持 `0755` 权限，并由 UFI-TOOLS 服务所用账号可读可执行。部署时需确认 UFI-TOOLS 服务账号能执行 `/usr/bin/ucode` 并读取 `/usr/libexec/unisoc-modem/hotspot.uc` 与 `/opt/nx-e5/nx-hotspot.uc`。

LuCI 适配新增本地 `nxhotspot` rpcd 对象，并在固定版本的 `luci-mod-network.json` ACL 中授予 `luci-mod-network-config` 最小 read/write 权限。`status` 只返回脱敏状态，`set` 只接受布尔值，`update` 接受 `ssid` 与 `password` 的子集。该适配不修改 UCI、`firewall`、`wifi reload` 或 `hostapd` 配置。

## 上游来源与固定哈希

下表中的 UFI 文件哈希按 LF 规范化后的内容计算。`stage_ufi.py` 会拒绝未知哈希，避免在未核对的源码上安装路由补丁。

| 来源与文件 | SHA256 |
|---|---|
| e5 `hotspot.uc`，`e12e6b0` | LF `8db507751e195a72d3b9fadcba795e925832c15df78e900457e551cdd60d2edf` |
| mu300 `hotspot.uc`，`981ae59a` | `9c9824fd4b9a80bf27b02df5c850b0de550a826feba1ae2e57cc54b26fcc7eb6` |
| NX302J 独立所有者 `tools/nx-display/nx-hotspot.uc` | `8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80` |
| UFI `api/ui_compat.py` 上游 | `5dcd4f92c77111e7155fc87dbd7657ec3fcc61dafb963ec96876d2769a0c77d5` |
| UFI `api/ui_compat.py` 统一补丁后 | `6503df63b7bcd427a7a35dc6bea93c4e064f76162213eccc0ce00963a6f78ee1` |
| 旧 `NX302J_HOTSPOT_UFI_OVERLAY_V1` 补丁，仅用于迁移识别 | `e6d64933831899dfbdd4ea44693504de7ec2e1e20e89b9f3aa1cbfa3031ad70a` |
| UFI `api/__init__.py` | `a60c5d68eecec76369e50c1b5a50bbd1625d11d66edd7d4f9506dc5012ac9ce7` |
| UFI `app.py` | `436e2d1b3774b51a634b11db0b1a4ea87522f9e9d5ffc9454f7846cd79365a17` |
| UFI `auth.py` | `faf27845f66d9646f4486258cbf691fc140a9d1a826d76f3977dfd7f9804ef95` |
| UFI `control.py` | `62341cb44f2d2d8ba5b50aaf177e82b94bceb2b3e6172db1645b23d5906ea62b` |
| UFI 前端 `main.js` | `641a7d5fbbaa2da42c1f56a2bd236787b59a144e4844ad4ec793ebe84df1b994` |

`e5-linux` 基准提交为 `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`，`mu300-linux` 基准提交为 `981ae59a53cfd1a8b2f9b60502170ec30dcff35f`。完整上游源码保持原位，本目录不覆盖它们。

## 文件清单

| 文件 | 作用 |
|---|---|
| `hotspot.uc` | NX302J 热点适配模块，提供 `snapshot`、`config`、`runtime`、`status`、`set`、`update`、`ufi_fields` 与 `ufi_action`，读写只委托 `/opt/nx-e5/nx-hotspot.uc` |
| `hotspot-bridge.uc` | 旧版 UFI-TOOLS 到 `hotspot.uc` 的固定 stdin/stdout 桥，仅保留供旧根迁移哈希核对与历史模块测试 |
| `hotspot-rpc.uc` | 本地 rpcd 适配器，暴露脱敏 `status` 与受控 `set`、`update`，不返回 PSK |
| `nxhotspot` | `/usr/libexec/rpcd/` 的 rpcd 入口，只转交给 `hotspot-rpc.uc` |
| `nx_hotspot.py` | 旧版 UFI-TOOLS Python 路由适配，仅保留供旧根迁移哈希核对与历史模块测试，新 staging 不再安装 |
| `nx-hotspot.js` | LuCI 热点管理页，只读取脱敏状态，按需提交 SSID 或密码，并将写入串行执行 |
| `luci-app-nx-hotspot.json` | LuCI 菜单项 `admin/network/nx-hotspot` |
| `stage.py` | 离线根安装器，安装 `hotspot.uc`，可选修改 e5 `api.uc`、`dash.uc` 和固定版本 LuCI 文件 |
| `stage_ufi.py` | 统一 UFI overlay 的兼容入口，委托 `ufi-compat/stage.py`；根 staging 原有调用点无需修改 |
| `probe-readonly.sh` | 未来 Linux 会话使用的只读取证脚本，当前未在手机执行 |
| `ucode_harness.cjs` | Node 离线逻辑桩，模拟 `hotspot.uc` 与桥接模块输入输出，不复现真实 libucode 解析器 |
| `fixtures/snapshot-*.json` | 运行、停止、隐藏、开放与不可用状态的离线夹具 |
| `fixtures/update-cases.json` | SSID-only、密码-only、联合更新、无变化和回滚场景 |
| `fixtures/luci/` | 固定版本 wireless 视图、菜单和 ACL 夹具，文件不含密码 |
| `test_hotspot_compat.py` | 热点合同、UFI 映射、rpcd 参数、拒绝路径与副作用边界测试 |
| `test_stage.py` | 离线根安全、LuCI 补丁、哈希、幂等和视图参数测试 |
| `test_ufi_overlay.py` | UFI 路由、真实 `Application.dispatch()`、认证、桥接、补丁锚点与安装安全测试 |

## 统一状态合同与 UFI 映射

`hotspot.snapshot()` 是 UFI、LuCI 与信息屏共用的脱敏状态源。当前合同包含 `available`、`configured`、`enabled`、`up`、`iface/radio/device/section/ifname`、`owner`、`manager`、`ssid`、`secured`、`hidden`、`encryption`、`auth_mode`、`max_clients`、`isolated`、`channel`、`band`、`freq`、`qr_revision`、`revision`、`error`、`clients_known` 与 `clients`。固定所有权字段为 `owner=hostapd.wlan0` 和 `manager=nx-e5`。合同不包含 `key` 或 `password`。

`clients` 只从 `/opt/nx-e5/nx-hotspot.uc` 的 `GET /snapshot` 读取，并重新投影为 `{mac, via}`。MAC 统一为小写，仅保留 `via=wifi` 的合法条目，重复 MAC 去重，所有者返回的多余字段不会透传。热点停用、`known` 非真、客户端集合不是数组、包含非法 MAC 或 `via` 非 `wifi` 时采用失败关闭策略，返回 `clients_known=false` 与空 `clients`。`hotspot.uc` 不直接调用 `hostapd` 的 `get_clients`。

UFI-TOOLS 的 `GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo` 返回顶层字段如下。

| UFI 字段 | NX302J 映射 |
|---|---|
| `WiFiModuleSwitch` | `snapshot.up ? "1" : "0"` |
| `ResponseList[0].AccessPointSwitchStatus` | `snapshot.up ? "1" : "0"`，与 `WiFiModuleSwitch` 保持一致 |
| `ResponseList[0].AccessPointIndex` | `0` |
| `ResponseList[0].ChipIndex` | 2.4 GHz 为 `"0"`，5 GHz 为 `"1"` |
| `ResponseList[0].SSID` | 当前 SSID |
| `ResponseList[0].Password` | 当前 PSK 的 base64，开放热点为 `""` |
| `ResponseList[0].AuthMode` | `WPA2PSK` 或 `OPEN` |
| `ResponseList[0].ApMaxStationNumber` | `"8"` |
| `ResponseList[0].ApBroadcastDisabled` | 隐藏为 `"1"`，广播为 `"0"` |
| `ResponseList[0].ApIsolate` | `"0"` |
| `ResponseList[0].QrImageUrl` | `/linux/placeholder.svg` |

`POST /api/ui/action` 的映射如下。

| UFI 动作 | 行为 |
|---|---|
| `switchWiFiModule` | 转为 `set(enabled)`，最终只调用所有者 `POST /wifi` |
| `switchWiFiChip` | 当前频段匹配时执行 `POST /wifi {on:true}`，其他频段在写入前拒绝 |
| `setAccessPointInfo` | base64 解码密码后进入统一 `update` 合同，仅按需写入 `ssid` 或 `key`，密码失败时回滚 SSID |

不支持字段、认证方式切换、频段切换、隐藏 SSID 修改、客户端数修改和客户端隔离修改均在任何配置写入前拒绝。

## UFI 动作超时、异步返回与重试合同

UFI-TOOLS 前端字段查询超时为 5 秒，动作提交默认超时为 10 秒；NX302J 所有者启停热点约需 20 秒，SSID 切换约需 28 秒。`nx_hotspot.py` 因此采用有界单并发执行，HTTP 请求不再等待完整所有者操作。

- 字段查询：`FIELD_TIMEOUT_SECONDS = 3.0`。没有进行中的动作时，`GET /api/ui/fields` 用 3 秒上限读取所有者并缓存已校验结果；有进行中的动作且已有缓存时，直接返回最近一次已校验的 `WiFiModuleSwitch` 与 `ResponseList`，不并发调用所有者。无缓存且读取超时时返回 HTTP 503，整个字段请求仍在 5 秒客户端上限内。
- 动作提交：同一进程最多只有一个活动动作，工作线程上限为 `ACTION_TIMEOUT_SECONDS = 90.0`，覆盖当前 20 秒启停、28 秒 SSID 切换以及所有者回退轮询的时间余量。HTTP 最多同步等待 `SYNC_WAIT_SECONDS = 1.0`。快速成功返回 `state="succeeded"`、`completed=true`；快速拒绝继续返回 HTTP 500 或对应状态码。
- 已受理合同：动作超过 1 秒仍未完成时，`POST /api/ui/action` 返回 HTTP 200，保留 UFI Web 需要的 `result="success"` 以表示“请求已受理”，并用 `completed=false` 与 `state` 区分真实完成状态。

```json
{
  "result": "success",
  "accepted": true,
  "job_id": "0123456789abcdef",
  "state": "pending",
  "completed": false,
  "retryable": true,
  "poll_after_ms": 500,
  "status_url": "/api/linux/hotspot-status?job_id=0123456789abcdef"
}
```

- 进度查询：`GET /api/linux/hotspot-status?job_id=<id>` 使用同一认证。省略 `job_id` 时返回当前活动动作；没有活动动作时返回最近一条记录，进程内没有记录时返回 `state="idle"`。`state` 取值为 `pending`、`running`、`succeeded`、`failed`、`unknown` 或 `idle`；响应包含 `completed`、`retryable`、`poll_after_ms`、`elapsed_ms`，失败或未确认时包含脱敏 `error`。响应不包含表单、密码或原始 base64。
- 幂等重试：活动动作未结束时，相同动作表单（键顺序不影响比较）再次提交会返回同一个 `job_id`，不会启动第二个桥接进程；不同动作在活动期间提交返回 HTTP 409。终态后再次提交会重新进入所有者，由所有者读取实际状态并跳过无变化配置或确认启停状态。
- 超时处理：所有者操作超过 90 秒时，桥接进程被终止，任务标记为 `state="unknown"`、`completed=true`、`retryable=true`，错误为 `NX302J 热点操作结果未确认`。兼容层不会回滚或伪造无线状态，客户端应先查询字段或进度，再决定是否重试。显式桥接拒绝标记为 `failed` 且通常不可重试；进程启动失败等瞬态错误标记为 `failed` 且 `retryable=true`。
- 记录上限：进程内最多保留 32 条动作记录，终态记录保留 300 秒，超出后旧 `job_id` 返回 HTTP 404。

明确限制：任务记录和工作线程都位于 UFI-TOOLS 进程内。服务重启后进度记录丢失，正在执行的子进程可能由所有者侧继续完成或中断，客户端必须重新读取 `GET /api/ui/fields` 获取实际状态，再决定是否重试。当前只支持单个 UFI-TOOLS HTTP 进程；多进程部署会各自维护单并发状态。现有 UFI Web 只检查 `result="success"`，不会主动轮询 `status_url`，因此慢动作后的失败需要重新打开字段或调用进度接口才能看到。动作进行中字段查询可能返回最近一次缓存状态，不能作为动作完成证据。所有实际启停与配置写入仍只经过 `/opt/nx-e5/nx-hotspot.uc`，本层不读写 UCI、不调用 `wifi reload`、不直接操作 `hostapd` 或模拟无线状态。

`nx_hotspot.py` 对桥接结果执行严格字段校验。`ResponseList` 条目必须恰好包含协议字段，禁止额外字段透传；`AccessPointIndex` 必须是非负整数且不重复，布尔值不会被当作整数接受；状态、频段、广播、隔离字段限定为 `"0"` 或 `"1"`；`AuthMode` 限定为 `OPEN` 或 `WPA2PSK`；`ApMaxStationNumber` 为 `1` 至 `64` 的十进制字符串；SSID 必须为 1 至 32 个 UTF-8 字节且无首尾空白；密码字段必须为规范 base64，开放热点必须为空，WPA2PSK 密码解码后必须为 8 至 63 位可打印 ASCII。桥接错误信息同时检查原始 base64 与解码后的密码，任何一项出现在错误文本中都会替换为通用错误。

## 离线安装与检查

以下命令只面向临时目录或明确准备的 NX302J 离线根。`stage_ufi.py` 委托统一入口，要求离线根具备 `etc/e5/device-profile == nx302j`、强认证 `etc/ufi-tools/config.json`，以及固定哈希的 UFI-TOOLS 包和模板。任一条件不满足时会拒绝写入。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/hotspot-compat/stage.py --root <nx302j-offline-root>
python -B -X utf8 e5-linux/devices/nx302j/hotspot-compat/stage_ufi.py --root <nx302j-offline-root>
python -B -X utf8 e5-linux/devices/nx302j/hotspot-compat/stage_ufi.py --root <nx302j-offline-root> --check
```

`stage_ufi.py` 安装的目标路径与 `ufi-compat/stage.py` 完全一致：

```text
usr/libexec/nx302j/ufi-hotspot.uc                          0755
usr/libexec/nx302j/ufi-device.uc                           0755
usr/lib/ufi-tools/ufitools/api/nx_ufi.py                   0644
usr/lib/ufi-tools/ufitools/api/nx_ufi_device.py            0644
usr/lib/ufi-tools/ufitools/api/nx_ufi_device_routes.py     0644
usr/lib/ufi-tools/ufitools/api/ui_compat.py                0644
```

旧根若存在哈希精确匹配 `e6d64933831899dfbdd4ea44693504de7ec2e1e20e89b9f3aa1cbfa3031ad70a` 的 `NX302J_HOTSPOT_UFI_OVERLAY_V1` 补丁，统一安装器会在同一事务中升级 `ui_compat.py` 并移除已核对哈希的旧桥和 `nx_hotspot.py`。旧标记被修改、旧桥或旧适配内容未知、存在新目标未知文件、符号链接、路径穿越或未知模板哈希时，安装器在写入前拒绝，不删除或覆盖未知文件。

`stage.py`、`stage_ufi.py` 与 `runtime-stage.py` 都使用目标目录内的唯一临时文件，写入后 `fsync` 文件，替换或删除后同步父目录。提交或同步失败会回滚已替换文件、恢复旧文件并清理本次创建的临时文件；不会删除预先存在的固定名文件。成功安装后重复执行保持字节不变，`--check` 只检查不写入。本次没有对手机、实际镜像或真实 UFI 离线根运行安装命令，只在自动清理的临时目录中完成测试。

## 单一所有者与集成边界

`hotspot.uc` 不读取或写入 UCI，不调用 `wifi reload`，不启动 `netifd` 或 `NetworkManager`。所有热点状态读取都来自 `/opt/nx-e5/nx-hotspot.uc` 的 `/snapshot`，所有启停与配置动作都只调用该独立所有者。`stage.py` 对 e5 `api.uc` 与 `dash.uc` 的补丁只读取 `hotspot.runtime()`，不再把 `network.wireless` 放在前面，避免 netifd 状态覆盖独立 hostapd 状态。

本地 LuCI 通过新增的 `nxhotspot` rpcd 对象访问同一份脱敏状态。ACL 只授予 `luci-mod-network-config` 读取 `nxhotspot.status`，写入 `nxhotspot.set` 与 `nxhotspot.update`。rpcd 适配器不返回 PSK，密码只出现在一次 `update` 请求的内存对象中。UFI-TOOLS 仍通过本机 `hotspot-bridge.uc` 子进程访问同一合同，不新增网络端口。

标准 LuCI `network/wireless` 视图在固定版本 `wireless.js` 上注入一个只读虚拟 AP。该视图从 `nxhotspot.status` 读取当前热点，显示 `wlan0`、SSID、信道与运行状态，并把行操作替换为“Manage hotspot”入口。UCI 删除、编辑、重启和无线重载入口不会出现在这一虚拟 AP 上。`getAssocList()` 返回空数组，避免依赖不存在的 netifd 无线运行时。

如果基础镜像或首启钩子（如 `91-e5-wireless`、`e5-first-wireless`）在设备上生成启用的 UCI 无线 AP，`netifd` 仍可能独立启动该 AP，与独立 hostapd 争夺同一无线接口。本兼容层不写 UCI，无法从运行时阻止这种配置；部署前必须确认 `/etc/config/wireless` 没有启用的无线接口。当前 c13 只读证据为 33 字节空配置，内容为 `# NX302J standalone AP owns phy0`。

## 已覆盖与不支持的字段

已覆盖热点启停、真实状态与 SSID 读取、WPA2-PSK 口令读取和更新、开放热点只读映射、当前频段映射，以及 `switchWiFiChip` 在当前频段一致时启动热点。

`update` 合同接受 `ssid` 与 `password` 的子集。仅改 SSID 时不读取 `/wifi-key`，仅改密码时不写 `ssid`，联合更新按 SSID、密码顺序执行。密码未提供或与当前值相同时跳过 `key` 写入。联合更新中密码失败时，兼容层会尝试恢复已经写入的旧 SSID。错误文本不回显密码或 base64 值。

现有 NX302J 所有者只暴露单 AP、单 SSID、启停与口令编辑。兼容层拒绝修改隐藏 SSID、最大客户端数、客户端隔离、认证方式、开放与 WPA2 切换、频段与 AP 索引。多 AP、WPA3、STA/AP 并发、客户端踢出和黑白名单没有纳入本兼容层。`QrImageUrl` 使用 UFI-TOOLS 已有的 `/linux/placeholder.svg` 占位值，前端拼接后请求受认证保护的 `/api/linux/placeholder.svg`。

## 离线测试

在仓库根目录运行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/hotspot-compat -p 'test_*.py' -v
```

本轮实际结果：

```text
Ran 98 tests in 6.624s
OK (skipped=2)
```

两个跳过项都是 Windows 当前权限无法创建符号链接的测试，符号链接拒绝逻辑保留，需在 Linux 或有符号链接权限的主机补跑。`test_ufi_overlay.py` 会复制固定 UFI-TOOLS 源码到临时目录，应用补丁，并通过真实 `Application`、`AuthChecker`、`Router`、`Request` 验证认证、路由、字段形状、动作转发与其他路由保持原行为。新增测试覆盖慢动作 1 秒内返回已受理、活动期间字段命中缓存且不重复启动桥接、相同表单幂等重试、不同动作 409 拒绝、进度查询脱敏、90 秒超时进入 `unknown` 并可重试、任务记录上限、字段 3 秒超时，以及源文件不访问 UCI、不调用 `wifi reload`、不直接操作无线管理器。桥接和字段逻辑另由 Node 逻辑桩执行，真实 ucode 语法、模块加载和 OpenWrt ABI 仍需实机验证。

本轮补充了客户端列表脱敏与失败关闭、停用态客户端清空、UFI 字段类型一致性、SSID/密码回滚未确认路径，以及桥接结果精确字段集、重复 AP 索引、状态不一致、认证方式、SSID 长度、客户端上限和密码形状的拒绝测试。已有视图测试继续验证 LuCI 只提交发生变化的 `ssid` 或 `password`，rpcd 适配器覆盖脱敏状态，固定 LuCI 夹具覆盖补丁哈希、幂等安装、虚拟 AP 发现与 ACL 最小权限。

以下两个外部回归也必须单独运行，它们不属于本目录测试发现范围。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 e5-linux/devices/nx302j/test_identity.py
python -B -X utf8 e5-linux/devices/nx302j/ufi-compat/test_nx_stage.py
```

## 当前 Linux 实机仍需部署验收

当前 c13 设备的 `boot_id` 为 `a809bbfa-1843-4c2f-b964-a0dc7219577d`。`hostapd.wlan0` 为 `ENABLED`，5 GHz，信道 36。`ubus call network.wireless status '{}'` 返回空对象，UCI 没有无线设备、接口或 AP 配置节。`/etc/config/wireless` 与 `/etc/nx-ap-session3/standalone` 都是 33 字节，内容为 `# NX302J standalone AP owns phy0`，SHA256 为 `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb`。

设备的 `/etc/hotplug.d/ieee80211/10-wifi-detect` 比较上述两个文件。两者不一致时，脚本会 source `/etc/nx-ap-session3/10-wifi-detect`，后者在 `ACTION=add` 时执行 `/sbin/wifi config` 与 `ubus call network.wireless retry`。当前兼容层没有修改这两个文件，也没有修改该 hotplug。

设备现有 `/usr/libexec/unisoc-modem/hotspot.uc` 为 3,558 字节，SHA256 为 `a677852ee2f62e893de1f22d988f277472c51923dbc89047d63057abc9c832de`，`stage.py` 将其识别为 `mu300-u30pro-verified-runtime-base`。部署前仍应先做本机备份。如果设备文件哈希发生变化，安装器会拒绝覆盖。

当前设备还没有 UFI-TOOLS 包、2333 服务、`nxhotspot` rpcd 对象或本目录安装的 LuCI 文件。以下验证需要在明确授权并准备好回退后执行，不能在本次只读阶段执行。

1. 在 NX302J 离线根或可回退镜像中备份目标文件，运行 `stage.py` 与 `stage_ufi.py`，并检查 `/usr/bin/ucode` 能加载 `hotspot.uc`、`hotspot-rpc.uc` 和 UFI bridge。
2. 启动 `rpcd` 后验证 `ubus list nxhotspot`，确认 `status` 不返回 PSK，`set` 只接受布尔值，`update` 只接受 `ssid` 与 `password` 的子集。
3. 打开 LuCI 标准 `network/wireless` 页面，确认当前 `hostapd.wlan0` 以只读虚拟 AP 被发现，行操作进入 `admin/network/nx-hotspot`，UCI 删除、编辑和 `wifi reload` 入口不出现。
4. 在热点管理页分别验证仅改 SSID、仅改密码、联合更新和开关操作。确认密码字段留空时不触发 `/wifi-key` 读取，错误响应不回显密码，密码更新失败时 SSID 回滚。
5. 启动 UFI-TOOLS 后验证无认证请求返回 401，带合法 `kano-t`、`kano-sign`、`authorization` 的请求返回顶层 `WiFiModuleSwitch` 与 `ResponseList`。确认三个热点动作只进入 NX 所有者，不进入 `nmcli`、`NetworkManager` 或 `control.set_hotspot()`。
6. 确认真实 UFI Panel 的 APK、入口 URL、认证方式和请求协议。如果 UFI Panel 使用另一套厂商接口，本包只能证明 UFI-TOOLS 路由合同，不能替代 Panel 入口适配。

## 部署写入与恢复清单

完整安装涉及以下文件。`hotspot.uc` 始终写入，`api.uc` 与 `dash.uc` 仅在离线根已存在时修改，其余 LuCI 与 rpcd 文件只有在固定哈希的三份 LuCI 输入同时存在时才会安装。

```text
/usr/libexec/unisoc-modem/hotspot.uc
/usr/libexec/unisoc-modem/hotspot-rpc.uc
/usr/libexec/rpcd/nxhotspot
/www/luci-static/resources/view/network/wireless.js
/www/luci-static/resources/view/network/nx-hotspot.js
/usr/share/luci/menu.d/luci-mod-network.json
/usr/share/luci/menu.d/luci-app-nx-hotspot.json
/usr/share/rpcd/acl.d/luci-mod-network.json
/usr/share/e5-infoscreen/api.uc
/usr/share/ucode/e5/dash.uc
```

如果同一离线根还安装了 UFI-TOOLS 适配，以下文件也会被写入或替换。

```text
/usr/libexec/unisoc-modem/hotspot-bridge.uc
/usr/lib/ufi-tools/ufitools/api/nx_hotspot.py
/usr/lib/ufi-tools/ufitools/api/ui_compat.py
```

部署前必须备份每个现有目标文件并记录权限。安装器使用临时文件、内容哈希预检和替换回滚，失败时不应留下部分输出。恢复时先恢复备份，再重启 `rpcd` 或重载 rpcd 配置，使 ACL 和对象注册表重新生效。不要调用 `wifi reload`，也不要重载或重启 `hostapd`、`netifd` 或 `wpa_supplicant` 作为恢复步骤。

本兼容层当前没有修改下列设备文件或运行配置。恢复时不应把仓库内容写回这些路径。

```text
/etc/config/wireless
/etc/nx-ap-session3/standalone
/etc/hotplug.d/ieee80211/10-wifi-detect
/etc/mu300/hotspot.conf
/run/mu300-hostapd.conf
```

`/run/mu300-hostapd.conf` 应由设备上的 NX AP 服务按自己的配置重新生成，不能把其中的密钥、PSK 或 base64 内容复制到仓库。若 AP 服务需要重新生成运行配置，由主会话在设备写入授权后执行，并保留 `/etc/config/wireless` 的哨兵内容和 hotplug 现状。

## 父级集成限制

`e5-linux/devices/nx302j/stage.py` 的 `_copy_hotspot_inputs()` 当前只复制以下输入。

```text
stage.HOTSPOT
stage.COMMON_API
stage.E5_DASH
```

因此父级 `_stage_ufi_overlay()` 调用本目录 `stage.py` 时，固定版本的 `wireless.js`、LuCI 菜单和 ACL 不会进入临时计划根，LuCI 适配不会由父级一键构建自动安装。本目录的 `stage.py` 可以在完整离线根上独立安装 LuCI 适配。主会话后续若要父级构建也自动安装，需要扩展 `_copy_hotspot_inputs()` 或增加独立 LuCI staging 调用。该父级文件不在本次允许修改范围内。

当前没有部署、没有写设备、没有读取或输出 Wi-Fi 密码，没有提交或推送。
