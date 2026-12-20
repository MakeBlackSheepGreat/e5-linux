# NX302J 发行、更新与 OTA 对齐

本目录只做离线 root staging。它生成 NX302J 的正式发行身份，复用畅行 60 构建链使用的共享 OTA runtime，并把信息屏更新检查放到安全保护层后方。代码不连接设备，不安装 OTA，不切槽，不重启。

## 上游基准

本次只读基准为 `e5-linux` HEAD `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`，安装器子模块为 `e59c3f3bc4341fbbe45cf1529031d35c0a5e3c25`。

| 入口 | 上游实际行为 |
|---|---|
| `tools/release-identity.py` | 生成固定 12 字段身份，包括 `private_version`、`image_version`、`package_name`、`profile`、`kernel_release`、`source_commit`、`source_fingerprint`、`source_dirty` 和 UTC 构建时间 |
| `openwrt/build-profile-tf.py` | 写入 `/etc/e5/release.json`、`image-version`、`build-time`、`build.json`，并更新 `feature-port.json` |
| `devices/m8/prepare-root.py` | 在 clean root 中调用 `installer/stage-ota.py`，因此畅行 60 正式包使用安装器子模块的 OTA runtime |
| `installer/stage-ota.py` | 安装 14 个 OTA RPC 方法、LZ4 helper、`/etc/unisoc-ota` 与 `builder` 两个 `0700` 状态目录，以及 `S06unisoc-ota` 启动链接 |
| `installer/runtime/.../engine.py` | `etc/e5-nv` 位于保护路径内，release diff 不能覆盖 NV |
| `devices/common/infoscreen/base/update`、`updates.uc` | 信息屏更新通过 `VERSION`、`update`、`update-job`、`ADAPTATION` 和 `e5-infoscreen.main.update_url` 工作 |

畅行 60 构建若缺少正式 `release.json`，OTA `identity()` 会拒绝继续。信息屏若缺少 `VERSION`、`update` 或 `update-job`，上游状态读取和启动检查都无法形成完整更新入口。

## 真机只读差异

只读窗口为同一启动会话 `26b05348-7e51-49d7-9f9a-f196e75a1a30`。

| 项目 | 真机状态 | 与畅行 60 正式入口的差异 |
|---|---|---|
| `/etc/e5` | 只有 `device-profile=nx302j` 和 `battery/` | `image-version`、`image-form`、`build-time`、`release.json`、`build.json`、`feature-port.json`、`device-model`、`device-hostname` 全部缺失 |
| `unisoc-ota` RPC | `status`、`inspect`、`start`、`rollback_check`、`rollback`、`discard_recovery`、`reboot` 共 7 方法 | 上游正式安装器 runtime 有 14 方法，额外包含生成、异步检查和生成包入口 |
| OTA 文件 | init、proxy、rpc、boot、ACL、菜单和页面与旧 `openwrt/luci-app-unisoc-ota` 一致 | 正式构建使用 `installer/runtime/luci-app-unisoc-ota` |
| OTA engine | 旧 engine 的 `PROTECTED` 缺少 `etc/e5-nv` | 正式 engine 保护 NV |
| OTA 状态和启动 | `/etc/unisoc-ota`、`/etc/rc.d/S06unisoc-ota` 缺失 | 正式 runtime 会建立状态目录和启动恢复链接 |
| OTA 身份读取 | `ubus call unisoc-ota status` 返回 `Missing release identity; use full installer once` | 正式 root 必须先有 `/etc/e5/release.json` |
| 信息屏更新 | 有 `updates.uc`，现已补入上游 1.6.7 `VERSION`、`update`、`update-job`；尚无 NX302J 专用 `update_url` | 更新入口可加载，检查时安全返回 `update_source_missing` |

旧 rpc 的 `status` 并非严格无副作用。其 `dispatch()` 在返回身份错误前执行 `STATE.mkdir()`。审计时该调用创建了原本不存在的空 `/etc/unisoc-ota`，随后只在该目录确认为空时执行 `rmdir`，回读为 `RESTORED_ABSENT`。此后没有再次调用设备状态或写接口。

## 离线产物

`stage.py` 将以下内容写入一个已由主 staging 准备好的 NX302J 离线 root。

### 发行身份

| 路径 | 内容 |
|---|---|
| `etc/e5/release.json` | 与 `tools/release-identity.py` 完全同格式的正式身份 |
| `etc/e5/image-version` | `nx302j-<private_version>` |
| `etc/e5/build-time` | 同一构建 epoch |
| `etc/e5/build.json` | 身份、源码和内核来源，并明确 `image_assembled=false`、`installer_assembled=false`、`ota_payload_assembled=false` |
| `etc/e5/image-form` | 已有值保留，缺失时写入 `standalone` |
| `etc/e5/feature-port.json` | 保留已有扩展字段，写入真实 `release_ready` 和未实机验证状态 |
| `etc/e5/device-model` | `努比亚小牛 NX302J` |
| `etc/e5/device-hostname` | `Xiaoniu` |

`profile.json` 当前为 `release_ready=false`。staging 不会把这个值伪造为已验收。

### 信息屏更新保护

