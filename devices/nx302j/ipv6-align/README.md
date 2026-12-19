# NX302J 蜂窝 IPv6、APN 与断网恢复对齐候选

更新：2026-12-18。范围仅为本目录。候选只修改调用者显式提供的离线
OpenWrt 根目录，拒绝文件系统根 `/`，未写手机、未重启、未切数据卡、未修改
实机 APN。

## 实机只读证据

通过 `tools/nx302j-ssh.ps1` 读取当前 Linux
`6.18.54-nx302j-lts3`，结果如下。

| 项目 | 当前值 |
|---|---|
| `sipa_eth0` | `NOARP,UP,LOWER_UP`，MTU 1500，QDisc `pfifo_fast` |
| IPv4 | `10.201.33.91/8`，默认路由直接指向 `sipa_eth0` |
| IPv6 地址 | `2409:8962:2bb4:d46e:796d:6a25:d869:f6b/64`，动态全局地址；另有 link-local |
| IPv6 默认路由 | `default via fe80::2 dev sipa_eth0` |
| IPv6 连通性 | `ping -6 2400:3200::1` 收到 1/1，26.590 ms |
| netifd WAN | `proto=mu300cell`，`ipv6-address=[]`、`ipv6-prefix=[]`，仅上报 IPv4 与两个 IPv4 DNS |
| br-lan IPv6 | 仅有 `fd66:1126:7956::1/60` ULA 和 link-local；运营商 `/64` 只作为 `metric 128` 路由出现 |
| NDP 状态 | `sipa_eth0` 没有邻居；`br-lan` 有运营商前缀内的邻居与手工 `/128` 路由 |
| LAN DHCPv6 | `ra=relay`、`dhcpv6=relay`、`ndp=relay`，RA flags 为 `managed-config other-config` |
| DNS | `resolv.conf.auto` 只有 `223.87.253.100`、`223.87.253.253`，IPv6 nameserver 数量为 0 |
| APN | `network.wan.proto=mu300cell`、`pdptype=IPV4V6`；没有 `apn_auto/iptype/init_epsbearer/sourcefilter` |
| 当前 APN 状态 | `mu300dash apn_get` 返回空 APN、`source=network`、`remembered=false`、`identity_ready=false`，数据拨号状态为 connected |
| 恢复进程 | `mu300-network-recovery` 运行中；`mu300-post` 的 `cellwatch` 已退出，`exit_code=1`；`mu300-ndp` 的 `exit_code=1` |
| ModemManager | `/usr/sbin/ModemManager`、`mmcli`、`lib/netifd/proto/modemmanager.sh`、Unisoc 插件均不存在 |

`mu300-ndp` 的完整服务需要 `ip monitor`，当前 `/usr/sbin/ip` 是
BusyBox `1.37.0`，其可用子命令只有 `address/route/link/neigh/rule`。
实机执行 `ip -6 monitor address` 返回 usage 与退出码 1，日志中的
`ndp-learn: LAN prefix route` 因而来自不断重启的一次性恢复路径。
`mu300-post` 的 `cellwatch` 也处于 `running=false, exit_code=1`，
`respawn.retry=0`；其启动时 stderr 没有进入当前日志，故这里只确认承载
轮询未运行，不虚构退出原因。

## 根因

1. **网络所有权没有对齐。** 当前数据面仍由旧 `mu300cell` 协议、
   `mu300cell-v6.sh`、`ndp-learn` 和 `mu300-network-recovery` 分担。netifd
   只把 WAN 当 IPv4 接口，IPv6 状态没有进入标准的
   `network.interface.wan`/动态 `wan_6` 合同。
2. **当前 LAN IPv6 依赖 relay 补丁链。** `sipa_eth0` 是无链路层地址的
   raw-IP/NOARP 接口。上游源码明确记录 odhcpd 不能在它上面完成 NDP relay，
   因此畅行 60 使用 ModemManager 加 odhcp6c 的 `extendprefix`，把运营商
   `/64` 通过 netifd 分配给 LAN，再启用 odhcpd 的 RA/DHCPv6 server。
3. **DNS 合同不完整。** Upstream Unisoc ModemManager 插件会从
   `+CGCONTRDP` 解析 IPv6 DNS，并交给 netifd。当前 `mu300cell` 只把两个
   IPv4 DNS 放进 netifd，实机 IPv6 nameserver 为 0。
4. **APN 后端处于旧方言。** 当前空 APN 是 SIM 默认 APN，优点是保持联网，
   但前端只能识别 `mu300cell/pdptype`，没有畅行 60 的
   `apn_auto=1`、共享 `apn-worker` 和按卡解析路径。
5. **恢复链不完整。** `mu300-network-recovery` 仍在运行，`mu300cell-v6.sh`
   也保留了 URC 触发的上下文检查；但 `mu300-post/cellwatch` 已退出，
   `mu300-ndp` 依赖固件缺少的 `ip monitor`。当前只有部分事件恢复路径有效，
   缺少持续承载监护人。畅行 60 的 MM 协议带 1/3/5/7 秒瞬时错误重试，
   `e5-network-recovery` 只监听 D-Bus/netifd 事件，在注册或 RAT
   恢复后幂等释放一次 setup，不轮询 AT、不切卡、不重置射频。

## 候选内容

`nx-ipv6-align.py` 提供 `plan`、`apply`、`rollback`、`status` 四个离线动作。

计划写入：

