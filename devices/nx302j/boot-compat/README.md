# NX302J 启动兼容层

本目录包含 NX302J 启动控制代码、rpcd/LuCI 适配和离线测试。2026-12-18 的真机快照仍只有旧私有 auto-default 服务与 `/usr/libexec/nx-boot-compat/boot-default.uc`；当前源码已收敛为 `/etc/init.d/e5-boot-ok` 和 `e5-linux@e12e6b0` 的上游 `unisoc-boot-default`、`boot-default.uc`、`boot-temporary.uc`。2026-12-21 的离线增量没有写入设备，也没有重启、部署、切槽或提交。

## 2026-12-21 离线增量：Android 自动返回与 180 秒健康门禁

本次在 `boot-compat` 内补齐三组独立组件。2026-12-22 复核确认下列 8 个文件和 `S20nx-trial-guard`、`S21nx-handoff-sync` 两个启动链接已经并入 `devices/nx302j/stage.py`，并包含在 `f21f5e9` 干净 root 中。2026-12-23 已在 `e63708e` 候选上完成 `android_once` 跨重启自动返回和真实 `nx-trial-guard` 180 秒超时回退验收，证据见父仓库 `docs/30-hardware/NX302J-Android返回与180秒健康门禁复验-20261223.md`。

| 组件 | 作用 | 关键安全边界 |
|---|---|---|
| `root/usr/libexec/nx-boot-compat/nx-handoff-sync` | 在 OpenWrt 运行期观察 `/run/e5linux/android-once`，把一次性请求镜像为 Linux 根上的 `/etc/e5linux/android-once`，并分配 `request_id` | 默认意图改为 Android 时清理镜像；损坏或符号链接请求不落盘；不修改启动控制页 |
| `root/usr/libexec/nx-boot-compat/nx-trial-guard` | 从内核启动时间计算 180 秒截止时间，只接受当前 boot ID 的屏幕健康标记；健康成立时退出并保持 `/run/stay`，超时则校验并写入 Android B 模板后重启 | `/run/stay` 和独立 SSH 管理不能让门禁通过；未知控制块或回读失败不重启；只替换 `misc[0x800:0x820]` 32 字节并保留同页其余 4064 字节 |
| `android-return/` Magisk 模块源 | Android B 启动完成后只读挂载 `/dev/block/sda77` 或 `e5root`，校验 `android-once` 持久请求与 `default-boot=linux`，写回 Linux A `2f/9e` 有界模板并重启 | 不写 boot_b、不修改默认意图、不标记 Linux A 成功；`request_id` 写入 Android 数据侧 `consumed`，防止健康失败回退 Android 后形成重启循环 |

`root/usr/libexec/nx-boot-compat/nx-handoff-sync` 与 `nx-trial-guard` 分别由 `S21nx-handoff-sync`、`S20nx-trial-guard` 启动。主 `stage.py` 的 `BOOT_COMPAT_FILES` 已包含这些文件，`stage_extra.py` 继续作为离线增量安装和幂等检查入口。当前 `nx-next-boot`、`nxboot.uc` 与 `e5-boot-ok` 的既有固定哈希未改动。

Android 侧模块目录包含 `module.prop`、`customize.sh`、`service.sh`、`nx-android-return.sh`。`nx-android-return.sh` 的测试模式只通过 `NX_ANDROID_RETURN_TEST_*` 环境变量使用普通文件夹具；生产模式固定使用 `_b` 槽、`NX302J` 型号、`ums9620_2h10` 板型和真实块设备路径。`request_id` 在控制页写入并完整回读匹配后才持久化到 `/data/adb/nx302j-boot-return/consumed`，然后才调用 Android 的 `reboot`。

离线回归由 `test_boot_return.py` 覆盖，包含镜像创建/清理、符号链接拒绝、健康标记校验、180 秒超时回写 Android B、未知控制块拒绝、Android 端去重和失败回读恢复。`boot-acceptance/` 已同步增加持久 handoff 与 Android agent 证据字段；2026-12-23 已在 `e63708e` 真机上完成 Android 侧 Magisk 模块自动返回和 180 秒到点回退实测。

## 当前证据状态

2026-12-18 最新只读复核（boot ID `26b05348-7e51-49d7-9f9a-f196e75a1a30`）：

