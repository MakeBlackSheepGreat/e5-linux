# NX302J UFI 设备管理只读聚合器候选

本目录提供一个只读聚合器候选，为 UFI Panel 设备管理页准备设备信息、USB 能力与角色、充电状态与限充、热点发现、启动目标和 SELinux 状态。实现全部位于本目录，尚未部署到任何运行根或设备。

## 文件

| 文件 | 作用 |
|---|---|
| `ufi-device.uc` | 规范实现。只读采集并校验状态，输出单一 `nx302j-ufi-device-v1` 快照。 |
| `nx_ufi_device.py` | Python 兼容桥接器。固定启动 `/usr/bin/ucode /usr/libexec/nx302j/ufi-device.uc`，限制超时与输出大小，并验证完整输出合同。 |
| `ucode_harness.cjs` | Node.js 离线夹具。用临时根目录、模拟命令和真实 `ufi-device.uc` 源码执行聚合器。 |
| `test_ufi_device.py` | 离线单元测试，覆盖聚合逻辑、来源降级、合同拒绝、只读审计和 Python 桥接器。 |
| `FIELDS.md` | 字段定义、来源语义及与 UFI 上游实现的差异。 |

## 只读来源

聚合器仅执行以下固定命令和读取动作。

| 组 | 来源 |
|---|---|
| 充电 | `ubus -t 4 call mu300-charge get '{}'`、`ubus -t 4 call e5-charge get '{}'` |
| USB | `ubus -t 4 call mu300dash usb_get '{}'`，对应已安装的 `usb-compat` 状态 |
| 启动 | `ubus -t 4 call nxboot status '{}'`，对应 `nx-boot` 的只读状态合同 |
| 热点发现 | 固定加载 `/opt/nx-e5/nx-hotspot.uc` 并只调用 `GET /snapshot`；只投影脱敏字段，不请求密钥、不读取 UCI wireless |
| SELinux | 读取 `/sys/fs/selinux/enforce` |
| 设备信息 | 读取 `/proc/stat`、`/proc/meminfo`、`/proc/uptime`、`/proc/cpuinfo`、设备树或 DMI、`/sys/class/thermal`、`/sys/class/power_supply`、`/sys/class/udc`、`/sys/devices/system/cpu`、`/sys/bus/usb/devices` |
| 存储 | `df -Pk '<UFI_DEVICE_STORAGE_PATH 或 />' 2>/dev/null` |

`ufi-device.uc` 不含 UCI 访问、`fs.writefile`、`set-role`、`configure`、重启、关机、无线配置写入或 SELinux 写入。`ucode_harness.cjs` 的 trace 会记录执行过的全部命令、`popen` 打开模式、固定所有者路径的加载记录和 `GET /snapshot` 调用，测试逐条核对。

## 单一输出合同

顶层输出固定为 `nx302j-ufi-device-v1`。

```json
{
  "schema": "nx302j-ufi-device-v1",
  "contract_version": 1,
  "read_only": true,
  "ok": true,
  "partial": false,
  "device": {},
  "usb": {},
  "hotspot": {},
  "charge": {},
  "boot": {},
  "selinux": {},
  "ufi": {},
  "sources": {},
  "errors": []
}
```

| 顶层字段 | 内容 |
|---|---|
| `ok` / `partial` | 任一来源或合同出现问题时为 `false` / `true`，问题写入 `errors`。 |
| `device` | 型号、电池、温区、CPU、内存、根文件系统存储和 uptime。 |
| `usb` | `usb-compat` 角色、策略、链路、Host 能力、强制覆盖能力、网络模式及 `role_contract`。 |
| `hotspot` | 独立 `hostapd.wlan0` 所有者的脱敏热点状态，包含 `available`、`configured`、`enabled`、`up`、SSID、频段、信道、认证方式和客户端计数。 |
| `charge` | 选中的充电源状态和统一后的 `limit` 限充语义。 |
| `boot` | `nx-boot` 的默认目标、下次目标、控制记录、回退约束与重启需求。 |
| `selinux` | `Enforcing`、`Permissive` 或 `Disabled`，附 `available` 与 `source`。 |
| `ufi` | UFI 兼容投影，包含 `baseDeviceInfo`、`usb_status`、`selinux` 和 `fields`。 |
| `sources` | 每个来源的 `ok`、`state`、`error`、`detail`。 |
| `errors` | 结构化问题列表，每项为 `source`、`code`、`message`。 |

字段类型、默认值和降级规则见 [FIELDS.md](FIELDS.md)。

## 关键规则

### 充电与限充

