# NX302J 非音频、非蓝牙 RPC 兼容层

本目录汇总 NX302J 的 `e5status`、`e5-cpu`、`e5-nv`、`e5-sms`、SIM PIN
四方法以及 `mu300dash` SIM 切卡兼容增量。`stage.py` 只处理离线
NX302J OpenWrt root，按固定输入校验、ACL 合并、原子 staging 和确定性
归档交付 12 个目标文件。本目录不包含音频、蓝牙、NV 写入、设备部署、
服务重载或提交操作。

## 上游基准与缺口审查

基准源码为 `e5-linux` 提交
`e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。畅行 60 的
`devices/changxing60/stage.py` 通过 `devices/m8/stage.py` 进入
`devices/t551m/ui.py`，实际使用 `luci-app-t551m` 的 rpcd、Python
持久化和 `t551m-atd`。NX302J 当前板级后端来自 `mu300-linux` 的
`mu300dash` 和 `mu300.dash`，因此保留上游方法名、参数与 ACL 角色，
只替换板级数据来源和运行路径。

| 对象 | 上游接口与实现 | NX302J 缺口 | 本目录处理 |
|---|---|---|---|
| `e5status` | `e5-linux/openwrt/luci-app-t551m/root/usr/share/rpcd/ucode/e5status.uc` 暴露 `status`、`cells`、`rates`、`sysinfo`、`sms_head` 五个只读方法，数据来自 `e5.dash` | `mu300.dash` 没有 `rates` 和 `e5-sms` inbox；活动卡与 SMS 元数据来自另一套路径 | 保留五个方法与 `slot` schema，改从 `mu300.dash` 取状态；补齐 8 个 SIPA 接口聚合、活动卡判定、`/run/mu300/sim-active-unknown`、共享 inbox 元数据与双卡旧池 `sms_head` 聚合 |
| `e5-cpu` | 上游 `rpcd/e5-cpu` 调用 `cpu-control`，持久化到 `/etc/e5-cpu*.json`，ACL 为读 `get`、写 `apply`/`reset` | NX 没有 e5 配置与 init 所有权，已有 `mu300dash.cpu_get/cpu_apply/cpu_voltage_get/cpu_voltage_save` | `e5-cpu` ACL 逐字节复用上游；仅用板级 rpcd 适配器合并电压、拆分 `frequency`/`thermal` 作用域并映射 `voltage_next`；写操作增加 `/run/mu300/device` 门控、锁、边界校验和回滚 |
| `e5-nv` | 上游 `e5-nv` 有 8 个方法，`status` 读取 NV 与块设备，其余方法可写回、备份、导出和删除备份 | 项目安全规则禁止 NV、校准和证书分区写入，离线阶段也没有安全写回证据 | 保留 `list` 的 8 方法 schema 与 `status` 只读响应骨架；`status` 只读取白名单内的元数据，不打开 NV 文件或块设备；其余 7 方法在文件访问前返回 `nv_read_only`；ACL 只授予 `e5-nv.status` 读取 |
| `e5-sms` | 上游 `e5-sms.uc` 通过 `/usr/libexec/e5-sms` 暴露 `list`、`sim`、`switch_card`、`send`、`delete`、`forward_test`、`forward_log`，ACL 含 read/write 两组合法方法 | NX 短信位于两个本地池，发送、删除和转发经由 `mu300dash`；旧切卡只依赖 `/usr/sbin/e5-sim` | V2 ucode 适配器直接扫描两个本地池并生成复合消息 ID；`send`/`delete`/`forward_test` 走 `mu300dash` 白名单；`switch_card` 优先调用带确认的 `mu300dash.sim_set`，方法不存在时回退固定 argv 的 `e5-sim` |
| `mu300dash` | 畅行 60 有 `sim_set`、`sim_status`、`sim_pin_get/unlock/set/change`、带 `slot` 的 `rates` 与 `button_set` | 原始及 c13 V1 `mu300dash` 只有 `data_sim_get/set/status`、`sim_get`、无参数 `rates`，缺少 SIM PIN 四方法与安全 `sim_set` | 合并 `dash-compat` V2 与 `panel-pin` 补丁：增加 `sim_set`（严格要求 `confirm:true`）、`sim_status`（兼容旧 10 位任务号）、`rates slot` 和四个 SIM PIN 直接分派；保留全部旧方法，不调用 `data-sim set` |

### 固定上游与补丁哈希

`stage.py` 对所有受管理文本执行 LF 归一化后写入，并用原始字节哈希或 LF
归一化哈希核对已有上游文件，拒绝未知布局。以下列出上游原始与 LF 归一化哈希。

- 上游 `e5status.uc`：原始 `bfa317b57e39947335c5d7d6c137ed482cb41570f530cd7359f0cf51d81dea9b`；LF `59361bde78258014cc29e5d1338c85b402e7bee60034cacb9324512a084c93ce`。
- 上游 `e5-cpu`：原始 `ec9338ede81662bea562e177149ab40388cd5a664ff40e2babbed4a10fb287b6`；LF `f9df61313aa58b6ef3659f1c0e2a0fcd354a170fe7290451153a9ae1ca52ed04`。
- 上游 `e5-nv`：原始 `f9b95b3e1488d9c4c1a5867712a61063d7f9d2582629953d2ad2f60c7077f46c`；LF `db7ccb8d51abb7928fd74d5f4ec285d4a93674247e8eaa4ad20d9d2e49d37ab3`。
- 上游 `e5-sms.uc`：原始 `5a3f0ff9daa85e14cdd750faa6987eb89c2e6ec8bf6c8b5bf6074a98f547362d`；LF `fdf11c74c970c63352669f5ff587338137cab3e2c37e5ddf4a0f7cfce681a053`；已知旧适配 V1（LF）：`9031e59d349eed5055b99480c1d2721881c7112b8d84432d9e0c306ba8228253`。
- 上游 `sim-pin.uc`：原始 `e9543988af09e0ef844bec6d147818e178c7ec91f8635c66895b0830d0259b77`；LF `7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12`。
- 上游 `sim-pin` runner：原始 `82b28f2bc4a3d708f5a1c0796bb22011f3bcfdc19bd10820c7bde47b1b70737d`；LF `810654499668fd969d09d8b8977255235f27505c0e6a53f35bd060c4e4f5d7e5`。
- 旧 `mu300dash`：`a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c`；历史 c13 V1：`d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60`。
- Vendored `dash_patch.py`：`7bfe7625cc87deddc8c32589b2b8c3a6f9f7880d252f98aa81c3ce065d97efa5`。
- Vendored `panel_pin_patch.py`：`8b756eb73c906ec732ef6ead3a4c3f107edf3d159c5029210c01306ae1d478de`。

`vendor/dash_patch.py` 与 `vendor/panel_pin_patch.py` 是
`dash-compat/patch-mu300dash.py` 和 `panel-pin/generate.py` 的固定副本，
测试会逐字节核对来源，避免 staging 时依赖工作树中的可变文件。

## 产物清单

`stage.py` 始终管理下列 12 个目标文件。前 10 个来自 `payload/`，后 2 个由现有
root 的 `mu300dash` 和 `luci-app-mu300.json` 经确定性补丁生成。

| 目标路径 | 模式 | LF SHA-256 或生成规则 |
|---|---:|---|
| `usr/share/rpcd/ucode/e5status.uc` | `0644` | `2537e383e8a01532a99b2eb40cdb1b18093a75af2467b2e1252c1b8f57c033d8`（含 ModemManager 缓存读取） |
| `usr/libexec/rpcd/e5-cpu` | `0755` | `ab893f831bc1bb53fd64d06b477e3d6b1ac483489eef85b4696cc024209ad565` |
| `usr/share/rpcd/acl.d/e5-cpu.json` | `0644` | `eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7` |
| `usr/libexec/rpcd/e5-nv` | `0755` | `92505bcebcb8cd8848d32631287bc6ff830b2990d2cb669bce216c2ab62b5367` |
| `usr/share/rpcd/acl.d/e5-nv.json` | `0644` | `daafbf77eb143680b67fd510f41a15649015dc575e9fee886be8ec3aadea2770` |
| `usr/share/rpcd/ucode/e5-sms.uc` | `0644` | `147ff1766b85e712a0074f620ea97f6f267f83a6aac6f3bc14fd7aed2adaec0e`（V2） |
| `usr/share/rpcd/acl.d/luci-app-e5-sms.json` | `0644` | `1c81c2e2165cb4f1cb9dfe36c6a37fcd157daab2801af619c61d329168b0ad82` |
| `usr/libexec/unisoc-modem/sim-pin.uc` | `0644` | `7186eafe177c05be0b133015a838bb575c38d9f0315e3d4c03981617ef088d12`（上游内容，LF 归一化） |
| `usr/libexec/unisoc-modem/sim-pin` | `0755` | `a9866f94dec20eb623466c6548fe56b5b9f048bab36dd94d7439c9510de348df` |
| `usr/libexec/unisoc-modem/nx-sim-pin.uc` | `0644` | `38f51dc624e91e1d5e04bfd99949aa5981822331297b3e333fc4aa647334afb2` |
| `usr/libexec/rpcd/mu300dash` | `0755` | 旧源输入生成 `28712103c499e02fd3f7c8a170f2788ec479ce0f31d92e2c330bc8e00b1b904d`；V1 输入生成 `0898ea6690f5dc5bea4ef59fc8d3cd57cb32828449f3dab4db5ddb6185c143f0` |
| `usr/share/rpcd/acl.d/luci-app-mu300.json` | `0644` | 在现有角色中合并最小方法，保留原字段和其他对象权限 |

`sim-pin.uc` 直接复用上游实现。`sim-pin` runner 沿用上游 stdin、`/var/lock/unisoc-sim-pin-<slot>` 非阻塞锁和 `%J` 输出合同，将 AT 执行委托给板级
`nx-sim-pin.uc`。`nx-sim-pin.uc` 对每个命令重新确认 AT owner：只有
`/run/t551m-at2/cmd.sock` 的权限、socket 类型、`/proc/net/unix` 注册状态和请求
边界都通过时才发命令；旧 `/opt/mu300/bin/mu300-at` + `mu300cell` 只允许四个固定
只读查询，写方法明确返回不支持。凭据只存在于 ucode 内存与 root-only socket 请求，
不进入 shell argv、AT 历史或日志。

### 旧接口兼容与确认语义

- `e5status` 保留上游五个方法名与 `slot` 参数，`rates` 同时保留上游字段
  `card/ts/device/net` 和看板使用的 `ifindex`。活动卡依次检查
  `/run/mu300/sim-active-unknown`、`/run/mu300-data-sim-actual`、
  `/sys/module/sipc_wwan/parameters/card`、UCI `unisoc_modem.main.data_sim`。
- `e5-cpu` 保留上游 `list/get/apply/reset` 和响应字段；`apply` 逐项校验 policy、
  频率、governor、温区和 trip 2 只读保护，任一步失败会尝试回滚并报告
  `rollback failed` 或 `state mismatch`。
- `e5-nv` 保留上游 8 个方法名与参数占位。`preview`、`sync`、`backups`、
  `delete_backup`、`compress_backup`、`manual_backup`、`prepare_download`
  均在任何文件访问前返回 `{"ok":false,"error":"nv_read_only"}`；未知方法返回
  `nv_invalid_method`。
- `e5-sms` 保留上游七个方法和复合 ID 语义。`send` 对号码、正文长度、卡槽和
  字段白名单先校验再进入 ubus，错误只返回静态码；`switch_card` 只接受严格整数
  `0` 或 `1`，先读 `mu300dash.data_sim_get`，再调用
  `mu300dash.sim_set {slot:"0|1", current:"0|1", confirm:true}`。`sim_set`
  返回业务失败时不回退，只有方法不可用才以固定可执行路径和 argv 启动
  `/usr/sbin/e5-sim`，不使用 shell。
- `sim_set` 在 ucode 校验层强制 `confirm` 为 JSON `true`，并要求
  `slot/current` 为字符串 `"0"`/`"1"`；真实当前卡与 `current` 不一致时拒绝提交。
  新增标准接口具备确认门槛。旧 `data_sim_set`、`data_sim_get`、`data_sim_status`
  仍按原合同保留用于旧客户端兼容，旧 ACL 中已有的 `mu300dash` `write:["*"]`
  也保持原授权，不产生额外写权限。

### ACL 最小权限

- `e5status` 只加入 `luci-app-mu300.read.ubus` 的五个方法，`write.ubus` 中明确
  拒绝出现 `e5status`。
- `e5-cpu.json` 与上游逐字节一致：读 `get`，写 `apply`、`reset`。合并到
  `luci-app-mu300` 时拒绝已有方法集合的扩权或通配符。
- `e5-nv.json` 只保留 `read.ubus.e5-nv:["status"]`，`write:{}`，不含
  `cgi-io.download` 或 `/tmp/e5-nv-download/export-*.tar.gz` 文件读取权限。
  `stage.py` 还会拒绝把 `e5-nv` 写权限合并进 `luci-app-mu300` 或已有额外读方法。
- `luci-app-e5-sms.json` 与上游逐字节一致：read 为 `list/sim/forward_log` 和
  `uci e5-notify`，write 为 `send/delete/switch_card/forward_test` 和 `uci e5-notify`。
- `luci-app-mu300` 对 `mu300dash` 只补读方法 `sim_status`、`sim_pin_get`
  和写方法 `sim_set`、`sim_pin_unlock`、
  `sim_pin_set`、`sim_pin_change`；原有方法、其他对象和 UCI 字段全部保留。

`stage.py` 解析 ACL 时拒绝重复 JSON key、非法结构、symlink 路径、越界路径、
未知目标文件和未知内容。`--root` 先完成全部预检和内存计算，再以同目录临时文件
和 `os.replace` 写入，避免失败时留下半套覆盖；`--archive` 仅写固定 mtime/uid/gid
的 USTAR 增量文件，不压缩。

## 离线 staging

只能对离线 NX302J OpenWrt root 操作。目标 root 必须包含
`etc/e5/device-profile` 且值为 `nx302j`，已有 `usr/libexec/rpcd/mu300dash`、
`usr/share/rpcd/acl.d/luci-app-mu300.json`，以及安全的 AT owner：
`t551m-atd`，或带三个兼容标记的旧 `mu300-at`。工具不会启动 rpcd、连接 ubus、
执行手机命令或访问网络。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 e5-linux/devices/nx302j/rpc-compat/stage.py --check <offline-root>
python -B -X utf8 e5-linux/devices/nx302j/rpc-compat/stage.py --root <offline-root>
python -B -X utf8 e5-linux/devices/nx302j/rpc-compat/stage.py `
  --root <offline-root> --archive <offline-overlay.tar>
