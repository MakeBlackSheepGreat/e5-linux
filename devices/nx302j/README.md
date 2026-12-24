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

## 默认内核 6.18.54 离线构建

在 Linux 上使用单独的干净 linux-lts-e5 检出，提交为 `020b970e351eee3887e6caaf2d653926e7086e44`。需要 AArch64 GCC、binutils、主机 C 编译器和内核构建依赖。candidate11 的输入为 candidate10 的完整 6.18 配置。每次准备均从干净树开始。

```sh
git clone --filter=blob:none --no-checkout https://github.com/dikeckaan/zte-ums9620-kernel-5.4.254.git /work/vendor54
python3 devices/nx302j/build-kernel.py --vendor-kernel /work/vendor54 --kernel /work/linux618 --build /work/out618 --base-config /work/candidate10/config --out /work/candidate11 --jobs 14
```

入口复用 41S 构建器、M8 公共平台、UFS、显示、电池和容器校验。使用 `prepare-lts.py` 和 `module-order-lts.txt`。独立准备入口 `prepare-kernel.py` 也使用相同的 LTS 准备器，勿与完整构建重复运行。历史 UFS 流程移至 `prepare-legacy-ufs.py`。两套模块不得混用。

触摸源码取自 b50db5b6224c11db42a246e8fcdaad1e1d59f478 的 touchscreen_v2 和 rose 配置。nx302j_ovt.ko 排在 spi-sprd.ko 之后。输出仅供离线检查，仍缺整机启动包与已验证的回退链路。显示时钟保留 3/3，不能据此确认 TD4160 时序。AW87XXX 和 FSA4480 仅用于满足上游声音模块的链接依赖，不代表本机识别了这两种硬件。禁止将模块热换到 7.2.8。

## 可选的离线板级配置

在 Linux 下对离线根目录运行 `stage.py --root ROOT`。以下两项默认关闭，输入缺失时不要发布相应镜像。

- `--with-audio` 从该根的 lib/firmware 读取本机 nx302j-audio_route.xml、nx302j-audio_pga.xml、nx302j-audio_config.xml、codec.xml，生成语音路由、媒体音量与 UCM。驱动和实机声学验证仍需单独完成。
- `--with-bluetooth PSKEY_INI RF_INI BTMAC_TXT` 接受同一台 NX302J 的 bt_configure_pskey.ini、bt_configure_rf.ini 或成对的 _aa 变体以及本机地址文件。调用上游打包器生成 176 和 252 字节的 Marlin3Lite 固件。仅在确认板型、变体和地址来源后使用。格式检查无法确认物料来源。不要分发带本机地址的产物。

## 离线回归

在 e5-linux 根目录运行以下命令。

    python -B -X utf8 -m unittest discover -s devices/nx302j -p 'test_*.py'

profile.json 的 verified 只表示单项证据。编译、部署、整机启动、用户体验及发布验收各自独立。

## USB 网络所有权与首次启动默认

- `stage.py` 安装 NX302J 专用的 `etc/hotplug.d/iface/10-e5-usb0`。该脚本以上游
  e12e6b0 版本为基线，唯一差异是在挂桥前无条件执行
  `ip link set dev usb0 up`；没有 `ip link ... down` 路径，netifd 继续持有空桥。
- `UPSTREAM_E5_FILES` 原样安装 `92-e5-default-boot`、
  `95-disable-ap-uapsd`、`95-e5-sms-forward`、`96-e5-usb-ipv4` 与
  `98-e5-lan-address`。`90-e5`、`91-e5-wireless`、`93-e5-luci` 不进入 NX 安装集，
  离线根中与上游字节完全相同的旧副本会被移除；`94-e5-bluetooth` 仍由蓝牙 staging
  单独管理。
- `90-e5-nx302j-network` 保留已有用户字段，将 `br-lan` 设为
  `bridge_empty=1`、删除 netifd `ports`、固定 NX MAC，并设置 LAN
  `192.168.77.1/24` 与 `ip6assign=64`。WAN 缺失或仍为默认 OpenWrt 占位时建立
  ModemManager `unisoc-sipc` 配置；已有 APN、认证字段和自定义 WAN 保持原值。
  成功后写入 `/etc/e5/configured.network`。
- `98-e5-nx302j-wireless` 不覆盖已有自定义无线配置。干净根没有
  `/etc/e5/install.conf` 的 `E5_WIFI_KEY` 时不创建热点并保持 radio disabled；
  提供密钥后才生成 `Xiaoniu-OpenWrt`、5 GHz 信道 149、VHT80、WPA2+CCMP 与
  `uapsd=0`。

## E5 主线收口

