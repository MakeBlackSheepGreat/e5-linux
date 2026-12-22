# NX302J 启动跨重启验收工具

本目录为默认 OpenWrt 与 Android 单次启动准备只读证据、受控重启入口和安全回退清单。2026-12-21 离线增量已加入持久 handoff、Android 返回代理和 180 秒健康门禁的验收字段；这些组件尚未部署到真机，真实跨重启结果仍需单独验收。

## 安全边界

- `inspect` 是默认入口，只读取本机、SSH、ADB 和救援素材，不调用启动 helper 的写操作。
- `arm` 默认 dry-run。执行时必须同时给出 `--execute-arm` 和精确确认词 `ARM_NX302J_BOOT_ACCEPTANCE`，只调用已审阅的 `/usr/libexec/nx-boot-compat/nx-next-boot` 固定动作。
- `reboot` 默认 dry-run。执行时必须同时给出 `--execute-reboot`、精确高危确认词 `REBOOT_NX302J_BOOT_ACCEPTANCE`、`--backup-management wifi|serial`，并通过新鲜的备用管理探针。脚本只发送一次 `sync; reboot`，不会重试。
- 观察有明确期限，`--max-observe-seconds` 默认 180，硬上限 300。超时后停止自动动作，改为人工处置。
- 工具不直接写 `misc`，不修改槽位属性，不擦写 `boot_a`/`boot_b`，不执行 fastboot，不标记 Linux A `successful=1`，不创建永久 Linux 成功状态。
- Android 单次请求除 `/run/e5linux/android-once` 外，还必须由 `nx-handoff-sync` 在 Linux 根生成带 `request_id` 的 `/etc/e5linux/android-once`。`reboot android-once` 现在必须看到 Android B `sys.boot_completed=1`、返回代理安装状态和新 boot ID 的 OpenWrt；只看到 Android B 会按超时处理，不能判定自动返回成功。
- Android 自动返回由 `boot-compat/android-return/` 的 Magisk 模块执行，本工具不安装模块、不直接写 `misc`，仅核对模块状态和最终跨重启证据。
- 失联时只按 [BROM 救援 SOP](../../../../docs/10-recovery/BROM-救援SOP.md) 由人工进入下载模式并使用 `tools/rescue-fix.ps1`。本工具只检查救援素材和主机状态，不执行 BROM 写入。

## 文件

| 文件 | 用途 |
|---|---|
| `boot_acceptance.py` | 只读快照、启动前置检查、默认 dry-run 的 `arm`/`reboot`、备用管理探针和有界观察 |
| `test_boot_acceptance.py` | 控制块、状态合同、安全门、单次重启、有界超时、Android B 与救援静态检查 |
| `EVIDENCE-CHECKLIST.md` | 默认 OpenWrt、Android 单次启动、回退和救援的逐项证据表 |

## 2026-12-21 离线增量验收合同

- `reviewed_deployed_files` 新增核对 `nx-trial-guard`、`nx-handoff-sync`、两个 init 脚本、两个自启链接及 `/usr/share/nx302j/android-return/` 下的 Magisk 模块源。
- `arm android-once` 执行后等待最多 5 秒核对持久 handoff；缺少 `/etc/e5linux/android-once`、`request_id` 格式错误或清理失败都返回 `POSTCONDITION_NOT_VERIFIED`。
- `reboot android-once` 观察到 ADB Android B 后，立即停止隔离 ADB server，继续等待 OpenWrt 新 boot ID；最终结果为 `PASS_ANDROID_ONCE_AUTO_RETURN` 时，必须同时满足 Android `sys.boot_completed=1`、返回代理已安装、持久请求已清理、控制页恢复 `2f/9e`、Linux A 仍 `successful=0`、Android B 保留 `successful=1` 和 `boot_b` 摘要不变。
- 超时结果区分 `ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN`、`ANDROID_B_VISIBLE_BOOT_COMPLETION_UNPROVEN` 与 `INCONCLUSIVE_OBSERVATION_TIMEOUT`；任何结果都不能单独替代开发者对屏幕和 Android 页面的现场核对。
- 健康门禁检查识别 `NX302J_HEALTH_GUARD_V2`：必须有存活进程、当前 boot ID 的 `health-ok`、匹配的 `boot-id` 和固定回退脚本；旧式只 `sleep 180` 的守卫不算通过。

## 常用命令

在仓库根目录运行。`-B` 可避免在工具目录之外写出 Python 字节码缓存。

```powershell
# 默认即 inspect，仅输出结论，不写文件
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py

# 完整只读 JSON 证据
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py inspect --scenario all --json

# 离线测试
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/boot-acceptance -p "test_boot_acceptance.py" -v
```

