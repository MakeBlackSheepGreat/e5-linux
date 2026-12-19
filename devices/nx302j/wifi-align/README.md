# NX302J Wi-Fi / 热点 OpenWrt 配置对齐分片

本目录提供 NX302J 的离线所有者对齐检查和配置分片 staging。它面向显式的
NX302J 离线根，不访问手机、ADB、SSH、ubus、UCI、网络或内核模块工具，也不调用
任何 `stage.py`。

当前状态是离线实现与自动测试，`hardware_verified=false`，没有访问设备，没有
执行真实写入、部署或刷写。

## 1. 上游所有者对照

### changxing60 的 OpenWrt 路径

仓库中的 OpenWrt 功能以标准 UCI 无线配置为基准。

| 上游路径 | 实际所有者或行为 |
|---|---|
| `e5-linux/openwrt/overlay/etc/uci-defaults/90-e5` | 首次启动写入 `/etc/config/network`，建立含 USB 与热点的 `br-lan` |
| `e5-linux/openwrt/overlay/etc/uci-defaults/91-e5-wireless` | 用 `uci batch` 写 `/etc/config/wireless` 的 `radio0` 与 `wifi-iface` AP，提交 `wireless` |
| `e5-linux/openwrt/overlay/usr/libexec/e5-first-wireless` | PHY 出现后补跑首启脚本，并执行 `wifi reload` |
| `e5-linux/devices/wifi-common.py` | 离线准备时安装 `20-e5-first-wireless`、`e5-first-wireless` 及其 init 链接 |
| `e5-linux/openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/hotspot.uc` | 从 UCI `wireless` 读取 AP，修改 `disabled` 或 `wireless` 后调用 `wifi reload` |

在这条路径中，`netifd` 配合 `wifi-scripts` 从 UCI 生成配置并管理 hostapd。
NX302J 如果启用这套 UCI AP，会新增第二个 hostapd 所有者。实机根因记录表明，
`/etc/board.json` 的 `wlan` 段、`/sbin/wifi config` 与
`ubus call network.wireless retry` 可将 `phy0` 拉入 netifd 所有权，并形成约
30 秒一次的 teardown 循环。证据见
[根因记录](../../../../docs/90-history/30-hardware/根因-netifd每30秒拆phy0-AP反复死-20261123.md)。

### changxing60 的 Debian rootfs 路径

`e5-linux/rootfs/overlay/usr/lib/ufi-tools/ufitools/control.py` 将 UFI-TOOLS 热点
映射到 NetworkManager 的 `Hotspot` 连接，使用 `nmcli connection down/up/modify`
读写配置。`e5-linux/rootfs/overlay/var/lib/ufi-tools/config.json` 固定
`hotspot_connection` 为 `Hotspot`。NX302J 的 OpenWrt 系统没有把 `wlan0` 交给
NetworkManager，`Hotspot.nmconnection` 出现时会与当前独立所有者冲突。

### NX302J 选择的唯一所有者

NX302J 保留本机验证过的独立 hostapd 所有者。

| 角色 | 设备路径 |
|---|---|
| 无线对象 | `hostapd.wlan0` |
| 所有者模块 | `/opt/nx-e5/nx-hotspot.uc` |
| 服务 | `/etc/init.d/nx302j-wlan0` |
| 监督器 | `/usr/sbin/nx302j-ap` |
| 运行配置 | `/run/mu300-hostapd.conf` |
| 持久配置 | `/etc/mu300/hotspot.conf` |
| 桥接成员 | `/sys/class/net/br-lan/brif/wlan0` |

固定基线如下。