- helper `status --json`：`default=openwrt`、`next_boot=openwrt`、`linux_successful=false`、`android_b_preserved=true`、`automatic_return=false`、`pending_android_once=false`、`reboot_scheduled=false`。
- 历史快照中 `/etc/e5linux/default-boot` 为 `linux`，运行槽为 `a`，`misc` 设备为 `/dev/sda3`，当前根挂载为 `/dev/sda77`；`/proc/cmdline` 不含 `e5.openwrt=`。本轮统一使用 `/etc/e5/linux-slot`、`/run/e5linux/misc-dev` 与 `/etc/e5/device-profile`。
- `/run/stay` 存在，`/run/.trial-guard/health-ok` 不存在。当前 `/run/.trial-guard/run` 是旧式 `sleep 180` 后直接 `sync` 与 `reboot -f` 的运行态脚本，缺少 `/run/stay` 和健康标记校验；未发现存活的守卫进程，`/run/.trial-guard/ready` 为残留 PID 记录。
- 当前根缺少 `/etc/init.d/nx-screen-recovery`、`S99nx-screen-recovery` 和健康标记，说明 180 秒健康门禁在当前运行态尚未闭环。
- 旧入口拒绝 stub 已从构建输入删除；`ubus list nxboot` 与 `ubus call nxboot status '{}'` 为 `Command failed: Not found`，rpcd 与 WebUI 尚未部署。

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
| `trial-page.bin[0x800:0x820]` | `5f61000042434142010200002f009e00000000000000000000000000fea6e768` |

## 部署前的真机只读状态（历史快照）

- 主会话将当时的 `nx-next-boot` 构建快照临时上传到 `/tmp`，以 `NX_BOOT_MISC=/dev/sda3` 执行 `status --json`。上传摘要与当时源码一致。真实结果为 `default=android`、`next_boot=android`，控制记录为 Android B `1e/9f`，`linux_successful=false`、`android_b_preserved=true`，没有警告。本轮已移除旧运行态回退，只读取上游 `/run/e5linux/misc-dev`。
- 独立核对历史 `misc` 设备为 `/dev/sda3`，`/dev/block/by-name/misc` 也解析为 `/dev/sda3`。helper 读取当前页使用 `dd bs=4096 count=1`，没有执行写操作。
- 历史 OpenWrt 会话运行于 Linux A，但后续普通重启目标仍是 Android B。此前报告的重启返回 Android 与这份实际控制记录一致。当前项目 helper 尚未安装到运行根。
- helper 统一通过 `/run/e5linux/misc-dev`、`/etc/e5/device-profile` 和可选 `/etc/e5/linux-slot` 校验运行环境。自动默认提升由上游 e12e6b0 的 `unisoc-boot-default` 与 `unisoc/boot-default.uc` 原样承担，NX302J 不再维护私有 `boot-default.uc`。
- 本次没有切槽、改默认意图、写 `misc`、重启或重载网络。USB NCM SSH 及蜂窝 WAN、热点保持运行。

## 固定的 NX302J 槽位与模板

NX302J 固定保留 Android B 和 Linux A。适配代码只接受下表两种模板及已经出现的消耗态记录。

| 用途 | 槽位 | 32 字节控制记录 | 关键字段 |
|---|---|---|---|
| OpenWrt 有界试启动 | A | `5f61000042434142010200002f009e00000000000000000000000000fea6e768` | 后缀 `_a`，A=`2f`（优先级 15、tries 2、successful 0），B=`9e`（优先级 14、tries 1、successful 1，保留 Android B 成功位） |
| Android B 回退 | B | `5f62000042434142010200001e009f0000000000000000000000000039be0c19` | 后缀 `_b`，A=`1e`（优先级 14、tries 1、successful 0），B=`9f`（优先级 15、tries 1、successful 1） |

Linux A 的 `successful` 位始终保持为 0。新的 Linux A 模板保留 Android B 的 `successful=1`；旧版 `2f/1e` 与 `1f/1e` 控制块继续只读兼容，重新武装时迁移到 `2f/9e`。历史 `9e/9f` Android 记录可以只读识别并给出警告，新写入不使用该记录。

## 上游公共实现复用

实现按 Changxing 60 实际发行路径的公共组件对齐，目标文件均在 `e5-linux` 上游树中可追溯。

