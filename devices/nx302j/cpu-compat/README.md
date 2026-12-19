# NX302J e5-cpu 兼容层

## 基线与哈希

- `e5-linux` 基线：`e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`（2026-12-15，`fix(e5): refine screen PIN layout and APN scope selection`）。
- `mu300-linux` 基线：`981ae59a53cfd1a8b2f9b60502170ec30dcff35f`（2026-12-15，`Merge remote-tracking branch 'upstream/HEAD' into nx302j`）。
- 本目录只包含源码兼容层、离线测试和审计说明。没有提交、推送、设备写入或远程连接。

关键上游文件 SHA256：

| 仓库 | 文件 | SHA256 |
|---|---|---|
| e5-linux | `openwrt/luci-app-t551m/root/usr/libexec/rpcd/e5-cpu` | `ec9338ede81662bea562e177149ab40388cd5a664ff40e2babbed4a10fb287b6` |
| e5-linux | `openwrt/luci-app-t551m/root/usr/libexec/unisoc-modem/cpu-control` | `97fb032c2f4b8c88d86fe8e313dbfbea026b171d836d20cb354a8ec992af0d79` |
| e5-linux | `openwrt/luci-app-t551m/root/usr/share/rpcd/acl.d/e5-cpu.json` | `735e3091c5fc1b433dd4276eee3a8825ae276ac145c2ffa8fb45961b63a54033` |
| e5-linux | `openwrt/luci-app-t551m/root/usr/share/luci/menu.d/e5-cpu.json` | `37ee5ba80c4fac9121f46503de42358b6dfe7d110ca3e0a0b897ec5275193489` |
| e5-linux | `openwrt/luci-app-t551m/htdocs/luci-static/resources/view/mu300/cpu.js` | `3d995e85bdb827c5c1c021cfa9785a7d997b0676d6530dd5ebae49e3e50e199a` |
| e5-linux | `openwrt/luci-app-t551m/root/etc/init.d/e5-cpu` | `fcc3b858ae7bf16deede4a4436029034d90de88d04c07ba5e727ef817c1d7e23` |
| mu300-linux | `openwrt/luci-app-mu300/root/usr/libexec/rpcd/mu300dash` | `a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c` |
| mu300-linux | `openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/cpu.uc` | `17c38d573a6534b8afc4301b1c28909c0c207acb8b2548ef32ac6fb42db15b45` |
| mu300-linux | `openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/cpu-thermal.uc` | `6a5bfe36a4442a90218619719efa2094e2ce05df055228940de78895a6af7e25` |
| mu300-linux | `openwrt/luci-app-mu300/root/usr/libexec/unisoc-modem/cpu-voltage.uc` | `9e2fbe071cf49fa68e68557dbfa95282a950ff7e5becd5d11b8d7f1776aff6da` |
| mu300-linux | `openwrt/luci-app-mu300/root/usr/share/rpcd/acl.d/luci-app-mu300.json` | `65c00112ecd1af61d840dc39bfadc5a46f50a2dbb536721ee1737958bbacc076` |
| mu300-linux | `openwrt/luci-app-mu300/root/etc/init.d/unisoc-cpu` | `d48f96b51dd51078526fc18921211219ea8016019c1c47d189de353f20391ed3` |

`stage.py` 对这六个 e5-linux 输入逐一校验固定 SHA256。任一上游文件变化都会停止生成，避免静默套用旧合同。`init` 和 `cpu-control` 只参与哈希核对，不进入输出文件。

已部署 `mu300dash` 与源码基线差异：

| 项目 | SHA256 | 字节数 |
|---|---|---:|
| 源码基线 `mu300-linux/.../mu300dash` | `a75879fc10cc6c65e66085835e6ae23df23b1fac259287cb94bc8a10a6be0b4c` | 27222 |
| `artifacts/logs/c13v3-session6-1217/dash-card-a.tgz` 内 `usr/libexec/rpcd/mu300dash` | `d52de6fe6449e0292eae01cd06346d4a8d994d5126a3ea0c3174d3331ac90d60` | 28857 |
| 归档文件 `dash-card-a.tgz` 自身 | `b002ad10f53e3b3a7421312581ea9d7faa58fa6029f03abd0250f5b7e98264b2` | 8888 |