| 对象 | SHA256 或约束 |
|---|---|
| `/etc/config/wireless` | 仅 33 字节哨兵 `# NX302J standalone AP owns phy0`，SHA256 `6b856bc0433c6dc1bb3c540dea969cdfbad53e6a68942e679254bf1fcbb305cb` |
| `/etc/hotplug.d/ieee80211/10-wifi-detect` | 独立所有者守卫，SHA256 `d1d67fa040d3fc1d50d00bf4d85edc590ecb1548d72fadf57612136bfcbd9ef7` |
| `/etc/nx-ap-session3/wireless` | 仅禁用 `radio0` 的上游模板，SHA256 `4049f894bdd0ac05a997ded1233d63d5828040050b46f011fb1d581554d84508` |
| `/etc/nx-ap-session3/10-wifi-detect` | 原始重试钩子，SHA256 `0f8f0830ce3f7708505596b6b933e6ec6bc1156af26ae890ba4b69ae015abdfb` |
| `/opt/nx-e5/nx-hotspot.uc` | SHA256 `8aa1c490a348ea3857c1f888b64424d91f0e8747c393cd9ab07663ed468d3d80` |

`/etc/config/network` 必须已有 `br-lan`，供独立所有者将 `wlan0` 接入局域网。
`/etc/board.json` 的 `wlan` 段属于只读风险信号，会被记录为
`board_wlan_claim_present`，本工具不会改写 `board.json`。NetworkManager
`Hotspot` 连接、缺失或变化的哨兵、变化的上游钩子、不完整的 standalone 备份集、
未知所有者模块与首启危险状态都会阻止 staging。

## 2. UFI Panel 发现合同

UFI Panel 所需的运行路由由现有
[`hotspot-compat`](../hotspot-compat/README.md) 提供。本目录生成描述该合同的审计
分片，并把实际路由保持在这条链上。

```text
UFI Panel
  -> GET /api/ui/fields?cmd=queryWiFiModuleSwitch,queryAccessPointInfo
  -> /usr/lib/ufi-tools/ufitools/api/nx_hotspot.py
  -> /usr/libexec/unisoc-modem/hotspot-bridge.uc
  -> /usr/libexec/unisoc-modem/hotspot.uc
  -> /opt/nx-e5/nx-hotspot.uc
  -> hostapd.wlan0
```

UFI-TOOLS 查询返回顶层 `WiFiModuleSwitch` 与 `ResponseList`。动作入口为
`POST /api/ui/action`，覆盖 `switchWiFiModule`、`switchWiFiChip` 与
`setAccessPointInfo`。热点密码仅在运行时由所有者 `GET /wifi-key` 提供给已认证的
UFI 字段读取，再按 UFI 协议返回。密码不进入 `inspect` 报告、事务日志、manifest
或任何 staging 文件。

`hotspot-compat` 与另一套 `ufi-compat` 适配互斥。离线检查能分别识别两套完整
安装。两套同时存在时，报告 `adapter_detected=conflict`、记录
`ufi_overlay_conflict` 并阻止 staging。

## 3. 本分片产物

`wifi_align.py` 只允许写入显式离线根下的以下受管文件。

| 文件 | 作用 |
|---|---|
| `/etc/nx-wifi-align/ownership.json` | 记录唯一所有者、netifd/NetworkManager 禁入约束、上游差异与 UFI 所有者 |
| `/etc/nx-wifi-align/wireless.projection` | 非运行审计投影，内容形状参考上游 UCI，供人工核对字段和加密状态 |
| `/etc/nx-wifi-align/ufi-discovery.json` | 记录 UFI Panel 查询字段、动作、桥接路径、密码来源与单所有者约束 |
| `/etc/nx-wifi-align/manifest.json` | 记录三个分片的内容哈希、长度、模式及本工具创建的目录 |

事务进行中会临时存在 `/etc/nx-wifi-align/.state/`，成功后清理。

`wireless.projection` 文件头固定包含
`NON-LIVE PROJECTION. DO NOT INSTALL AT /etc/config/wireless.`。它不含 Wi-Fi
密钥，也不得复制到 `/etc/config/wireless`。设备运行配置继续由
`/opt/nx-e5/nx-hotspot.uc` 管理。

以下运行文件始终只读。

