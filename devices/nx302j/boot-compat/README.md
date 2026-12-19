# NX302J 启动兼容层

本目录包含 NX302J 启动控制代码、rpcd/LuCI 适配和离线测试。当前 OpenWrt 运行根只安装了此前快照中的 helper、`boot-default.uc`、S99 服务及其启动链接；rpcd `nxboot`、LuCI 菜单、ACL 与视图尚未部署。本轮离线修复没有写入设备，也没有重启、切槽或提交。

## 当前证据状态

2026-12-18 最新只读复核（boot ID `26b05348-7e51-49d7-9f9a-f196e75a1a30`）：

- helper `status --json`：`default=openwrt`、`next_boot=openwrt`、`linux_successful=false`、`android_b_preserved=true`、`automatic_return=false`、`pending_android_once=false`、`reboot_scheduled=false`。
- `/etc/e5linux/default-boot` 为 `linux`，`/run/mu300/linux-slot` 为 `a`，`/run/mu300/misc-dev` 为 `/dev/sda3`，当前根挂载为 `/dev/sda77`；`/proc/cmdline` 不含 `e5.openwrt=`。
- `/run/stay` 存在，`/run/.trial-guard/health-ok` 不存在。当前 `/run/.trial-guard/run` 是旧式 `sleep 180` 后直接 `sync` 与 `reboot -f` 的运行态脚本，缺少 `/run/stay` 和健康标记校验；未发现存活的守卫进程，`/run/.trial-guard/ready` 为残留 PID 记录。
- 当前根缺少 `/etc/init.d/nx-screen-recovery`、`S99nx-screen-recovery` 和健康标记，说明 180 秒健康门禁在当前运行态尚未闭环。
- `/opt/mu300/bin/mu300-next-boot` 是 69 字节拒绝 stub；`ubus list nxboot` 与 `ubus call nxboot status '{}'` 均为 `Command failed: Not found`，rpcd 与 WebUI 尚未部署。

上述只读证据对应设备上的旧快照。当前本地源码相对已安装 helper 还包含同目录临时文件、`fsync`/`sync`、原子 rename、信号中断回滚、rpcd 错误文案和 LuCI 初始加载状态修复；这些改动均未部署。完整重启、S99 实际执行、自动重新武装、180 秒守卫和故障回退仍待实机验收。

此前会话的只读证据（boot ID `a809bbfa-1843-4c2f-b964-a0dc7219577d`）在设置默认目标前显示 Android B 控制记录，随后设置 OpenWrt 目标并保持同一会话不重启；USB SSH、蜂窝 WAN 和热点当时在线。该记录仅作历史基线，不能替代最新复核或跨重启验收。

离线基线取自本地快照 `backup/nx-c13v3-session6-1217/`，属于此前证据，未当作本轮在线回读：

| 对象 | SHA256 或内容 |
|---|---|
| `misc.bin` | `1d3d144e43fb1011469f88264a2a9ed294dbf36b13efbc2938791e8eb5be94a4` |
| `gpt.bin` | `2de79658e1db7dec6f3521d68ffe6a00d8954159c77d1f192a881124b5cb25a7` |
| `boot_a.bin` | `3edfa8d412d84833531dd44681fbc8f595029ad0bc9ba314d8096a5caf131bba` |
| `boot_b.bin` | `2c313e058bb03d8644c9697aded3d1bd58da0d23cdc250cf97a6b321a9c25f0c` |
| `misc.bin[0x800:0x820]` | `5f62000042434142010200001e009f0000000000000000000000000039be0c19` |
| `trial-page.bin[0x800:0x820]` | `5f61000042434142010200002f001e000000000000000000000000001c4994eb` |

## 部署前的真机只读状态（历史快照）

