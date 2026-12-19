# NX302J `mu300dash` 标准 SIM 与速率兼容增量

本目录只保存 NX302J 的离线增量生成器、逻辑夹具和测试。当前没有部署到设备，没有修改运行中的 UCI、服务或启动流程，也没有提交或推送。

## 上游与实际发行对照

基准版本为 `e5-linux` 提交 `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。畅行 60 实际发行中的 `mu300dash` 使用以下公共接口：

- `sim_set` 接收字符串参数 `slot`、`current`、`confirm`。`slot/current` 只接受 `"0"` 或 `"1"`，`confirm` 只接受 JSON `true`。
- `sim_status` 接收字符串参数 `id`，上游任务号必须是 32 位小写十六进制。
- `rates` 接收字符串参数 `slot`，由 `e5status rates` 返回 `card/ts/device/net`。
- `button_set` 的声明包含 `long`、`long_command`、`double`、`double_command`、`power_double`、`power_double_command`。

NX302J 历史 Linux 基线使用 `mu300-linux` 后端，关键差异如下。

| 方法 | 畅行 60 实现 | NX302J 旧实现 | V2 适配 |
|---|---|---|---|
| `sim_set` | 调用 `data-sim set`，由 `e5-sim` 切卡并生成 `uuid4().hex` | 没有该方法，旧入口为 `data_sim_set.target` | 严格校验后读取真实 `data-sim get`，再调用现有 `data-sim start` |
| `sim_status` | 轮询 `data-sim status` 的 32 位任务 | 没有该方法，旧入口为 `data_sim_status.id` | 把旧 10 位任务号可逆编码为 32 位 token，解码后调用真实 `data-sim status` |
| `rates` | `e5status rates` 按 `slot` 读取 SIPA 计数器 | `rates` 没有参数，交给 `dashboard-rates` | 克隆上游按卡聚合逻辑，读取 NX302J 的实际 SIPA 接口 |
| `button_set` | 六参数 | 六参数已经存在 | 保留原声明和 `$DASH/buttons set` 分派 |

历史 c13 V1 基线的方法声明来自 [cx60-recheck-1218.json](../../../../artifacts/logs/c13v3-session6-1217/cx60-recheck-1218.json)。脱敏后的实际方法面如下。

```text
sim_get              []
data_sim_get         []
data_sim_set         [target]
data_sim_status      [id]
rates                []
button_set           [double, double_command, long, long_command,
                      power_double, power_double_command]
wifi_sleep_get       []
```

同一历史样本中的只读调用为：

```text
mu300dash.wifi_sleep_get
{"ok":true,"supported":true,"minutes":10}

mu300dash.sim_get
{"ok":1}
```

该样本只保存了 `sim_get` 的摘要，没有保留完整字段。V1 当时缺 `sim_set`、`sim_status`，`rates` 也缺 `slot`。因此本目录只补齐这些分配项，SIM PIN 留给独立工作。

## 增量内容

`patch-mu300dash.py` 只接受真实 `mu300-linux` 后端，并提供三种结果。

- 原始 `mu300-linux` 源可一次生成 V1 加 V2。
- 已部署的 c13 V1 源可原位升级到 V2。
- 已生成的 V2 源重复执行时保持字节不变。

生成器保留 `data_sim_get/set/status`、`sim_get`、现有 SMS 后端、`sms_send.card/slot`、Wi-Fi 休眠、六参数 `button_set` 和其他旧方法。它拒绝畅行 60 的 `t551m-sms` 实现、未知布局、重复标记和不完整 V1/V2 修改。

### `sim_set`

处理顺序固定如下。

1. 读取 stdin 中的 JSON，并在进入 SIM 后端前完成严格校验。
2. 调用现有 `$DASH/data-sim get`。
3. 实际卡与请求的 `current` 不一致时拒绝提交。
4. 实际卡、保存卡和目标卡一致且 `ready:true` 时返回
   `{"ok":true,"state":"done","target":"0|1","unchanged":true}`。
5. 其他可执行情况调用现有 `$DASH/data-sim start <target>`，不调用 `data-sim set`，不创建第二条 AT 通道。
6. 后端失败、双卡未就绪、射频检查失败或任务提交失败均保留为
   `ok:false,state:error`。

### 任务号兼容

旧 `lock-jobs.sh` 生成 10 位 `[A-Za-z0-9]` 任务号。上游页面只接受 32 位小写十六进制，因此 V2 使用下列可逆编码：

```text
每个 base62 字符编码为两位十六进制，共 20 位
追加 12 个 0，最终得到 32 位 token
```

`sim_status` 同时接受新 token 和旧 10 位任务号。它只把真实后端的 `queued` 映射为上游认识的 `running`，并传播后端 `state`、`ok` 和 `error`。`done` 只在后端实际返回完成时出现，`running` 和失败状态不会改写成成功。

### `rates`

显式 `slot 0` 只聚合 `sipa_eth0` 到 `sipa_eth7`。显式 `slot 1` 只聚合 `sipa_eth8` 到 `sipa_eth15`。显式卡槽不会回退到另一张卡。

省略或传入空 `slot` 时，活动卡按以下顺序只读判定：

1. `/run/mu300/sim-active-unknown` 存在时返回 `Invalid SIM slot`。
2. `/run/mu300-data-sim-actual`。
3. `/sys/module/sipc_wwan/parameters/card`。
4. UCI `unisoc_modem.main.data_sim`。

返回值同时包含上游字段和旧看板字段。

```text
上游字段  card, ts, device, net
旧字段    available, device, ifindex, boot_id, ts, rx, tx
```

主接口不存在时返回 `net:null,available:false`。计数器缺失时保持不可用。读取到负计数或时钟不可读时返回显式错误。该方法只读取 sysfs、procfs 和 UCI，不访问 SIM 后端，也不发 AT。

## 固定输入与产物

| 文件 | 大小 | SHA-256 |
|---|---:|---|
| `mu300-linux` 旧 `mu300dash` | 27,222 | `a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c` |
| c13 已部署 V1 `dash-card-a.tgz` 成员 | 28,857 | `d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60` |
| 原始旧源生成的 V2 | 41,338 | `24780e9995c529326a34b6c2d05778188a08324b32de5b5f92fb1553191fd9f1` |
| 已部署 V1 升级的 V2 | 41,187 | `a86b5cbcc1ddfdc12e4c06d4174c2b40611942b65631e0f04d4b5d93b5d865d2` |

`usb-compat` 当前把原始旧源生成的 V2 哈希登记为已知集成基线。其他并行任务若改变 `mu300dash` 布局，相关生成器会拒绝未知哈希，合并时需要显式复核。

## 离线检查与生成

仅对离线源或离线 staging 目录运行以下命令。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/dash-compat/patch-mu300dash.py `
  --check <offline-mu300dash>
