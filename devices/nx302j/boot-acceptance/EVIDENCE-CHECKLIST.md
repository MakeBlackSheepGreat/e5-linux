# NX302J 启动跨重启证据清单

用途：按场景保存可复核证据。每轮记录日期、操作者授权、主机、设备 boot ID、命令原文和原始输出。离线测试、SSH 可达或 ADB 可见都不能单独替代启动结论。

## A. 通用只读基线

| 编号 | 证据 | 采集方式 | 通过条件 | 本轮状态 |
|---|---|---|---|---|
| A01 | 主机工具与仓库路径 | `Get-Command python,pwsh,ssh,adb` | 命令路径明确，项目专用 SSH 文件存在 | 已有 |
| A02 | 主管理通道 | `tools/nx302j-ssh.ps1` 只读命令 | USB NCM 源地址、直连邻居和主机密钥校验通过 | 通过 |
| A03 | 备用 Wi-Fi 管理 | 主机 WLAN 源地址绑定 SSH | 同一设备 boot ID，源地址来自独立 Wi-Fi 适配器 | 通过，`192.168.77.227 -> 192.168.77.1` |
| A04 | USB 串口候选 | PnP 与 `[SerialPort]::GetPortNames()` | 唯一 USB 串口存在，排除蓝牙虚拟串口 | 发现 `COM9`，未主动发送探针 |
| A05 | boot ID | `/proc/sys/kernel/random/boot_id` | 每次启动唯一，重启后必须变化 | 本轮 `26b05348-7e51-49d7-9f9a-f196e75a1a30` |
| A06 | `nxboot status` | `ubus call nxboot status '{}'` | `ok=1`、profile 为 `nx302j`、字段合规 | 通过 |
| A07 | helper 状态 | `nx-boot-compat/nx-next-boot status --json` | 与 ubus 关键字段一致 | 通过 |
| A08 | 独立控制页 | `dd if=$misc bs=4096 count=1 ... od -j 2048 -N 32` | BCAB、版本 1、双槽、CRC32、固定模板或允许的消耗态 | 本轮 `2f/9e`，CRC 通过 |
| A09 | slot | `/etc/e5/linux-slot`、`/proc/cmdline` | OpenWrt 运行态为 A；Android 运行态由 ADB slot 证明 | 本轮 A |
| A10 | `misc` 设备身份 | `/run/e5linux/misc-dev` 与 by-name 链接 | 路径为块设备，目标一致 | `/dev/sda3` |
| A11 | Android B image | `boot_b` 前 48 MiB `dd bs=4096 count=12288` | 摘要等于本机备份，B 分区未变 | `60340ff1...403ea` |
| A12 | Android A image | `boot_a` 前 48 MiB | 摘要与本轮候选和备份一致 | `c8c6eb2d...08cd` |
| A13 | 已部署启动组件 | 21 个固定路径摘要和相对链接（含 handoff sync、180 秒门禁和 Android 模块源） | 等于 `boot_acceptance.py` 审阅值 | 离线清单已更新，真机待重验 |
| A14 | 救援素材 | `spd_dump_full.exe`、FDL1、FDL2、恢复页、脚本 | 长度与 SHA256 匹配 | 通过 |
| A15 | 救援恢复页 | 4096 字节页 | 前 32 字节为零，`0x800` 为 Android B `1e/9f` 页 | 通过 |
| A16 | 本机备份 | `misc.bin`、`gpt.bin`、`boot_b.bin` | 摘要匹配 | 通过 |
| A17 | BROM 当前状态 | PnP `VID_1782&PID_4D00`、`spd_dump` 进程 | Linux 运行态可为 0；正式救援时按 SOP 出现 | 0 节点、0 进程 |
| A18 | BROM 握手 | 只能人工进下载模式 | `Write Part Done` 和恢复后 `_b` 证据 | 未测试，保持未声明 |

本轮掌握的文件摘要。

