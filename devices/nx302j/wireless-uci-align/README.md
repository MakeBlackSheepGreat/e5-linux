# NX302J 标准 UCI wireless 状态对齐

本目录评估 NX302J 与畅行 60 的标准 UCI wireless 字段关系，同时保持
`hostapd.wlan0` 为唯一热点所有者。当前结果为“结构兼容投影可用”，
“原始 UCI/netifd 运行态已对齐”不成立。

本轮只执行了设备只读采样，没有写设备，没有部署，没有重载
`hostapd`/`netifd`，没有执行 `wifi reload`、`wifi config` 或
`ubus call network.wireless retry`，也没有加载或卸载 WLAN 模块。

## 1. 真机只读结论

采样文件在
[`artifacts/live-readonly-20261218.txt`](artifacts/live-readonly-20261218.txt)。
分析结果在
[`artifacts/live-20261218/report.json`](artifacts/live-20261218/report.json)。

| 项目 | 实机观测 |
|---|---|
| profile | `nx302j` |
| 内核 | `6.18.54-nx302j-lts3` |
| boot ID | `26b05348-7e51-49d7-9f9a-f196e75a1a30` |
| `uci show wireless` | 无 `wifi-device`、`wifi-iface` 或其它无线配置节 |
| `/etc/config/wireless` | 33 B 哨兵文件，SHA256 `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb` |
| `ubus network.wireless status` | `{}` |
| hostapd 对象 | 仅 `hostapd.wlan0` |
| hostapd 状态 | `ENABLED`，驱动 `nl80211`，`phy0` |
| 热点参数 | SSID `NX302J-4BDC`，信道 36，5180 MHz，VHT80，国家码 CN |
| hostapd 进程 | 1 个受管实例，命令参数使用 `/run/mu300-hostapd.conf` |
| `iw dev wlan0 info` | `type AP`，信道 36，5180 MHz，80 MHz，center1 5210 MHz |
| PHY 路径 | `platform/sprd-marlin3/sprd-marlin3:wlan` |
| 内核驱动名 | `wlan` |
| 网桥 | `wlan0` 是 `br-lan` 成员，`ip -o link` 报告 `master br-lan` |
| `br-lan` 成员 | `usb0`、`wlan0` |
| LAN 配置 | `network.lan.device=br-lan`，`br-lan` 是 netifd bridge device |
| DHCP | `dnsmasq` 2 个 PID，`/tmp/dhcp.leases` 存在，当前 2 条租约 |
| DHCP LAN | `dhcp.lan.interface=lan`，`dhcp.lan.dhcpv4=server`，地址池 100+150 |
| netifd 拆除记录 | 当前日志环中 `0` 条 `radio0: wifi-scripts:` 记录 |

早先记录中的 `/etc/board.json` WLAN claim 仍然存在。该段包含 `phy0`、
`sprd-marlin3` 路径与 2G/5G 能力。当前 UCI wireless 为空，独立 hotplug 守卫
也保持原哈希，因此 netifd 没有取得 `radio0`。一旦把标准 AP 配置写入
`/etc/config/wireless`，现有证据链表明 `netifd`/`wifi-scripts` 存在重新认领
`phy0` 的风险。

本轮判定如下。

| 判定项 | 结果 |
|---|---|
| 独立 `hostapd.wlan0` 所有者 | 健康 |
| 热点广播与 `iw` 状态 | 一致 |
| `wlan0` 网桥与 DHCP 路径 | 已验证 |
| 原始 `uci show wireless` 与畅行 60 | 未对齐，NX302J 为空 |
| 原始 `ubus network.wireless status` 与畅行 60 | 未对齐，NX302J 为 `{}` |
| 非运行 UCI 兼容投影 | 已生成 |
| 只读标准状态桥接模块 | 已实现，待部署和实机 ABI 验收 |
| 真实 UCI 安装 | 禁止，当前会破坏单所有者模型 |

## 2. 畅行 60 上游结构