- 主会话将当时的 `nx-next-boot` 构建快照临时上传到 `/tmp`，以 `NX_BOOT_MISC=/dev/sda3` 执行 `status --json`。上传摘要与当时源码一致。真实结果为 `default=android`、`next_boot=android`，控制记录为 Android B `1e/9f`，`linux_successful=false`、`android_b_preserved=true`，没有警告。之后本地增加了 `/run/mu300/misc-dev` 回退读取路径，并通过离线回归。
- 独立核对 `/run/mu300/misc-dev` 内容为 `/dev/sda3`，`/dev/block/by-name/misc` 也解析为 `/dev/sda3`。helper 读取当前页使用 `dd bs=4096 count=1`，没有执行写操作。
- 这说明当前 OpenWrt 会话运行于 Linux A，但后续普通重启目标仍是 Android B。此前报告的重启返回 Android 与这份实际控制记录一致。设备现有 `/opt/mu300/bin/mu300-next-boot` 仍是 69 字节拒绝 stub，项目 helper 尚未安装到运行根。
- helper 现在依次检查上游 `/run/e5linux/misc-dev` 和 NX 当前 init 提供的 `/run/mu300/misc-dev`。兼容分支通过 23 项离线回归，并在真机上从 `/run/mu300/misc-dev` 只读解析到同一状态。更新后的 helper 仍只在 `/tmp`，尚未安装到系统运行根。
- 本次没有切槽、改默认意图、写 `misc`、重启或重载网络。USB NCM SSH 及蜂窝 WAN、热点保持运行。

## 固定的 NX302J 槽位与模板

NX302J 固定保留 Android B 和 Linux A。适配代码只接受下表两种模板及已经出现的消耗态记录。

| 用途 | 槽位 | 32 字节控制记录 | 关键字段 |
|---|---|---|---|
| OpenWrt 有界试启动 | A | `5f61000042434142010200002f001e000000000000000000000000001c4994eb` | 后缀 `_a`，A=`2f`（优先级 15、tries 2、successful 0），B=`1e`（优先级 14、tries 1、successful 0） |
| Android B 回退 | B | `5f62000042434142010200001e009f0000000000000000000000000039be0c19` | 后缀 `_b`，A=`1e`（优先级 14、tries 1、successful 0），B=`9f`（优先级 15、tries 1、successful 1） |

Linux A 的 `successful` 位始终保持为 0。历史 `9e/9f` 记录可以只读识别并给出警告，新写入不使用该记录。

## 上游公共实现复用

实现按 Changxing 60 实际发行路径的公共组件对齐，目标文件均在 `e5-linux` 上游树中可追溯。

| 本目录实现 | 上游依据 | 保留的行为 |
|---|---|---|
| `default-openwrt` | `rootfs/overlay/opt/e5/e5-next-boot` 的 `linux` | 保存默认启动意图，写入 Linux A 有界试启动记录，满 60 秒或明确选择后自动提升，Linux 不标成功 |
| `android-switch` | `e5-next-boot` 的 `android`、LuCI `os android`、`boot-temporary.uc` | 保存 Android 默认意图并写入 Android B 回退记录。上游会安排重启，本层返回 `reboot_required: true` 并禁止自己调用重启 |
| `android-once` | 信息屏 `android_once` 与 `e5-next-boot android` 的接口语义 | 写入 Android B 记录并保留 OpenWrt 默认意图。上游信息屏实际把 Android 持久设为默认，本层单独提供不改变默认意图的请求状态 |
| `--rearm` | `e5-next-boot --rearm`、`e5-boot-ok` | 仅在默认意图为 OpenWrt 时重新写入 Linux A 记录 |
| `S99nx-boot-default`、`--rearm` | `e5-boot-ok` | OpenWrt 到达 S99 后只重新武装 Linux A 的两次有界尝试，不设置成功位；`--rearm` 失败时 LK 仍可耗尽 A 并回到 Android B |
| `--auto-default`、`boot-default.uc` | `unisoc-boot-default`、`boot-default.uc`、`BOOT-AUTO-DEFAULT-20261126.zh-CN.md` | 正常 OpenWrt 启动满 60 秒后提升为默认。手动选择、failsafe、充电启动和 `e5.openwrt=` 试运行镜像均阻止提升 |
| 事务、锁、备份与回读 | `e5-next-boot`、`boot/tests/boot-slot-roles.py`、`mu300-linux/tests/boot_settings_runtime.py` | 使用同一把 `flock` 锁，保存旧意图和旧页，目标目录内 `mktemp`、写入、`fsync`、原子 rename；同步失败不继续提交，失败时恢复旧页和旧意图 |
| 只读策略交叉校验 | `tools/nx-display/nxbootpolicy.py` | `2f/1e` 通过 `trial_ready`，`1e/9f` 通过 `android_template_ready`，历史 `9e/9f` 产生 A 成功位警告 |