归档清单 `dash-card-a-manifest.json` 记录的目标模式为十进制 `493`，即 `0755`，`files` 哈希与归档内 `d52de6fe...` 一致；其 `old` 字段记录旧哈希 `63ae0a69a86a7da94680383978ef7162c60bc6069b41c7210f59ef30f6cff778`。逐行差异集中在 `NX302J_MU300DASH_COMPAT_V1` 的 SIM/SMS 卡槽作用域处理；`cpu_get`、`cpu_apply`、`cpu_voltage_get`、`cpu_voltage_save` 四个 CPU 路由均保留，CPU 合同未改变。兼容层测试使用该合同的内存 fake，未把归档脚本当作本机实时后端。

本目录生成结果：

| 目标路径 | 模式 | SHA256 |
|---|---:|---|
| `usr/share/rpcd/acl.d/e5-cpu.json` | 0644 | `735e3091c5fc1b433dd4276eee3a8825ae276ac145c2ffa8fb45961b63a54033` |
| `usr/share/luci/menu.d/e5-cpu.json` | 0644 | `37ee5ba80c4fac9121f46503de42358b6dfe7d110ca3e0a0b897ec5275193489` |
| `www/luci-static/resources/view/mu300/cpu.js` | 0644 | `3d995e85bdb827c5c1c021cfa9785a7d997b0676d6530dd5ebae49e3e50e199a` |
| `usr/libexec/rpcd/e5-cpu` | 0755 | `ab893f831bc1bb53fd64d06b477e3d6b1ac483489eef85b4696cc024209ad565` |
| `usr/share/rpcd/acl.d/luci-app-mu300.json`（传入基线 ACL 后合并） | 0644 | `ed60648dfc582e3d87928bf6ccc3e2bbfa24cff8a8897f5705a80cf9c362fa38` |

兼容层不生成 `etc/init.d/e5-cpu`、`etc/e5-cpu.json`、`etc/e5-cpu-voltage.json`、`etc/e5-cpu-voltage-armed.json`，也不生成任何 audio、Bluetooth、misc、NV 或校准路径。

## 上游 RPC 合同与复用分界

上游 `e5-cpu` 对象合同：

| 方法 | 参数 | 结果 |
|---|---|---|
| `list` | 无 | `{"get":{},"apply":{"changes":{},"persist":true},"reset":{}}` |
| `get` | 无 | CPU policy、温区、持久化标记和电压状态 |
| `apply` | `changes`（含 `policies`、`thermal`），`persist` 可省略或为布尔值 | 应用并回读快照 |
| `reset` | 无 | 调频/温控恢复启动基线，电压保存为下次启动原厂值 |

上游 `e5-cpu` 的 `apply` 策略项字段为 `id`、`cpus`、`min`、`max`、`governor`、`voltage_next`；温控项字段为 `zone`、`trip`、`temp`。上游 `cpu-control` 把调频和温控写入同一个 `/etc/e5-cpu.json`，把下次启动电压写入 `/etc/e5-cpu-voltage.json`，并维护 `/etc/e5-cpu-voltage-armed.json`。

`mu300dash` 实际合同：

| 方法 | 参数 | 结果或副作用 |
|---|---|---|
| `cpu_get` | 无 | `ok`、`policies`、`zones`、`persist`、`thermal_persist` |
| `cpu_apply` | `{"payload":"<JSON 字符串>"}` | payload 含 `scope`（`frequency` 或 `thermal`）、对应 `changes`/`thermal`、`persist`，可选 `reset` |
| `cpu_voltage_get` | 无 | `ok`、`supported`、`firmware`、`domains`、`offsets`、`pending`、`recovery` |
| `cpu_voltage_save` | `{"payload":"{\"offsets\":[...]}"}` | 保存下次启动的三个域偏移，不直接改当前电压 |

