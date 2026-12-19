# NX302J e5-sms RPC 兼容层

## 目标

在 `e5-sms` rpcd 对象上提供畅行 60 上游的标准方法名、参数名和返回骨架，让 UFI 与远程调用端可以按标准契约访问 NX302J 现有短信服务。兼容层只替换 rpcd 的 ucode 插件和 ACL，保留 NX 原始 helper、`mu300dash`、短信池服务和全部配置。

## 上游契约

对照基线为仓库 `e5-linux` 提交 `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`：

- `e5-linux/openwrt/overlay/usr/share/rpcd/ucode/e5-sms.uc`
- `e5-linux/openwrt/overlay/usr/share/rpcd/acl.d/luci-app-e5-sms.json`
- `e5-linux/openwrt/overlay/usr/libexec/e5-sms`
- `e5-linux/openwrt/overlay/www/luci-static/resources/view/e5-sms/sms.js`

标准方法与参数：

| 方法 | 参数 | ACL | 兼容层语义 |
|---|---|---|---|
| `list` | 无 | read | 直接只读扫描 NX 两个本地短信池，返回 `messages, sim, dual_sim, slots, updated` |
| `sim` | 无 | read | 调用 `mu300dash.data_sim_get`，返回 `card, name, operator, state` |
| `switch_card` | `{card:0}`，整数 `0/1` | write | 以 argv 方式后台启动 `/usr/sbin/e5-sim 0` 或 `/usr/sbin/e5-sim 1` |
| `send` | `{number:'', text:'', card:''}` | write | 校验参数后通过 ubus 内存调用 `mu300dash.sms_send` |
| `delete` | `{id:0}` | write | 还原复合 ID，调用 `mu300dash.sms_delete`，固定 `sim:"0"` |
| `forward_test` | `{card:0}`，整数 `0/1` | write | 先读 `forward_status.mode`，再调用 `forward_test` |
| `forward_log` | 无 | read | 读取 `forward_status.status.history`，输出脱敏白名单字段 |

ACL 与上游文件逐字节一致。read 分组为 `e5-sms: list, sim, forward_log` 与 `uci: e5-notify`，write 分组为 `e5-sms: send, delete, switch_card, forward_test` 与 `uci: e5-notify`。

## NX 实际后端与薄适配

NX302J 实机部署证据指向 `mu300-linux` 版 `mu300dash` 与 `dash-compat/patch-mu300dash.py`。实机归档 `artifacts/logs/c13v3-session6-1217/dash-card-a.tgz` 中的 `mu300dash` 已包含 `sms_send` 的 `card` 参数支持。`e5-linux/openwrt/luci-app-t551m/root/usr/libexec/rpcd/mu300dash` 对应畅行 60 的 `t551m-sms` 实现，仅用于确认上游字段语义。

实际短信池来源为 `mu300-linux/rootfs/overlay/opt/mu300/bin/mu300-sms`：

- card 0 / SIM1：`/etc/mu300/sms/msg`
- card 1 / SIM2：`/etc/mu300/sms/sim1/msg`

薄适配关系：

| 标准入口 | 复用的现有实现 | 说明 |
|---|---|---|
| `list` | 两个本地池的最小只读解析器 | 不调用 `mu300dash.sms_list`、`sms_show`、`sms_sync`，不标记已读 |
| `sim` | `mu300dash.data_sim_get` | 优先 `actual_sim`，缺失时取 `saved_sim`，再回退 `0` |
| `send` | `mu300dash.sms_send` | 后端字段 `{num, text, card, slot}` 中 `card` 与 `slot` 同为 `"0"` 或 `"1"` |
| `delete` | `mu300dash.sms_delete` | 参数严格为 `{id:"<raw>", sim:"0", slot:"<card>"}`，不带 `card` |
| `forward_test` | `mu300dash.forward_status`、`forward_test` | `shared` 模式使用 `profile:"shared"`，`per_sim` 模式按卡使用 `sim0` 或 `sim1` |
| `forward_log` | `mu300dash.forward_status` | `shared` 直接读取，`per_sim` 合并 `sim0` 与 `sim1` 历史 |

兼容层不替换 `/usr/libexec/e5-sms`、`/usr/libexec/rpcd/e5-sms`、`/usr/libexec/e5-sms-receive` 或任何配置文件。

## 标准字段与本地池投影

消息字段固定为 `id, card, sim, number, text, time, state, direction, unread`：

- `dir: mt` 投影为 `direction:"in"`，接受 `status: read/unread`，`unread` 为 JSON 布尔值。
- `dir: mo` 投影为 `direction:"out"`，要求 `status: sent`，`unread:false`。
- `from` 映射为来信 `number`，`to` 映射为去信 `number`。
- `scts` 支持 ISO `YYYY-MM-DDTHH:MM:SS±HH:MM` 或空格分隔形式，支持 `Z` 与 `±HHMM`，支持文本模式 `YY/MM/DD,HH:MM:SS±QQ` 与无偏移形式。
- 文本模式两位偏移按 15 分钟单位换算，例如 `+32` 转为 `+08:00`，`-12` 转为 `-03:00`。
- 时间统一规范化为 ISO 形式，排序沿用上游比较规则：`time` 降序，相同时按 `id` 降序。
- 文件头缺少关键字段、方向或状态非法、日期时间或偏移越界、分隔结构损坏时，跳过该记录。
- 仅接受普通文件。symlink、目录、FIFO 与其他非普通节点均跳过。
- 正文仅去掉 `store_msg` 追加的单个尾部换行，正文内部换行保持原样。