当前生产 staging 以 `e5-linux` 上游 `e12e6b0` 和 `devices/changxing60/` 的
实际组件为唯一基准，直接复用 `devices/t551m/ui.py`、`devices/e5/stage.py`
和 `openwrt/luci-app-t551m/` 安装的公共 `mu300dash`、`e5status`、
`e5-charge`、`e5-cpu`、`e5-nv`、`e5-sms`、`device-usb`、标准 UCI
`hotspot.uc`。上游公共实现本身仍保留 `mu300`/`mu300dash` 内部命名，NX302J
不再创建同名私有替代实现。

上游信息屏 `/api/qr` 依赖 `/usr/bin/qrencode`。`stage-runtime.py` 将该文件列为
必需运行依赖，缺失时拒绝候选部署，避免热点页在运行时退化为二维码加载错误。
上游 `/api/sms-read` 调用 `e5-sms-notify read`，因此 `/usr/bin/e5-sms-notify`
必须指向 `/usr/libexec/e5-sms-notify`。`stage-runtime.py` 会自动把旧的 NX
只读 `test` 包装器迁移为该上游软链接，并拒绝未知文件覆盖。

已删除的 NX302J 私有兼容层：

- `dash-compat/`、`cpu-compat/`、`panel-pin/`、`panel-status/`、
  `rpc-compat/`、`sms-compat/`、`usb-compat/` 和 `vendor/mu300/`
- `overlay/call-notify`、`overlay/usr/libexec/rpcd/e5-cpu`、重复的
  `overlay/e5-sms-send`
- `mu300-charge` RPC/ACL/锁/状态别名、旧 `/opt/mu300/bin/mu300-next-boot`
  stub 和 `/run/mu300` 启动路径
- `hotspot-bridge.uc`、旧独立 hostapd `hotspot.uc`、
  `hotspot-ufi.uc`、`nx_hotspot.py` 和新旧 Wi-Fi 审计兼容脚本
  `wifi-align/`、`wireless-uci-align/`、`wifi-sleep-stage.py`、
  `wifi-sleep-cli.uc`，以及旧 LuCI 注入 `nxhotspot`、`hotspot-rpc.uc`、
  `nx-hotspot.js`、`luci-app-nx-hotspot.json`

NX302J 板级仍保留的必要适配仅有：`overlay/e5-sms-receive` 的空卡错误归一化、
`charge-patches/` 的 BQ256xx/SC27xx 驱动修复、`charge-rpc/` 的 BQ256xx
策略与启动门控、`nv-compat/` 的只读 NV 安全边界、`boot-compat/` 的 Linux A
有界试启动与 Android B 回退，以及屏幕、触摸、PWM 背光和 UFI 设备聚合器。

热点与信息屏边界按上游所有者拆分：`/usr/libexec/unisoc-modem/hotspot.uc`
保持 `e5-linux@e12e6b0` 的 23 行 `config/set` 原字节，上游 `dash.uc` 与
`/usr/share/e5-infoscreen/api.uc` 不再由热点 staging 改写；NX302J 的
`snapshot`、`update`、`ufi_fields`、`ufi_action`、`runtime`、`status` 和
`sleep` 扩展位于独立板级模块 `/usr/libexec/nx302j/hotspot-uci.uc`。LuCI
无线页面直接使用上游 `wireless.js`、标准菜单和 ACL，不再伪造 `wlan0` 或
注入额外管理页。旧
`/opt/nx-e5/nx-hotspot.uc` 已无活动消费者，不作为新运行路径依赖。

## SELinux 能力对齐

2026-12-18 审计确认：`candidate13` 与 `candidate14` 的完整配置相同，均未编译 SELinux、AUDIT、SECURITYFS 或 SECURITY_NETWORK，`CONFIG_LSM` 也不含 `selinux`。USB NCM SSH 只读复核时设备正在运行 NX302J Linux c13，`boot_id=a809bbfa-1843-4c2f-b964-a0dc7219577d`，运行配置与 candidate13/14 相同；`/sys/fs/selinux`、SELinux 用户态和策略均不存在。

独立离线补丁、发行基准审计与只读探针位于 `devices/nx302j/selinux-compat/`。畅行 60 发行源码和 OpenWrt 25.12.5 基础 rootfs 没有完整 SELinux 实现，因此结论是“无上游基准”。补丁保留 `SECURITY_SELINUX_DEVELOP=y` 与现有 `CONFIG_CMDLINE_FORCE=y`，拒绝注入 `enforcing=1`，不安装用户空间、不挂载 `selinuxfs`、不加载策略。使用说明与板级依赖见该目录 `README.md`。

在工作区根目录运行补丁测试：

    python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/selinux-compat -p 'test_*.py'