```

`--check` 只计算待改路径并在标准输出列出 `changed:`；`--root` 执行原子写入；
`--archive` 要求同时给出 `--root`，归档包含全部 12 个管理文件。错误信息以
`rpc-compat:` 前缀写到 stderr，退出码为 2。

## 离线测试

测试只使用临时目录、Python mock/模块加载、Node.js ucode 逻辑夹具和 Git POSIX
`sh -n`，不连接设备。运行命令：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/rpc-compat -p 'test_*.py' -v
```

当前环境为 Windows PowerShell、Python 3.11.4、Node.js v24.11.1。2026-12-18
完整结果为 `Ran 96 tests ... OK`。

| 测试文件 | 数量 | 覆盖内容 |
|---|---:|---|
| `test_rpc_compat.py` | 13 | staging 12 文件、幂等、确定性 archive、路径/权限/ACL 拒绝、原始与 V1 `mu300dash` 升级哈希、`sh -n`、SIM 编码与 rates 逻辑 |
| `test_status_runtime.py` | 7 | `e5status.uc` 五方法、活动卡优先级与 unknown marker、8 接口 rates、共享 inbox、双卡旧池聚合、坏元数据和只读边界 |
| `test_nv_runtime.py` | 9 | `e5-nv` 上游 schema、`status` 脱敏与 metadata 限制、symlink/超长/坏 JSON、7 个危险方法零文件访问拒绝、ACL/无写导入 |
| `test_cpu_runtime.py` | 23 | `e5-cpu` 的 `list/get/apply/reset`、设备门控、频率/温控/电压边界、持久化、锁与并发、回滚失败和状态不一致、ubus 白名单 |
| `test_sms_runtime.py` | 34 | `e5-sms` schema/ACL、双池解析、复合 ID、symlink/坏记录跳过、发送/删除/转发错误脱敏、`sim_set` 确认与 `e5-sim` 回退 |
| `test_pin_runtime.py` | 10 | 上游 SIM PIN 校验与四方法命令序列、t551m owner 重检、超时与无重试、旧 mu300cell 只读限制、凭据不回显和 runner 锁合同 |