| 本目录实现 | 上游依据 | 保留的行为 |
|---|---|---|
| `default-openwrt` | `rootfs/overlay/opt/e5/e5-next-boot` 的 `linux` | 保存默认启动意图，写入 Linux A 有界试启动记录，满 60 秒或明确选择后自动提升，Linux 不标成功 |
| `android-switch` | `e5-next-boot` 的 `android`、LuCI `os android`、`boot-temporary.uc` | 保存 Android 默认意图并写入 Android B 回退记录。上游会安排重启，本层返回 `reboot_required: true` 并禁止自己调用重启 |
| `android-once` | 信息屏 `android_once` 与 `e5-next-boot android` 的接口语义 | 写入 Android B 记录并保留 OpenWrt 默认意图。上游信息屏实际把 Android 持久设为默认，本层单独提供不改变默认意图的请求状态 |
| `--rearm` | `e5-next-boot --rearm`、`nx-boot-ready` | 仅在默认意图为 OpenWrt 且 health-ok 或独立 SSH 管理通道成立后重新写入 Linux A 记录；不设置成功位 |
| `S99e5-boot-ok` | 上游 `e5-boot-ok` | 仅解析 `misc`、校验 helper 状态并启动一次性 auto-default 实例；清除首启 `sd-trial`/`part-trial` 标记；不在 S99 调用 `--rearm` |
| `--auto-default` | 上游 `unisoc-boot-default`、`unisoc/boot-default.uc` | 原样复用 e12e6b0 的 60 秒截止定时器与提升逻辑，不使用 NX 私有实现 |
| `S99nx-boot-ready` | `stage.py` 的 `BOOT_READY_PROGRAM` | 无 `/run/.trial-guard/run` 时也等待当前 boot_id 的 `health-ok`，或等待 `usb0` up、`usb0` 属于 `br-lan`、`br-lan` 有 global IPv4、`dropbear` 运行四项同时成立；成立后才写 `/run/stay`、终止旧守卫并调用 `/opt/e5/e5-next-boot --rearm` |
| 事务、锁、备份与回读 | `e5-next-boot`、`boot/tests/boot-slot-roles.py`、上游启动合同测试 | 使用同一把 `flock` 锁，保存旧意图和旧页，目标目录内 `mktemp`、写入、`fsync`、原子 rename；同步失败不继续提交，失败时恢复旧页和旧意图 |
| 只读策略交叉校验 | `devices/nx302j/boot-compat/nxbootpolicy.py` | `2f/9e` 与兼容的 `2f/1e` 通过 `trial_ready`，`1e/9f` 通过 `android_template_ready`，历史 `9e/9f` 产生 A 成功位警告。模块来自父仓库 `tools/nx-display/nxbootpolicy.py`，仓库内保留同字节副本，工作区存在原文件时测试附带一致性断言 |

上游 `e5-next-boot` 与旧 NX 脚本直接对分区使用 `dd bs=1 seek=2048`。本目录改为完整 4096 字节页读取、修改和回写，并保留页内其余字节。

## 文件

