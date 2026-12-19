# NX302J e5status 兼容增量

本目录只生成 `e5status` 的只读兼容层，保留现有 `mu300status`、
`mu300dash`、`mu300rates`、LuCI、信息屏和用户配置。

公开 schema 基准为 `e5-linux`
`e12e6b0e0547cc3f54ddcdc0989f7214f15a9501` 的畅行 60 公共源码。

- `openwrt/luci-app-t551m/root/usr/share/rpcd/ucode/e5status.uc`
- `openwrt/luci-app-t551m/root/usr/share/ucode/e5/dash.uc`
- `openwrt/luci-app-t551m/root/usr/share/rpcd/acl.d/luci-app-mu300.json`

NX302J 数据源对照工作区内的 `mu300-linux` 源码工作树。

- `openwrt/luci-app-mu300/root/usr/share/rpcd/ucode/mu300status.uc`
- `openwrt/luci-app-mu300/root/usr/share/ucode/mu300/dash.uc`
- `openwrt/luci-app-mu300/root/usr/share/rpcd/acl.d/luci-app-mu300.json`

生成的插件与现有 `mu300status.uc` 导入同一个 `mu300.dash` 模块，不修改
`mu300status.uc`、`mu300.dash` 或 `mu300rates.uc`，也不增加 AT 所有者、
轮询服务或配置写入。

## 生成内容

| 目标文件 | 处理 |
|---|---|
| `usr/share/rpcd/ucode/e5status.uc` | 新增 0644 的 ucode 只读 RPC |
| `usr/share/rpcd/acl.d/luci-app-mu300.json` | 仅在 `read.ubus` 增加 `e5status` 五项方法 |

ACL 只增加 `status`、`cells`、`rates`、`sysinfo`、`sms_head` 的读取权限。
生成器不会增加 `e5status` 写权限，也不会改写现有
`mu300status`、`mu300dash`、`mu300rates` 或用户配置。NX302J 公共
`devices/nx302j/stage.py` 在 M8 公共 stage 和 NX 身份初始化后调用此生成器。
M8 已放入的 e5status 文件只允许在字节摘要与畅行 60 上游发行源一致时替换。
基准摘要为 `bfa317b57e39947335c5d7d6c137ed482cb41570f530cd7359f0cf51d81dea9b`。

## Schema 适配

| e5status 方法 | 上游 schema | NX302J 数据源 |
|---|---|---|
| `status` | `{slot}`，返回 `info/cell/sig/cell_age/sig_age/refreshing` | 解析默认卡槽并校验后调用现有 `mu300.dash.status` |
| `cells` | `{slot}`，同上且 `info:null` | 校验并转发现有 `mu300.dash.status(slot,true)` |
| `sysinfo` | `{slot}`，返回完整系统快照 | 调用现有 `mu300.dash.info`，无效卡槽按上游拒绝 |
| `rates` | `{card,ts,device,ifindex,net:{rx,tx}}` | 复用上游八个 CID 合计逻辑，读取 `sipa_eth0..7` 或 `sipa_eth8..15` |
| `sms_head` | 只返回源标识和 `signature` | 优先读新共享 inbox 元数据，否则组合现有各卡短信池元数据 |

空 slot 按 NX 数据源顺序解析。`/run/mu300/sim-active-unknown` 存在时
明确返回无效卡槽，不拿已保存配置冒充实测槽位。其余依次取
`/run/mu300-data-sim-actual`、`/sys/module/sipc_wwan/parameters/card`、
UCI `unisoc_modem.main.data_sim`，缺省为 `0`。显式传入的 slot 只接受
字符串 `0` 或 `1`，单插槽配置对 slot 1 的拒绝仍由现有 `mu300.dash`
执行。

`mu300rates` 只返回当前 WAN 设备的扁平
`available/device/ifindex/boot_id/ts/rx/tx`。`e5status.rates` 沿用上游
公开合同的 `card/net` 结构和每卡八个 CID 合计，两者不互相替代。

