# NX302J 6.18 WLAN 发送队列超时与 30 秒重建：离线修复包

本目录是离线实现与验证分片。当前结论等级是“源码与离线行为已验证，实机未验证”：
没有连接设备，没有重启、刷写、部署或加载/卸载模块，也没有执行网络请求。

交付包含两条可独立采用的修复线：

| 修复线 | 对象 | 作用 |
|---|---|---|
| 源码补丁 | `sprd_wlan_combo` 的 `cfg80211.c`、`tx.c`、`sdio.c` | 处理 AP 发送队列唤醒、TX 完成轮询调度、AP ARP/DNS 命令队列压力、SDIO 完成列表分配失败回收 |
| 运行时守卫 | NX302J OpenWrt 离线根中的 `10-wifi-detect` | 移除已定位的 PHY-add 重入触发源，同时保留用户自定义无线配置和其他设备的原行为 |

两条线都只接受调用者明确给出的离线目录，使用精确摘要或精确源码锚点，带备份和事务
回滚。运行时代码不调用任何模块卸载、设备重启、远程登录、网络或包管理命令。

## 1. 实机与历史证据

### 1.1 6.18 的 TX watchdog

| 证据 | 观测 |
|---|---|
| [`artifacts/logs/c13v3-liveprobe-1217/diag145.txt`](../../../../artifacts/logs/c13v3-liveprobe-1217/diag145.txt) 第 164 行 | `[77.721989] misc wlan wlan0: NETDEV WATCHDOG: CPU: 0: transmit queue 0 timed out 2324 ms` |
| 同文件第 179 行 | `[149.324432] misc wlan wlan0: NETDEV WATCHDOG: CPU: 1: transmit queue 0 timed out 2004 ms` |
| `c13v3-session5-1217/session-observed-194.txt` | 一次超时记录为 CPU 1、2700 ms |
| `c13v3-session6-1217/live-final.txt` | 一次超时记录为 CPU 0、2824 ms |
| `docs/90-history/30-hardware/NX302J-6.18-candidate10实机与后续适配-20261217.md` 第 281 行 | 独立 AP 运行期间仍在 75.108 秒出现一次发送队列超时；参考源码中 `iface_open` 推迟打开 AP 队列，`sprd_cfg80211_start_ap()` 成功后只调用 `netif_carrier_on()`，队列要等看门狗超时回调才恢复 |

这些记录直接证明 6.18 上存在 `wlan0` 发送队列停止推进。它们不能单独区分一次直接
原因，也不能证明每一次超时都由同一个分支触发。

### 1.2 30 秒 `Tearing down phy0`

| 证据 | 观测 |
|---|---|
| `c13v3-touchboot2-1217/ap-monitor.txt` 第 1 至 12 行 | `19:59:52`、`20:00:22`、`20:00:52` 三次 teardown，间隔 30 秒；随后 `Remove interface 'phy0'` 与 `AP-DISABLED` |
| `docs/90-history/30-hardware/NX302J-6.18-candidate10实机与后续适配-20261217.md` 第 256、260 行 | 另一轮在 `20:39:53`、`20:40:23`、`20:40:53` 三次 teardown；上游 121 B 的 `10-wifi-detect` 在 PHY `add` 时运行 `/sbin/wifi config` 与 `ubus call network.wireless retry` |
| 同文件第 281 行 | 改用独立 AP 并避开 netifd 热插拔后，74 至 460 秒未见 netifd 拆除，stale carrier 引起的 TX watchdog 仍可发生 |

30 秒重建与 TX watchdog 是两个可分别出现的现象。前者已有 netifd/wifi-scripts
重配时序证据。后者在独立 AP 下仍出现，说明只压住热插拔循环不会自动修复驱动发送
队列。两者也可能互相放大：每次拆除都会销毁并重建接口，驱动内部失败路径仍未经验证。

### 1.3 NX302J 7.2.8 已验证历史

[`history/20261122.md`](../history/20261122.md) 与现有离线脚本给出三条可复用结论。