- `etc/config/network`
  - WAN 改为 `modemmanager/unisoc-sipc`。
  - 设置为 `iptype=ipv4v6`、`metric=10`、`signalrate=30`、
    `disable_modem=0`、`init_epsbearer=keep`、`sourcefilter=0`。
  - 空 APN 使用 `apn_auto=1`。已有显式 APN 或已有
    `apn_auto=0` 时保留用户选择，不写入 APN、用户名或密码。
  - `lan.ip6assign` 改为 64。
  - 只删除标准静态 `wan6`，遇到自定义项时阻断。
- `etc/config/dhcp`
  - `lan.ra=server`、`dhcpv6=server`、`ndp=disabled`。
  - `ra_flags` 只保留 `other-config`。
  - 保留现有 DHCPv4 地址池、租期与 `dhcp.wan`。
- `etc/config/firewall`
  - WAN zone 确保包含 `wan` 和 `wan_6`。
  - 保留其他自定义网络成员。
- Upstream 运行资产
  - `e5-apn-auto` 与 `e5-network-recovery` 的 helper/init 文件。
  - `unisoc-modem/{apn,apn-worker,apn.uc}` 共享 APN 后端。
  - `unisoc-modem/{roaming,radio-allowed}`，供恢复服务读取漫游策略与
    SIM 射频状态。
  - `S96`/`K10` 服务链接只在目标不存在时创建。

安全门：

- 离线根必须带 `etc/e5/device-profile` 且内容为 `nx302j`。
- ModemManager、`mmcli`、netifd 协议脚本、DBus、Unisoc 插件和 udev 规则
  必须齐全。
- 协议脚本必须包含 `unisoc-apn-selection`、`unisoc-pdp-connect-retry` 和
  `init_epsbearer=keep` 相关上游钩子。
- 旧 `mu300-atd/mu300cell/mu300-network-recovery/mu300-ndp/mu300-post/
  mu300-sipa` 启动链接或 `mu300-at*` 等运行时标记存在时拒绝应用。
- 所有目标父路径不得经过符号链接。已有异源服务链接、重复 UCI section、
  自定义 `wan6` 或外来 WAN 协议都会阻断。
- `plan` 不写文件。`apply` 在任何阻断下保持零写入。

## 使用

候选只接收离线根：

```sh
python3 -B -X utf8 e5-linux/devices/nx302j/ipv6-align/nx-ipv6-align.py \
  plan --root /path/to/offline-root --json

python3 -B -X utf8 e5-linux/devices/nx302j/ipv6-align/nx-ipv6-align.py \
  apply --root /path/to/offline-root \
  --transaction nx302j-ipv6-20261218 --json
```

事务备份和 SHA256 清单写入目标根的
`etc/nx-ipv6-align/transactions/<id>/`。回滚前先验证当前文件仍等于候选写入的
摘要；用户或其他流程已改动任一体检文件时，整次回滚拒绝执行。

```sh
python3 -B -X utf8 e5-linux/devices/nx302j/ipv6-align/nx-ipv6-align.py \
  rollback --root /path/to/offline-root \
  --transaction nx302j-ipv6-20261218 --json
```

当前实机缺少 ModemManager/Unisoc 全部文件，且旧网络服务仍在启动，故本候选
对当前根会返回 blocked。这里没有把缺包状态伪装成可部署状态。

## 离线测试

```powershell
python -B -X utf8 -m unittest -v `
  "e5-linux\devices\nx302j\ipv6-align\test_nx_ipv6_align.py"
```

测试覆盖计划只读、畅行 60 配置映射、显式 APN/密码保留与脱敏、UCI
section 冲突、CRLF、服务链接冲突、缺 MM 资产、旧 AT 所有权阻断、
apply 幂等、摘要清单、故障前零写入、修改后拒绝回滚和完整恢复。

## 部署与验收

1. 在现有构建流程中生成带 E5 网络启动补丁的 ModemManager/Unisoc、DBus、
   odhcp6c/odhcpd 与匹配内核模块。先运行上游 `mm-lts.py` 预检。
2. 制作独立离线根，退出旧 `mu300-atd`、`mu300-ndp` 类进程的出根状态，
   再运行本候选 `plan`。所有 blocker 清零后才允许 `apply`。
3. 只有具备备用管理通道和回退启动镜像时，才把已应用候选的根放进未来试验
   启动候选。当前会话不执行部署或重启。
4. 启动后只读验收：
   - `uci show network.wan` 为 `modemmanager/unisoc-sipc`，IPv4+IPv6 请求
     与 APN 策略符合预检结果。
   - `ubus call network.interface.wan status` 有 IPv4；动态 `wan_6`
     获得全局地址/前缀，LAN 获得 `ip6assign=64` 的运营商前缀。
   - `ip -6 route` 存在经 `sipa_eth0` 的真实 RA 默认路由；LAN 客户端前缀
     经 `br-lan`，不再依赖 `ndp-learn` relay。
   - `/tmp/resolv.conf.d/resolv.conf.auto` 出现实际下发的 IPv6 DNS；
     LAN 客户端同时取得 IPv6 地址、路由器与 DNS，并完成双栈 HTTPS。
   - `mu300dash apn_get` 显示 `source=auto` 或显式 profile；
     有可用 ICCID 时 `identity_ready=true`。不以猜测 APN 替代身份读取。
   - 日志只应有 `e5-network-recovery` 的事件驱动恢复，不应出现周期 AT
     轮询、射频重置或重复 setup 风暴。
5. 断网恢复分项验收时每次只改变一个变量。记录 WAN setup 代次、恢复耗时、
   手工 `ifdown` 是否保持关闭、APN profile 与数据卡均未改变。真实移动、
   跨小区和跨 RAT 需要外场记录，室内单元测试不能替代。

离线回滚完成后，使用上一已验证启动候选恢复设备。在线根 `/` 会被脚本拒绝，
避免一个通用回滚入口在设备运行期误改持久分区。