`mu300-linux` 的 `cpu.uc` 把频率和温控分别保存到 `/etc/unisoc-modem/cpu.json` 的两个作用域；`cpu-voltage.uc` 使用 `/etc/unisoc-modem/cpu-voltage.json`、`/etc/unisoc-modem/cpu-voltage-armed.json` 和 `/run/unisoc-cpu-voltage-recovery.json`。`mu300dash` 的 `cpu_apply` 转发到 `/usr/libexec/unisoc-modem/cpu`，后者对写操作使用非阻塞 `flock`；`cpu_voltage_save` 转发到 `/usr/libexec/unisoc-modem/cpu-voltage`，使用独立阻塞锁。

复用与适配分界：

- 逐字节复用：`e5-cpu` ACL、LuCI 菜单和 `mu300/cpu.js` 视图。它们继续调用 `e5-cpu` 对象，字段布局保持上游合同。
- 适配替换：仅 `usr/libexec/rpcd/e5-cpu` 改为本目录的 `e5-cpu.py`。它调用 `mu300dash` 的四个 CPU 方法，合并 `cpu_get` 与 `cpu_voltage_get`，拆分 `scope`，并把 `voltage_next` 映射到独立的 `cpu_voltage_save`。
- 不部署：上游 `etc/init.d/e5-cpu`、`unisoc-modem/cpu-control` 和 e5 配置文件。NX 继续使用板级 `unisoc-cpu` 服务与 `mu300dash`。
- ACL 合并：`stage.merge_existing_acl` 在现有 `luci-app-mu300` 角色中只补充 `e5-cpu` 的读 `get` 和写 `apply`、`reset`。其他对象、字段、UCI 权限和已有 `e5-cpu` 权限均保留；已有 `e5-cpu` 方法集合与合同不一致时直接拒绝，避免扩权。
- 后端调用：`UbusBackend` 只允许四个 `mu300dash` 方法，使用参数列表调用 `subprocess.run`，不经过 shell。

## 安全控制表

| 控制面 | 允许条件 | 拒绝条件 |
|---|---|---|
| 频率 `min`/`max` | 必须是当前 policy 的 `frequencies` 成员，同时落在 `hardware_min` 至 `hardware_max`，且 `min <= max` | 未知频率、非整数、布尔值、浮点、越界、倒置范围 |
| governor | 必须属于当前 `governors` 列表 | 空值、未知名称、非字符串 |
| CPU topology | 请求中的 `cpus` 必须等于当前 policy 的 `cpus` | 拓扑变化或 policy 不可写 |
| policy 选择 | 已存在、未重复、`writable` 为真 | 未知 policy、重复 policy、离线 policy、未知字段 |
| 温区选择 | 只允许唯一的 `soc-thmzone`，且 trip 0/1/2 各唯一 | 其他温区、重复温区、缺失或重复 trip |
| trip 0/1 | `passive`、后端可写；trip 0 为 40000 至 70000，trip 1 为 41000 至 85000；1000 步进；trip 0 < trip 1 | 越界、非整千、顺序不递增、重复、不可写、非 passive |
| trip 2 | 必须为 `critical` 且温度 110000；始终只读 | 修改 trip 2、类型变化、临界温度变化 |
| 电压 `voltage_next` | 整数，-50000 至 25000，3125 步进；非零值要求后端 `supported` 且设备为 `nx302j`；零值用于清除下次启动偏移 | 越界、非步进、非整数、布尔值、无电压域、后端不支持非零值 |
| 设备门控 | `apply`/`reset` 要求 `/run/mu300/device` 内容去除空白后等于 `nx302j` | 文件缺失、其他板型或读取失败 |
| 写锁 | `apply`/`reset` 使用 `/run/e5-cpu-compat.lock` 的 `fcntl.flock(LOCK_EX)`；`get` 不加写锁 | 锁文件无法创建或获取 |
| 持久化 | `persist` 只接受 `true`、`false` 或省略；显式 `true` 要求至少一个可写控制面 | 非布尔类型、无控制面时要求持久化、控制面不可用时清除或刷新已保存配置 |

温控边界按 NX 历史 `soc-thmzone` 的 trip 0=70000、trip 1=85000、trip 2=110000 收窄。后端报告的 `writable` 仍必须为真；`trip 2` 在适配层被强制改回只读。其他温区即使后端报告可写，适配层也不开放控制。