```text
/etc/config/wireless
/etc/config/network
/etc/hotplug.d/ieee80211/10-wifi-detect
/etc/board.json
/etc/mu300/hotspot.conf
/run/mu300-hostapd.conf
```

## 4. 迁移流程

### 4.1 只读能力检测

在明确授权的只读窗口，经 stdin 在设备上运行
[`probe-readonly.sh`](probe-readonly.sh)。脚本不写文件，不启停服务，不读写热点
配置内容，不打印 ubus 响应中的 SSID 或密钥字段。

```sh
ssh <nx302j-ssh-target> 'sh -s' < e5-linux/devices/nx302j/wifi-align/probe-readonly.sh
```

脚本固定输出 `hardware_verified=0`。离线根测试可用
`NX_WIFI_ALIGN_ROOT=<temp-root>` 调用同一脚本。

进入迁移前，以下条件应同时成立。

| 输出字段 | 期望 |
|---|---|
| `profile_ok` | `1` |
| `wireless_state` | `standalone-sentinel` |
| `hotplug_state` | `standalone-guard` |
| `standalone_state_complete` | `1` |
| `owner_module_ok`、`owner_service_ok`、`owner_supervisor_ok` | 均为 `1` |
| `br_lan_configured` | `1` |
| `firstboot_hazard`、`networkmanager_hotspot_conflict` | 均为 `0` |
| `network_wireless_owner_state` | `empty` |
| `file_owner_risk` | `0` |
| `dual_owner_risk` | `0` |
| `safe_standalone_files` | `1` |

`ubus` 不可达、`ubus list` 失败或 `network.wireless` 状态无法读取时，
`dual_owner_risk` 输出 `unknown`，不会把证据不足误报为 `0`。

### 4.2 离线预检与 staging

先准备与目标设备基线一致的 NX302J 离线根，再执行只读检查。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-align/wifi_align.py inspect --root <nx302j-offline-root>
```

期望 `status=ready`、`baseline_ok=true`、`safe_to_stage=true`。确认无误后生成
配置分片。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-align/wifi_align.py stage --root <nx302j-offline-root>
python -B -X utf8 e5-linux/devices/nx302j/wifi-align/wifi_align.py stage --check --root <nx302j-offline-root>
```

`stage --check` 在尚未 staging 时返回码为 `2` 与 `result=check-failed`。
staging 完成后返回码为 `0` 与 `result=check-passed`。重复 `stage` 返回
`already-staged`。所有者配置或 UFI 适配状态变化后，旧分片标记为 `stale`，再次
`stage` 只更新发生变化的受管文件。

工具拒绝宿主根、缺失根、根符号链接、中间路径符号链接、未知 profile、未知目标
文件、被手工改动的受管文件以及不安全的所有者基线。

### 4.3 授权后部署

真实部署属于后续独立授权窗口。写入前按
[写入与试启动检查](../../../../docs/30-hardware/写入与试启动检查.md)核对设备身份、
备份与回退条件。保留 Android B，禁止写入 NV、校准、证书分区和 `super`。

运行层只选择一套已审阅适配。当前主线使用 `hotspot-compat`，其固定文件安装由
现有离线安装器准备，真实设备的复制、备份与回读由授权部署流程完成。两套 UFI
适配不得同时部署。部署前备份将被替换的原文件并记录权限，禁止把真实口令、令牌
或私钥写入仓库、日志或提交说明。

本目录的 `wifi_align.py` 面向离线根，`/` 会按宿主根被拒绝。设备上的
`/etc/nx-wifi-align/` 审计分片可在授权部署时随候选内容放置，工具本身不连接设备。

部署和恢复过程中不得执行以下操作。

```text
wifi reload
wifi config
ubus call network.wireless retry
rmmod sprd_wlan_combo
rmmod wcn_bsp
```