上游基准为 `e5-linux` 提交
`e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。

主要结构来自
[`91-e5-wireless`](../../../openwrt/overlay/etc/uci-defaults/91-e5-wireless)
和
[`hotspot.uc`](../../../openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc)。

| UCI 对象 | 上游字段 |
|---|---|
| `wireless.radio0` | `band=5g`、默认 `channel=149`、`htmode=VHT80`、`country=CN`、`cell_density=0` |
| `wireless.default_radio0` | `device=radio0`、`mode=ap`、`uapsd=0`、`network=lan`、`ifname=wlan0`、`wps_pushbutton=0` |
| AP 身份 | 可配置 SSID、`encryption=psk2+ccmp`、可配置 `key` |
| 启停字段 | `radio0.disabled` 与 `default_radio0.disabled` |
| 运行所有权 | `netifd` + `wifi-scripts` 生成并管理 hostapd |
| 热点写入 | `hotspot.uc` 读取 UCI AP，执行 `uci commit wireless`，随后调用 `wifi reload` |
| 运行时查询 | `network.wireless status['radio0'].up`、`pending`、`interfaces[]` |

这里对齐的是字段合同和语义。NX302J 的稳定值为信道 36，上游首次启动默认值为
信道 149。兼容投影保留 NX302J 当前值 36，不把 149 抄回设备。

## 3. 选择方案

本次选择非运行兼容投影加只读桥接候选。

### 3.1 非运行 UCI 兼容投影

[`wireless_uci_align.py`](wireless_uci_align.py) 根据只读样本生成
[`wireless.compat.uci`](artifacts/live-20261218/wireless.compat.uci)。
该文件采用上游 UCI 的 `radio0` 与 `default_radio0` 形状，带有固定标记
`NX302J_WIRELESS_UCI_COMPAT_PROJECTION_V1`，并明确写出
`NON-LIVE COMPATIBILITY PROJECTION. DO NOT INSTALL OR COMMIT.`。

该文件不得放入 `/etc/config/wireless`，不得执行 `uci commit wireless`，也不得
作为 `wifi reload` 的输入。它用于审计、比较和供显式兼容代码读取。

### 3.2 安全桥接模块

[`nx_wireless_uci_bridge.uc`](nx_wireless_uci_bridge.uc) 只读取
`hostapd.wlan0` 的 `get_status` 和一份固定白名单的 hostapd 配置字段。

模块提供三个只读入口。

| 入口 | 作用 |
|---|---|
| `projection()` | 生成脱敏、带来源和限制说明的兼容状态 |
| `wireless_status()` | 生成仅含 `radio0` 的合成状态映射 |
| `standard_hotspot_config()` | 生成与上游 `hotspot.config()` 接近的只读字段视图 |

该模块不会注册或替换 ubus `network.wireless`。真实 ubus
`network.wireless status` 继续由 netifd 持有并保持 `{}`。调用方必须显式导入
本模块，并在读取结果中识别 `synthetic=true`、`not_netifd=true`。

该模块不替代现有 LuCI 热点管理、`nxhotspot` 或
`hotspot-compat/hotspot.uc`。部署时只允许选定的只读消费者显式接入本模块，
不得把本模块直接改名为 `hotspot.uc` 后覆盖现有写入链。

## 4. 不能伪装成标准驱动配置的部分

以下限制已经写入报告、UCI 投影和 ucode 桥接返回值。

| 项目 | 当前处理 |
|---|---|
| `radio0`、`default_radio0` | 只作为兼容别名，真实 `/etc/config/wireless` 中不存在 |
| `wireless.radio0.type=mac80211` | 不输出。实机只证明 hostapd 驱动为 `nl80211`，sysfs 驱动名为 `wlan` |
| `wireless.radio0.path` | 仅写入由 sysfs 观察到的 `platform/sprd-marlin3/sprd-marlin3:wlan` |
| `cell_density` | 上游默认值为 0，独立 hostapd 没有提供可核对状态，因此不输出 |
| `uapsd` | 上游脚本设置为 0，独立 hostapd 运行证据不足，因此不输出 |
| `wps_pushbutton` | 上游脚本设置为 0，独立 hostapd 运行证据不足，因此不输出 |
| `key` | 永不进入样本、报告或产物，继续由 `hostapd.wlan0` 配置持有 |
| `network=lan` | 由 `wlan0` 属于 `br-lan`、hostapd `bridge=br-lan` 和 LAN UCI 共同推导 |
| `network.wireless` | 不伪造。真实对象继续返回 `{}`，合成映射不会注册到 ubus |
| 热点写入 API | 不提供。UCI commit、`wifi reload/config` 与 wireless retry 均被拒绝 |
| 其它模式 | STA、mesh、多 BSS、任意 PHY 选择与多无线设备不在本兼容层范围 |

这些限制保证兼容层不会把合成字段误报为 netifd 已管理的标准驱动配置。

## 5. 文件说明

| 文件 | 作用 |
|---|---|
| [`capture-live-readonly.ps1`](capture-live-readonly.ps1) | 通过 `tools/nx302j-ssh.ps1` 把只读探针送到设备 stdin，仅在本目录写样本 |
| [`probe-readonly.sh`](probe-readonly.sh) | 采样 UCI、ubus、hostapd、iw、bridge 与 DHCP，不写设备 |
| [`wireless_uci_align.py`](wireless_uci_align.py) | 解析样本、核对证据、阻止双所有者风险、生成投影和清单 |
| [`nx_wireless_uci_bridge.uc`](nx_wireless_uci_bridge.uc) | 只读 ucode 状态桥接候选 |
| [`ucode_harness.cjs`](ucode_harness.cjs) | Node 逻辑桩，模拟 `fs` 与 `ubus` 并捕获写尝试 |
| [`test_wireless_uci_align.py`](test_wireless_uci_align.py) | 实机样本、上游结构、投影、阻断条件、秘密防泄漏与桥接测试 |
| [`artifacts/live-readonly-20261218.txt`](artifacts/live-readonly-20261218.txt) | 已脱敏真机样本 |
| [`artifacts/live-20261218/report.json`](artifacts/live-20261218/report.json) | 逐字段评估、风险和限制 |
| [`artifacts/live-20261218/wireless.compat.uci`](artifacts/live-20261218/wireless.compat.uci) | 非运行 UCI 兼容投影 |
| [`artifacts/live-20261218/network-wireless.compat.json`](artifacts/live-20261218/network-wireless.compat.json) | 带 `not_netifd` 元数据的合成状态映射 |
| [`artifacts/live-20261218/manifest.json`](artifacts/live-20261218/manifest.json) | 产物哈希、长度和权限 |

样本只保留 SSID、频率、信道、配置哈希、进程数和租约数。BSSID、MAC 与所有
口令字段均被移除或替换为 `<redacted>`。hostapd 配置只输出固定白名单键，
`wpa_passphrase` 与 `key` 不进入只读样本。

## 6. 使用命令

### 6.1 真机只读采样

```powershell
.\e5-linux\devices\nx302j\wireless-uci-align\capture-live-readonly.ps1 `
  -OutputPath .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-readonly-20261218.txt
```