| 路径 | 作用 |
|---|---|
| `root/usr/libexec/nx-boot-compat/nx-next-boot` | 事务型启动控制 helper。所有 `misc` 读写都使用 `dd bs=4096 count=1`；默认意图在目标目录内创建同文件系统临时文件，经 `fsync`/`sync`、内容校验和原子 rename 安装；HUP/INT/TERM 以非零状态退出并在删除临时文件前回滚未提交的页与意图；`e5.openwrt=` 试运行镜像上拒绝 `--rearm`，避免在上游试运行生命周期内补充 A 槽 tries |
| `root/usr/libexec/nx-boot-compat/nxboot.uc` | rpcd 兼容 API 对象，只允许固定的三个操作并要求 `confirm: true`；逐字段校验 helper 返回，重复单次请求的错误文案指向“取消待执行请求”的实际入口 |
| `root/etc/init.d/e5-boot-ok` | S99 规范服务源文件，校验 `misc` 和 helper 状态后启动上游一次性 auto-default 实例，并清除首启 `sd-trial`/`part-trial` 标记；不在健康门禁前重新武装 |
| `root/usr/libexec/rpcd/nxboot` | rpcd 入口 shim |
| `root/usr/share/luci/menu.d/luci-app-nxboot.json` | LuCI 菜单入口 `admin/system/nxboot`，指向 `nxboot/switch` 视图 |
| `root/usr/share/rpcd/acl.d/luci-app-nxboot.json` | LuCI ACL，仅允许读取 `nxboot.status` 和写入 `nxboot.act` |
| `root/www/luci-static/resources/view/nxboot/switch.js` | 启动切换视图：显示默认意图、下次目标、Android B 保留、有界试启动与返回限制，确认后调用三种固定操作，不自动重启 |
| `root/usr/libexec/nx-boot-compat/nx-handoff-sync` | 把 `/run` 中的一次性 Android 请求持久镜像到 Linux 根，并为 Android 返回代理写入唯一 `request_id` |
| `root/etc/init.d/nx-handoff-sync` | `START=21` 的 procd 常驻服务，运行上述 handoff 镜像守护 |
| `root/usr/libexec/nx-boot-compat/nx-trial-guard` | 180 秒健康门禁与 Android B 回退；只接受当前 boot ID 的屏幕健康标记，超时前校验 4096 字节 `misc` 页并安全写入 32 字节回退模板 |
| `root/etc/init.d/nx-trial-guard` | `START=20` 的一次性 procd 服务，启动健康门禁 |
| `android-return/nx-android-return.sh` | Android B 侧自动返回代理；读取 Linux 根持久请求，去重后写回 Linux A 有界模板并重启 |
| `android-return/service.sh`、`module.prop`、`customize.sh` | Magisk 模块入口、身份和安装校验；安装本身不改任何启动控制 |
| `stage_extra.py` | 独立于共享 `devices/nx302j/stage.py` 的离线增量安装和幂等检查入口 |
| `test_boot_compat.py` | 在临时普通文件上的事务、信号/故障注入、状态机矩阵、RPC/LuCI 策略、ucode 执行和静态安全回归 |
| `test_boot_return.py` | handoff 镜像、180 秒健康门禁、Android 返回代理和 `stage_extra.py` 的离线回归 |
| `ucode_rpc_harness.cjs` | Node 夹具，执行 `nxboot.uc` 的 `list`、`status` 与 `act` 分支 |

`root/usr/...`、`root/www/...` 与 `root/etc/...` 表示构建/部署输入布局。`devices/nx302j/stage.py` 和 `stage-runtime.py` 的 `BOOT_COMPAT_FILES` 均列出同一组 7 个固定输入，其中包含 `etc/init.d/e5-boot-ok`。`stage.py` 在离线 staging 中启用 `S99e5-boot-ok -> ../init.d/e5-boot-ok`，并且只按精确路径和已知内容清理已退役的 `S99nx-boot-default`、`etc/init.d/nx-boot-default` 与 `usr/libexec/nx-boot-compat/boot-default.uc`；未知占用直接拒绝。上游 `unisoc-boot-default`、`unisoc/boot-default.uc` 与 `unisoc-modem/boot-temporary.uc` 由 `UPSTREAM_E5_FILES` 原样进入根目录，统一为 LF 后与 e12e6b0 Git blob 字节一致。

## 开机生命周期

1. `default-openwrt` 保存 `linux` 意图并写入 Linux A 的 `2f/9e` 有界模板。它不会重启，也不会设置 A 的成功位，同时保留 Android B 的 `successful=1`。
2. S99 服务先通过 E5 存储解析器定位 `misc`，并把目标写入 `/run/e5linux/misc-dev` 后导出给 helper。缺少 `/usr/lib/e5/storage.sh` 或存储解析结果时服务失败关闭，不借用旧运行态路径。
3. 服务先用 `status --json` 验证控制块。未知记录或角色冲突不会进入写入路径。
4. `e5-boot-ok` 以 procd 一次性实例启动 `/usr/bin/ucode /usr/libexec/unisoc-boot-default /opt/e5/e5-next-boot /etc/e5linux/default-boot`。正常 OpenWrt 满上游 60 秒截止时间后，`--auto-default` 可把显式的 Android 或空意图提升为 OpenWrt，并沿用同一事务。
5. `e5-boot-ok` 不在 S99 提前执行 `--rearm`。独立的 `nx-boot-ready`（`S99nx-boot-ready`）等待当前 boot_id 的 `/run/.trial-guard/health-ok`，或等待独立管理通道四项条件同时成立：`/sys/class/net/usb0/operstate` 为 `up`；`/sys/class/net/br-lan/brif/usb0` 存在或 `/sys/class/net/usb0/master` 指向 `br-lan`；`ip -4 -o addr show dev br-lan scope global` 非空；`pidof dropbear` 成功。即使不存在旧 `/run/.trial-guard/run` 也执行同一健康等待。条件成立后才创建 `/run/stay`、终止旧 c13 守卫并通过 `/opt/e5/e5-next-boot --rearm` 重新武装 Linux A。
6. `--rearm` 只在持久意图为 OpenWrt 且当前不是 `e5.openwrt=` 试运行镜像时把本次消耗后的 A 记录恢复到 `2f/9e`。A 的 `successful` 仍为 0，Android B 的 `successful` 保持为 1；失败时 LK 可耗尽 A 的 tries 并回到 Android B。
   - `e5.openwrt=` 试运行镜像的 `--rearm` 返回 `changed:false, reason:"trial_image"`，不清除一次性标记，也不补充 A 槽 tries。
   - `nx-next-boot`、`nxboot.uc` 与 `e5-boot-ok` 不创建健康标记也不调用重启；独立的 `nx-trial-guard` 只读取当前 boot ID 的健康标记，超时才执行校验后的 Android B 回退。`nx-boot-ready` 继续负责健康成立后的 `/run/stay` 和 `--rearm`。
