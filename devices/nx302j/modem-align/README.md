# NX302J ModemManager 与 Unisoc 对齐分片

> 历史离线候选记录，2026-12-18 快照用于保留迁移来源。当前真机已运行
> ModemManager + Unisoc，并以 `e5-linux@e12e6b0` 的公共 `t551m-at`
> 接口对齐；当前状态见项目根仓库 2026-12-21 验收文档。

本目录推进 NX302J 原生 ModemManager 和内置 Unisoc 插件对齐畅行 60。当前交付为
可离线检查和打包的候选，真机状态保持原样。`hardware_verified=false`，候选尚未
部署，快照中旧移动 IPv4 仍由既有 AT 所有者维持。

## 1. 结论

- 已生成离线候选清单 `candidate/manifest.json`。`candidate/payload.tar` 记录
  2026-12-18 的本地归档，内容包含外部发行版预编译的 AArch64 文件，不纳入仓库。
- 候选基于畅行 60 使用的 `modemmanager-1.24.0-r951`。该包为 AArch64 musl，
  `ModemManager` 和 `mmcli` 可用，二进制和 netifd 协议包含 Unisoc 插件标记。
- 2026-12-18 快照中的单 AT 所有者持有 `/dev/stty_nr0` 到 `/dev/stty_nr7`，
  对应 broker 仍在运行。`sipc_wwan` 模块文件已存在，模块尚未加载，
  `/sys/class/wwan` 为空。
- 快照 WAN 使用旧移动协议，`sipa_eth0=10.201.33.91/8`、默认路由
  `default dev sipa_eth0 scope link`，WAN 状态 `up=true`。
- 离线构建、探针和测试未向设备写入文件，未加载或卸载内核模块，未启停服务，
  未重启设备，未发送 AT 指令、短信或读取 PIN 与消息正文。

`build` 需要本机的 `artifacts/nx-display/native/lts2/candidate11` 与
`modem-r951/modemmanager-extracted.tar`，两者都不在仓库内。缺少输入时
`build` 与 `verify` 无法运行，`candidate/manifest.json` 保留来源、哈希和
阻塞条件作为记录。

