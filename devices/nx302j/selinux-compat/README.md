# NX302J SELinux 能力对齐补丁

更新：2026-12-18。此目录只包含离线配置补丁、基准审计、校验脚本与只读探针，不修改设备，不自动接入当前候选构建，也不启用 enforcing。

## 当前结论

结论是 **无上游基准**。以本仓库 `e5-linux/devices/changxing60/` 的发行源码、`e5-linux/upstream/` 的上游配置和 OpenWrt 25.12.5 armsr/armv8 官方 rootfs 清单为唯一边界，没有找到畅行 60 可复用的完整 SELinux 实现。NX302J 当前同时缺内核配置、用户态、策略和启动挂载，不能归类为 UI 显示问题。

| 层次 | 结论 | 证据边界 |
| --- | --- | --- |
| linux-lts-e5 上游能力 | 6.18.54 源码包含 `security/selinux`。`SECURITY_SELINUX` 依赖 `SECURITY_NETWORK && AUDIT && NET && INET`。 | 固定提交 `020b970e351eee3887e6caaf2d653926e7086e44` 的 Kconfig |
| 畅行 60 发行源码 | `upstream/e5-mainline.config` 只有 `CONFIG_SECURITY=y`，不含 `CONFIG_AUDIT`、`CONFIG_SECURITYFS`、`CONFIG_SECURITY_NETWORK`、`CONFIG_SECURITY_SELINUX` 或 LSM 列表中的 `selinux`。`devices/changxing60/kernel.config`、准备器和 staging 没有 SELinux 增量。 | 未取得畅行 60 实机 Linux 运行状态，仓库也没有畅行 60 完整已编译 `.config` 产物；只能确认发行源码没有可复用实现 |
| 畅行 60 用户空间与启动策略 | `openwrt/build-rootfs.sh` 与 `build-profile-tf.py` 的安装清单没有 `libselinux`、`libsepol`、`policycoreutils`、`checkpolicy`、`restorecon` 或策略文件。正式发行组装传入 `--cmdline ''`，断言最终参数为 `e5.part_v=2`。 | `boot/build-boot-image.py` 的通用默认参数含 `selinux=0 androidboot.selinux=permissive enforcing=0`，发行构建入口会覆盖它 |
| OpenWrt 基础 rootfs | 官方 `rootfs.tar.gz` 的 SHA256 为 `493336e176fdc1d6a377763e87a58c5854c24f51e83e586b209783e4bb648d42`；其中 APK 数据库共 131 个包，不含 SELinux、sepol、audit 或 policycoreutils。对应 manifest 的 SHA256 为 `700277de40df3c675349ca8437685a8c9092acb8599b84a17e0d8036fa074961`。 | manifest 已固定在本目录 `fixtures/`，离线测试校验其摘要；rootfs 归档摘要从官方目录清单核对 |
| NX302J 源码 | `devices/nx302j/kernel.config` 没有 SELinux/LSM/AUDIT/SECURITYFS；`prepare-lts.py` 只从上游配置复制设备前缀，不复制这些安全项；`stage.py` 不安装 SELinux 工具或策略。 | `profile.json` 仍记录 `trial.candidate=candidate10`，候选身份需结合 `artifacts/` 判定 |
| NX302J 已编译候选 | `candidate13/config` 与 `candidate14/config` 的 SHA256 相同。两者均为 `# CONFIG_AUDIT is not set`、`# CONFIG_SECURITYFS is not set`、`# CONFIG_SECURITY_NETWORK is not set`，没有 `CONFIG_SECURITY_SELINUX`，`CONFIG_LSM` 不含 `selinux`。 | 只证明现有候选缺少内核 SELinux 机制；新补丁尚未编译 |
| NX302J 当前实机 | 2026-12-18 严格主机密钥校验后经 USB NCM SSH 只读确认运行 Linux c13，`boot_id=a809bbfa-1843-4c2f-b964-a0dc7219577d`，`6.18.54-nx302j-lts3`，OpenWrt 25.12.5。运行配置 SHA256 与 candidate13/14 相同；`/sys/fs/selinux`、`/sys/kernel/security`、`/sys/module/selinux`、策略目录、SELinux 工具与 APK 包均缺失，dmesg 仅 `lsm=capability` | `artifacts/logs/selinux-audit-20261218/device-live-probe-20261218.txt`、`device-readonly.json` |
| 历史原厂 Android | `docs/90-history/reference/nx302j-kernel.config` 有 `CONFIG_SECURITY_SELINUX=y`、`CONFIG_SECURITYFS=y`、`CONFIG_AUDIT=y`、`CONFIG_SECURITY_SELINUX_DEVELOP=y`。 | 这是原厂 Android 内核证据，不能作为 Linux 6.18 候选或当前运行状态 |