```

输出必须是独立的离线目标。生成器拒绝覆盖输入文件，并在默认情况下拒绝覆盖已有输出。

```powershell
python -B -X utf8 e5-linux/devices/nx302j/dash-compat/patch-mu300dash.py `
  <offline-mu300dash> -o <offline-output-mu300dash>
```

再次检查生成结果：

```powershell
python -B -X utf8 e5-linux/devices/nx302j/dash-compat/patch-mu300dash.py `
  --check <offline-output-mu300dash>
```

预期 `compatibility_version` 为 `2`，`state` 为 `patched`。

## 离线测试

在工作区根目录运行：

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/dash-compat `
  -p 'test_*.py' -v
```

当前 47 项测试全部通过。覆盖范围如下。

- 原始旧源、V1 升级、V2 幂等、CRLF、错误布局、重复标记和并行修改拒绝。
- `slot/current/confirm` 类型与取值严格校验，非法请求不会进入旧后端。
- `current` 过期拒绝、同卡完成、未就绪提交、后端失败和异常 JSON。
- 10 位旧任务号与 32 位 token 的双向映射，非法 token、状态传播和中断拒绝。
- `slot 0/1` 八接口隔离、活动卡判定顺序、接口缺失、计数器缺失和负值。
- `data_sim_*`、`sim_get`、Wi-Fi 休眠、六参数 `button_set` 和旧字段保留。
- Git POSIX `sh -n` 语法检查。
- 用固定旧源和真实 c13 V1 归档执行离线生成，并核对两个 V2 哈希。

测试环境为 Windows PowerShell、Python 3.11、Node.js v24.11.1 和 Git POSIX `sh`。`ucode_logic_harness.cjs` 执行嵌入 ucode 源码的同一控制流，并模拟 `fs/json/type/match/int/substr/split/trim/sprintf/getenv` 等内建。该夹具不提供真实 libucode 解析器、rpcd 协议、LuCI ACL 或 OpenWrt ABI 验收。

## 当前设备证据

### Android 可读

主会话通过 ADB 只读确认：

```text
系统      Android NX302J
当前槽    _b
uptime    约 733 秒
USB       charging,adb
COM9      无
USB NCM   无
```

`192.168.77.1` 是 Tailscale 路由，不能用作 NX302J USB NCM 地址。当前只读摘要没有提供 Android `boot_id`，因此本目录不声明当前 Android boot ID。

### Linux OpenWrt 历史证据

历史 c13 样本记录了 Linux `boot_id`：

```text
45c75d41-46d1-4afa-8b7c-510370f103db
```

该样本中的 uptime 为 10,324 秒。历史 V1 部署使用同一启动，经 `sh -n`、方法声明和 `wifi_sleep_get` 回读，原件保存在设备 `/etc/nx-cx-screen/dash-card-a`。证据见 `artifacts/logs/c13v3-session6-1217/dash-card-install.txt` 与 `cx60-recheck-1218.json`。

当前设备已回到 Android，没有可用的 USB NCM 或 Linux OpenWrt SSH 会话。当前 V2 没有在真实 `ubus`、`rpcd` 或 libucode 中执行。相关实机输出统一标为 Linux 待复验。

## 未执行事项与风险

- 未部署 V2，未重启，未 reload/restart 服务，未修改 UCI、SIM、射频、网络、启动槽或任何设备文件。
- 未执行切卡、AT、短信、SIM PIN、Wi-Fi 或蜂窝状态变更。
- 未连接 `192.168.77.1`，未尝试密码认证，未读取凭据、SIM PIN、短信正文或 Wi-Fi 密码。
- Node 夹具不能证明真实 ucode 语法、libucode 行为、rpcd 超时和 LuCI ACL 已通过。
- 32 位 token 只适用于本兼容层产生的旧 10 位任务号。它不能把上游已经存在的真实 32 位任务号解码为 NX302J 旧任务。
- V2 通过现有 `data-sim start` 提交旧异步任务，没有复制 `e5-sim`，也没有新增独立切卡实现。
- 当前 Android 状态不能验证 Linux 侧 `data-sim get` 的 `ready/actual_sim/saved_sim` 字段、SIPA 计数器或 `sim_status` 输出。恢复 Linux 后需要先做只读方法核对，再进行受控写入验收。
