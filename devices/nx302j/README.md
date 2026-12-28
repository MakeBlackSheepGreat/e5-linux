# 努比亚小牛 NX302J · P720S15

NX302J 的 Linux/OpenWrt 板级适配，构建在 `e5-linux` 畅行 60 公共实现之上。
当前处于 bring-up 阶段，`release_ready=false`，尚未达到正式发行状态。

## 当前候选（2026-12-27）

| 项目 | 值 |
| --- | --- |
| 整机候选 | `nx302j-r20261226.162122-gbbe726be-s90526b10` |
| 源码 | `e5-linux@bbe726be6761b155a4515a94c245da74468517e9`，分支 `nx302j` |
| 上游基线 | `e5-linux@e12e6b0`，固定内核 `020b970e` |
| 内核 | `6.18.54-nx302j-lts3` |
| 整机包 | `nx302j-openwrt-25.12.5-r20261226.162122-gbbe726be-s90526b10-k6.18.54.zip`，195955068 字节，SHA256 `f80236045e1d7a14e7ca5ab919950c9727af69646ec14b730d66df21c81ba9e1` |
| 根镜像 | 2147483648 字节，SHA256 `cc9fda68d84fe9aeaa5d71d69ec82f17a8c874de032eb3024a4139a8ad3b8dfb` |
| boot_a 前 48 MiB | SHA256 `2a6d9f63bf6e2e1a6e98404c8229304607c26c2310635b403120c7ddb790b216` |
| 启动控制 | `default=openwrt`、`next_boot=openwrt`、`linux_successful=false`、Android B 保留 |
| 发行状态 | `release_ready=false`、`installation_hardware_verified=false` |

候选对应的父仓库证据为 `artifacts/acceptance/20261227-voltage-wifi-sms/summary.json`。

## 真机已验证能力

| 功能域 | 状态 |
| --- | --- |
| 启动 | OpenWrt 默认启动、Linux A 有界试启动、Android B 保留、Android 单次启动自动返回、180 秒健康门禁 |
| 蜂窝 | ModemManager + Unisoc 插件、5G NR、IPv4、IPv6 前缀与 DNS、短信收发、双卡 RPC 基础合同 |
| 热点 | 标准 UCI/wpad、`Xiaoniu-OpenWrt`、5 GHz 信道 149、VHT80、WPA2、换密后旧密码拒绝、单客户端 63.81 Mbps |
| 无线扫描 | AP 保持信道 149 VHT80 时创建 managed vif，扫描返回 9 个 BSS，hostapd PID 不变 |
| 显示 | DRM/Panfrost/Cage/Cog/WPE、720×1612 TD4160、触摸、亮度联动、自动息屏、PWM0 门控彻底关屏 |
| 电源 | UMP96xx FGU、BQ256xx、JEITA、40/80 限充、暂停与恢复、充电页面、系统 suspend/resume |
| CPU 调压 | 双槽 SML 完整性门禁下域 0/1/2 最小 ±3125 µV 跨重启通过，公共 `cpu-control` 保持上游原样 |
| 音频 | UMP9620 声卡、AGDSP B、PulseAudio、扬声器/听筒/主麦克风、媒体与通话音量、`e5-sounds` |
| 蓝牙 | HCI、扫描、配对、HFP、A2DP、AVRCP uinput、连接延迟修复，EDIFIER W830NB 真机验证 |
| 安装 | USB 设备模式 NCM 管理通道、官方安装器、OTA patch apply/rollback 与中断自动恢复 |

## 剩余差距（8 项）

| 优先级 | 功能域 | 当前状态 | 剩余工作 |
| --- | --- | --- | --- |
| P0 | 冷启动显示稳定性 | 单次冷启动与 18 轮历史回归均有零故障记录，仍出现过偶发 DPU underflow、TE ESD timeout、DPHY PLL 重试后自愈 | 完成连续多轮零故障冷启动并消除首启根因 |
| P0 | 正式发行与 OTA | 官方安装与本地 OTA patch 可用，`release_ready=false` | 签名 HTTPS feed、升级、校验失败回滚、卸载、发行元数据 |
| P1 | 电池完整周期 | 限充、JEITA、暂停恢复、100% 附近 `full_once` 通过，`power_on=0` | 40%→100% 完整周期、DCP 3 A 输入、`power_on=true` 插电冷启动、长时间温控 |
| P1 | USB Host 硬件闭环 | `host_supported=1`，当前角色为 device，OTG 列表为空 | 外接 U 盘或网卡验证 VBUS 带载、枚举、Host LAN、网络模式写入、拔出恢复、once 跨重启 |
| P1 | 音频外设与真实通话 | 扬声器、听筒、主麦克风、AGDSP B、音量、RTPC、`e5-sounds` 已验收 | 实体 3.5 mm 耳机与耳机麦克风、PulseAudio 插拔切换、真实蜂窝通话双向声学、蓝牙 HFP/A2DP 声学复验 |
| P1 | 热点长期稳定性 | 标准 UCI 热点与单次真实客户端通过 | 持续吞吐、发送队列超时、换密后长时间重连、完整六轮冷启动 |
| P1 | GPU 与交互性能 | 触摸到页签 P50 122.5 ms、P95 132.85 ms，`stable_fps_verified=false` | 连续动画 FPS、真实掉帧率、227 ms 尾部离群归因、触摸到画面完整时间戳 |
| P1 | 24 小时长稳与异常场景 | 多轮冷启动、suspend/resume、OTA 中断恢复有证据 | 24 小时持续运行、异常断电、USB 拔出、网络断开与恢复 |

UFI Panel APK 属于上游主线之外的可选扩展，单独记录，不计入上述 8 项。