7. 如果根没有到达 S99、状态校验失败、健康等待失败或 `--rearm` 失败，A 不获得新的尝试次数。LK tries 回退、e5 上游 init 的试运行回退和 Android B 的 `9f` 成功位均保持原契约。

`/run/openwrt-boot-manual` 只覆盖当前启动。`default-openwrt`、`android-switch` 或 `android_once` 在当前系统创建它，同一启动上的自动提升因此被阻止；断电重启清空 `/run` 后，持久意图文件仍决定下一次行为。一次性 Android 标记位于 `/run/e5linux/android-once`，同样属于 tmpfs；新增 `nx-handoff-sync` 会把它镜像到 Linux 根的 `/etc/e5linux/android-once`，供 Android 返回模块跨重启读取。若控制页仍为 Android，`--rearm` 返回 `android_once_pending` 并保留标记。

## API 契约

`nx-next-boot` 支持以下调用。写入操作都先取得 `/run/openwrt-default-boot.lock`，锁竞争时返回 `boot control busy`。物理实现保留在 `/usr/libexec/nx-boot-compat/nx-next-boot` 供固定哈希与验收；规范命令入口 `/opt/e5/e5-next-boot` 指向该实现，`/usr/bin/e5-next-boot` 指向 `/opt/e5/e5-next-boot`。`e5-boot-ok`、`nx-boot-ready`、`nxboot.uc`、`screen_boot_control.py`、`nxoverview.py` 和原生屏幕设置都通过规范入口调用。上游 `action` 与 `boot-temporary.uc` 调用的 `e5-next-boot android` 映射为 NX 的 `android-switch` 持久切换；NX `android-once` 仅由 `nxboot` RPC 与信息屏启动控制使用，保持持久默认 OpenWrt。

| 调用 | 持久默认意图 | `misc[0x800:0x820]` | 再启动 | 返回要点 |
|---|---|---|---|---|
| `default-openwrt` / `linux` | `linux` | Linux A `2f/9e` | 不自动重启 | `persistent_default=openwrt`，`linux_successful=false`，`reboot_required=false` |
| `android-switch` / `android` | `android` | Android B `1e/9f` | 由调用方决定 | `android_b_preserved=true`，`reboot_required=true`，`reboot_scheduled=false` |
| `android-once` | 保持 `linux` | Android B `1e/9f` | 由调用方决定 | `android_b_preserved=true`，`pending_android_once=true`，helper 自身 `automatic_return=false`、`return_contract=android_handoff_required`；Android 返回由独立模块完成 |
| `--rearm` | 仅 `linux` 时执行 | Linux A `2f/9e` | 无 | 默认意图为 Android 时无操作。存在一次性 Android 请求且控制页仍为 Android 时无操作 |
| `--auto-default` | 由 `android` 或空值提升为 `linux` | Linux A `2f/9e` | 无 | 手动选择、failsafe、充电启动、试运行镜像和未知意图均无操作 |
| `status --json` | 只读 | 只读 | 无 | 返回默认意图、下次目标、原始控制块、警告和回退约束 |
| `next` | 只读 | 只读 | 无 | 仅输出 `linux`、`android` 或 `unknown`（与上游 `e5-next-boot next` 词法一致，供信息屏 `settings.uc next_boot()` 使用；`status --json` 的 `next_boot` 仍为 `openwrt`/`android`） |