| 对象 | SHA256 |
|---|---|
| `boot_a` 前 48 MiB | `c8c6eb2d57d94145ca92aa9039aca6bc59c6deb8d873bc023925dd503c7a08cd` |
| `boot_b` 前 48 MiB | `60340ff170c3379bfd23d93efe140e9057fe149097f686d915a5897ceff403ea` |
| 当前 `misc` 首页 4096 B | `69581cb07708497c674e4ab9c5e5e90a3eb6e482c76e27342a68faadcbc40bc1` |
| 本地备份 `misc.bin` | `1d3d144e43fb1011469f88264a2a9ed294dbf36b13efbc2938791e8eb5be94a4` |
| 本地备份 `gpt.bin` | `2de79658e1db7dec6f3521d68ffe6a00d8954159c77d1f192a881124b5cb25a7` |
| `spd_dump_full.exe` | `7ddd36cd80343702b688d4a917ebafca12052b5e5ebbf128b8093b648649aed7` |
| `fdl1-dl.bin` | `4bebf3d2f19610023cadd2c536e8c22911ba942dcfa10dc1ac2bd317e349cd07` |
| `fdl2-dl.bin` | `95fd4ecaeaf0d7d762c45be37771a58b2bc7a59339fbd76293c09d04378eeb61` |

## B. 默认 OpenWrt 跨重启

### B1. 重启前

| 编号 | 字段或证据 | 通过条件 |
|---|---|---|
| B01 | 持久意图 | `/etc/e5linux/default-boot=linux` |
| B02 | 默认启动 | ubus/helper `default=openwrt`、`default_intent=linux` |
| B03 | 下次启动 | `next_boot=openwrt` |
| B04 | 待执行 Android | `pending_android_once=false` |
| B05 | 控制页 | `5f61000042434142010200002f009e00000000000000000000000000fea6e768` |
| B06 | A 槽 | `successful=false`、`tries=2`、`priority=15` |
| B07 | B 槽 | 回退页存在、`boot_b` 摘要匹配、`android_b_preserved=true` |
| B08 | Linux 成功位 | `linux_successful=false` |
| B09 | 自动重启声明 | helper `reboot_scheduled=false` |
| B10 | trial 镜像门控 | `/proc/cmdline` 不含 `e5.openwrt=` |
| B11 | 备用管理 | 最新 Wi-Fi 或串口探针 boot ID 等于主通道 |
| B12 | 授权 | 当次明确授权一次重启和允许的最大观察时间 |

当前 B01 至 B10 通过；B11 的 Wi-Fi 探针通过；B12 尚未给出，本轮未重启。

### B2. 重启后

| 编号 | 字段或证据 | 通过条件 |
|---|---|---|
| B13 | 新 boot ID | 与 B05 前记录的 boot ID 不同 |
| B14 | 可达性 | USB NCM 或已验证 Wi-Fi 备用 SSH 到达 OpenWrt |
| B15 | 默认启动 | 仍为 `openwrt/linux` |
| B16 | 下次启动 | `next_boot=openwrt` |
| B17 | 控制页重武装 | 新启动到达 S99 后重新为 `2f/9e` |
| B18 | Linux 成功位 | 仍为 `false` |
| B19 | Android B | `boot_b` 前 48 MiB 摘要不变 |
| B20 | S99/rearm | 服务或日志能证明 `--rearm` 执行且没有补设 A 成功位 |
| B21 | 有界结果 | 在授权窗口内得到 PASS；超时则写 `INCONCLUSIVE` |

工具成功结果包括 `PASS_DEFAULT_OPENWRT_CROSS_REBOOT` 或 `PASS_DEFAULT_OPENWRT_CROSS_REBOOT_VIA_WIFI_BACKUP`。第二条表示主 NCM 未及时恢复，但已验证的 Wi-Fi 备用路径取得新 boot ID 和完整合同。

## C. Android 单次启动跨重启

### C1. 武装前

| 编号 | 字段或证据 | 通过条件 |
|---|---|---|
| C01 | 默认 OpenWrt 前置 | B01 至 B13 的前置字段全部通过 |
| C02 | 当前无单次请求 | `pending_android_once=false` |
| C03 | 控制页 | Linux A `2f/9e` |
| C04 | A 成功位 | `successful=false` |

### C2. 武装后，重启前

| 编号 | 字段或证据 | 通过条件 |
|---|---|---|
| C05 | 持久意图 | 仍为 `linux` |
| C06 | 默认启动 | 仍为 `openwrt` |
| C07 | 下次启动 | `next_boot=android` |
| C08 | 一次性标记 | `/run/e5linux/android-once` 为普通文件，`/etc/e5linux/android-once` 含合法 `request_id` |
| C09 | 自动返回合同 | helper 返回 `return_contract=android_handoff_required`、`automatic_return=false`（helper 本身不调度重启），同时 Android 返回模块已安装 |
| C10 | 控制页 | Android B `1e/9f` |
| C11 | A 槽 | `successful=false` |
| C12 | B 槽 | `successful=true`、`priority` 高于 A |
| C13 | tmpfs 标记 | `/run/e5linux/android-once` 为普通文件，内容可识别 |
| C14 | helper 重启声明 | `reboot_required=true`、`reboot_scheduled=false` |
| C15 | 备用管理 | 新鲜 Wi-Fi/串口探针 boot ID 等于主通道 |
| C16 | 授权 | 当次明确授权 helper 写页和一次重启 |