1. 优先使用 `mu300-charge.get`，失败或合同无效时回退 `e5-charge.get`。
2. 两个来源都有效时比较公共字段，不一致会保留 `mu300-charge` 结果并报告 `charge_source_mismatch`。
3. `charge.limit` 固定输出 `enabled`、`stopped`、`paused`、`full_once`、`active`、`policy_permits_charge`、`reason`、`start`、`stop`。
4. `active` 表示当前存在停止或暂停限制。`policy_permits_charge` 表示按当前策略允许继续充电，包含临时充满一次的语义。
5. 充电 RPC 均不可用或明确报告 `available: false` 时，设备电池字段可回退到 sysfs。无法读取时保持 `null` 或 `-1`，不构造读数。

### USB 能力与角色

1. 当前角色、策略、`role_supported`、`host_supported` 和 `role_contract` 均来自 `mu300dash.usb_get`。
2. `host_supported` 仅在 `role_supported` 明确包含 `host` 时为真。
3. `force_role_supported` 始终为 `false`，`role_override` 始终为空串。来源宣称强制覆盖能力时，聚合器关闭该字段并记录 `usb_contract_invalid`。
4. `role_contract.boot_auto` 始终为 `false`。来源宣称开机自动角色时记为合同错误。
5. `usb.role=auto` 只说明当前策略，无法据此推导真实端口模式，因此 `typec_mode` 为 `unknown`。
6. `usb_network_protocal` 将 USB 网络模式投影为 UFI 前端选项：`ncm` 或 `auto` 对应 `0`，`rndis` 对应 `1`，`ecm` 对应 `2`，其他值输出空串。该字段是只读投影，不能代替 `SET_USB_NETWORK_PROTOCAL` 写接口。

### 启动目标

1. 仅接受 `nx302j-boot-helper-v1`、`profile=nx302j`、Linux A 与 Android B 槽位合同。
2. `nxboot.status` 的有效控制记录只允许 Linux A 试启动模板、Linux A 已消耗模板、Android B 模板与已消耗模板，以及历史 Android 成功位模板。
3. `linux_successful` 始终为 `false`，`android_b_preserved` 仅在状态有效时为 `true`。
4. `automatic_return` 与 `reboot_scheduled` 始终为 `false`。`reboot_required` 保留 `nx-boot` 的只读判断，仅表示目标与当前默认意图不一致或存在待执行 Android 单次请求。
5. 控制记录异常、字段被篡改或合同不满足时，启动组整体不可用，目标写为 `unknown`。

### 热点发现

1. 热点状态固定来自 `/opt/nx-e5/nx-hotspot.uc` 的 `GET /snapshot`。聚合器只加载该固定路径并调用这一只读入口，不调用 `/wifi-key`、`POST /wifi`、`/settings/hotspot` 或任何 UCI、netifd、hostapd 命令。
2. `wifi` 对象必须通过 SSID、布尔状态、信道、频段、频率、二维码版本和错误字段校验。校验通过时输出 `available:true, configured:true`，`enabled` 与 `up` 均采用所有者的 `wifi.up`。
3. 所有者不可用或返回畸形数据时，`hotspot` 固定降级为 `source_ok:false, available:false, up:false, ssid:""`，记录 `hotspot_unavailable` 或 `hotspot_contract_invalid`，不伪造热点在线。
4. 仅透传脱敏字段和经过校验的客户端数量，不输出客户端 MAC 列表、PSK、密码或 `/wifi-key` 内容。
5. `ufi.fields.WiFiModuleSwitch` 为 `hotspot.up ? "1" : "0"`。`queryAccessPointInfo` 含受保护的密码字段，继续由 `ufi-compat` 与 `hotspot-compat` 的热点路由负责，本聚合器不读取热点密钥。

### SELinux

`/sys/fs/selinux/enforce` 内容去除首尾空白后等于 `1` 时为 `Enforcing`。文件可读且内容为其他值时按仓库 Linux UFI-TOOLS 端口规则返回 `Permissive`。文件不存在或不可读时返回 `Disabled` 且 `available=false`。

## Python 桥接器

`nx_ufi_device.snapshot()` 固定使用参数数组 `["/usr/bin/ucode", "/usr/libexec/nx302j/ufi-device.uc"]`，`shell=False`，超时 20 秒，标准输出上限 512 KiB。子进程 stderr 不进入返回值和异常文本。

错误文本只有两种：

- `NX302J 设备状态读取失败`：进程启动失败、非零退出、超时、非 UTF-8、非 JSON、空输出或超长输出。
- `NX302J 设备状态格式无效`：JSON 可解析，但不满足 `nx302j-ufi-device-v1` 结构、类型或安全约束。

桥接器拒绝 `force_role_supported=true`、非空 `role_override`、无 Host 能力却声明 `host_supported`、角色合同与能力列表不一致、`boot_auto=true`、Linux 成功标记、计划重启、自动返回、丢失 Android B 回退、SELinux 投影不一致、热点所有者或字段异常、热点对象携带密钥、`WiFiModuleSwitch` 与 `hotspot.up` 不一致、限充派生字段不一致和缺失来源记录等输出。