只重载本次受影响的兼容服务，例如 `rpcd` 与 UFI-TOOLS 服务。禁止把重载
`hostapd`、`netifd` 或 `wpa_supplicant` 作为部署或回滚步骤。

### 4.4 部署后回读与功能验证

部署后重新运行 `probe-readonly.sh`，期望仍满足 4.1 的安全条件，并新增：

| 输出字段 | 期望 |
|---|---|
| `ufi_adapter_detected` | `hotspot-compat` |
| `ufi_discovery_prerequisites` | `1` |
| `port_2333_listening` | UFI-TOOLS 启动后为 `1` |
| `hostapd_object_present` | `1` |
| `hostapd_status` | 热点开启时为 `ENABLED` |
| `hostapd_instances` | `1` |
| `bridge_member` | `1` |

通过 UFI Panel 或已授权且保持认证的真实客户端验证以下读写路径，日志不得记录密码
明文、base64 密码或认证令牌。

1. `queryWiFiModuleSwitch,queryAccessPointInfo` 返回可发现的 `WiFiModuleSwitch=1` 和非空 `ResponseList`。
2. 用 `switchWiFiChip` 验证当前频段开启，用 `switchWiFiModule` 验证关闭与重新开启。
3. 用 `setAccessPointInfo` 分别执行仅改 SSID、仅改密码、联合修改。
4. 每次写入后通过脱敏的 `nxhotspot status`、UFI 字段和 `hostapd.wlan0 get_status` 回读。
5. 记录无认证请求被拒绝、非法字段或频段被拒绝、密码写入失败时旧 SSID 恢复。
6. 检查 `/etc/config/wireless` 保持原哨兵 SHA256，`network.wireless status` 保持 `{}`，`nmcli` 未参与，日志没有新增 `Tearing down phy0`。

### 4.5 至少六轮运行回归

离线测试只能证明脚本与事务逻辑。`e5-linux/AGENTS.md` 要求运行时代码至少完成
六轮有记录的回归，才可报告为 ready。每轮均应保留脱敏命令输出、时间和结果，并覆盖：

1. 真实 UFI Panel 字段发现与认证失败路径。
2. 启停、仅改 SSID、仅改密码、联合修改和恢复原设置。
3. 并发请求、所有者写入失败及回滚。
4. 升级兼容层并保留用户热点配置。
5. 回滚兼容层并保留写入后的用户热点配置。
6. 持续运行期间每 30 秒观察 `hostapd.wlan0`、桥成员、netifd 日志与 `wlan0` 状态，确认没有周期性 teardown。

完成六轮及外部客户端关联、DHCP/DNS/NAT 验证之前，硬件状态仍为未验证。

### 4.6 回滚与中断恢复

离线受管分片的回滚命令如下。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-align/wifi_align.py rollback --root <nx302j-offline-root>
```

`rollback` 先核对 manifest 中每个文件的内容、哈希和 POSIX 模式，拒绝删除被用户
改动过的文件，也拒绝处理未知文件。成功时只删除本工具创建的四个受管文件与它创建
的空目录，保留 staging 前已存在的目录。重复回滚返回 `already-clean`。

`stage` 与 `rollback` 使用临时文件、原子替换、内容、哈希与模式回读。任何写入或
回读异常都会触发事务恢复。进程被中断时 `.state/` 保留，`inspect` 显示
`transaction-pending`，显式恢复命令如下。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/wifi-align/wifi_align.py recover --root <nx302j-offline-root>
```

恢复前核对目标和备份。目标被手工改动、事务目录出现未知文件或备份哈希不符时会
拒绝覆盖并保留现场。`stage` 与 `rollback` 也会在开始前自动恢复可安全恢复的
pending 事务。

真实设备的兼容层回滚只恢复授权部署时备份并被本次改动涉及的兼容文件。回滚必须
保留用户经 UFI 或所有者写入的新热点配置，除非用户明确要求恢复旧热点参数。恢复
后重载受影响的 `rpcd` 或 UFI-TOOLS 服务，不重载 `hostapd`、`netifd` 或
`wpa_supplicant`，不卸载 `sprd_wlan_combo` 与 `wcn_bsp`。