上游 `e5-next-boot` 与旧 NX 脚本直接对分区使用 `dd bs=1 seek=2048`。本目录改为完整 4096 字节页读取、修改和回写，并保留页内其余字节。

## 文件

| 路径 | 作用 |
|---|---|
| `root/usr/libexec/nx-boot-compat/nx-next-boot` | 事务型启动控制 helper。所有 `misc` 读写都使用 `dd bs=4096 count=1`；默认意图在目标目录内创建同文件系统临时文件，经 `fsync`/`sync`、内容校验和原子 rename 安装；HUP/INT/TERM 以非零状态退出并在删除临时文件前回滚未提交的页与意图；`e5.openwrt=` 试运行镜像上拒绝 `--rearm`，避免在 180 秒守卫裁决前补充 A 槽 tries |
| `root/usr/libexec/nx-boot-compat/nxboot.uc` | rpcd 兼容 API 对象，只允许固定的三个操作并要求 `confirm: true`；逐字段校验 helper 返回，重复单次请求的错误文案指向“取消待执行请求”的实际入口 |
| `root/usr/libexec/nx-boot-compat/boot-default.uc` | 上游 60 秒截止定时器的 NX302J 源码适配，由 S99 服务注册为一次性任务 |
| `root/usr/libexec/rpcd/nxboot` | rpcd 入口 shim |
| `root/usr/share/luci/menu.d/luci-app-nxboot.json` | LuCI 菜单入口 `admin/system/nxboot`，指向 `nxboot/switch` 视图 |
| `root/usr/share/rpcd/acl.d/luci-app-nxboot.json` | LuCI ACL，仅允许读取 `nxboot.status` 和写入 `nxboot.act` |
| `root/www/luci-static/resources/view/nxboot/switch.js` | 启动切换视图：显示默认意图、下次目标、Android B 保留、有界试启动与返回限制，确认后调用三种固定操作，不自动重启 |
| `root/etc/init.d/nx-boot-default` | S99 服务源文件，与 `stage.py` 的 `BOOT_DEFAULT_SERVICE` 逐字节一致；校验状态后启动一次性 `boot-default.uc` 并调用 `--rearm` |
| `root/opt/mu300/bin/mu300-next-boot` | 旧入口拒绝 stub，固定退出 1，不重新武装、不写意图、不写 `misc`、不重启 |
| `test_boot_compat.py` | 在临时普通文件上的事务、信号/故障注入、状态机矩阵、RPC/LuCI 策略、ucode 执行和静态安全回归 |
| `ucode_rpc_harness.cjs` | Node 夹具，执行 `nxboot.uc` 的 `list`、`status` 与 `act` 分支 |
| `ucode_boot_default_harness.cjs` | Node 夹具，执行 `boot-default.uc` 的门禁、60 秒截止时间与一次性 helper 调用 |

`root/usr/...`、`root/www/...`、`root/etc/...` 与 `root/opt/...` 表示构建/部署输入布局。`devices/nx302j/stage.py` 的 `BOOT_COMPAT_FILES` 列出 7 个固定输入，S99 由 `BOOT_DEFAULT_SERVICE` 生成；stub 由试运行根构建器另行保留，不能把旧的完整版 `mu300-next-boot` 装回运行根。`stage-runtime.py` 的 `BOOT_COMPAT_FILES` 已包含同一组 7 个输入与 `etc/init.d/nx-boot-default`。

## 开机生命周期