| 历史实现 | 已验证内容 |
|---|---|
| [`wifi-tx.py`](../wifi-tx.py) | 7.2.8 上删除仅把 AP 组播送入 `CMD_TX_DATA` 的三个 helper 和 IPv6 调用分支；普通 AP 组播增加 74 帧，`CMD_TX_DATA` 增量为 0 |
| [`wifi-completion.py`](../wifi-completion.py) | 7.2.8 上 `sc2355_add_topop_list()` 分配 work 失败时改为 `sc2355_handle_pop_list(&pop_work); return 0;`；20 次故障注入全部回收，期间增加 49 帧、无 `FW_ERROR` |
| [`wifi-ap-queue.py`](../wifi-ap-queue.py) | 参考树和提取分支 C 测试验证 `START_AP` 成功后仅对 AP 唤醒队列；尚未部署到运行模块 |

同仓库纪律记录确认该设备卸载无线相关模块可能触发定时器 use-after-free，只能换文件后
随下次启动验证。本交付没有包含任何在线卸载步骤。

## 2. 上游 `changxing60` 无线实现对照

| 上游路径 | 实现方式 | 对 NX302J 的含义 |
|---|---|---|
| `e5-linux/devices/changxing60/stage.py` → `m8/stage.py` → `devices/wifi-common.py` | 共享平台 stage 安装无线 overlay | 配置与驱动修复分层，板级文件只保留本板差异 |
| `e5-linux/openwrt/overlay/etc/uci-defaults/91-e5-wireless` | 标准 UCI 建立 5 GHz AP，默认信道 149、VHT80、WPA2 | NX302J 当前独立 hostapd 所有者与之不同，直接叠加会引入第二所有者 |
| `overlay/usr/libexec/e5-first-wireless` 与 `hotplug.d/ieee80211/20-e5-first-wireless` | PHY 出现后补跑首启配置并 `wifi reload` | 属于受控首启配置流程，不能原样套到独立 AP |
| `overlay/etc/hotplug.d/ieee80211/90-sc2355-recovery` | 监听恢复标志，60 秒限频，用接口 `down/up` 恢复，不卸载模块 | 上游已经采用接口级恢复；NX302J 的 30 秒循环来自上游通用 `10-wifi-detect` 重配，需要单独守卫 |
| `e5-linux/devices/t551m/wifi.py` | 累积 TX 完成循环插入 `cond_resched()`；AP ARP/DNS 保留数据队列；`iface_prepare_xmit()` 使用 `skb_cow_head()` | 调度与命令队列压力修复具有上游依据；本包采纳前两项，headroom 修复未见 NX302J 6.18 对应故障证据，未加入 |
| `devices/common/wifi-tx.py`、`wifi-completion.py`、`wifi-ba.py` 及其测试 | 组播数据队列、SDIO 完成回收、V4 BA 恢复与 120 ms 准入错峰 | NX302J 的模块树路径、日志文本、helper 形状与共享 in-tree 版本不完全相同；历史记录明确说明 BA 补丁因缺函数和签名不兼容未移植 |

本包没有引入 UCI 无线所有者，也不复制 `changxing60` 的板级校准、固件或网络参数。

## 3. 根因假设与边界

### 3.1 TX watchdog 的工作假设

现有证据支持多因素假设。

1. AP 接口打开时队列被刻意停止，以等待固件接受 `START_AP`。成功路径只开 carrier，
   没有唤醒队列。看门狗超时会重新调度队列，因此偶发超时可能发生在首个 AP 建链窗口，
   也可能在后续停止队列事件中重复出现。
2. 发送完成线程会连续轮询并处理累积完成项。在 `PREEMPT_NONE` 下，
   `wait_for_completion()` 遇到待处理 wakeup 时可以持续返回，RX 和中断工作可能被饿死。
3. AP ARP、AP DNS 及普通 AP 组播进入 `CMD_TX_DATA` 后缺少数据队列的业务背压。
   短突发可能挤占固件控制响应，进一步触发接口重置或完成停滞。
4. `sprd_alloc_work()` 使用失败时，SDIO 总线已经交出的完成列表若返回错误就会失去
   唯一回收机会。反复失败会使缓冲区池收缩，最终表现成发送队列不再完成。