`support/status_ucode_harness.cjs`、`support/sms_ucode_harness.cjs` 和
`support/dash_ucode_harness.cjs` 在 Node 中注入 `fs`、`uci`、`ubus`、`uloop`、
`socket`/`clock` 或 dash mock，执行真实 ucode 源文；它们验证控制流和参数处理，
不提供 libucode 解析器或 OpenWrt ABI。

## 无法离线验证项

以下项目需要后续在目标 OpenWrt/Linux 环境做只读或经授权的受控实机验证，本目录
测试结果不计入硬件验收。

- 真实 libucode 对 `e5status.uc`、`e5-sms.uc`、`nx-sim-pin.uc`、`sim-pin` 的
  解析、编译与库 ABI，包括 `fs.stat().dev`、`fs.popen`、`fs.open().lock`、
  `socket.poll`、`ARGV` 和 JSON 输出的实际行为。
- rpcd 加载对象、`ubus list e5status/e5-cpu/e5-nv/e5-sms` 的注册结果、真实
  `ubus call` 参数编解码，以及 LuCI 会话对上述 ACL 角色的实际授权。
- `mu300.dash`、`mu300dash` 在目标 root 上的真实模块路径、方法可用性和返回字段；
  `cpu_get/cpu_apply/cpu_voltage_get/cpu_voltage_save`、`data_sim_get`、`sms_send`、
  `sms_delete`、`forward_status`、`forward_test` 的实机响应和错误文本。
