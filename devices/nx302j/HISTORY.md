# NX302J 历史状态记录

本文件保存 2026-12-26 之前的候选与验收叙述，供追溯使用。当前状态见 README.md，完整证据在父仓库 artifacts/acceptance/ 与 docs/30-hardware/。

# 努比亚小牛 NX302J · P720S15

2026-12-24 与畅行 60 共用 linux-lts-e5 6.18.54 基线和 `6.18.54-nx302j-lts3` 内核。
当前真机运行候选 `nx302j-r20261224.001937-gd47f57dd-s0d45397b`（源码
`e5-linux@d47f57ddf372d1e2b9395a44aed3df29d4765763`）。

当前候选完成系统 deep suspend/resume 与显示门控恢复验收。系统休眠会关闭
`sprd-vpu-pd` 并清除 UMS9620 显示门控，而 CCF 引用计数仍为非零，直接通过
`disable`/`enable` 无法把 set 寄存器重新写入。`display-lts.py` 在系统恢复路径直接恢复
`dpu-vsp-eb`、`dpu-eb`、`dsi0-eb` set 位后调用 `sprd_dsi_prepare_glb()`，并保留
普通冷启动/息屏/亮屏的 DPHY-before-DSI 顺序。整机包 SHA256 `3e559ac5…`，官方安装器
`SUCCESS 51.6 s`，`sprd-drm.ko` SHA256 `1b7db363…`，boot_a 前 48 MiB SHA256
`035bae6c…`。真机完成 3 次成功 deep suspend/RTC 唤醒和 3 轮普通息屏/点亮，boot_id
保持 `62496750-b9b7-4c1b-92dd-b341a5538112`，`suspend_stats.success` 0→3；唤醒后
`DSI-1 connected/enabled/On`、六个显示时钟硬件 enable、目标故障计数为 0。真实
`/dev/dri/card0` 截图显示 5G、IPv4/IPv6、`Xiaoniu-OpenWrt`、USB 设备模式与 37% 充电。
随后 6 轮重启回归中 5 轮无异常，第 4 轮 boot
`e3c0dbc6-da8f-49be-86dc-11c274cc8301` 在首启出现 DPU update done、TE ESD 和
DPHY PLL 失败各 1 次并自愈，首启冷启动显示稳定性仍未关闭；结构化结果位于
`artifacts/acceptance/20261224-suspend/coldboot6-summary.json`。
证据位于父仓库 `artifacts/acceptance/20261224-suspend/`，完整记录见
`docs/30-hardware/NX302J-系统休眠唤醒与显示门控恢复验收-20261224.md`。

前序 `84ee404` 候选确认 `sprd-drm.ko` 在 initramfs 阶段由 `/linux-modules` 加载，位置早于
`switch_root`，仅替换持久根模块无法影响首启。此前 H3 在
`dpu_wait_all_update_done()` 前加 20 ms 的实验已证伪。本轮在
`sprd_dsi_encoder_enable()` 的 `sprd_dpu_resume()` 返回后、首次
`sprd_dpu_run()` 之前加入 `mdelay(20)`，并把模块纳入完整 boot/initramfs。
整机包 SHA256 `8f2e318b…`，官方安装器 `SUCCESS 48.7 s`，boot_a 前 48 MiB
SHA256 `bff5d746…`。安装首启与连续 12 轮冷启动全部 PASS，ready 58.11–64.72 秒，
全部日志无 DPU/TE/DPHY/ESD recovery、IRQ 54、hard/soft lockup、panic、OOM 或
NETDEV WATCHDOG。真机锁屏与解锁概览截图、每轮证据和结构化摘要位于父仓库
`artifacts/acceptance/20261224-dpu-exp-delay/`，完整记录见
`docs/30-hardware/NX302J-首启DPU稳定、系统OTA回滚与12轮冷启动验收-20261224.md`。