## 5. 离线验证命令

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/wifi-align -p 'test_*.py' -v
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/hotspot-compat -p 'test_*.py' -v
```

有 Git Bash 或 Linux `/bin/sh` 时，额外检查脚本语法。

```powershell
& 'C:\Program Files\Git\bin\sh.exe' -n e5-linux/devices/nx302j/wifi-align/probe-readonly.sh
```

Windows 主机上的 POSIX 模式位断言只在 POSIX 主机执行，Linux 主机执行完整模式检查。
自动测试全部在临时目录进行，不接触真实设备。

## 6. 真机只读验证命令

以下命令只读。`uci show` 只输出去掉值的键名，避免意外输出密钥。

```sh
cat /etc/e5/device-profile
sha256sum \
  /etc/config/wireless \
  /etc/nx-ap-session3/standalone \
  /etc/nx-ap-session3/wireless \
  /etc/nx-ap-session3/10-wifi-detect \
  /etc/hotplug.d/ieee80211/10-wifi-detect \
  /opt/nx-e5/nx-hotspot.uc
uci -q show wireless | cut -d= -f1
grep -n 'br-lan' /etc/config/network
cat /etc/board.json
ubus list | grep -E '^(hostapd\.|network\.wireless$)' || true
ubus call hostapd.wlan0 get_status '{}'
ubus call network.wireless status '{}' | tr -d ' \t\r\n' | grep -qx '{}' \
  && echo 'network.wireless=empty' || echo 'network.wireless=nonempty(redacted)'
ip -d link show wlan0
ip -d link show br-lan
ls -l /sys/class/net/br-lan/brif/wlan0
pidof hostapd
ss -ltn | grep ':2333 '
logread | grep 'netifd: radio0: wifi-scripts:' | tail -n 20
```

预期结果包括：`device-profile` 为 `nx302j`。上述六个 SHA256 与第 1 节一致。
`uci show` 没有无线配置项。`network.wireless=empty`。`hostapd.wlan0` 为
`ENABLED`。`wlan0` 是 `br-lan` 成员。日志中没有新的 30 秒 teardown 记录。

部署并启动 UFI-TOOLS 后，以下命令继续只读。

```sh
sh /tmp/probe-readonly.sh
ubus list nxhotspot
ubus call nxhotspot status '{}'
/etc/init.d/ufi-tools enabled && echo 'ufi-tools=enabled'
```

`nxhotspot status` 是脱敏视图，不返回 PSK。UFI 字段接口包含协议要求的
base64 `Password`，不要直接 `curl` 后转储响应。使用真实 UFI Panel 或带响应过滤与
脱敏的已授权客户端核对 `WiFiModuleSwitch`、`ResponseList[0].SSID`、
`AccessPointSwitchStatus`、`ChipIndex` 与 `AuthMode`。任何错误响应、请求头和日志
都不应包含密码、base64 密码或认证令牌。

授权部署后，可按 35 秒间隔做至少六次只读采样。

```sh
i=0
while [ "$i" -lt 6 ]; do
  date
  ubus call hostapd.wlan0 get_status '{}' | sed -n 's/.*"status"[[:space:]]*:[[:space:]]*"\([^"]*\)".*/\1/p'
  ubus call network.wireless status '{}' | tr -d ' \t\r\n' | grep -qx '{}' \
    && echo 'network.wireless=empty' || echo 'network.wireless=nonempty(redacted)'
  ls -l /sys/class/net/br-lan/brif/wlan0
  logread | grep 'netifd: radio0: wifi-scripts:' | tail -n 2
  i=$((i + 1))
  [ "$i" -lt 6 ] && sleep 35
done
```

该采样只证明短时观察，不替代六轮完整回归、客户端联网测试和长期稳定性验收。