## 离线测试

在仓库根目录运行。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover `
    -s .\e5-linux\devices\nx302j\ufi-device `
    -p 'test_*.py' `
    -v

node --check .\e5-linux\devices\nx302j\ufi-device\ucode_harness.cjs
```

Node 夹具也可手工执行 `ufi-device.uc`。场景 JSON 可设置 `root`、`storagePath`、`ubus`、`df`、`traceFile`，并支持 `popenFailureCommands`、`__readThrow`、`__closeThrow` 等故障注入。所有文件均在测试进程创建的临时目录内。

当前 18 项测试覆盖：

- 完整快照、UFI 投影、设备信息计算和存储单位。
- 只读固定命令审计、无写 API 或写动作字符串。
- 独立 hostapd 所有者快照、运行与停止状态、开放与隐藏热点、客户端计数脱敏、畸形返回、所有者缺失和 `WiFiModuleSwitch` 投影。
- 充电优先、回退、双源不一致、限充、暂停、临时充满、不可用与 sysfs 回退。
- USB 角色、Host 能力、强制覆盖拒绝、旧字段缺省、网络模式投影和 `auto` 角色保守处理。
- 启动目标、Android 单次请求、控制模板校验、伪造成功位与自动重启拒绝。
- SELinux 四种文件内容规则。
- 空设备信息与畸形 sysfs/proc 的降级。
- 超时、超长输出、非法 JSON、进程创建失败、读取失败、关闭失败和错误文本脱敏。
- Python 固定 argv、超时、输出大小、格式与合同篡改拒绝。

## 验证边界

本目录是离线候选。Node 夹具执行真实 `ufi-device.uc` 源码，但使用 Node 实现的 ucode 子集、模拟 `loadfile`、模拟 ubus/df 和热点所有者快照，不能证明目标机真实 `libucode` 解析、OpenWrt rpcd ACL、ubus 会话权限或 sysfs 行为。当前没有部署到运行根，没有安装 UFI-TOOLS 或 UFI Panel，也没有取得真实 UFI Panel APK 请求抓包或真实设备端到端响应。

本任务没有执行设备写入、分区写入、服务重载、角色切换、充电配置、SELinux 模式切换、重启或关机。目标机当前是否安装相关服务仍须通过独立只读检查确认。

## 2026-12-18 实机只读证据

以下内容来自仅通过 `tools/nx302j-ssh.ps1` 执行的只读查询。没有写入设备，没有改无线配置，没有切换 USB 角色、充电策略、启动目标或分区。