### C3. Android B 启动后

| 编号 | 字段或证据 | 通过条件 |
|---|---|---|
| C17 | 新启动 | ADB boot ID 可用，或屏幕/串口给出新启动证据 |
| C18 | slot | `getprop ro.boot.slot_suffix` 为 `_b` |
| C19 | 设备身份 | model/build 含 `NX302J` |
| C20 | Android B 控制页 | 只读首页允许 `1e/9f`、`1e/8f` 或历史 `9e/9f` |
| C21 | 历史页警告 | 若为 `9e/9f`，记录 A `successful=1` 警告，后续 OpenWrt 试验前先清零 |
| C22 | 自动返回 | Android `sys.boot_completed=1` 后由返回代理写回 Linux A `2f/9e` 并重启；未观察到返回时记录 `ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN` |
| C23 | 用户可用性 | 人工检查解锁、显示、触控、通信等范围 |
| C24 | 返回 OpenWrt | 新 boot ID、持久标记清理、控制页 `2f/9e`、A `successful=0`、B `successful=1`、B 摘要不变、代理已安装 |
| C25 | 返回超时/失败 | 180 秒健康门禁超时后写入 Android B 并重启；`/run/.trial-guard/cancelled` 记录 `health_timeout` 或 `fallback_failed` |

工具完整成功结果为 `PASS_ANDROID_ONCE_AUTO_RETURN`，同时要求 Android B 启动、slot、身份、只读控制页、`sys.boot_completed=1`、代理安装和自动回到新 OpenWrt boot ID。单纯看到 Android B 只作为中间证据，不能判定完整往返通过。

## D. 安全回退与失败处置

| 层级或场景 | 期望证据 | 不足时的动作 |
|---|---|---|
| LK 次数回退 | `uboot_log` 中 `Booting slot_a`、失败计数、`jump to kernel` 和下一次 `Booting slot_b` 能形成时序 | 停止重复试启动，保留日志，人工判断 |
| S99 `--rearm` | 普通 OpenWrt 启动到达 S99，控制页回到 `2f/9e`，Linux success 仍为 0 | 不补写成功位，不手工增 tries |
| 180 秒健康门禁 | `NX302J_HEALTH_GUARD_V2` 存活进程、当前 boot ID 的 health marker、`/run/stay`、取消记录和一次真实重启 | 真机尚未部署；必须另立单变量试验，不能只看 sleep 进程 |
| Android B 实际回退 | Android `_b`、身份、允许的控制页和用户可见启动 | 保留 pstore/串口/USB 证据 |
| Wi-Fi 备用管理 | 独立源地址 SSH 与同一 boot ID；重启后仍可再次取得完整快照 | 人工改用串口，禁止盲重启 |
| 串口备用管理 | 唯一 USB COM，非蓝牙；只读回显和同一 boot ID | 人工确认终端可用，禁止猜测端口 |
| BROM | 先轮询，再人工按键，`Write Part Done: misc`，重启后 `_b` 和 Android 正常 | 只按 BROM SOP，不自行改命令 |

超时后的默认动作是停止。工具输出中的 `manual_next_step` 只提示进入已确认的 Wi-Fi/串口管理或人工 BROM SOP，不会自动二次重启或写回退页。

## E. 本轮结论

- 默认 OpenWrt 的当前运行态、控制块、slot、Android B、部署摘要、Wi-Fi 备用管理和救援素材均通过只读前置检查。
- 2026-12-18 历史运行态结论为 `DEFAULT_OPENWRT_PRECHECK_OK_NOT_YET_CROSS_REBOOT`。
- 2026-12-21 离线源码已补齐持久 handoff、Android 返回代理和 `NX302J_HEALTH_GUARD_V2` 180 秒门禁；真机尚未部署该增量。
- 跨重启、180 秒健康门禁到点回退、Android 单次真实落地、自动返回和 BROM 握手仍必须在真机执行并保存证据。
- 本轮未修改启动槽、`misc` 或设备启动状态，未重启设备。