1. `default-openwrt` 保存 `linux` 意图并写入 Linux A 的 `2f/1e` 有界模板。它不会重启，也不会设置 A 的成功位。
2. S99 服务先通过 E5 存储解析器定位 `misc`。当前运行根缺少 `/usr/lib/e5/storage.sh` 时，只接受 `/run/mu300/misc-dev` 给出的 `/dev/*` 目标，并把同一路径导出给 helper。
3. 服务先用 `status --json` 验证控制块。未知记录或角色冲突不会进入写入路径。
4. 服务以 procd 一次性实例启动 `boot-default.uc`。正常 OpenWrt 满 60 秒后，`--auto-default` 可把显式的 Android 或空意图提升为 OpenWrt，并沿用同一事务。
5. S99 同步执行 `--rearm`。只有持久意图已经是 OpenWrt 且当前不是 `e5.openwrt=` 试运行镜像时，才把本次启动消耗后的 A 记录恢复到 `2f/1e`。A 的 `successful` 仍为 0。
6. `e5.openwrt=` 试运行镜像的 `--rearm` 返回 `changed:false, reason:"trial_image"`，不清除一次性标记，也不补充 A 槽 tries。
   - 180 秒守卫源码位于范围外的 `tools/nx-display/build-c13-trial.py`，由 init 在 `trial` 或 `nx_trial` 模式武装，默认 Linux 模式忽略。
   - 超时后必须同时满足 `/run/stay` 存在，且 `/run/.trial-guard` 为普通目录、`health-ok` 为普通文件、内容严格等于 `NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot=<当前 bootid>`，并与守卫记录的 boot ID 一致，才记录 `cancelled`。任一条件缺失、旧 boot ID、符号链接或缺失健康标记都会执行 `.trial-guard/busybox sync` 后 `.trial-guard/busybox reboot -f`。
   - screen-recovery 仅在完整健康门禁通过后发布 `health-ok`（设计总超时约 105 秒，小于 180 秒守卫）。当前真机既缺少 screen-recovery，也仍运行缺少健康校验的旧守卫脚本，因此不能把离线契约测试视为守卫已部署。
   - LK 随后按未成功的 A 槽 tries 回到 Android B。boot-compat 不创建、修改或删除 `/run/stay`、`/run/.trial-guard/*`，也不负责重启。
7. 如果根没有到达 S99、状态校验失败或 `--rearm` 失败，A 不获得新的尝试次数。LK tries 回退、180 秒 init 守卫到点重启和 Android B 的 `9f` 成功位均保持原契约。

`/run/openwrt-boot-manual` 只覆盖当前启动。`default-openwrt`、`android-switch` 或 `android_once` 在当前系统创建它，同一启动上的自动提升因此被阻止；断电重启清空 `/run` 后，持久意图文件仍决定下一次行为。一次性 Android 标记位于 `/run/e5linux/android-once`，同样属于 tmpfs。若控制页仍为 Android，`--rearm` 返回 `android_once_pending` 并保留标记。真正重启进入 Android 会清空 `/run`，当前没有 Android 侧持久代理或反向交接，因此跨 Android 自动返回 OpenWrt 仍不成立。

## API 契约

`nx-next-boot` 支持以下调用。写入操作都先取得 `/run/openwrt-default-boot.lock`，锁竞争时返回 `boot control busy`。

| 调用 | 持久默认意图 | `misc[0x800:0x820]` | 再启动 | 返回要点 |
|---|---|---|---|---|
| `default-openwrt` | `linux` | Linux A `2f/1e` | 不自动重启 | `persistent_default=openwrt`，`linux_successful=false`，`reboot_required=false` |
| `android-switch` | `android` | Android B `1e/9f` | 由调用方决定 | `android_b_preserved=true`，`reboot_required=true`，`reboot_scheduled=false` |
| `android-once` | 保持 `linux` | Android B `1e/9f` | 由调用方决定 | `android_b_preserved=true`，`pending_android_once=true`，`automatic_return=false`，`return_contract=android_handoff_required` |
| `--rearm` | 仅 `linux` 时执行 | Linux A `2f/1e` | 无 | 默认意图为 Android 时无操作。存在一次性 Android 请求且控制页仍为 Android 时无操作 |
| `--auto-default` | 由 `android` 或空值提升为 `linux` | Linux A `2f/1e` | 无 | 手动选择、failsafe、充电启动、试运行镜像和未知意图均无操作 |
| `status --json` | 只读 | 只读 | 无 | 返回默认意图、下次目标、原始控制块、警告和回退约束 |
| `next` | 只读 | 只读 | 无 | 仅输出 `openwrt`、`android` 或 `unknown` |