- 系统与启动：`OpenWrt 25.12.5 r33051-f5dae5ece4`，内核 `6.18.54-nx302j-lts3`，`boot_id=26b05348-7e51-49d7-9f9a-f196e75a1a30`，采样时 uptime `21241.20 s`。
- Ubus 充电：`mu300-charge.get` 与 `e5-charge.get` 同为 `ok=true`、`supported=true`、`available=true`、`capacity=92`、`current_ma=0`、`status="Not charging"`、`online=true`、`enabled=true`、`start=70`、`stop=80`、`full_once=false`、`paused=false`、`stopped=true`、`reason="limit"`、`charge_type="N/A"`。签名包含 `configure`、`full_once`、`pause`、`resume`，本次只调用了 `get`。
- Ubus USB：`mu300dash.usb_get` 返回 `ok=1`、`role="device"`、`policy="auto"`、`role_supported=["auto","device"]`、`host_supported=0`、`force_role_supported=0`、`role_override=""`、`usb_link.state="connected"`、握手 `480 Mbps high-speed`、`net_mode="ncm"`、`net_supported=["ncm","ecm","rndis"]`、`pending=0`。`mu300dash` 同时声明 `usb_set`，本次没有调用。
- Ubus 启动：`nxboot` 对象不存在，`ubus -v list nxboot` 和 `ubus call nxboot status '{}'` 均返回 `Command failed: Not found`（退出 4）。因此候选的 `boot` 组在当前设备降级为 `unknown` 并记录 `ubus_call_failed`，直到 `boot-compat` 的 `nxboot` RPC 部署后才能读取 Android 切换状态。
- 独立热点：`hostapd.wlan0` 对象存在，`get_status` 返回 `status="ENABLED"`、`freq=5180`、`channel=36`、`phy="phy0"`；`network.wireless status '{}'` 为空对象，`uci show wireless` 无输出，`/etc/config/wireless` 与 `/etc/nx-ap-session3/standalone` 均为 33 字节哨兵且 SHA256 同为 `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb`。
- 热点所有者：以只读 `loadfile("/opt/nx-e5/nx-hotspot.uc",{raw_mode:true})` 调用其 `GET /snapshot`，返回 `known=true`、`wifi.up=true`、`wifi.secured=true`、`wifi.hidden=false`、`wifi.channel="36"`、`wifi.freq=5180`、`wifi.band="5G"`、`wifi.state="on"`、`clients=[]`。本次没有调用 `/wifi-key`，没有读取或输出 Wi-Fi 密码。
- USB sysfs：`/sys/bus/platform/devices/64400000.spi:pmic@0:typec@380/usb_role_policy` 权限为 `-rw-r--r--`，值 `auto`；同级 `usb_role` 为 `-r--r--r--`，值 `device`；UDC `25100000.dwc3` 为 `configured`、`high-speed`、`maximum_speed=super-speed-plus`，无 `role` 属性；gadget 绑定 `ncm.usb0` 与 `acm.GS0`。Type-C `data_role="host [device]"`、`power_role="source [sink]"`。
- 电源 sysfs：`sc27xx-fgu` 为 `type=Battery`、`capacity=92`、`status="Not charging"`、`current_now=0`、`voltage_now=4176000`；`bq256xx-charger` 为 `type=USB`、`online=1`、`status="Not charging"`、`usb_type="Unknown [SDP] DCP CDP ACA"`。
- 设备与 SELinux：设备树 `model="Spreadtrum UMS9620 SoC"`，20 个 thermal zone，根挂载 `df -Pk /` 为 `total≈132500964 KiB`、已用 `4598328 KiB`；`/sys/fs/selinux/enforce` 缺失，候选按上游规则输出 `Disabled`。
- HTTP 与 UFI 资源：监听端口包含 `80/443`（uhttpd）、`8088`（`/opt/nx-e5/http` 信息屏）、`18883`（`nxstatus.py`）、`22`（dropbear）、`7681`（ttyd）。`2333` 未监听，访问 `127.0.0.1:2333/` 与 `/api/ui/fields` 返回 curl 退出 7；在 `127.0.0.1:80` 访问 `/api/ui/fields`、`/api/usb_status`、`/api/baseDeviceInfo` 均返回 404。
- UFI 路径：`/usr/lib/ufi-tools`、`/usr/libexec/nx302j`、`/etc/ufi-tools`、`/etc/init.d/ufi-tools`、`/usr/libexec/unisoc-modem/hotspot-bridge.uc` 均不存在；`/opt/nx-e5/nx-hotspot.uc` 存在，挂载点运行的是独立 `hostapd /run/mu300-hostapd.conf`。

## 部署依赖

`ufi-compat/stage.py` 的 `TEMPLATE_SHA256` 已同步以下 LF 归一化模板哈希，`stage._template` 对两份模板的只读核对均通过。本次没有修改该文件，后续若再改聚合器或适配器，必须由父级重新同步哈希，否则 staging 会以 `unknown template sha256` 拒绝：

- `ufi-device.uc`：`c66ac78b16e3f31b8489d832ea0c1a606ca98cdf9b9a9661b01e6ac902e4642d`
- `nx_ufi_device.py`：`b43b6a4e5264121978141603e0fc9f45df528a26f2b83eeefd6c68150e55284e`

其余部署依赖：

1. 先用 `ufi-compat/runtime-stage.py` 生成强认证配置和 UFI-TOOLS 运行层，再由 `ufi-compat/stage.py` 安装聚合器、Python 适配器、设备路由、热点桥和 UFI 覆盖层。当前设备没有 `/usr/lib/ufi-tools` 与 2333 服务。
2. 部署 `boot-compat` 的 `nxboot.uc`、rpcd shim 与 ACL 后，聚合器才能读取 Android 切换状态。启动写操作继续要求显式 `confirm: true`，不自动重启，不标 Linux A 成功。
3. 部署 `usb-compat` V3 后，`mu300dash.usb_get` 才会按真实 PMIC 节点报告 `host_supported`。当前实机仍是 `host_supported=0`。USB host 切换会重新协商 Type-C 并中断 USB NCM SSH，只能在具备 Wi-Fi 或串口备用管理通道的独立验收窗口进行，本候选不执行实机切换。
4. 热点仍由 `/opt/nx-e5/nx-hotspot.uc`、`nx302j-ap` 和独立 `hostapd.wlan0` 管理。部署只安装 UFI/聚合器读取路径，不写 `/etc/config/wireless`、`/etc/nx-ap-session3/standalone`、`/run/mu300-hostapd.conf` 或任何无线命令。
5. UFI Panel 受限会话的 rpcd ACL、真实 2333 认证、热点查询和 `queryAccessPointInfo` 仍须在部署后做端到端验证。本次只读证据不能替代 UFI Panel 实机请求抓包。
