# NX302J e5-nv 只读兼容层

基准为 `e5-linux` 提交 `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501` 中畅行 60 使用的
`openwrt/luci-app-t551m/root`。

## 上游接口审计

上游 RPC 入口是 `usr/libexec/rpcd/e5-nv`，实际实现位于
`usr/lib/e5/nv_persistence.py`，关联模块为 `nv_writeback.py`、`nv_format.py`、
`nv_opaque.py` 和 `nv_backups.py`。ACL 把八个方法分成读取与写入两组。

| 方法 | 上游 ACL | 上游实际行为 | 风险 | NX302J 策略 |
|---|---|---|---|---|
| `status` | read | `Manager.status()` 哈希并校验 `/opt/e5/nv` 九个文件，`map()` 打开原机块设备读取并哈希九个分区，`overview()` 解析 IMEI、设备 CID、固定 NV 差异和 delta/calinv 写回资格 | 读取实机 NV 内容与身份数据，返回 IMEI | 保留 `status` 名称，改为仅读安全元数据并输出只读降级状态 |
| `preview` | write | 读取原机和/或工作 NV，检查写回范围，写入 `/run/e5-nv/preview.json` 并签发确认令牌 | 读取敏感 NV，准备后续写入授权 | 明确拒绝 `nv_read_only` |
| `sync` | write | 启动后台 worker，停止蜂窝服务，备份原机与工作九个 NV。导入方向替换整个工作 NV，写回方向对固定、运行时、delta/calinv 物理分区执行完整覆盖 | 最高风险，包含 NV 写入、IMEI、校准、恢复和断电恢复 | 明确拒绝 `nv_read_only` |
| `backups` | read | 枚举 `/etc/e5-nv/backups` 的备份目录、记录文件、大小、状态和保护标志 | 暴露备份清单、路径和恢复状态，属于备份面 | 明确拒绝 `nv_read_only` |
| `delete_backup` | write | 在 `yes` 确认后递归删除指定备份目录 | 破坏备份，阻断恢复 | 明确拒绝 `nv_read_only` |
| `compress_backup` | write | 启动异步 worker 压缩备份、校验解压内容并移除重复快照 | 改写备份文件 | 明确拒绝 `nv_read_only` |
| `manual_backup` | write | 暂停 NV 写入进程，读取原机和工作的九个 NV 并生成 gzip 备份 | 读取并保存校准、身份、IMEI 等完整敏感数据 | 明确拒绝 `nv_read_only` |
| `prepare_download` | write | 把指定备份内容打包为 `/tmp/e5-nv-download/export-*.tar.gz`，生成下载清单与说明 | 完整 NV 数据导出与外泄路径 | 明确拒绝 `nv_read_only` |

`e5-nv list` 仅返回方法签名，保留上游八个方法名和参数占位，便于接口识别。
所有状态变更和备份相关方法都返回：

```json
{"ok": false, "error": "nv_read_only"}
```

兼容层不提供证书读写入口，也不访问证书目录。八个上游方法之外的其他方法一律返回
`{"ok": false, "error": "nv_invalid_method"}`。

## 只读 `status` 契约

兼容层不导入 `nv_persistence` 或相关写回模块。`status` 只读取以下固定元数据文件，
并限制最大读取长度。

- `etc/e5/device-profile`
- `etc/e5/modem-slot`，仅在值为 `a` 或 `b` 时作为 `firmware_slot`
- `lib/firmware/android-firmware-slot`，仅在 `modem-slot` 不存在时作为安全回退
- `etc/e5-nv/last-sync.json`，只输出方向、时间、布尔状态和匹配 `nv_*` 的错误码
- `run/e5-nv/job.json`，只输出状态、已知操作名、已知阶段、任务 ID 和匹配 `nv_*` 的错误码
- `proc/sys/kernel/random/boot_id`，只用于把已跨启动的 `reboot_required` 置为 `false`

`initialized` 只通过 `lstat` 判断 `opt/e5/nv` 是否为目录，不读取目录内容。
兼容层不打开块设备、`/sys/class/block`、`/opt/e5/nv` 下任何 NV 文件、
`/etc/e5-nv/backups`、校准文件或证书文件。命令行为只检查显式槽位配置与固件槽元数据。

返回字段保留页面和客户端使用的只读状态骨架：

- `ok: true`、`read_only: true`
- `profile`、`firmware_slot`、`initialized`
- `validated: false`、`work_validated: false`、`original_validated: false`
- `can_import: false`、`can_export: false`
- `import_reason`、`export_reason` 和 `reason` 使用 `nv_read_only`，元数据路径异常时使用 `nv_unsafe_path` 或 `nv_state_unavailable`
- `last_sync` 与 `job` 只保留白名单字段，移除备份路径、日志原因、下载结果、哈希、启动 ID 和身份信息
- 响应不包含 `imei`、`comparison`、`backup_path`、原始 NV 哈希或校准信息

## ACL

`acl.json` 只授予 `e5-nv.status` 的 ubus 读取权限。`write` 为空，
同时移除上游的 `cgi-io.download` 和 `/tmp/e5-nv-download/export-*.tar.gz` 文件读取授权。

## 离线部署到根目录

`stage.py` 只改离线 NX302J 根目录中的两个文件，并校验根目录的
`etc/e5/device-profile` 为 `nx302j`。输入必须是上游 `e5-nv` 与上游 ACL，
已部署过的兼容文件可重复执行。

```sh
python3 devices/nx302j/nv-compat/stage.py --root /path/to/nx302j/root
python3 devices/nx302j/nv-compat/stage.py --root /path/to/nx302j/root --check
```

部署文件与权限：

| 路径 | 权限 | 内容 |
|---|---:|---|
| `usr/libexec/rpcd/e5-nv` | `0755` | `e5_nv.py` 兼容入口 |
| `usr/share/rpcd/acl.d/e5-nv.json` | `0644` | 只读 ACL |

上游 `usr/lib/e5/nv_persistence.py` 及其他模块保持原样，供安装器和离线维护继续使用。
本目录不启动 rpcd、不连接 ubus、不操作实机。

## 离线测试

在 `e5-linux` 根目录执行：

```sh
python -B -X utf8 -m unittest discover \
  -s devices/nx302j/nv-compat -p 'test_*.py' -v
```

测试使用临时根目录和合成 NV 哨兵文件，验证上游接口一致、所有危险方法无文件访问即拒绝、
`status` 不读取 NV/备份/块设备、敏感字段被剥离、ACL 无写权限、部署幂等与漂移拒绝。

## 实机证据边界

- 当前 Android 可读证据来自主会话的 ADB 只读确认。手机运行 Android NX302J，活动槽为 `_b`，
  uptime 为 733 秒，USB 状态为 `charging,adb`。
- 主机当前没有 `COM9`，也没有 USB NCM。`192.168.77.1` 的路由属于 Tailscale，不能作为
  NX302J 的 USB NCM 手机地址，也不能通过 SSH 将其视作手机 OpenWrt 管理口。
- NX302J Linux/OpenWrt 下的 `e5-nv` RPC 部署、`rpcd` 加载、ACL 生效和 `status` 返回均待
  下次 Linux 试启动复验。本目录的离线测试和离线根目录部署验证不计入 Linux 实机验收。