以下操作只对离线目录和临时测试目录生效：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 e5-linux/devices/nx302j/modem-align/modem_align.py build
python -B -X utf8 e5-linux/devices/nx302j/modem-align/modem_align.py verify
python -B -X utf8 e5-linux/devices/nx302j/modem-align/modem_align.py inspect
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/modem-align -p 'test_*.py' -v
```

## 2. 只读实机证据

证据快照位于 `evidence/nx302j-readonly-20261218.json`。采集时间为
2026-12-18T12:25:31Z，复核时间为 2026-12-18T12:46:37Z。

| 项目 | 实测 |
|---|---|
| 系统 | `nx302j`，OpenWrt `25.12.5 r33051-f5dae5ece4` |
| 内核 | `6.18.54-nx302j-lts3` |
| AT 所有者 | 旧 AT 所有者持有 `stty_nr0..7`，对应 broker 仍在运行 |
| 模块 | `sipc_core`、`spipe`、`sipa_core`、`sipa_eth` 已加载，`sipc_wwan` 未加载 |
| WAN | 旧移动协议，`sipa_eth0`，`up=true`，IPv4 `10.201.33.91/8` |
| 路由 | `default dev sipa_eth0 scope link` |
| D-Bus | `dbus 1.16.2-r4` 已运行，系统套接字存在 |
| 核心依赖 | `glib2 2.82.0-r1`、`ppp 2.5.2-r3`、`python3 3.13.18-r1`、`libc 1.2.5-r5` |
| 缺失包 | `dbus-utils`、`lua-cjson`、`modemmanager`、`modemmanager-rpcd` |
| 缺失文件 | `/usr/sbin/ModemManager`、`/usr/bin/mmcli`、`/usr/bin/dbus-monitor`、`/usr/libexec/e5-background`、`dbus_next` wheel、静态 `e5-modemd` |
| 旧 AT 工具 | 旧 AT 工具存在，`/opt/e5/e5-at`、`/lib/netifd/proto/modemmanager.sh` 缺失 |
| 旧 APN/漫游工具 | `/usr/libexec/unisoc-modem/apn` 与 `roaming` 为 ucode 实现 |
| 锁状态 | `/etc/unisoc-modem/lock-state.d` 存在 `lte`、`nr`，当前启动回放标记在 `/run` |

`/usr/libexec/unisoc-modem/roaming policy` 的实测返回为
`{"ok":0,"error":"roaming_invalid"}`。该实现支持 `get`、`set`、`check`，
与畅行 60 的 Python 工具契约不同。

## 3. 与畅行 60 的差距

畅行 60 构建路径包含以下关键资产：

| 上游资产 | 作用 |
|---|---|
| `e5-linux/rootfs/deb-patches/modemmanager-01..25-*.patch` | Unisoc 插件、AT over D-Bus、数据重拨、移动性、射频和漫游策略 |
| `e5-linux/openwrt/build-modemmanager.sh` | 生成含 Unisoc 插件的 OpenWrt APK，版本 `1.24.0-r951` |
| `e5-linux/openwrt/overlay/etc/init.d/e5-sipc-wwan` | 等待 AT 通道后加载 `sipc_wwan`，参数含 `tx_gap_ms=50` |
| `e5-linux/openwrt/overlay/lib/udev/rules.d/78-mm-e5-sipc.rules` | 仅放行已标记的 Unisoc 端口，并忽略普通 tty |
| `e5-linux/openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/{apn,apn-worker,apn.uc,roaming,radio-allowed}` | 在 MM 持有 AT 时提供 APN、漫游与射频策略 |
| `e5-linux/openwrt/overlay/etc/init.d/e5-network-recovery` | 通过 `dbus-monitor` 和缓存属性恢复网络 |
| `e5-linux/openwrt/overlay/etc/init.d/e5-mm-state` | 通过 `dbus_next` 订阅 MM 属性 |

本候选复用了相同的 ModemManager 包和核心规则。当前 NX302J 与上游存在三类
实际差异。

1. `ModemManager` 的补丁版 `modemmanager.sh` 会调用
   `apn resolve "$device"` 和 `roaming allow`。NX302J 现有 ucode 工具不提供
   这两个契约，需要把畅行 60 的 Python 工具集随 WAN 协议一起切换。
2. `modemmanager-rpcd` 需要 `lua-cjson`，`e5-network-recovery` 需要
   `dbus-utils` 中的 `dbus-monitor`，`e5-mm-state` 需要 `e5-background` 和
   `dbus_next` wheel。这些依赖当前缺失。
3. `e5-modemd` 是 CP 断言恢复辅助程序。当前仅有候选源码，没有匹配的静态
   AArch64 二进制。

## 4. 候选内容

`candidate/payload.tar` 分为三个阶段目录，均不直接对应运行根。

### phase-a-core

共 45 个文件。包含 ModemManager、wrapper、monitor、`mmcli`、`libmm-glib`、
`modemmanager-unisoc-renew`、netifd 协议、D-Bus 策略、hotplug 助手、77 系列
规则和 `78-mm-e5-sipc.rules`。

该阶段不含 `/etc/rc.d` 链接，不含 `/etc/config/network`，不改变当前 AT 所有者
和当前 MTD、UFS 或设备文件。

### phase-b-cutover

共 8 个文件。包含共享 `e5-sipc-wwan`、畅行 60 的 APN 与漫游工具，以及
上游公共 `usr/libexec/unisoc-modem/t551m-at` 和 `etc/init.d/t551m-at`。

ModemManager 独占 nr1，`t551m-at` 使用 nr2 作为交互通道、nr6/nr7 作为采集
通道；环号集合与 `sipc_wwan` 的 `cmd_ring=1`、`urc_ring=0`、
`drain_rings=3` 不重叠。NX302J 的 `e5-at` 将该设备 profile 接入同一条
上游公共路由，不再保留私有 `nx-mm-at`。

### projections

包含两个非运行投影：

- `projections/activation-network.batch` 将 WAN 设为 `modemmanager`、
  `device=unisoc-sipc`、`apn_auto=1`、`iptype=ipv4`、
  `init_epsbearer=keep`、`sourcefilter=0`，并删除 `wan6`。
- `projections/activation-unisoc-modem.batch` 将 AT 后端切到上游
  `t551m-at`、端口设为 `/dev/stty_nr2`、`replay_timeout` 恢复为 `90`，
  并将两个 SIM 的 `allow_roaming` 设为 `0`。

这两个文件只用于后续有界试启动时生成 UCI 差异。不得把它们复制到
`/etc/config/network` 或 `/etc/config/unisoc_modem`。

### 延后项

以下上游文件不进入候选归档：

- `usr/libexec/rpcd/modemmanager`
- `usr/libexec/e5-network-recovery`
- `etc/init.d/e5-network-recovery`
- `etc/init.d/e5-mm-state`
- `etc/init.d/e5-modemd`

`candidate/manifest.json` 为每个延后项记录了具体依赖缺口。

## 5. 离线探针

`probe-readonly.sh` 可经现有固定 USB SSH 工具运行。脚本只读取 `/proc`、
`/sys`、包数据库、明确的 UCI 键和哈希值，不调用 `mmcli`、AT 客户端、服务控制
或模块工具，也不读取 PIN、短信、IMSI、ICCID 或密码。

2026-12-18 的实机输出确认以下字段：

```text
profile_ok=1
at_owner_channels=0,1,2,3,4,5,6,7
sipc_wwan_loaded=0
sipa_eth_loaded=1
at_owner_pids=<snapshot>
at_owner_names=<snapshot>
wan_up=1
sipa_eth0_ipv4=10.201.33.91/8
default_route_dev=sipa_eth0
current_network_healthy=1
activation_blocked=1
hardware_verified=0
```

## 6. 部署条件

真机部署属于后续独立授权窗口。当前候选保持隔离，部署时至少满足以下条件。

1. 采用整根副本或独立试启动根进行开机切换。保留当前根和 Android B，准备回退到
   当前旧移动启动路径。禁止在线停止旧 AT 所有者后立即加载
   `sipc_wwan` 的热切换。
2. 试启动根在启动早期不得启动旧 AT 服务，也不得启动任何直接打开
   `/dev/stty_nr0` 或 `/dev/stty_nr1` 的旧工具。确认没有残留的旧 AT
   所有者、broker、旧拨号脚本或 `mobile-data watch`。
3. 先安装 `phase-a-core` 和 `phase-b-cutover`，在试启动根建立 D-Bus 策略，再按
   `dbus`、`e5-sipc-wwan`、`modemmanager` 的顺序启动。候选归档本身不带 rc
   链接，试启动镜像需要单独审计启用关系。
4. `e5-sipc-wwan` 只在确认旧所有者不再持有通道后加载 `sipc_wwan`。加载参数沿用
   共享脚本中的 `card=0 tx_gap_ms=50`。成功后应出现
   `/sys/class/wwan/wwan*at*` 和 `/dev/wwan0at0`。
5. 在试启动根应用两个投影中的 UCI 差异。初始 WAN 只请求 IPv4。当前实测默认
   路由与目标 `sipa_eth0` 一致，可继续保留现有 IPv4 出口目标。
6. `replay_timeout=90` 使用上游启动锁回放合同；`lock-control` 与
   `t551m-at` 的独立通道必须同时存在，避免占用 ModemManager 的 nr1。
7. 首次启动只验证 MM 枚举、单 AT 所有者、IPv4 地址、默认路由、DNS、HTTP
   出口和断线恢复。短信、通话、eSIM、双卡切换和 IPv6 不在本轮启用范围。
8. `e5-linux/AGENTS.md` 要求运行迁移至少六轮记录完整回归。当前测试均为离线测试，
   不能替代六轮运行验收。

## 7. 风险与未解决项

| 项目 | 当前判断 |
|---|---|
| SIPC 双读者 | 风险最高。`sipc_wwan` 与 `stty_nr0/1` 的任何旧读者互斥，错误并发可占满 ring 并触发 CP 断言 |
| WWAN 端口硬件注册 | 未加载 `sipc_wwan`，只确认平台拓扑为 `sipc-virt/core@5/channel@6`，真实 `wwan*at*` 路径待试启动验证 |
| APN 与漫游工具 | 当前 ucode 版本与 MM 补丁版协议不兼容，必须在试启动根整体替换为 `phase-b-cutover` |
| 启动锁回放 | 已改为上游 `lock-control` 与 `t551m-at` 的 nr2/nr6/nr7 独立通道，仍需跨重启回归 |
| `e5-network-recovery` | 缺少 `dbus-utils`，并且依赖的两字段 `roaming policy` 与当前实现不符 |
| `modemmanager-rpcd` | 缺少 `lua-cjson`，当前未纳入候选 |
| `e5-mm-state` | 缺少 `/usr/libexec/e5-background` 与 `dbus_next` wheel，当前未纳入候选 |
| `e5-modemd` | 缺少匹配的静态 AArch64 二进制，当前未纳入候选 |
| IPv6 | 当前 WAN 无 IPv6 地址，候选只请求 IPv4，IPv6 对齐延后 |
| 语音与短信 | 本轮禁止发送短信和读取消息正文，语音、短信与 IMS 未验收 |
| 真实硬件验收 | 尚未完成，状态保持 `hardware_verified=false` |

## 8. 产物列表

| 路径 | 说明 |
|---|---|
| `modem_align.py` | 离线构建、校验和激活阻塞报告工具 |
| `probe-readonly.sh` | 固定只读采集脚本，已通过实机只读运行 |
| `assets/activation-unisoc-modem.batch` | 非运行 AT 后端与漫游投影 |
| `assets/activation-network.batch` | 非运行 WAN IPv4 投影 |
| `evidence/nx302j-readonly-20261218.json` | 脱敏只读快照 |
| `candidate/manifest.json` | 候选来源、哈希、阶段、依赖和阻塞条件 |
| `candidate/payload.tar` | 本地生成的三阶段候选归档，含外部发行版预编译文件，不入库 |
| `test_modem_align.py` | 18 项离线测试，另有 3 项 `nx-mm-action` 测试，覆盖来源校验、打包、篡改拒绝、依赖缺口、只读探针和投影约束 |