`get` 返回的字段保持上游布局，包括 `ok`、`available`、`policies`、`zones`、`persistent`、`voltage_writable`、`voltage_boot_writable`、`voltage_reboot_required`、`voltage_min`、`voltage_max`、`voltage_step`、`voltage_unavailable_reason`、`voltage_error`、`overclock_available`、`last_boot_error`。policy 内包含 `effective_min`/`effective_max`、`voltages`、`voltage_domain`、`voltage_offset`、`voltage_next`、`voltage_boot_writable`、`voltage_actual`、`sram_voltage_actual`。`mu300dash` 当前不提供实测 regulator 读数，因此两个 `voltage_actual` 字段保留为 `null`，UI 显示为不可用。

## 事务、回滚与并发边界

单次 `e5-cpu.apply` 在一个适配层写锁内按以下顺序执行：

1. 读取 `cpu_get` 和 `cpu_voltage_get`，校验全部请求。
2. 调用 `mu300dash.cpu_apply` 应用频率作用域。
3. 调用 `mu300dash.cpu_apply` 应用温控作用域。
4. 调用 `mu300dash.cpu_voltage_save` 保存下次启动电压。
5. 重新读取状态并返回快照。

任一步返回失败时，适配层按相反顺序尝试回滚：先恢复电压（仅当本次尝试过电压），再恢复温控（仅当本次尝试过温控），再恢复频率（仅当本次尝试过频率）。回滚后再次读取状态，比较 policy 的 `cpus`、`min`、`max`、`governor`、温控 trip 的 `type`、`temp`、`hysteresis`、`throttles_cpu`、`writable`、持久化标记和电压偏移。调用失败、读回失败或状态不一致都会返回包含 `rollback failed`、`voltage/thermal/frequency rollback failed`、`state mismatch: ...` 的明确错误。

回滚边界：

- 单次适配层调用内的回滚可以覆盖“频率成功、温控失败”“温控成功、电压失败”以及回滚调用本身失败；回滚失败会保留明确错误，不能保证恢复原状。
- 回滚不是跨进程事务。LuCI 的 `mu300/cpu.js` 直接调用 `mu300dash`，信息屏的 `/opt/nx-e5` 控制链使用 `nx-cpu-reader`，它们和 `e5-cpu` 兼容层使用不同锁文件。跨页面并发写入可能交错，适配层的锁不能阻止另一个页面在回滚前改写同一 sysfs 或配置文件。
- `mu300` 的 `cpu` 包装器对写操作使用非阻塞 `flock`；适配层在自身锁内调用时，如果后端锁被其他进程占用，后端返回忙错误，适配层随后尝试回滚。回滚本身仍可能与并发写入竞争。
- 掉电、进程被杀或内核在 sysfs 写入中途失败不在软件回滚保证范围内。电压只保存为下次启动配置，当前启动内的活动偏移不会被 `cpu_voltage_save` 即时修改。
- 适配层在所有可写 policy 或温控 trip 不可用时拒绝清除或刷新已保存的调频/温控配置，因为 `mu300 cpu.uc` 的 `apply` 要求非空 changes/thermal 数组。该限制防止空请求误删配置，也意味着离线状态下无法通过本 RPC 清空旧配置。

## 持久化与启动所有权

`e5-cpu.py` 不创建任何配置文件，不写入 `/etc/e5-cpu.json`，不生成 e5 的 init 脚本。调频和温控的持久化由 `mu300dash` 的 `cpu_apply` 负责，落在 `/etc/unisoc-modem/cpu.json` 的 `frequency`、`thermal` 作用域；电压由 `cpu_voltage_save` 负责，落在 `/etc/unisoc-modem/cpu-voltage.json`，启动武装状态在 `/etc/unisoc-modem/cpu-voltage-armed.json`。

`persist` 语义按上游组合合同映射到两个独立后端作用域：