| 路径 | 作用 |
|---|---|
| `usr/share/e5-infoscreen/updates.upstream.uc` | 保存当前上游 `updates.uc`，健康路径继续复用其检查和恢复协议 |
| `usr/share/e5-infoscreen/updates.uc` | `NX302J_RELEASE_UPDATE_GUARD_V1` 保护层 |
| `usr/share/e5-infoscreen/ADAPTATION` | 固定为 `nx302j-mobile-v1`，阻止通用信息屏包进入可用更新 |

保护层仅在以下条件全部成立时加载上游更新实现：

- `update` 与 `update-job` 存在。
- `VERSION` 是点分数字。
- `ADAPTATION` 严格等于 `nx302j-mobile-v1`。
- `/etc/e5/release.json` 的 `format=1`、profile、镜像版本和内核版本与 NX302J 一致。
- UCI `e5-infoscreen.main.update_url` 是显式 HTTPS 地址。

任一门控失败时返回 `supported=false` 和稳定的错误码。它不加载上游模块，不创建更新锁，不启动更新任务，并保留上次 `latest.json`、`checked_at` 与回退包信息。上游状态读取抛错时同样降级为 `update_status_failed`。

健康路径仍委托上游代码。`check` 只启动检查，`apply` 与 `rollback` 继续使用上游事务。staging 和离线测试不调用这两个动作。

### OTA 入口

`stage.py` 先在临时 root 中执行上游 `installer/stage-ota.py`，校验关键文件和 ACL，再整批提交到目标离线 root。它会安装：

- 14 方法 `unisoc-ota` RPC 与页面。
- `lz4raw-aarch64.so` 和构建回执。
- `/etc/unisoc-ota`、`builder` 安全状态目录。
- `S06unisoc-ota` 中断事务恢复链接。
- 包含 `etc/e5-nv` 保护的最新 engine。

## 使用

目标 root 必须已经包含 `etc/e5/device-profile=nx302j` 和 `usr/share/e5-infoscreen/updates.uc`。内核版本可由唯一匹配的 `lib/modules/*-nx302j-*` 自动发现，也可以显式传入。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/release-align/stage.py `
  --root D:\offline-root `
  --kernel-release 6.18.54-nx302j-lts3
```

命令只写 `D:\offline-root`。脚本拒绝文件系统根、错误 profile、NV/OTA 活跃事务、父目录或目标符号链接，以及提交中途失败。提交失败会恢复原文件并删除本次新建的空目录。

## 测试

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/release-align/tests `
  -p "test_*.py" -v
```

2026-12-18 本地结果：12 项通过。覆盖身份 schema、OTA runtime 哈希与 14 方法、`etc/e5-nv` 保护、幂等、提交回滚、错误 profile、活跃 OTA、符号链接拒绝、更新组件缺失、版本与适配校验、HTTPS 源校验、最后快照保留、忙碌拒绝和上游异常降级。

同一版 `updates.uc` 已通过真机 `ucode -e` 语法加载。该检查只在设备内存中执行源文本，没有创建或修改文件。

相关回归也通过：

- `screen-settings-contract` 37 项通过。
- `nx302j/test_identity.py` 23 项通过。
- 上游安装器 `test_ota` 与 `test_ota_rpc` 共 89 项通过，Windows 环境按用例跳过 68 项依赖 Linux 权限、锁和 xattr 的设备级测试。

## 部署依赖

- 主 `nx302j/stage.py` 已在构建链末尾调用本模块，并保留已有 `build_epoch` 使重复 staging 幂等。
- 目标 root 必须来自完整、可回退的 NX302J 候选构建，并包含真实内核模块和 BusyBox。
- 信息屏基础包现已包含来自上游 Enceka/infoscreen 1.6.7 的 `VERSION` 与 `update-job`，主 staging 会一并交付；当前真机已补部署并在设置页读回 `1.6.7`。
- `/etc/config/e5-infoscreen` 必须由发布者显式配置 NX302J 专用 HTTPS `update_url`。仓库没有可冒用的正式更新源。
- 更新 feed 必须声明 `adaptation=nx302j-mobile-v1`，更新包必须带同值 `ADAPTATION`。
- 写入设备前仍需完成备份、逐项写入检查、独立候选回读和用户授权窗口。

## 真正未完成项

- 正式 boot.img、rootfs、安装器 ZIP/TAR、`files/RELEASE.json`、`files/device-profile.json` 和 `BUILD.json` 尚未由本模块组装。
- 上游 HEAD 的 `openwrt/build-profile-tf.py` 和 `openwrt/bundle/finalize-package.py` 没有 NX302J 的正式 MODELS 登记。本地工作树只有前者的未提交部分改动。完整安装入口仍需在允许范围内完成并复核。
- 正式 HTTPS 更新 feed、发布包、SHA256 清单和 `nx302j-mobile-v1` 适配包尚未制作。
- `profile.json` 仍为 `release_ready=false`，`installation_hardware_verified=false`。安装、升级、OTA、失败恢复和跨重启回退均未实机验收。
- 真机已部署 14 方法 OTA runtime、release 身份和 `S06unisoc-ota`，但尚未执行真实安装、升级、OTA 回滚或跨重启恢复验收。
