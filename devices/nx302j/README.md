# 努比亚小牛 NX302J · P720S15

2026-12-23 与畅行 60 共用 linux-lts-e5 6.18.54 基线和 `6.18.54-nx302j-lts3` 内核。
当前真机运行候选 `nx302j-r20261223.044708-ge63708eb-s58cf2284`（源码 `e5-linux@e63708e`，
内核仍为 `c598f27` 的 `6.18.54-nx302j-lts3 #10`，`Image` `2d43e2ca…` 未变）。
该候选已完成 `android_once` 跨重启自动返回，以及真实 `nx-trial-guard` 180 秒超时写入
Android B（`misc_changed=1`）后自动返回 OpenWrt；返回 boot `fac4ff66` 控制页恢复 `2f/9e`，
健康标记匹配，ModemManager、IPv4/IPv6、热点与 40/80 限充回读正常，
真实屏幕锁屏截图与返回首启显示自愈记录见父仓库
`docs/30-hardware/NX302J-Android返回与180秒健康门禁复验-20261223.md`。
返回首启偶发 `dpu underflow → TE esd timeout → DPHY PLL 重试 → ESD recovery end`
仍保留为显示稳定性缺口。
本轮补齐本机原厂 JEITA 充电分级与恢复闭环：解析原厂 DTB 的
`battery/dcp-jeita-temp-table`，在 `nx-charge.uc` 中按 0/5/10/45/55℃ 与 recovery
温度限制恒流/恒压；停充、暂停、OTG 时优先保持默认 3.0 A/4.4 V，恢复充电时同时写回
`constant_charge_current`、`constant_charge_voltage` 和 `input_current_limit`（100 mA
停充、500 mA 恢复），避免只改 `charge_type` 的恢复不完整。整机包 SHA256 `7315727b…`，
官方安装器 `SUCCESS 45.8 s`，boot `0cfa6570…`，真机 30℃ 正常档与 pause/resume 回环
均回读 3.0A/4.4V/500mA，故障计数为 0。证据在父仓库
`artifacts/acceptance/20261223-jeita-e63708e/`；GPU profiling 与硬件 DVFS 对齐核对也在
`gpu-align-check.txt`。此前 `647d95c` 的 UFI 字段证据仍在
`artifacts/acceptance/20261223-ufifields-647d95c/`。
此前 `2b6ddbd` 的信息屏“下次重启进入 Linux”词法修复证据仍在
`artifacts/acceptance/20261223-nextboot-2b6ddbd/`。
此前 `c598f27` 的 BQ256xx 健康解码修复、6 轮冷启动、`full_once` 自动复位、GPU profiling 约 384 MHz
（上游 glue 索引 3，DT `sprd,dvfs-default=0`）证据仍在 `artifacts/acceptance/20261223-charge-c598f27/`。

## 设备验证范围

- 原厂 MyOS13.0.21_NX302J_UNI，UMS9620，UFS 4096。Android 保留 B 槽，OpenWrt 从
  `/dev/sda77` 的 `/` 运行。当前启动未出现 IRQ 54 unbalanced enable、hard lockup
  或 NETDEV WATCHDOG；Linux A 仍不写成功位。S99 `e5-boot-ok` 只启动 e12e6b0 上游
  一次性 auto-default 实例，不在健康前重新武装；`nx-boot-ready` 在当前 `boot_id`
  的屏幕健康标记，或 `usb0` operstate 为 `up`、`usb0` 已属于 `br-lan`
  （`brif/usb0` 或 `master` 指向 `br-lan`）、`br-lan` 有 global IPv4、`dropbear`
  运行四项同时成立后，才写入 `/run/stay`、取消旧 c13 定时器并有界重新武装。
- 6.18 已实测 ModemManager 接管模组，5G NR 蜂窝 IPv4/IPv6 与 DNS 可用；SC27xx FGU
  与 BQ256xx 充电节点、70/80 限充和 RPC 回读可用；标准 UCI/wpad 热点默认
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