rpcd `act` 只接受 `default_openwrt`、`android_once`、`android_switch`，每次请求必须显式传入 `"confirm": true`。API 返回 `reboot_scheduled: false`，没有调用重启、关机、fastboot、槽位命令或 `systemctl reboot`。

LuCI 视图只通过 `nxboot.status` 与 `nxboot.act` 交互。用户确认后，视图分别以 `default_openwrt`、`android_once`、`android_switch` 调用 `act` 并固定传入 `confirm: true`。收到 `reboot_scheduled: false` 时，界面明确提示用户自行决定是否以及何时重启；页面代码不包含重启或位置刷新调用。状态契约异常时，三个写操作按钮全部禁用。

“默认启动 OpenWrt”按钮在状态合同完整时始终可操作。存在待执行的 Android 单次请求时，重复的 `android_once` 按钮被禁用；“默认启动 OpenWrt”仍可用于取消该单次请求并重新武装 Linux A，确认框会说明取消语义；“切换默认启动为 Android”保持可操作。固定控制记录、默认意图、下次目标、Android B 保留、Linux A `successful=0`、自动返回、自动重启和 helper 警告都在页面中可见。首次读取状态期间界面显示“正在读取状态”并禁用写按钮，只有收到异常合同后才显示“合同异常”。

## 单次 Android 的返回边界

`android-once` 已实现“保留 OpenWrt 默认意图并把下一次启动指向 Android B”。跨 Android 返回 OpenWrt 仍依赖 Android 侧的返回代理。现有上游公共实现没有提供从 OpenWrt A 进入 Android B 后自动恢复 Linux A 的 Android 代理，现有 LK 与 `misc` 两槽记录也缺少这条反向交接。

因此本实现明确报告 `automatic_return: false` 和 `return_contract: android_handoff_required`。API 不会把持久默认改为 Android，也不会宣称 Android 启动后会自动回到 OpenWrt。Android B 页上存在 `/run/e5linux/android-once` 时，`--rearm` 返回 `android_once_pending` 并保留标记。若同一运行态的后续 OpenWrt 现场观察到 Linux A 页并仍有该标记，`--rearm` 会消费标记并重新武装 A；真正重启会清空 `/run`，所以这条同会话恢复路径不能充当跨 Android 的自动返回。

这项边界必须在后续实机验收中单独判定。若验收要求“从 OpenWrt 发出请求，进入 Android 一次，随后无需用户操作自动回到 OpenWrt”，当前范围仍缺 Android 侧交接实现与真机证据。

## 事务和页内保护

每次写入遵循相同顺序：

1. 获取 `flock` 锁，读取 `misc` 首个 4096 字节页。
2. 检查当前控制记录属于 NX302J 允许的固定记录集合，角色冲突或未知记录直接拒绝。
3. 在临时页中将 `0x800..0x81f` 替换为固定 32 字节模板，其余 4064 字节保持不变。
4. 在默认意图目标目录内创建 backup 与 candidate 临时文件，确保与目标处于同一文件系统；保存并校验旧默认意图，写入并校验候选意图。同步候选文件和备份时优先使用 `fsync FILE`。检测到 `fsync` 后，其失败直接中止，不再用其他同步命令掩盖；系统没有 `fsync` 时才尝试 `sync -f FILE`，最后回退到全局 `sync` 并传播其失败状态。
5. 使用 `dd bs=4096 count=1 conv=notrunc` 写回完整的首个 4096 字节页，执行 `sync` 并用 `dd bs=4096 count=1` 回读比较。
6. 再次校验候选意图后，使用同目录 `mv -f` 原子 rename 覆盖默认意图，同步目标目录并回读。任一步失败时保留或原子恢复旧默认意图，并恢复旧页；锁随进程退出释放。

默认意图恢复优先使用同目录备份文件原子 rename 覆盖目标；原目标不存在时删除新文件，并同步父目录。恢复路径不再从 `/run` 临时目录跨文件系统 `mv`，也不直接 `cp` 覆盖目标。页回滚复用相同页写入函数，`misc` 从不接受 `bs=1`、整分区覆盖或 `seek=2048` 写入。