rpcd `act` 只接受 `default_openwrt`、`android_once`、`android_switch`，每次请求必须显式传入 `"confirm": true`。API 返回 `reboot_scheduled: false`，没有调用重启、关机、fastboot、槽位命令或 `systemctl reboot`。

LuCI 视图只通过 `nxboot.status` 与 `nxboot.act` 交互。用户确认后，视图分别以 `default_openwrt`、`android_once`、`android_switch` 调用 `act` 并固定传入 `confirm: true`。收到 `reboot_scheduled: false` 时，界面明确提示用户自行决定是否以及何时重启；页面代码不包含重启或位置刷新调用。状态契约异常时，三个写操作按钮全部禁用。

“默认启动 OpenWrt”按钮在状态合同完整时始终可操作。存在待执行的 Android 单次请求时，重复的 `android_once` 按钮被禁用；“默认启动 OpenWrt”仍可用于取消该单次请求并重新武装 Linux A，确认框会说明取消语义；“切换默认启动为 Android”保持可操作。固定控制记录、默认意图、下次目标、Android B 保留、Linux A `successful=0`、自动返回、自动重启和 helper 警告都在页面中可见。首次读取状态期间界面显示“正在读取状态”并禁用写按钮，只有收到异常合同后才显示“合同异常”。

## 单次 Android 的返回边界

`android-once` 仍保留 OpenWrt 默认意图并把下一次启动指向 Android B。上游公共发行没有 Android 侧反向返回代理，本次在 `boot-compat/android-return/` 和两个新增 OpenWrt 服务中补齐离线实现：

1. OpenWrt 侧 `nx-handoff-sync` 观察到 helper 写入的 `/run/e5linux/android-once` 后，在 Linux 根原子写入包含 `request_id` 的 `/etc/e5linux/android-once`。
2. 进入 Android B 后，`nx-android-return.sh` 只读挂载 Linux 根，确认 `default-boot=linux`、持久请求有效且 `request_id` 尚未消费，然后使用 4096 字节 `misc` 页写入 Linux A `2f/9e` 模板，完整回读一致后才写入 Android 侧 `consumed` 并重启。
3. 回到 OpenWrt 后，`nx-handoff-sync` 在 `/run` 无待执行请求时清理持久镜像。若 Linux 启动失败并被 180 秒门禁送回 Android，`request_id` 已经出现在 `consumed`，Android 代理不会再次抢启动，避免循环。

现有 helper 的公开字段仍保持 `automatic_return: false` 与 `return_contract: android_handoff_required`，原因是 `nx-next-boot` 自身不调度重启，且共享 RPC/UI 合同尚未合并修改。自动返回现在由 Android 侧代理完成，`boot-acceptance.py` 会同时核对持久请求、Android agent 安装、Android `sys.boot_completed=1`、新 boot ID 和持久请求清理。模块安装、真实 Android 启动、返回耗时和 Magisk 环境兼容性尚未在真机验证，不能仅凭离线测试标记为已验收。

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

测试只操作系统临时目录中的普通文件。覆盖内容包括固定模板 CRC 和 SHA256、A/B 角色、页内其余字节保持、4096 字节 `dd` 审计、PATH 中 `od` 失效时回退完整 BusyBox、锁竞争、分区写失败、回读失败、默认意图临时文件位于目标目录、跨文件系统旧实现拒绝、`fsync`/`sync -f` 可用方案与严格失败传播、候选文件或父目录同步失败时保留旧意图和旧页、坏 CRC/截断/零长度控制文件、损坏或不可清理的一次性标记、损坏与非普通 intent、只读状态无目录副作用、失败保留原目标、rename 后校验失败原子恢复、页写入/意图 rename/一次性标记/提交后信号注入、成功后回读、一次性 Android 标记失败、失败后的恢复、`--rearm` 门控、历史 A 成功位警告、rpcd 固定允许列表、LuCI 菜单/ACL/视图契约、禁止重启和真实分区路径，以及与 `nxbootpolicy.py` 的策略一致性。上游三文件按 e12e6b0 Git blob 逐字节校验；服务静态测试核对 `e5-boot-ok` 不提前 `--rearm`、不包含成功位或重启调用，并核对旧私有路径只在精确内容与精确链接条件下清理。