五处源码修改分别切断这些失败链。任何一处是否单独足以消除目标机型上的 watchdog，
当前没有实机 A/B 证据。

### 3.2 30 秒循环的工作假设

已固定的上游热插拔脚本每次收到 PHY `add` 都调用 `wifi config` 与
`ubus call network.wireless retry`。对于只有禁用 `radio0` 的模板或独立 AP 哨兵，
本次 PHY 事件仍可能触发 netifd 取得无线电所有权、重新生成配置、移除并重建接口。
下一次 PHY `add` 再进入同一路径，形成约 30 秒的循环。

运行时守卫只在以下状态跳过这两条命令。

| 条件 | 值 |
|---|---|
| `etc/e5/device-profile` | 精确为 `nx302j\n` |
| `etc/config/wireless` | 精确 128 B、SHA256 `4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508` 的 disabled-only 模板；或精确 33 B、SHA256 `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb` 的独立 AP 哨兵 |
| 运行时状态工具 | `cat` 成功、`wc -c` 成功、`sha256sum` 成功且文件类型为普通可读文件 |

其他 profile、未知无线配置、摘要工具失败、文件不存在或 `ACTION` 不为 `add` 时继续
执行原有命令。守卫从不打开写句柄修改 `etc/config/wireless`，也不读取其中的密钥。
它保留任意用户配置，并让这些配置继续走原有配置应用路径。

若设备端 netifd 已保存 pending radio 状态，该离线文件替换不会清理内存状态。真实部署
后是否需要一次受控启动属于未验证项和单独授权步骤。

## 4. 交付文件

| 文件 | 说明 |
|---|---|
| `nx_offline.py` | 仅做文件读写的共享底层；拒绝链接、路径逃逸、超大文件和根目录；提供原子替换 |
| `wifi_timeout_patch.py` | 精确锚点源码补丁，支持 `check`、`apply`、`rollback` |
| `runtime_guard.py` | 离线根 `10-wifi-detect` 事务替换，支持 `check`、`apply`、`rollback` |
| `test_wifi_timeout_patch.py` | 源码补丁、事务恢复、漂移拒绝与提取分支 C 行为测试 |
| `test_runtime_guard.py` | 摘要固定、配置保留、回滚、POSIX shell 策略与静态禁项测试 |

## 5. 源码补丁内容

`wifi_timeout_patch.py` 支持两种源码布局：

```text
<root>/common/cfg80211.c
<root>/sc2355/tx.c
<root>/sc2355/sdio.c
```

也支持 in-tree 布局：

```text
<root>/drivers/unisoc_platform/sprd_wlan_combo/common/cfg80211.c
<root>/drivers/unisoc_platform/sprd_wlan_combo/sc2355/tx.c
<root>/drivers/unisoc_platform/sprd_wlan_combo/sc2355/sdio.c
```

五处变换均要求旧片段在目标文件中恰好出现一次。若文件已有其他改动导致锚点为零次、
多次或部分匹配，`check` 返回非零，`apply` 在写入任何源码前拒绝。

| 补丁名 | 精确位置 | 结果 |
|---|---|---|
| `ap-queue-after-start` | `sprd_cfg80211_start_ap()` 的 `sprd_start_ap()` 返回处理 | 失败只记错；成功先 `netif_carrier_on(ndev)`，再仅在 `NL80211_IFTYPE_AP` 时 `netif_wake_queue(ndev)` |
| `tx-completion-cond-resched` | `tx_work_queue(tx_mgmt);` 后的累积完成循环 | 每次迭代结束前调用一次 `cond_resched()`，让 RX 与中断路径获得调度机会 |
| `ap-arp-data-queue` | `tx_filter_ip_pkt()` 的 ARP 分支 | `SPRD_MODE_AP` 与 `SPRD_MODE_P2P_GO` 返回 1，继续走受流控的数据队列 |
| `ap-dns-data-queue` | `is_data2cmd` 命令路径分类 | 普通 AP/P2P GO DNS 返回 1；显式排除 IPv4/IPv6 DHCP、VoWiFi 与 RTSP，保留专用命令处理 |
| `sdio-oom-completion-reclaim` | `sc2355_add_topop_list()` 的 `!misc_work` 分支 | 调用 `sc2355_handle_pop_list(&pop_work)` 后返回 0，不再丢弃已完成列表 |

