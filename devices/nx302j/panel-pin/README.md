# NX302J SIM PIN 上游四方法板级增量

本目录只处理上游公开的四个 SIM PIN 方法：

| 方法 | 上游参数 | 用途 |
|---|---|---|
| `sim_pin_get` | `slot` | 读取 CPIN 状态、SC 锁状态和 PIN/PUK 剩余次数 |
| `sim_pin_unlock` | `slot`, `kind`, `pin`, `new_pin` | 解锁 SIM PIN 或使用 PUK 重置 PIN |
| `sim_pin_set` | `slot`, `enabled`, `pin` | 启用或停用 SIM PIN |
| `sim_pin_change` | `slot`, `pin`, `new_pin` | 修改 SIM PIN |

基准源码为 `e5-linux`
`e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。增量保留现有
`mu300cell`、短信、流量、USB、Wi-Fi、面板和其他 `mu300dash`
方法。

## 畅行 60 实际发行对照

畅行 60 的 `devices/changxing60/stage.py` 调用 `devices/m8/stage.py`，
后者调用 `devices/t551m/ui.py`。因此畅行 60 实际安装完整的
`luci-app-t551m/root`、`opt/e5/t551m-atd` 和
`etc/init.d/t551m-at`。文本资源经过 `devices/staging.py`
的 `source_bytes()` 转成 LF 后写入发行根。

上游实现及语义如下。

- `sim-pin.uc` 保留方法名、参数和返回字段。
- `sim_pin_get` 先读 `AT+CPIN?`，成功后再读
  `AT+CLCK="SC",2`、`AT+CPINR="SIM PIN"` 和
  `AT+CPINR="SIM PUK"`。
- `sim_pin_set` 和 `sim_pin_change` 要求 PIN 为 4 到 8 位 ASCII
  数字，要求 SIM 已处于 `READY`，先检查状态再写。
- `sim_pin_unlock` 只接受 `SIM PIN` 或 `SIM PUK`。PUK 固定为 8 位，
  PIN 为 4 到 8 位，写入前核对当前锁定状态。
- 失败不重试。CME 结果只返回号码，不返回 AT 回显或提交的凭据。
- `sim-pin` runner 使用 `/var/lock/unisoc-sim-pin-<slot>` 非阻塞锁，
  锁文件模式为 `0600`。
- 上游 `mu300dash` 在通用 AT 历史和方法日志之前直接执行
  `ucode "$DASH/sim-pin" "$2"`。四方法不进入 `at_history`、
  `last-outputs.log` 或通用 `at` 路径。

本目录的 `payload/usr/libexec/unisoc-modem/sim-pin.uc` 为上游 LF
文件原字节，SHA256 为
`7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12`。
上游 runner 的 LF SHA256 为
`810654499668fd969d09d8b8977255235f27505c0e6a53f35bd060c4e4f5d7e5`。
生成器也接受 Windows 工作树中的上游 CRLF 变体，但存在风险的未知
`sim-pin.uc` 仍会拒绝覆盖。

## NX302J AT 所有者路由

运行时只接受两个明确的 AT 所有者。

| 检测结果 | `sim_pin_get` | 三个写方法 |
|---|---|---|
| `t551m-atd` socket 存在且 `/proc/net/unix` 有对应项 | 支持 | 支持 |
| 旧 `mu300cell` daemon、FIFO、owner PID 和受控 client 均匹配 | 支持只读查询 | 明确返回 `unsupported:1` |
| 两个所有者同时可用 | 拒绝 | 拒绝 |
| 无所有者、owner 消失或 slot 未配置 | 明确不可用 | 明确不可用 |

卡槽 `0` 始终可检查。卡槽 `1` 还要求
`unisoc_modem.main.sim_slots=2`。单卡 NX 配置对 slot 1 返回
“当前机型未配置该 SIM 卡槽”，不向 AT owner 发命令。

### t551m-atd

路径固定为 `/run/t551m-at2/cmd.sock`。`atd.c` 用 `umask 0077`、
目录模式 `0700` 和 root 进程独占 AT 通道。适配器先检查 socket
文件类型、目录与 socket 不允许组或其他用户访问、以及
`/proc/net/unix`，每条命令前再检查 owner 是否仍唯一。

每条请求使用固定的 `plain:true` JSON 合同：

| 字段 | 值 |
|---|---|
| `command` | `AT+SPACTCARD=<slot>;` 加白名单命令 |
| `timeout` | `4` 秒 |
| `deadline` | 单调时钟加 12 秒 |
| `plain` | `true` |

Unix socket 连接上限为 250 毫秒。读取使用
`socket.poll(100, peer)` 和 `MSG_DONTWAIT`，客户端总等待上限为
17 秒，响应上限为 262144 字节。`POLLERR`、`POLLHUP`、异常 EOF、
非法 transport 状态和短写都按失败处理。

AT 命令采用精确白名单，只允许上游产生的四类查询和四类固定写命令。
凭据不进入 shell 参数、FIFO、answer 文件、AT 历史或方法日志。

### 旧 mu300cell

旧后端通过
`/opt/mu300/bin/mu300-at -> /run/mu300-at*/cmd FIFO -> mu300-atd`
工作。daemon 会把原命令和回显写入 answer 文件，client 也会把命令放进
argv。因此该后端只允许四个固定的只读查询。

运行时会同时核对：

- `/run/mu300-at/cmd` 或 `/run/mu300-at4/cmd` 是 FIFO。
- `owner/pid` 指向存活进程。
- `/proc/<pid>/cmdline` 的进程名为 `mu300-atd` 或
  `mu300-modemd`。
- `/opt/mu300/bin/mu300-at` 是带执行位、组和其他用户不可写的普通文件，并包含
  `MU300_AT_DIR`、`MU300_AT_DAEMON_ONLY` 和
  `MU300_AT_LOCK_WAIT` 合同标记。

查询使用 `MU300_AT_LOCK_WAIT=1` 和 `mu300-at -t 4`。三个写方法在
参数合法时返回 `{ok:0,unsupported:1}`，在参数非法时保留上游校验
错误，不启动 client。

历史
`artifacts/logs/c13v3-session6-1217/cx60-recheck-1218.json`
记录过 NX 的 `mu300cell` 和 `sipa_eth0`，并明确列出旧
`mu300dash` 缺少四个 PIN 方法。这份 JSON 是历史只读快照，不能代替
当前 Linux 状态。本次没有连接该设备或调用任何 PIN 方法。

## 生成内容

| 目标文件 | 模式 | 处理 |
|---|---:|---|
| `usr/libexec/unisoc-modem/sim-pin.uc` | `0644` | 上游核心原字节 |
| `usr/libexec/unisoc-modem/sim-pin` | `0755` | 保留上游锁和 stdin 合同，转入板级适配器 |
| `usr/libexec/unisoc-modem/nx-sim-pin.uc` | `0644` | NX owner 检测、白名单、超时和不支持返回 |
| `usr/libexec/rpcd/mu300dash` | `0755` | 上游发行保持原字节，旧版本只增量加入四方法声明和直接分派 |
| `usr/share/rpcd/acl.d/luci-app-mu300.json` | `0644` | 只补缺失的 PIN 读方法和三个写方法 |

生成器拒绝以下输入：

- `etc/e5/device-profile` 不等于 `nx302j`。
- 目标为 symlink 或非普通文件。
- 没有安全的 `t551m-atd` 或 daemon-only 旧 `mu300-at`。
- `mu300dash` 已有部分、未知、额外或 schema 冲突的 PIN 方法。
- 已存在未知 `sim-pin`、`sim-pin.uc` 或 `nx-sim-pin.uc`。
- ACL 结构、重复 key 或 schema 不符合预期。

写入使用同目录临时文件和 `os.replace`。`--check` 只做读取和计划。
`--archive` 生成固定 mtime、uid、gid 的 USTAR 增量，不压缩，便于
逐项校验。

## 使用

以下命令只对离线 root 操作，不部署到设备。

```sh
cd e5-linux
python3 devices/nx302j/panel-pin/generate.py --check ROOT
python3 devices/nx302j/panel-pin/generate.py --root ROOT
python3 devices/nx302j/panel-pin/generate.py \
  --root ROOT --archive /tmp/nx302j-panel-pin.tar