Node 夹具会执行 `nxboot.uc` 的 `list`、`status` 与 `act` 分支，模拟 `fs.popen`、布尔 JSON、混合 stderr、非零退出、缺失 helper、固定控制记录和越权字段。LuCI 夹具直接执行 `switch.js` 的 `statusProblem()`、`writeAllowed()`、`actionProblem()` 和初始渲染，验证加载态不误报合同异常、普通状态可操作、Android 单次待处理时仅禁用重复单次请求、合同异常时禁用全部写操作。

无重启状态机矩阵覆盖两种持久意图、五种允许的控制记录和一次性标记，逐项核对 `next_boot`、`pending_android_once`、`reboot_required`、`linux_successful=false`、`android_b_preserved=true`、`automatic_return=false` 与无写入副作用；另有固定五种控制记录的完整转换周期，依次验证 `--rearm`、`android-once`、`default-openwrt` 取消、`android-switch`、清理会话手动标记后的 `--auto-default` 和第 4 步均不设置 Linux 成功位。RPC 测试把真实 helper 的三个操作回复和后续状态交给 `nxboot.uc` 合同校验，并拒绝单次请求指向 Linux A 页或 Android 默认意图的矛盾状态。staging 测试验证 `e5-boot-ok` 与固定哈希一致、只启用 `S99e5-boot-ok`、不存在重复 auto-default 服务、旧私有文件按条件清理，确认旧控制核心不创建健康标记、不调用重启，也不抢占上游 init 的试运行回退职责。新增 `test_boot_return.py` 独立验证 handoff 镜像、Android 返回代理和 `nx-trial-guard`。

Windows 主机使用 Git for Windows 自带的 POSIX `sh` 运行 shell 测试。Linux 和 OpenWrt 目标环境使用系统 `sh`。本机没有真实 `ucode`，Node 夹具不能证明 libucode 解析、rpcd stdin 协议、ubus ACL 或 LuCI 浏览器渲染。这些离线结果也不能代替手机启动、回滚或跨重启验收。

## staging 状态与离线部署清单

`stage-runtime.py` 与主 `stage.py` 的 `BOOT_COMPAT_FILES` 均列出同一组 7 个固定输入，其中直接包含 `etc/init.d/e5-boot-ok`，不再生成旧服务。`stage.py` 还通过 `UPSTREAM_E5_FILES` 安装 e12e6b0 的三个上游启动文件，并启用 `S99e5-boot-ok`。之前部署到真机的旧 helper、RPC 与 LuCI 页面早于本轮规范路径收敛，不能作为新 `nxboot.uc`、`e5-boot-ok` 或上游启动文件的部署证据；本轮没有写入设备。

新增的 Android 返回与 180 秒门禁文件包含 8 个普通文件（含 `/usr/share/nx302j/android-return/` 下的 Magisk 模块源）和 2 个自启链接 `S20nx-trial-guard`、`S21nx-handoff-sync`。`stage.py` 已将它们纳入正式 staging，`stage_extra.py` 保留重复执行和 `--check` 能力。`f21f5e9` 干净 root 已回读这些条目，真实 Android 模块安装、跨重启返回和 180 秒回退仍需单独验收。

`nx-next-boot` 的十六进制读取优先调用 PATH 中的 `od`，缺失或执行失败时回退到 `NX_BOOT_BUSYBOX`（默认 `/opt/e5/bin/busybox`）、`/bin/busybox` 与 `/usr/bin/busybox` 的 `od` applet。该回退用于兼容旧根退役 `/opt/mu300` 后遗留的 `/usr/bin/od` 断链；完整 E5 根仍由 `stage.py` 修复 applet 链接到 `/opt/e5/bin/busybox`。

部署前必须在主机侧核对以下 LF 归一化 SHA256 和模式。`S99e5-boot-ok` 是相对符号链接；旧私有服务、旧 auto-default 状态机与旧链接由离线 staging 按已知内容和精确路径清理，未知占用必须拒绝。