脚本只允许把输出写入本目录。设备端临时执行的脚本来自 SSH stdin，没有在设备
上创建临时文件。

### 6.2 评估样本

```powershell
python -B -X utf8 .\e5-linux\devices\nx302j\wireless-uci-align\wireless_uci_align.py `
  inspect `
  --probe .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-readonly-20261218.txt
```

只有 `status=ready_for_projection` 且 `safe_to_project=true` 时才允许生成投影。

### 6.3 生成并核对投影

```powershell
python -B -X utf8 .\e5-linux\devices\nx302j\wireless-uci-align\wireless_uci_align.py `
  evaluate `
  --probe .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-readonly-20261218.txt `
  --output .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-20261218

python -B -X utf8 .\e5-linux\devices\nx302j\wireless-uci-align\wireless_uci_align.py `
  check `
  --probe .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-readonly-20261218.txt `
  --output .\e5-linux\devices\nx302j\wireless-uci-align\artifacts\live-20261218
```

评估器拒绝文件系统根、`/etc`、`/usr`、`/run` 等直接系统路径，也拒绝输出目录
中的未知文件、被修改产物和不匹配清单。

## 7. 测试

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover `
  -s .\e5-linux\devices\nx302j\wireless-uci-align `
  -p 'test_*.py' -v