- `persist: true`：将当前可写频率和温控设置写入 `cpu.json` 的两个作用域。`get` 的 `persistent` 在任一作用域存在时为真。
- `persist: false`：清除对应已保存作用域。存在已保存作用域但对应控制面不可写时返回错误，避免产生部分清除。
- 省略 `persist`：保留已有持久化状态；若任一后端作用域已经持久化，则刷新两个作用域以维持组合配置一致。若两个作用域都未持久化，则只在当前启动内应用。
- `voltage_next` 不受 `persist` 控制，单独保存到 `cpu-voltage.json`；`reset` 将下次启动偏移写为 `[0, 0, 0]`，活动偏移需重启后才恢复。

启动所有权属于 `mu300-linux` 的 `etc/init.d/unisoc-cpu`（`START=99`）。它调用 `/usr/libexec/unisoc-modem/cpu boot` 读取 `/etc/unisoc-modem/cpu.json`，再调用 `cpu-voltage confirm` 确认电压读回。NX 不部署上游 `e5-cpu` init，因此兼容层没有第二套开机回放。

双持久化源收敛风险：

- 信息屏 `/opt/nx-e5` 通过 `tools/nx-display/nx-cpu-reader` 读取和写入 `/opt/nx-e5/cpu-settings.json`、`/opt/nx-e5/thermal-settings.json`。兼容层写入 `/etc/unisoc-modem/cpu.json`。两套频率/温控配置和锁命名空间独立，在 LuCI 兼容页与信息屏之间不会自动收敛；开机回放只读取 `mu300` 的 `cpu.json`。
- 信息屏电压适配 `tools/nx-display/nx-voltage.uc` 调用同一个 `mu300` 的 `/usr/libexec/unisoc-modem/cpu-voltage`，电压配置最终共享 `/etc/unisoc-modem/cpu-voltage.json`。频率/温控仍存在双源差异。
- 兼容层不引入第三套持久化。若镜像仍保留上游 `e5-cpu` 的 `cpu-control` 或 `e5-cpu` init，才会重新出现 `/etc/e5-cpu.json` 来源；NX 原生 UI 打包路径当前把 `cpu-control` 替换为 `nx-cpu-reader`，本目录的 `stage.py` 也不会生成 e5 init。

## 离线验证