`status` 和 `next` 不创建默认意图目录。intent 必须仅包含可识别的单行值，额外内容或非普通文件视为 `unknown`；`android-once` 标记必须是固定内容、非符号链接的普通文件，损坏标记不会继续被计为待处理请求。

HUP、INT、TERM 由独立 trap 转为非零退出，再由 EXIT trap 在删除临时文件前按当前事务阶段执行回滚：意图 rename 可能已发生但变量尚未更新时，通过候选文件是否仍存在判断并恢复 backup；页写入已开始但尚未提交时恢复原 4096 字节页；`android_once` 在页未恢复成功时保留标记与手动标记。提交点之后收到信号保留已经持久化的新状态，避免破坏已确认事务。锁随进程退出释放。

## 离线回归

在仓库根目录运行：

```powershell
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/boot-compat -p "test_*.py" -v
```

测试只操作系统临时目录中的普通文件。覆盖内容包括固定模板 CRC 和 SHA256、A/B 角色、页内其余字节保持、4096 字节 `dd` 审计、锁竞争、分区写失败、回读失败、默认意图临时文件位于目标目录、跨文件系统旧实现拒绝、`fsync`/`sync -f` 可用方案与严格失败传播、候选文件或父目录同步失败时保留旧意图和旧页、坏 CRC/截断/零长度控制文件、损坏或不可清理的一次性标记、损坏与非普通 intent、只读状态无目录副作用、失败保留原目标、rename 后校验失败原子恢复、页写入/意图 rename/一次性标记/提交后信号注入、成功后回读、一次性 Android 标记失败、失败后的恢复、`--rearm` 门控、60 秒自动默认门控、历史 A 成功位警告、rpcd 固定允许列表、LuCI 菜单/ACL/视图契约、禁止重启和真实分区路径，以及与 `nxbootpolicy.py` 的策略一致性。

Node 夹具会执行 `nxboot.uc` 的 `list`、`status` 与 `act` 分支，模拟 `fs.popen`、布尔 JSON、混合 stderr、非零退出、缺失 helper、固定控制记录和越权字段；另一夹具执行 `boot-default.uc` 的实际门禁、截止时间计算、单次 `--auto-default` 调用和失败不重试。LuCI 夹具直接执行 `switch.js` 的 `statusProblem()`、`writeAllowed()`、`actionProblem()` 和初始渲染，验证加载态不误报合同异常、普通状态可操作、Android 单次待处理时仅禁用重复单次请求、合同异常时禁用全部写操作。

无重启状态机矩阵覆盖两种持久意图、五种允许的控制记录和一次性标记，逐项核对 `next_boot`、`pending_android_once`、`reboot_required`、`linux_successful=false`、`android_b_preserved=true`、`automatic_return=false` 与无写入副作用；另有固定五种控制记录的完整转换周期，依次验证 `--rearm`、`android-once`、`default-openwrt` 取消、`android-switch`、清理会话手动标记后的 `--auto-default` 和第 4 步均不设置 Linux 成功位。RPC 测试把真实 helper 的三个操作回复和后续状态交给 `nxboot.uc` 合同校验，并拒绝单次请求指向 Linux A 页或 Android 默认意图的矛盾状态。S99/stub/守卫测试验证服务与 `stage.py` 生成文本一致、stub 对六种旧调用均退出 1 且无输出、180 秒守卫仍由 init 独占回退，并要求 `/run/stay` 与当前 boot ID 的健康标记。

Windows 主机使用 Git for Windows 自带的 POSIX `sh` 运行 shell 测试。Linux 和 OpenWrt 目标环境使用系统 `sh`。本机没有真实 `ucode`，Node 夹具不能证明 libucode 解析、rpcd stdin 协议、ubus ACL 或 LuCI 浏览器渲染。这些离线结果也不能代替手机启动、回滚或跨重启验收。

## staging 状态与离线部署清单