```

上游发行 root 通常只需替换 runner 并新增适配器。历史旧 root 会同时
补入上游核心、runner、适配器、最小 `mu300dash` 分派和 ACL。

## 当前设备证据

主会话在 2026-12-18 通过 ADB 只读确认手机当前运行 Android NX302J，
slot 为 `_b`，采样 uptime 为 733 秒，USB 状态包含 charging 和 adb。
当前没有 COM9，没有 USB NCM。Linux/OpenWrt 侧的 socket、FIFO、
`ubus`、UCI、ACL 和 PIN 状态接口均待下次进入 Linux 后只读复验。

`192.168.77.1` 的路由经过 Tailscale，不能作为 USB NCM 手机地址。
之前将该地址当作手机 OpenWrt 的判断已排除，相关读数不作为 NX302J
实机证据。本次没有再次连接该地址。

## 离线验证

在 `e5-linux` 根目录执行：

```sh
python -B -X utf8 -m unittest discover \
  -s devices/nx302j/panel-pin -p 'test_*.py' -v
```

2026-12-18 的本机结果为 22 项测试完成，其中 21 项通过，1 项
symlink 测试因当前 Windows 账号不能创建符号链接而跳过。测试覆盖：

- LF 上游核心、CRLF 上游发行兼容和材料哈希。
- 旧 root 最小增量、幂等、CRLF shell、ACL 最小权限和空列表。
- 确定性 archive、原子拒绝路径、错误 profile、未知实现和不安全 owner。
- 用 Node 执行实际 ucode 源文的模拟运行测试，覆盖 owner 选择、
  slot 0/1、四方法命令序列、白名单、超时、短写、EOF、owner 消失、
  无重试、凭据不回显和旧后端只读限制。

本机没有可用的 `ucode`/`rpcd` 目标运行环境。Node 测试会转换本目录
使用的 ucode 子集并注入 mock `fs`、`socket`、`uci` 和 `clock`，
不能声明目标固件已完成 ucode 语法编译或 rpcd 加载。

## 剩余风险

- 尚未在 NX302J Linux 上验证 `t551m-atd` 的当前运行状态、socket
  权限、PIN 查询返回和 modem 固件支持。
- 尚未对真实 rpcd 做 `list` 或 ACL 授权调用。历史快照中的缺失结论
  只适用于该快照。
- 单卡、双卡和 SIM PIN 重试次数都依赖真实 UCI 与 modem 固件语义。
- 两个 AT owner 的检测与每条命令前的复核已经实现。服务配置之外的
  并发启动竞态仍需要在目标 root 做只读集成测试。
- 旧 mu300cell 的三个写方法保持明确不支持。启用它们需要先把凭据
  移出 argv 和 answer 文件，并提供新的受控 daemon 合同。
- 本目录没有执行设备写入、服务重载、接口切换、重启、提交、推送或
  部署。没有调用 PIN 解锁、设置、修改，也没有读取真实 PIN 或试错。