### NX302J 缺口的性质

| 项目 | 状态 | 判断 |
| --- | --- | --- |
| 内核配置 | 缺 | 当前运行配置未启用 `AUDIT`、`SECURITY_NETWORK`、`SECURITY_SELINUX`，`CONFIG_LSM` 也不含 `selinux` |
| 用户态 | 缺 | 当前根目录没有 SELinux 库、工具或 APK 包，发行源码也没有安装步骤 |
| 策略 | 缺 | 没有策略文件、文件上下文加载器、重标记流程、`selinuxfs` 挂载或策略加载服务 |
| UI 显示 | 可从状态文件读取，但源文件缺失 | UFI overlay 的 `/sys/fs/selinux/enforce` 读取只能展示状态；当前连内核机制都没有，修 UI 无法产生 SELinux 功能 |

## 补丁内容

`selinux-permissive.fragment` 提供最小机制对齐：

- `CONFIG_AUDIT=y`、`CONFIG_AUDITSYSCALL=y`、`CONFIG_SECURITY=y`、`CONFIG_SECURITY_NETWORK=y`：满足 `SECURITY_SELINUX` 的 Kconfig 依赖，并让 AVC 审计有输出通道。
- `CONFIG_SECURITY_SELINUX=y`、`CONFIG_SECURITY_SELINUX_BOOTPARAM=y`、`CONFIG_SECURITY_SELINUX_AVC_STATS=y`：编译 SELinux、允许启动参数关闭 SELinux、保留 AVC 统计。
- `CONFIG_SECURITY_SELINUX_DEVELOP=y`：Linux 6.18 的 `security/selinux/hooks.c` 在该项启用时令 `selinux_enforcing_boot` 默认初始化为 0；启动参数中没有 `enforcing=1` 时，SELinux 以 permissive 初始化。该项也保留经 `selinuxfs` 运行时切换模式的能力，因此后续 rootfs 与策略阶段需单独限制管理权限，本补丁不提供切换命令。
- `CONFIG_DEFAULT_SECURITY_SELINUX=y` 与 `CONFIG_LSM` 中的 `selinux`：让 SELinux 真正进入 LSM 初始化顺序。旧配置 `CONFIG_DEFAULT_SECURITY_DAC=y` 会被清除。
- `CONFIG_SECURITYFS=y`：提供 `/sys/kernel/security` 诊断能力的编译支持，不属于 SELinux 编译依赖，也不会自动挂载文件系统。
- `CONFIG_CMDLINE_FORCE=y` 且在 `CONFIG_CMDLINE` 中保留 `fw_devlink=permissive`、`pd_ignore_unused`、`regulator_ignore_unused`、`clk_ignore_unused`。脚本拒绝 `enforcing=1`、裸 `enforcing` 或 `androidboot.selinux=enforcing`，避免外部启动参数把系统推入 enforcing。

`apply-config.py` 读取完整候选 `.config`，保留原有行顺序和板级项，只替换受管键。它拒绝原地覆盖、重复键、缺少 Kconfig 依赖、同时启用 SMACK/TOMOYO/AppArmor 等互斥主 LSM、以及缺失四个启动稳定参数或关闭 `CMDLINE_FORCE` 的基线。