本包明确排除的改动：

- 7.2.8 验证过的删除 AP 组播 helper。现有 `wifi-tx.py` 已承担这项工作，其 6.18
  实际源码形状尚未在本地取得。直接叠加会产生重复变换和不同锚点，故本包拒绝猜测。
- 上游 V4 BA 恢复。NX302J 历史树缺少所需函数且签名不兼容。
- 上游 RX 协议字节序、WMC 元数据、扫描定时器、固件复位事件等修复。它们与本次 TX
  watchdog 无直接证据关联，跨版本风险更高。
- `iface_prepare_xmit()` 的 headroom 重写。上游存在该修复，但 NX302J 6.18 没有对应的
  克隆 skb 或可写 headroom 故障证据。
- 固件、校准、板级参数、UCI 默认无线配置和任何设备写入。

## 6. 运行时守卫离线用法

`runtime_guard.py` 的目标是一个明确的离线根目录，例如从授权备份解包到测试机的目录。
它不是远程执行器。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/runtime_guard.py check  D:\nx302j-root
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/runtime_guard.py apply  D:\nx302j-root
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/runtime_guard.py rollback D:\nx302j-root
```

`apply` 要求：

- 根目录真实存在且不是链接或文件系统根；
- `etc/e5/device-profile` 精确为 `nx302j\n`；
- `etc/hotplug.d/ieee80211/10-wifi-detect` 精确为已固定的 121 B 上游脚本；
- `etc/nx302j-wifi-timeout/` 不存在。

成功后只改受管热插拔脚本，并在离线根的 `etc/nx302j-wifi-timeout/` 保存原始备份与
`manifest.json`。`etc/config/wireless`、`etc/board.json`、设备 profile 和无线密钥文件
均不写入。

`rollback` 先核对当前热插拔脚本仍等于本工具安装的守卫。用户后来修改过守卫脚本时
会拒绝覆盖并保留现场；用户后来修改过 `etc/config/wireless` 时仍能回滚守卫，且不会
回退无线配置。摘要工具在运行时失败时按失败关闭处理，转去执行上游重试。

本工具只准备离线文件，不负责把文件放回手机。真实部署、清理 netifd pending 状态、
选择重启窗口和实机验收需要另外的明确授权流程。

## 7. 源码补丁离线用法

`--state` 必须是源码树外、尚不存在的新目录。工具把原件和 manifest 放在该目录，避免
备份混入驱动构建。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/wifi_timeout_patch.py check  D:\sprd_wlan_combo-clean
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/wifi_timeout_patch.py apply  D:\sprd_wlan_combo-clean --state D:\states\nx302j-wifi-timeout-01
python -B -X utf8 e5-linux/devices/nx302j/wifi-timeout/wifi_timeout_patch.py rollback D:\sprd_wlan_combo-clean --state D:\states\nx302j-wifi-timeout-01
```

行为约定：

- `check` 不写文件。状态为 `patchable` 或 `patched` 时退出 0，未知或部分匹配退出 1。
- `apply` 先在内存中验证全部文件和全部锚点，再写备份、manifest 和原子替换。
- 任一文件替换失败时，已替换文件恢复为内存中的原字节，并删除本次新建状态目录。
- 有 manifest 时重复 `apply` 只核对已补丁摘要并返回 `already-applied`。
- 若源码在没有 manifest 的情况下已经全部带精确补丁片段，返回
  `already-applied-without-manifest`，不写入文件；此时没有备份可回滚。
- `rollback` 先校验每个备份摘要和当前文件摘要。当前文件必须等于原始或本工具的补丁
  结果；任何 apply 后人工编辑都会让整次回滚在写入前拒绝，保留用户修改和状态目录。
- 状态位于源码树内、已存在、是链接或含未知 manifest 时拒绝。