复合 ID 方案：

```text
标准 id = raw_id * 2 + card
raw_id  = floor(id / 2)
card    = id % 2
```

例：两池各自的原始编号 `000001` 分别投影为 card 0 的 `id:2` 和 card 1 的 `id:3`。`delete(3)` 还原为 `{id:"1", sim:"0", slot:"1"}`。有效标准 ID 范围为 `2..2147483647`。

## 安全边界

- `list` 仅在运行时读取两个本地池的普通文件，不经过会标记已读的 `sms_show`。
- `send` 在进入 ubus 前完成字段白名单、类型、号码、空正文、480 字符上限和卡槽校验。正文只存在于 ubus 内存参数与后端任务文件，兼容层不使用 shell、argv、日志或错误文本传递正文。
- `send` 失败只返回静态错误码，后端任意错误文本不会回显。
- `delete` 仅传 `sim:"0"`，不会触发 SIM 原件删除或同步。
- `switch_card` 只接受整数 `0/1`，固定可执行文件路径与 `"0"`/`"1"` argv，不拼接 shell 命令。缺少可执行 `/usr/sbin/e5-sim` 或启动失败时返回 `e5-sim unavailable`，避免静默成功。
- `forward_test` 只透传白名单错误码，启动为异步后结果需通过 `forward_log` 查看。
- `forward_log` 每条记录只输出 `time, card, sim, test, ok, code, error`，不返回 `kind`、`method`、`result`、`http_code`、号码、正文、URL、配置或凭据。未知结果码会被丢弃。
- 顶层对全部方法做防御性异常捕获，内部错误不回显原文。

## 离线 staging

`stage.py` 只面向离线 NX302J OpenWrt root。它校验：

- root 存在且为宿主根之外的真实目录。
- `etc/e5/device-profile` 精确为 `nx302j`，路径组件不存在 symlink 或越界。
- 现有的 `usr/share/rpcd/ucode/e5-sms.uc` 与 `usr/share/rpcd/acl.d/luci-app-e5-sms.json` 必须匹配已固定的上游文件，或已经等于本兼容层产物。未知同名文件会被拒绝覆盖。
- 自身模板存在、非 symlink、UTF-8、标记与 ACL 内容正确，且不包含 `system(`、`popen(`、写文件与删文件调用。
- 仅原子替换上述两个输出，权限均为 `0644`。重复执行保持幂等。

用法：

```powershell
python -B -X utf8 e5-linux\devices\nx302j\sms-compat\stage.py --root <offline-root> --check
python -B -X utf8 e5-linux\devices\nx302j\sms-compat\stage.py --root <offline-root>
```

两种模式都输出 JSON 报告。`--check` 在文件缺失、仍为上游待替换、未知同名文件或权限不符时返回退出码 2，并列出 `issues`。

## 离线测试

测试位于 `test_e5_sms.py` 与 `ucode_harness.cjs`。由于当前 Windows 主机没有 `ucode` 可执行文件，Node 测试适配器直接加载仓库真实 `e5-sms.uc` 文本，在 mock 的 `fs`、`ubus`、`uloop` 上执行控制流与参数处理。它验证兼容层逻辑，不替代目标设备上的 libucode 解析与运行验收。

运行命令：

```powershell
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/sms-compat -p "test_*.py" -v
```

覆盖范围包括方法 schema、ACL、双池解析、复合 ID、symlink 与非普通节点拒绝、损坏记录跳过、发送全部校验与防泄漏、删除本地模式、转发路由、日志脱敏、切卡 argv 方式，以及离线 staging 的重构、幂等与路径安全。

## 设备证据边界

当前已核实证据仅限 Android 侧：

- 手机运行 Android `NX302J`，活动槽 `_b`。
- 主会话只读确认 uptime `733s`，USB 组合 `charging,adb`。
- 当前没有 `COM9`，没有 USB NCM。
- `192.168.77.1` 的路由经由 Tailscale，该地址与手机 OpenWrt 无关，本任务未将其作为手机访问地址。

Linux 侧待复验：

- NX302J 启动 Linux 后 `rpcd` 加载 `e5-sms.uc` 与 ACL 的实际结果。
- NX 实机 `mu300dash` 的 `data_sim_get`、`sms_send`、`sms_delete`、`forward_status`、`forward_test` 真实连通性。
- `/usr/sbin/e5-sim` 在 NX 上的部署状态与切卡行为。
- 真实短信列表、发送、删除、转发测试与 UFI/远程端识别标准方法参数。

本次工作只进行了离线源码对齐、实现与 mock 测试。未通过 SSH、ADB、ubus、rpcd、uci 访问任何设备，未读取真实短信正文，未发送、删除或同步短信，未写任何设备配置，未提交或推送仓库。