## 离线使用

以下配置与构建命令在 `e5-linux` 根目录执行。先准备候选配置，输出必须写到新文件：

```sh
python3 devices/nx302j/selinux-compat/apply-config.py \
  --input /work/candidate13/config \
  --output /work/candidate13-selinux.config
```

现有 `devices/nx302j/build-kernel.py` 会把 `--base-config` 的全部键继续传给 `olddefconfig`。因此可将新文件作为后续候选的 `--base-config` 使用，再在构建输出上复核：

```sh
python3 devices/nx302j/selinux-compat/apply-config.py --verify /work/out/config
```

本次只生成了配置预览并完成离线测试，没有运行内核编译、制作启动镜像、生成模块包或部署。

## 板级与策略依赖

内核编译出 SELinux 只提供 LSM 机制和 `selinuxfs` 文件系统类型。要让 `getenforce` 和 `/sys/fs/selinux` 在实机可用，后续还需独立的 rootfs 与策略阶段：

1. 核对 OpenWrt 25.12.5 musl AArch64 feed，安装或交叉编译 ABI 匹配的 `libselinux`、`libsepol`、`libaudit` 和所需工具，例如 `getenforce`、`checkpolicy`、`semodule`、`restorecon`、策略加载器。当前仓库没有提供或验证这些包。
2. 启动脚本显式挂载 `selinuxfs` 到 `/sys/fs/selinux`。内核注册 `selinuxfs` 不会自动在 `/sys/fs/selinux` 建立挂载点。
3. 候选内核已启用 `CONFIG_EXT4_FS_SECURITY=y`，后续仍需验证 rootfs 镜像与工具链能设置并保留 `security.selinux` 扩展属性，准备匹配 NX302J 文件布局、设备节点、服务、USB NCM、显示、蓝牙、音频等域的完整策略和文件上下文，并提供加载、重标记与失败恢复流程。
4. 在独立候选与恢复链路完成前保持 permissive 或不加载策略。不得把原厂 Android 的策略、NES 或他机策略直接用于 NX302J Linux。

没有上述策略与标签体系时，`enforcing` 会导致服务无法访问设备节点、配置和套接字。本补丁刻意不挂载 `selinuxfs`、不加载策略、不执行 `setenforce`，也不启用 enforcing。

## 离线测试

在工作区根目录运行：

```sh
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/selinux-compat -p 'test_*.py'
```

审计脚本可直接输出机器可读结论：

```sh
python -B -X utf8 e5-linux/devices/nx302j/selinux-compat/audit-baseline.py
```

本次 20 项测试全部通过。新增测试固定 OpenWrt 25.12.5 基础 rootfs 清单摘要并验证其中没有 SELinux 包，同时验证畅行 60 内核配置、准备器、staging 和正式启动入口均没有可复用 SELinux 实现。原有测试继续覆盖 Kconfig 目标项、LSM 合并、幂等、`olddefconfig` 选择归一化、NX302J 构建配置合并、原板级启动参数保留、依赖缺失拒绝、互斥主 LSM 拒绝、enforcing/Android 启动参数拒绝、非原地写入，以及只读探针的静态安全性。

对实际 `candidate13/config` 的离线预览保存在 `artifacts/logs/selinux-audit-20261218/candidate13-selinux-permissive-preview.config`，SHA256 为 `34a135a661a8af70e78fa65ab9eddf340f3965f47b106aaa8ab62dfffc1a0cf4`。该文件未参与编译，也未部署。

`probe-readonly.sh` 已在已验证的 NX302J Linux c13 上执行，采集到运行内核配置、`/sys/fs/selinux`、安全文件和 OpenWrt APK 数据库的缺失证据。该结果证明当前内核对 SELinux 的编译和运行支持均不存在，原厂 Android 配置与 Debian UFI overlay 不能作为 Linux 能力证据。