## 共享文件改动边界

本分支 395 个改动文件中，65 个位于 `devices/nx302j/` 之外。按性质分为四类。

1. 通用修复，其他机型同样受益。包括 `openwrt/build-rootfs.sh` 补 `ucode-mod-socket`、`openwrt/upgrade-uhttpd.sh` 的 apk 重试、`openwrt/build-block-mount-inner.sh` 只编译 fstools、`upstream/stage-root-modules.py` 按 CONFIG 判定可选模块、`boot/storage.sh` 的 UFS sysfs 身份回退、安装器补 `l_agdsp_b.img`、`openwrt/stage-lpac.py` 的 host-apk 路径、`build-bluez.sh` 的构建卷参数。
2. 共享运行时的能力改进。包括信息屏动态设置刷新与背光恢复、`e5-infoscreen` reload、`e5-pulseaudio` 开机后 A2DP 重连、`e5-bt-connect` 外部超时、`e5-sms-receive` 空卡错误归一化、`nv_persistence.py` 只读 NV 边界、`unisoc-network-performance` 与 `unisoc-modem/euicc` 的 rpcd 类型修复。
3. profile 注册点。包括 `openwrt/build-profile-tf.py`、`tools/build-profile-kernel.py`、`tools/build-layout.json`、`tools/build-release.py`、`devices/yuanhang41s/build-kernel.py` 的 `nx302j` 分支，均由 profile 名或设备树判定，其他机型走原路径。
4. 测试更新。上述改动的 `boot/tests/`、`devices/*/test_*.py`、`openwrt/tests/` 用例。

面向上游提交时，第 1、2 类适合拆成独立共享修复 PR，第 3 类随 NX302J bring-up PR 一起提交。

## 设备与安全边界

- 原厂 MyOS13.0.21_NX302J_UNI，UMS9620，UFS 4096。Android 保留 B 槽，OpenWrt 从
  `/dev/sda77` 的 `/` 运行。Linux A 不写成功位，`S99 e5-boot-ok` 只在上游一次性
  auto-default 实例上运行；`nx-boot-ready` 在屏幕健康或 `usb0` 已入 `br-lan` 且有
  全局 IPv4、`dropbear` 运行时才写 `/run/stay` 并有界重新武装。
- 6.18 已实测 ModemManager 接管模组，5G NR 蜂窝 IPv4/IPv6 与 DNS 可用；SC27xx FGU
  与 BQ256xx 充电节点、40/80 限充和 RPC 回读可用；标准 UCI/wpad 热点默认
  `Xiaoniu-OpenWrt`、5 GHz 信道 149、VHT80；`e5-sms` 收件箱可读；Panfrost、
  Cage、Cog 与 WPE 打开 `renderD128`；UFI-TOOLS 2333 可访问。TD4160 触摸与
  屏幕恢复门禁已完成多轮 Android 返回验收；UFI-TOOLS 运行 e5-linux rootfs Python
  端口与 NX ufi-compat，`/api/ui/fields` 返回标准热点、电池和 USB 字段，强令牌生效。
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

触摸源码取自 b50db5b6224c11db42a246e8fcdaad1e1d59f478 的 touchscreen_v2 和 rose 配置。nx302j_ovt.ko 排在 spi-sprd.ko 之后。构建入口同时把 `devices/nx302j/pwm/nx302j_bl.c` 编译成 `nx302j_bl.ko`，校验 vermagic 后写入完整模块清单，PWM0 门控由此进入 boot/initramfs。显示时钟保留 3/3，不能据此确认 TD4160 时序。AW87XXX 和 FSA4480 仅用于满足上游声音模块的链接依赖，不代表本机识别了这两种硬件。禁止将模块热换到 7.2.8。

## 可选的离线板级配置

在 Linux 下对离线根目录运行 `stage.py --root ROOT`。以下两项默认关闭，输入缺失时不要发布相应镜像。

- `--with-audio` 只在向外部根目录离线 staging 时使用，从该根的 lib/firmware 读取本机 nx302j-audio_route.xml、nx302j-audio_pga.xml、nx302j-audio_config.xml、codec.xml，生成语音路由、媒体音量与 UCM。正式构建由 `audio-stage.py` 自动执行同一流程，当前候选已完成真机播放、采集和 RPC 验收。
- `--with-bluetooth PSKEY_INI RF_INI BTMAC_TXT` 接受同一台 NX302J 的 bt_configure_pskey.ini、bt_configure_rf.ini 或成对的 _aa 变体以及本机地址文件。调用上游打包器生成 176 和 252 字节的 Marlin3Lite 固件。仅在确认板型、变体和地址来源后使用。格式检查无法确认物料来源。不要分发带本机地址的产物。

## 离线回归

在 e5-linux 根目录运行以下命令。`unittest discover` 只递归带 `__init__.py` 的目录，
`boot-compat`、`charge-rpc`、`ufi-compat` 等 23 个板级子目录需要逐个起点运行。

    python -B -X utf8 -m unittest discover -s devices/nx302j -p 'test_*.py'
    for d in devices/nx302j/*/; do
        ls "$d"test_*.py >/dev/null 2>&1 || continue
        python -B -X utf8 -m unittest discover -s "$d" -p 'test_*.py' || exit 1
    done

`boot-compat` 的原子写入用例依赖 Linux rename 语义，在 MSYS/Git Bash 下会报
`mv: Bad file descriptor`，请在 Linux 构建机运行。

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

## 历史状态

2026-12-26 之前的候选、冷启动与性能叙述已移至 [HISTORY.md](HISTORY.md)。当前差距与证据以本文件和父仓库 `docs/30-hardware/` 为准。