这里不做内核编译、模块打包或部署。应用补丁后应先在独立 Linux 构建树中执行目标内核
的真实编译、静态检查和授权后的重启验证。

## 8. 离线测试

在仓库根目录运行：

```powershell
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/wifi-timeout -p 'test_*.py' -v
```

本机执行结果为 22 项通过、0 失败、0 跳过。验证覆盖：

- 两种源码布局、五个精确锚点、幂等检查、未知或重复锚点整批拒绝；
- manifest、逐文件备份摘要、完整应用与回滚；
- 第二次原子替换故障注入后的第一文件自动恢复和状态清理；
- apply 后源码漂移时拒绝回滚并保留用户编辑；
- 目标目录复用、源码树内状态、符号链接与路径逃逸拒绝；
- 从补丁后源码提取 AP 成功、AP 失败、非 AP、失败且非 AP 四分支，使用宿主机 C
  编译器执行断言；
- 从补丁后源码提取 `sc2355_add_topop_list()`，分别执行 work 分配失败与成功路径，
  验证失败路径回收一次且返回 0；
- ARP/DNS 返回位置、DNS 保留 DHCP/VoWiFi/RTSP 排除条件、`cond_resched()` 位于
  累积完成循环尾部和单次计数；
- 运行时固定 128 B、33 B 与 121 B 摘要，apply 只修改受管热插拔脚本；
- 自定义无线配置存在时回滚仍恢复上游，守卫脚本漂移时拒绝覆盖；
- 用真实 POSIX shell 和伪装 `wifi`、`ubus`、`logger` 验证 disabled 模板与独立 AP
  哨兵跳过重试，未知配置和其他 profile 继续原命令，非 `add` 事件无动作；
- 生产 Python 文件不导入进程、套接字、HTTP 或远程控制模块，也不含模块卸载、
  重启、远程登录或下载命令字样；生成的 shell 守卫同样不含这些命令。

C 行为测试依赖宿主机 `gcc`、`cc` 或 `clang`。POSIX shell 策略测试依赖可用的
`sh`/`bash`；缺失时对应测试明确标记为跳过，不把未执行写成通过。本机两套工具均可用，
因此本次没有跳过。

## 9. 尚未验证

以下项目没有在本任务中完成，不能由 22 项离线测试推出。

1. 本地工作区没有完整的 NX302J 6.18 `sprd_wlan_combo` 源码树。精确锚点来自现有
   NX302J 适配脚本和上游同形源码，仍需在真实 6.18 模块源上先运行 `check`；若摘要
   或空格、日志函数不同，工具会拒绝，不会自动套用。
2. 未编译这五处修改，未运行 `sparse`、编译告警清零、KASAN、lockdep 或并发压力测试。
   锁上下文、函数返回语义与 SDIO 完成生命周期仍是编译前假设。
3. 未生成或部署新 `sprd_wlan_combo.ko`，未替换运行模块，未做 A/B 启动。五处改动对
   `NETDEV WATCHDOG` 计数、队列恢复时延、吞吐和功耗的真实影响未知。
4. 未证明 AP 组播、ARP、DNS 的数据队列改动对固件背压一定充分；也没有现场确认
   6.18 每次 watchdog 都经过这些分支。
5. 未把运行时守卫安装到设备，未验证重启后 30 秒 teardown 是否消失、独立 hostapd
   是否能长期保持、外部客户端关联与 DHCP/转发是否稳定。
6. 运行时守卫对自定义 UCI 配置继续执行上游重试，因此只保证不破坏该路径并提供
   回滚；自定义配置如果本来就触发周期性重配，本工具不宣称已修复。
7. 未清理真实设备可能残留的 netifd pending radio 状态，也未验证接口重建与其他
   30 秒周期来源的关系。
8. 未验证客户端 DNS、NAT、公网、IPv6、低功耗睡眠/唤醒后的无线恢复。
9. 未移植上游 BA、RX、scan、firmware reset 等其他无线改进，也未评价它们与本补丁
   的联合效果。

本包不记录、复现或输出任何设备密码、私钥、Wi-Fi 密钥或凭据。