2026-12-21 离线回归 53 项通过，包含新增持久 handoff、Android 自动返回观察和 `NX302J_HEALTH_GUARD_V2` 门禁合同检查。

准备下一次启动的 dry-run 命令。它们不会写设备。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py arm default-openwrt
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py arm android-once
```

以下命令属于后续单独授权的实机动作，本轮未执行。第一条通过固定 helper 把下一次启动设为 Android B 并保留 OpenWrt 持久默认，会占用一次 `misc[0x800:0x820]` 写入。第二条发送一次重启。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py arm android-once --execute-arm --confirm-arm ARM_NX302J_BOOT_ACCEPTANCE

python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py reboot android-once --execute-reboot --high-risk-confirm REBOOT_NX302J_BOOT_ACCEPTANCE --backup-management wifi --max-observe-seconds 180
```

默认 OpenWrt 场景的受控重启命令如下。当前只读检查已满足前置条件，是否执行仍需单独授权。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/boot-acceptance/boot_acceptance.py reboot default-openwrt --execute-reboot --high-risk-confirm REBOOT_NX302J_BOOT_ACCEPTANCE --backup-management wifi --max-observe-seconds 180
```

Wi-Fi 源地址会在只有一个独立 Wi-Fi 适配器匹配时自动选择。存在多个候选时须显式传 `--wifi-source-ip <本机Wi-Fi地址>`。串口方式使用 `--backup-management serial`，必要时传 `--serial-port COM9`，工具会发送只读回显和 `cat /proc/sys/kernel/random/boot_id`，要求 boot ID 与主通道一致。

## 当前只读基线

2026-12-18 本次只读复核得到以下证据。它们是当前会话事实，不代表重启后的结果。

| 项目 | 当前值 | 判断 |
|---|---|---|
| 主 SSH | `tools/nx302j-ssh.ps1` 经 USB NCM，OpenWrt 25.12.5，Linux `6.18.54-nx302j-lts3` | 可达 |
| 当前 boot ID | `26b05348-7e51-49d7-9f9a-f196e75a1a30` | 重启前基线 |
| `ubus call nxboot status '{}'` | `ok=1`、`default=openwrt`、`next_boot=openwrt`、`linux_successful=false`、`android_b_preserved=true`、`pending_android_once=false`、`reboot_scheduled=false` | 与 helper `status --json` 一致 |
| helper 独立调用 | 主快照后再次执行 `nx-next-boot status --json` | 返回有效 JSON，关键合同一致 |
| 控制块 `misc[0x800:0x820]` | `5f61000042434142010200002f009e00000000000000000000000000fea6e768` | BCAB、CRC 有效，后缀 `_a`，A=`2f`（successful=0 tries=2 priority=15），B=`9e`（successful=1 tries=1 priority=14） |
| 运行槽与设备 | `/etc/e5/linux-slot=a`，`/run/e5linux/misc-dev=/dev/sda3`，`misc -> /dev/sda3`，`boot_a -> /dev/sda39`，`boot_b -> /dev/sda40` | Linux A 运行，Android B 保留 |
| `boot_a` 前 48 MiB | `c8c6eb2d57d94145ca92aa9039aca6bc59c6deb8d873bc023925dd503c7a08cd` | 与本地候选基线一致 |
| `boot_b` 前 48 MiB | `60340ff170c3379bfd23d93efe140e9057fe149097f686d915a5897ceff403ea` | 与 `backup/nx-c13v3-session6-1217/boot_b.bin` 相同 |
| 控制页 SHA256 | `69581cb07708497c674e4ab9c5e5e90a3eb6e482c76e27342a68faadcbc40bc1` | 与本地备份页仅替换 `0x800..0x81f` 后的摘要一致 |
| 验收目标启动文件 | helper、`nxboot.uc`、`e5-boot-ok`、e12e6b0 上游 `unisoc-boot-default` / `unisoc/boot-default.uc` / `boot-temporary.uc`、rpcd、菜单、ACL、LuCI 视图、`S99e5-boot-ok` 相对链接共 11 项 | 源码已收敛到规范路径，真机尚未部署；上表其余只读数据仍对应 2026-12-18 历史快照 |
| Wi-Fi 备用管理 | 主机 WLAN `192.168.77.227` 绑定源地址 SSH 到 `192.168.77.1` 成功 | 返回同一 boot ID；这是当前已验证的独立管理通道 |
| 串口候选 | 主机 `COM9`，`USB\VID_0525&PID_A4A1&MI_02` | 设备存在；本轮未主动写入串口探针 |
| 180 秒健康门禁运行态 | `/run/.trial-guard/run` 存在，内容仍是旧式 `sleep 180` 后直接 `reboot -f`；无存活守卫进程，缺 `health-ok` 和当前 `boot-id` | 不能计入已生效的自动健康门禁证据 |
| 救援素材 | 本地备份 `misc.bin`、`gpt.bin`、`boot_b.bin`、FDL1、FDL2、`spd_dump_full.exe`、`misc-restore-4k.bin`、`rescue-fix.ps1` | 文件存在，大小和 SHA256 均匹配 |
| 救援恢复页 | 4096 字节，前 32 字节全零，`0x800` 为 `5f62000042434142010200001e009f0000000000000000000000000039be0c19` | 是 Android B 回退页，摘要 `1d3d144e...`，不可整分区写入 |
| BROM 主机状态 | PnP `VID_1782&PID_4D00` 节点 0，`spd_dump` 进程 0，当前 PowerShell 未提权 | Linux 运行态下正常；可做只读素材检查和后续人工救援，正式写入须提权并人工进下载模式 |

`inspect` 的当前结论为 `DEFAULT_OPENWRT_PRECHECK_OK_NOT_YET_CROSS_REBOOT`。Android 单次请求当前未武装。

## 跨重启验收步骤

### 默认 OpenWrt

1. 运行 `inspect --scenario all --json` 保存重启前证据，核对 boot ID、`nxboot status`、独立控制块、slot、`boot_a`/`boot_b` 摘要、已部署文件摘要、Wi-Fi 或串口备用管理、救援素材。
2. 单独取得重启授权。确认设备当前为普通默认 OpenWrt，内核命令行不含 `e5.openwrt=`，控制页为 `2f/9e`，`default=openwrt`、`next_boot=openwrt`、`pending_android_once=false`。
3. 用 `reboot default-openwrt` 的受控入口执行。脚本会在发送前再次核对状态和备用管理 boot ID，然后只发送一次 `sync; reboot`。
4. 在新 boot ID 上观察有界结果。通过条件包括新 boot ID、USB NCM 或 Wi-Fi 备用 SSH 可达 OpenWrt、S99 已把控制页恢复为 `2f/9e`、`nxboot status` 仍报告 `default=openwrt`、`next_boot=openwrt`、`linux_successful=false`、`android_b_preserved=true`、`reboot_scheduled=false`、A 槽 `successful=0`、B 槽 `successful=1`，且 `boot_b` 摘要未变。
5. 若 300 秒硬上限内未得到新 boot ID 的完整合同，记录 `INCONCLUSIVE_OBSERVATION_TIMEOUT`。停止自动动作，通过已确认的 Wi-Fi/串口管理通道人工查看；确认卡死且常规通道失联后，才由人工按 BROM SOP 处理。

S99 重武装后的完整 trial 页和“自动回退已端到端发生”是两项独立证据。完成本步骤证明默认 OpenWrt 跨一次重启仍可达且页面重新武装，180 秒到点回退须另行做单变量试验。

### Android 单次启动

1. 先完成默认 OpenWrt 基线检查，确认持久意图 `/etc/e5linux/default-boot=linux`、页面 `2f/9e`、无待执行单次请求。
2. 单独授权 `arm android-once`。执行后必须读到 `default=openwrt`、`default_intent=linux`、`next_boot=android`、`pending_android_once=true`、`return_contract=android_handoff_required`、`automatic_return=false`、`linux_successful=false`、`android_b_preserved=true`，独立控制页为 Android B `1e/9f`，tmpfs 标记 `/run/e5linux/android-once` 为普通文件，Linux 根持久请求 `/etc/e5linux/android-once` 含合法 `request_id`，Linux A 仍 `successful=0`。
3. 单独授权 `reboot android-once`。发送前仍要求 Wi-Fi 或串口备用管理可用，且 boot ID 与主通道一致。
4. 启动后通过只读 ADB 证据核对 `ro.boot.slot_suffix=_b`、型号或构建包含 `NX302J`、`sys.boot_completed=1`、模块 `/data/adb/modules/nx302j_boot_return` 已安装，并尝试用 root 只读 `dd bs=4096 count=1` 取 `misc` 首页。允许的 Android B 记录包括 `1e/9f`、消耗态 `1e/8f` 和历史 `9e/9f`。历史 `9e/9f` 含 A `successful=1`，工具会保留警告；任何后续 OpenWrt 试启动前都必须先清零双槽成功位。
5. 若 ADB 未授权、未出现在观察窗口内或无法只读取得控制页，结论保持未完成，转人工用串口/屏幕/Android 工具取证。不能把 OpenWrt SSH 消失单独当作 Android B 成功。
6. Android 返回代理读取持久请求后，写入 Linux A `2f/9e` 并记录 `request_id` 到 `/data/adb/nx302j-boot-return/consumed`，随后重启。只有观察到新 boot ID 的 OpenWrt、持久请求被清理且控制器恢复 `2f/9e`，才判定 `PASS_ANDROID_ONCE_AUTO_RETURN`。如果 Android 停在桌面不再返回，结论为 `ANDROID_B_OBSERVED_NO_AUTOMATIC_RETURN`；如果持久请求未生成，前置检查直接阻止重启。
7. Android 侧模块安装、延迟设置（`/data/adb/nx302j-boot-return/delay`，默认 20 秒）和真实 Magisk 环境必须在真机确认。本工具不会替用户安装模块，也不会在未观察到返回时自动重试。

### 安全回退证据

- LK 层看控制块和 `uboot_log`。`2f/9e` 表示 A 有两次有界尝试且 `successful=0`，B 保留为回退并保持 `successful=1`。旧 `2f/1e` 仍可只读兼容。必须用新启动后的控制页、slot 和日志证明实际消耗与回退，单靠模板或离线测试不足。
- OpenWrt 用户态看 S99 与 `--rearm`。只有持久意图为 OpenWrt 且普通启动到达 S99 才恢复 A 的次数；`--rearm` 永不设置 Linux 成功位。
- 180 秒健康门禁由 `nx-trial-guard` 负责，只接受当前 boot ID 的严格健康标记，不以 `/run/stay` 或独立 SSH 代替屏幕健康。超时路径必须在锁内读取完整 4096 字节页、校验控制块、写入 Android B 模板并完整回读后才执行 `reboot -f`；失败时保留原页并记录 `fallback_failed`。当前真机尚未部署和实测该脚本，不能把现有旧 c13 `sleep 180` 进程当作新门禁证据。
- 主机侧救援只使用 `tools/rescue-fix.ps1`。先电脑轮询，再人工 `POWER+VOL_UP` 7–10 秒关机，随后 `POWER+VOL_DOWN` 进下载模式；看到 `Write Part Done: misc` 后还须核对 Android B 槽。该握手只能人工触发，本轮未测试。

## 不能自动化的判断点

| 判断点 | 自动化边界 | 需要的证据或人工结论 |
|---|---|---|
| 是否授权重启或写入一次启动控制 | 工具只能提示 dry-run 和检查确认词，无法替人承担风险 | 当次明确授权；备用管理已就绪；操作者知情 |
| 屏幕是否黑屏、卡 logo、花屏或输入失效 | SSH/ADB 看不到真实光学和触控体验 | 人工目视、拍照或录像，必要时串口日志 |
| OpenWrt 是否“足够正常”可长期使用 | 脚本能核对协议、页面、哈希和可达性 | 人工规定观察时间与功能抽样范围 |
| 180 秒超时是正常取消、健康门禁触发的回退，还是 panic/硬锁死 | 可核对新守卫进程、`boot-id`、健康标记和 `cancelled` 内容，无法自动证明光学画面 | 单独授权故障试验、`/run/.trial-guard/cancelled`、串口日志、pstore、`uboot_log` |
| Android B 是否真的适合作为用户回退系统 | ADB 属性和控制页只能证明启动身份与页面 | 人工检查解锁、显示、触控、通信等基本可用性，并接受是否恢复用户数据由操作者决定 |
| Android 单次后是否自动回 OpenWrt | 代码已提供持久请求镜像和 Android Magisk 返回代理；工具核对 `sys.boot_completed=1`、agent 安装和新 OpenWrt boot ID | 部署模块后在真实 Android B 上做一次完整往返；不能仅凭离线测试通过 |
| Android 模块是否已在指定 Magisk 环境运行 | 本工具只读查询 `/data/adb/modules/nx302j_boot_return` 与 `/data/adb/nx302j-boot-return/consumed` | 人工在 Magisk 安装模块、确认 root/授权与 `service.sh` 日志 |
| BROM 下载模式握手是否成功 | Linux 运行态无法证明，且需人工按键和提权 | 人工按 SOP 操作；`Write Part Done: misc` 日志；重启后 `_b` 与 Android 正常启动 |
| 超时或 ADB 不可见时的真实状态 | 有界观察结束后信息不足 | 通过 Wi-Fi/串口人工检查；必要时拍照、看屏幕或进入 SOP |
| 一次通过能否代表所有未来启动 | 单次证据只覆盖该候选、该 boot ID 和该环境 | 人工决定是否追加多轮重启、长稳或故障注入验收 |