系统 OTA 差异补丁已完成真实正反路径验收。非法 ID 与错误 ID 均被拒绝，错误请求保留
上传补丁且不修改版本。合法补丁完成 `apply → rollback → apply` 三次跨重启，LuCI 系统
补丁页真实显示目标版本与 325.5 MiB 恢复副本。证据位于
`artifacts/acceptance/20261224-ota/`。当前仍缺签名 HTTPS 更新源、签名校验、卸载、
中断恢复与 `release_ready=true`。

`84ee404` 候选的交互性能与上游差异已再次采样。真实概览/设置页签切换的触摸释放
到目标页可见为 P50 122.5 ms、P95 132.85 ms。激活后 550 ms 窗口记录 107 个 KMS
间隔，P50 17 ms、P95 41.2 ms，10 个超过 33.4 ms。20 秒清醒窗口平均 CPU busy
4.531%，WPE、Cog、Cage 均位于 CPU 4-7 并持有 Panfrost。8088 `/api/status` 60
次回环采样 P50 64.29 ms、P95 116.83 ms。连续动画 FPS 仍未量化，`c13-fps-probe`
当前返回 `NO_DATA`。269 项非音频共享文件中 232 项一致，19 项运行时内容差异已逐项
分类，直接回退会损失的未适配公共文件数量为 0。证据位于父仓库
`artifacts/acceptance/20261224-perf-final/` 与
`docs/30-hardware/NX302J-交互性能量化与19项上游差异复核-20261224.md`。

此前 `e63708e` 的 `android_once` 跨重启自动返回与 180 秒真实健康门禁、`e63708e`
的 JEITA 充电分级、`647d95c` 的 UFI 字段、`2b6ddbd` 的下次重启词法与 `c598f27`
的 BQ256xx 健康解码证据继续保留在 `profile.json` notes 和父仓库各验收目录。

## 设备验证范围

- 原厂 MyOS13.0.21_NX302J_UNI，UMS9620，UFS 4096。Android 保留 B 槽，OpenWrt 从
  `/dev/sda77` 的 `/` 运行。当前启动未出现 IRQ 54 unbalanced enable、hard lockup
  或 NETDEV WATCHDOG；Linux A 仍不写成功位。S99 `e5-boot-ok` 只启动 e12e6b0 上游
  一次性 auto-default 实例，不在健康前重新武装；`nx-boot-ready` 在当前 `boot_id`
  的屏幕健康标记，或 `usb0` operstate 为 `up`、`usb0` 已属于 `br-lan`
  （`brif/usb0` 或 `master` 指向 `br-lan`）、`br-lan` 有 global IPv4、`dropbear`
  运行四项同时成立后，才写入 `/run/stay`、取消旧 c13 定时器并有界重新武装。
- 6.18 已实测 ModemManager 接管模组，5G NR 蜂窝 IPv4/IPv6 与 DNS 可用；SC27xx FGU
  与 BQ256xx 充电节点、40/80 限充和 RPC 回读可用；标准 UCI/wpad 热点默认
  `Xiaoniu-OpenWrt`、5 GHz 信道 149、VHT80；`e5-sms` 收件箱可读；Panfrost、
  Cage、Cog 与 WPE 打开 `renderD128`；UFI-TOOLS 2333 可访问。TD4160 触摸与
  屏幕恢复门禁已完成多轮 Android 返回验收；UFI-TOOLS 运行 e5-linux rootfs Python
  端口与 NX ufi-compat，`/api/ui/fields` 返回标准热点、电池和 USB 字段，强令牌生效。
  真实通话音频、蓝牙耳机链路、真实 UFI Panel APK 写合同与稳定帧率另案量化。
- 7.2.8 的 kbase、VirGL、nx-wlr、显示、触摸、单卡联网、热点及限充记录单独保留。当前版本不可沿用旧验收结果。
- bq256xx 和 sc27xx-fgu 对应 5000 mAh 电池。严禁照搬其他机型充电参数和功放路由。
- **禁止在线卸载 sprd_wlan_combo 或 wcn_bsp**。补丁依据、计数器测试和旧版诊断见[历史记录](history/20261122.md)，其中旧进度已失效。