- `/run/t551m-at2/cmd.sock` 的实际权限、socket 与 owner 进程、`t551m-atd` 的
  `plain:true` 请求协议和超时行为；旧 `mu300cell` 的 FIFO、PID 与 `/opt/mu300/bin/mu300-at`
  合同；真实卡槽配置、双卡切换、SIM PIN/PUK 重试计数、CME 错误和 modem 固件行为。
- NX302J 实际 `/proc/uptime`、`/run/mu300-data-sim-actual`、`/sys/module/sipc_wwan/parameters/card`、
  `sipa_eth0..15`、`/etc/e5-sms/inbox.json` 与 `/etc/mu300/sms*` 数据；真实短信正文
  读取、发送、删除、转发和 `/usr/sbin/e5-sim` 回退路径。
- 真实 CPU/thermal/电压写路径、持久化文件、重启回放、与 LuCI/信息屏并发时的锁冲突、
  sysfs 写入失败后的回滚效果，以及 `voltage_actual` 的实测值（当前固定返回 `null`）。
- 真实目标 root 的文件所有权与权限位。Windows 上只验证归档内模式和语义，POSIX
  文件模式断言仅能在 POSIX 主机执行；`stage.py` 写入目标机后的权限也依赖目标文件系统。
- 设备部署、服务重载、实机写入、回滚、启动与 Android B 回退：本任务未访问设备，
  未提交、未推送、未修改本目录外任何文件。