`stage-runtime.py` 已列出同一组固定输入和 `etc/init.d/nx-boot-default`。本轮仅在 `boot-compat/` 内修改 helper、测试和本文档，没有通过 staging、SSH 或设备命令部署这些修改。`devices/nx302j/stage.py` 与 `luci-align/stage.py` 仍锁定本轮修改前的 helper SHA256；二者位于本次写入边界之外，统一构建前必须由对应所有者更新固定哈希。

部署前必须在主机侧核对以下 LF 归一化 SHA256 和模式。`S99nx-boot-default` 是相对符号链接，`mu300-next-boot` 必须保持拒绝 stub，不能用旧完整版覆盖。

| 目标路径 | 模式 | SHA256 / 链接目标 |
|---|---:|---|
| `usr/libexec/nx-boot-compat/nx-next-boot` | `0755` | `851890c5abf6d30349075287aa24619b6a3aa8954c61c37f955d5260001ef3f5` |
| `usr/libexec/nx-boot-compat/nxboot.uc` | `0644` | `a7aacbc9dc6684a3ab0d4fc7b61921fee0849a50f74503d9a7b651a494c6961a` |
| `usr/libexec/nx-boot-compat/boot-default.uc` | `0644` | `d658f475a33b73f040322a0e8add293670ad566c5ec9ce1ea4fed129d7f2f33a` |
| `usr/libexec/rpcd/nxboot` | `0755` | `c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432` |
| `usr/share/luci/menu.d/luci-app-nxboot.json` | `0644` | `28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e` |
| `usr/share/rpcd/acl.d/luci-app-nxboot.json` | `0644` | `e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5` |
| `www/luci-static/resources/view/nxboot/switch.js` | `0644` | `7c84d28ce7f5b6ebce20ba857b192c77a7f33e5be3d1a761b2d356695bba8353` |
| `etc/init.d/nx-boot-default` | `0755` | `8b99a5e604db9cb35ba65bd51e49b5cd85de927cdc16c73fe3a90abe920da25d` |
| `etc/rc.d/S99nx-boot-default` | 相对链接 | `../init.d/nx-boot-default` |
| `opt/mu300/bin/mu300-next-boot` | `0755` | `08f3065befaea84b79bbf0227802d8a9a0a86c79ed776137d794c0d681f852b4`，内容必须为拒绝 stub |

离线部署步骤需要单独授权后执行。先备份将被替换的现有文件并记录设备侧 SHA256，再只读确认 GPT、`misc` 首 4096 字节页、默认控制块、Android B 和当前 boot ID。文件核对通过后安装上表条目，重载 rpcd，并让 LuCI/uhttpd 重新读取菜单、ACL 和静态视图。部署过程不得修改 `/run/stay`、`/run/.trial-guard/*`、`boot_b`、Linux A 成功位或槽位属性，也不得自动重启。

## 需单独授权的跨重启实机验收

本轮已在当前 OpenWrt 会话完成默认目标设置，没有安排重启。项目启动链仍保留 Android B 回退。下列行为都尚无实机证据，每一步都需要单独授权。

1. 授权部署后，核对上表十个入口，重载 rpcd/LuCI，并确认保存文件没有触发重启。
2. 授权一次受控重启，只验证 Linux A 启动、USB SSH、S99 执行和 `--rearm`。必须确认 A 控制模板恢复为 `2f/1e`，A/B 的 `successful` 仍为 0，helper 报 `linux_successful=false`、`android_b_preserved=true`、`reboot_scheduled=false`。
3. 单独授权验证 `default_openwrt`、`android_once` 和 `android_switch`。每次操作只接受允许的控制记录，RPC 只返回 `reboot_required`，不能自行重启或永久切 A。
4. 单独授权验证 WebUI 的 rpcd stdin、ubus ACL、LuCI 菜单和浏览器渲染。离线 Node/DOM 夹具不能替代这项验收。
5. 单独授权验证 180 秒守卫。超时前检查 `/run/stay`、screen-recovery 健康标记和当前 boot ID，超时后确认只发生一次既有守卫路径的强制回退，再读取 Android B 控制记录和 pstore。
6. 单独评估并授权跨 Android 自动返回实验。当前 `automatic_return=false`，没有 Android 侧持久交接，因此不能把单次 Android 请求描述成完整往返流程。