| 目标路径 | 模式 | SHA256 / 链接目标 |
|---|---:|---|
| `usr/libexec/nx-boot-compat/nx-next-boot` | `0755` | `f5525730180c7a79f0e498ecb5a555e2b7c71e8f53e7b15c38f731ba74eb1075` |
| `usr/libexec/nx-boot-compat/nxboot.uc` | `0644` | `618b7127b92a44e46ea1e811802162c3689f563530c93452e3c0cd3ea7e6196d` |
| `etc/init.d/e5-boot-ok` | `0755` | `baa57950d13f7b62063bc5556487a5d9e2eb4d9442218299601e6976f2ff2530` |
| `usr/libexec/unisoc-boot-default` | `0644` | `91cf875b5cd7f7cffb9a2e67b839bd6f0e9407fc0cfed8248328f947c63e03e8` |
| `usr/share/ucode/unisoc/boot-default.uc` | `0644` | `f35469b18bd9e60c05c3c66018177fca66b86f4d956903f8932c86b70461b339` |
| `usr/libexec/unisoc-modem/boot-temporary.uc` | `0644` | `2a186dc683a0e164573c2590546062de60b901ac4044ff35166637eb9a16a6b0` |
| `usr/libexec/rpcd/nxboot` | `0755` | `c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432` |
| `usr/share/luci/menu.d/luci-app-nxboot.json` | `0644` | `28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e` |
| `usr/share/rpcd/acl.d/luci-app-nxboot.json` | `0644` | `e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5` |
| `www/luci-static/resources/view/nxboot/switch.js` | `0644` | `cce4222de2ac41c0aa6fc11c5e6a898a03d131fc279e3acc75431ca6787f9698` |
| `etc/rc.d/S99e5-boot-ok` | 相对链接 | `../init.d/e5-boot-ok` |

`e5-boot-ok` 只负责启动上游一次性自动默认提升，不在 S99 提前重新武装；单独的 `nx-boot-ready`（`S99nx-boot-ready`）在当前 boot_id 的屏幕健康标记，或 `usb0` up、`usb0` 属于 `br-lan`、`br-lan` 有 global IPv4、`dropbear` 运行四项同时成立后，才写入 `/run/stay`、取消旧 c13 180 秒定时器并调用规范入口 `/opt/e5/e5-next-boot --rearm`。两者都不标记 Linux A 成功，也不自动重启。

离线部署步骤需要单独授权后执行。先备份将被替换的现有文件并记录设备侧 SHA256，再只读确认 GPT、`misc` 首 4096 字节页、默认控制块、Android B 和当前 boot ID。文件核对通过后安装上表条目，重载 rpcd，并让 LuCI/uhttpd 重新读取菜单、ACL 和静态视图。部署过程不得修改 `/run/stay`、`/run/.trial-guard/*`、`boot_b`、Linux A 成功位或槽位属性，也不得自动重启。

## 需单独授权的跨重启实机验收

本轮已在当前 OpenWrt 会话完成默认目标设置，没有安排重启。项目启动链仍保留 Android B 回退。下列行为都尚无实机证据，每一步都需要单独授权。

1. 授权部署后，核对上表十一个入口，重载 rpcd/LuCI，并确认保存文件没有触发重启。
2. 授权一次受控重启，只验证 Linux A 启动、USB SSH、S99 执行和 `--rearm`。必须确认 A 控制模板恢复为 `2f/9e`，A 的 `successful=0`、B 的 `successful=1`，helper 报 `linux_successful=false`、`android_b_preserved=true`、`reboot_scheduled=false`。
3. 单独授权验证 `default_openwrt`、`android_once` 和 `android_switch`。每次操作只接受允许的控制记录，RPC 只返回 `reboot_required`，不能自行重启或永久切 A。
4. 单独授权验证 WebUI 的 rpcd stdin、ubus ACL、LuCI 菜单和浏览器渲染。离线 Node/DOM 夹具不能替代这项验收。
5. 单独授权验证 e5 上游试运行回退、S99 重新武装和 Android B 控制记录，确认 A 槽未设成功位且失败路径仍回到 Android B。
6. `nx-trial-guard`、`nx-handoff-sync` 与 Android Magisk 模块已进入正式 staging 和安装包。2026-12-22 已修复 `nx-handoff-sync` 在 BusyBox 上使用小数 `sleep` 导致服务退出的问题；2026-12-23 已在 `e63708e` 真机完成 Android B 单次启动自动返回、持久请求清理和真实 180 秒健康门禁到点写入 Android B 后自动返回 OpenWrt 的单变量验收。