测试环境：Windows PowerShell，Python 3.11.4。`PYTHONDONTWRITEBYTECODE=1` 与 `python -B` 同时使用，避免生成 `__pycache__` 和 `.pyc`。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s e5-linux/devices/nx302j/cpu-compat -p "test_*.py" -v
```

实际结果：

```text
Ran 27 tests in 0.243s
OK
```

覆盖内容：

- 上游六个输入 SHA256 校验、原字节复用、目标路径与模式、无 init、无 audio/Bluetooth/misc/NV 路径。
- `list`/`get`/`apply`/`reset` RPC 合同、畸形 JSON、未知方法、非对象请求和错误 `persist` 类型。
- `cpu_get` 字段转换、effective 字段回退、电压表与三域合并、supported、unavailable、缺失电压后端和设备门控。
- 频率、governor、topology、最小/最大值、类型、policy 重复/离线、温区名称、trip 0/1 边界与顺序、trip 2 只读、临界温度保护。
- 频率成功温控失败回滚、温控成功电压失败回滚、电压回滚失败、频率回滚失败、状态不一致和明确 `rollback failed` 报错。
- `persist` 的 true/false/省略语义、`reset` 语义、电压 next-boot 语义和 unsupported 非零值拒绝。
- `/run/mu300/device` 写门控、兼容层写锁注入与并发串行化、`UbusBackend` 四方法白名单、参数列表调用、无 shell 和失败响应。
- 现有 `luci-app-mu300` ACL 合并保留原字段、幂等、拒绝已有 `e5-cpu` 扩权。

## 实机证据

### 当前 Android 状态（主会话提供）

- 设备：NX302J，当前运行 Android，槽位 `_b`。
- uptime：733 秒。
- USB 状态：`charging,adb`。
- 主机侧：没有 COM9，没有 USB NCM。
- `192.168.77.1` 是 Tailscale 路由地址，不能作为手机 USB NCM 地址。

以上是主会话提供的当前只读观察，本分工没有通过 ADB、SSH 或设备命令复核，也没有执行任何写入。

### 历史 Linux 只读证据

- `artifacts/nx-display/upstream-gap-final-20261216.json`（SHA256 `79b41cd3769c5fa90a8a96ce1f3e04e0ceca4febd3362b75b8829cf50e7d11f5`）：早期 Linux 只读快照。`cpu_backend` 记录 `policy0`（CPU 0-3）、`policy4`（CPU 4-6）、`policy7`（CPU 7），`soc-thmzone` 的 trip 0/1/2 为 70000/85000/110000，`persist` 和 `thermal_persist` 为 false。该文件属于历史 Linux 试启动，不能证明当前 Android 或当前 OpenWrt 状态。
- `artifacts/logs/c13v3-session6-1217/cx60-recheck-1218.json`（SHA256 `770ab26abaab8247a0d86db6420ce907ee8647544f79ab430f4394a968cced5b`）：历史 Linux 页面与 RPC 检查。记录 `e5-cpu` 服务为 false、`mu300dash.cpu_get` 返回 `ok:1`，并记录 `mu300/cpu` 菜单哈希 `39ae5408e327b920dfdad103ceda59cd9e69dd718f81d3fc3a8db4c4016ef485`。该文件不能替代当前设备复验。

### 当前 Linux / OpenWrt 状态

- 当前 Linux/OpenWrt 未部署，待复验。
- 当前没有本工作产生的实机 RPC 结果、ACL 生效结果、重启回放结果或电压生效结果。
- 本工作只有源码和离线测试证据，未做当前设备实机验收。

后续只读复验命令清单：

```sh
cat /run/mu300/device
cat /proc/sys/kernel/random/boot_id
ubus list e5-cpu
ubus call e5-cpu get
ubus list mu300dash
ubus call mu300dash cpu_get
ubus call mu300dash cpu_voltage_get
ls -l /usr/libexec/rpcd/e5-cpu /usr/libexec/unisoc-modem/cpu /usr/libexec/unisoc-modem/cpu-voltage
sha256sum /usr/libexec/rpcd/e5-cpu
ls -l /etc/init.d/e5-cpu /etc/rc.d/S*e5-cpu 2>/dev/null
cat /usr/share/rpcd/acl.d/e5-cpu.json
cat /usr/share/rpcd/acl.d/luci-app-mu300.json
ls -l /etc/unisoc-modem/cpu.json /etc/unisoc-modem/cpu-voltage.json /opt/nx-e5/cpu-settings.json /opt/nx-e5/thermal-settings.json 2>/dev/null
cat /sys/class/thermal/thermal_zone19/type
for t in 0 1 2; do cat /sys/class/thermal/thermal_zone19/trip_point_${t}_type; cat /sys/class/thermal/thermal_zone19/trip_point_${t}_temp; done
```

## 未解决风险

- 跨页面并发不是原子事务。兼容层锁只覆盖自身 `apply`/`reset`，无法串行化 `mu300/cpu.js`、信息屏 `nx-cpu-reader` 和兼容层的并发写入。
- 频率/温控存在 `/opt/nx-e5` 与 `/etc/unisoc-modem` 双持久化源；开机回放只使用 `mu300` 路径。两套页面之间不会自动同步或收敛。
- `mu300dash` 不提供 regulator 实测电压，`voltage_actual` 与 `sram_voltage_actual` 固定为 `null`。
- `mu300` 的 `cpu` 写入口使用非阻塞锁；并发冲突时的回滚仍可能被其他写入者打断。
- 离线测试在 Windows 使用 fake locker 验证锁调用顺序；真实 OpenWrt 上的 `fcntl` 锁、rpcd ACL 会话和 ubus 进程间行为尚未实机验证。
- 所有可写控制面离线时，适配层无法通过当前 RPC 清除或刷新旧的调频/温控持久化配置。
- 当前设备运行 Android，当前 Linux/OpenWrt 未部署。历史 Linux JSON 和归档 `mu300dash` 只能作为历史证据，不能替代当前实机验收。