```

本轮结果：

```text
Ran 20 tests in 0.943s
OK
```

覆盖内容如下。

- 真实只读样本字段与上游 UCI 源码一致。
- 原始 UCI 或非空 `network.wireless` 出现时阻止投影。
- hostapd 双实例、SSID/信道/HT 模式/国家码冲突、桥接缺失、DHCP 缺失和 netifd teardown 均阻止投影。
- `type`、`cell_density`、`uapsd`、`wps_pushbutton` 与 `key` 不得被虚构。
- 注入测试密码、base64 密码和 UCI key 后，报告与所有产物仍不包含秘密。
- Node 逻辑桩确认 ucode 桥接只调用 `hostapd.wlan0 get_status`，没有文件写、UCI 或 netifd 写尝试。
- 输出事务拒绝未知文件、被修改产物和直接系统路径。
- Shell 静态边界拒绝 UCI mutation、无线重载、模块加载/卸载、进程信号、桥接 mutation 与未知写重定向。

Node 逻辑桩不验证真实 libucode 解析器、OpenWrt ABI、ubus 权限或模块加载。
这些必须在后续授权部署窗口单独验收。

## 8. 部署条件

本轮不部署。兼容桥接候选正式接入前必须同时满足以下条件。

1. 重新运行只读探针，`probe_root=live`、`profile=nx302j`、
   `hardware_verified=true`、`status=ready_for_projection`、`blockers=[]`。
2. 启动 ID 与变更窗口一致，用户明确授权写入，并按
   [写入与试启动检查](../../../../docs/30-hardware/写入与试启动检查.md)完成身份和回退检查。
3. `/etc/config/wireless` 仍为哨兵哈希
   `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb`。
4. `/etc/hotplug.d/ieee80211/10-wifi-detect` 仍为
   `d1d67fa040d3fc1d50d00bf4d85edc590ecb1548d72fadf57612136bfcbd9ef7`。
5. `/opt/nx-e5/nx-hotspot.uc` 仍为
   `8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80`。
6. `network.wireless status` 仍为 `{}`，`uci show wireless` 仍为空。
7. 仅一个 `hostapd.wlan0` 对象和一个受管 hostapd 进程，`wlan0` 为 `br-lan`
   成员，DHCP 与当前热点配置正常。
8. 安装前对目标 ucode 模块做真实 `libucode` 编译和加载测试。Node 逻辑测试
   不能替代这一步。
9. 新模块只安装到单独目标路径，并由一个已审阅的只读调用方显式导入。
   不覆盖现有 `hotspot.uc`，不注册 `network.wireless`，不把兼容映射当作
   netifd 状态。
10. 部署后至少完成六轮回归，覆盖 hostapd 重启、热点开关、SSID/密码修改后
    回读、客户端 DHCP、跨 30 秒 teardown 日志观察、模块回退和保留用户热点配置。

真实 UCI AP 安装仍被禁止，除非另立任务同时解决以下前置条件。

- 清除或安全改造 `/etc/board.json` 的 WLAN claim 生成来源。
- 用可持续的机制替代当前 sentinel hotplug guard。
- 把 UFI、LuCI、屏幕和休眠调用统一切换到 netifd/wifi-scripts 所有者。
- 证明冷启动、热点开关、配置修改、DHCP、自动回退与 Android B 保留可用。

当前保留 Android B 和现有独立所有者更符合已证实的热点稳定性。