`sms_head` 从不读取短信正文。新 `/etc/e5-sms/inbox.json` 存在时，签名与
上游相同。没有共享 inbox 时，兼容层使用现有
`dash.sms_head(slot)` 返回的真实池路径、数量、下一 ID 和目录时间组成签名，
源标识写为 `mu300-sms`。元数据缺失、类型不符、负值或现有后端返回错误时，
`sms_head` 返回错误，不生成占位签名。

外部 `sms_command` 适配器由现有 `dash.sms_head` 报告 `{adapter:true}`。
该格式由外部适配器拥有，本兼容层返回错误，不推断另一套短信池格式。

## 使用

在 `e5-linux` 根目录对离线 NX302J OpenWrt 根执行以下命令。

```sh
python3 devices/nx302j/panel-status/generate.py --root ROOT
python3 devices/nx302j/panel-status/generate.py --check ROOT
```

`--check` 不写文件。目标根必须包含
`etc/e5/device-profile` 且内容为 `nx302j`。目标已有本生成器标记的
`e5status.uc` 可以幂等更新。无标记文件仅在匹配上述精确上游摘要时接受，
其他文件、ACL 缺失、结构不符、额外方法或 `e5status` 写权限都会在写入前拒绝。

## 当前设备证据与边界

2026-12-18 通过项目 USB NCM SSH 在 OpenWrt `25.12.5`、Linux
`6.18.54-nx302j-lts3` 实测部署。设备原有 `mu300.dash`、`mu300status`
保持不变。部署前 `e5status` 不存在，运行时 ACL 也没有该对象。

当前 `/usr/share/rpcd/ucode/e5status.uc` SHA256 为
`00c5ad9c327b5e952426999575fdfe6df59ce929e94a1f3df01ce704e8976974`。
运行时 `luci-app-mu300.json` SHA256 为
`2d251301b076d29dc208d97b37468e7b58c5c77ea3fd28cad64c265d23debe84`，
相对原文件只增加 `read.ubus.e5status` 的五个上游只读方法。`write` ACL 与
其他读权限均逐项比较后保持原值。

设备注册了 `status`、`cells`、`rates`、`sysinfo`、`sms_head`。五个方法的
本机只读调用均返回合法 JSON，未返回 `error` 字段。RPC 服务重启后，boot ID
未变化，SSH、5 GHz hostapd 和 `sipa_eth0` 蜂窝 WAN 保持在线。外部 UFI Panel
或指定远程 App 的登录态授权和页面行为仍需单独验证。部署前 ACL 备份、
候选文件和原子部署脚本保存在 `backup/nx302j-e5status-20261218/`。

## 离线验证

在 `e5-linux` 根目录执行以下命令。

```sh
python -B -X utf8 -m unittest discover \
  -s devices/nx302j/panel-status -p 'test_*.py' -v
```

测试覆盖只读 `--check`、幂等生成、ACL 最小权限、旧 RPC 文件不变、异常输入
拒绝、Node 模拟的 ucode 兼容子集、默认卡槽回退、八 CID 合计、共享与旧短信
池签名、未知活动槽拒绝，以及元数据和计数读取失败时不编造数据。

## 剩余风险

- 插件方法合约由 Node 模拟并由目标固件的 ucode 编译器验证。目标 root 的
  只读 RPC 已通过实机调用，外部管理客户端的 ACL 会话仍未验收。
- `status/cells` 保留 `mu300.dash` 的既有采集行为，真实调用可能触发原有
  后台小区缓存刷新。本增量没有增加轮询、AT 所有者或新服务。
- 旧短信池用元数据组合签名。它能反映现有池变化，数值格式与上游单文件
  inbox 签名不同，调用者只需按上游约定比较字符串是否变化。
- 使用外部短信适配器时，`sms_head` 返回不可用错误。上游式新短信监听器
  在该配置下不会根据签名变化提示新短信。
- ACL 是当前包文件的受控文本增量。完整 OpenWrt 构建由 NX 板级 stage 调用
  本生成器。实机部署前对目标摘要做保护，ACL 与插件使用临时文件后原子替换。
