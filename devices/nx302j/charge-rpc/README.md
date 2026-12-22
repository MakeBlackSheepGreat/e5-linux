# NX302J 上游 e5-charge RPC 与板级分派

## 设计

本目录以 `e5-linux@e12e6b0` 的上游 `luci-app-t551m` 为 RPC 基线，并保留
NX302J 的 BQ256xx/SC27xx 板级策略：

- `/usr/libexec/rpcd/e5-charge` 原字节安装上游 Python shim，权限 `0755`。
- `/usr/lib/e5/e5_charge.py` 以上游模块为基线，仅在文件末尾追加 NX302J
  板级分派代码，权限 `0644`。
- 只有 `/etc/e5/device-profile` 等于 `nx302j` 时启用板级分派。此时
  `METHODS` 保留上游的 `get`、`configure`、`full_once`，并增加
  `pause`、`resume`。其他板型继续执行上游的 `/sys/class/power_supply`
  状态读取、UCI 写入和 `/etc/init.d/e5-charge reload` 逻辑。
- `/usr/libexec/e5-charge-core.uc` 是 NX302J 唯一策略所有者，
  `/usr/libexec/e5-charge-cli.uc` 是导入该控制器的薄 CLI。
- 控制器每次读取或写入 UCI 都重新创建 cursor，避免常驻 daemon 复用旧快照
  把外部写入的 `full_once` 或阈值回滚。NX 写操作成功后还会调用上游
  `/etc/init.d/e5-charge reload`，让常驻控制器立即按新策略重新接管。
- NX 的 `get` 无锁执行 `/usr/bin/ucode /usr/libexec/e5-charge-cli.uc get`。
- NX 的 `configure`、`full_once`、`pause`、`resume` 统一通过
  `/usr/bin/flock -n /run/e5-charge.lock` 串行调用 CLI。子进程使用固定
  argv 列表，禁用 shell 拼接。
- `configure` 在启动子进程前严格验证 `enabled`、`start`、`stop` 和可选的
  `power_on`。`power_on` 缺省、`None` 或空字符串时省略该参数，整数 `0`
  会原样传递。
- RPC 解析 CLI 的 JSON 对象并保留 core 返回的 `ok`、`error` 与全部字段。
  写操作无输出且退出码为 `1` 时返回 `charge_busy`，其余缺失输出、坏
  JSON 或非对象结果返回 `charge_unavailable`。

本目录不覆盖 `www/luci-static/resources/mu300/charge.js`，也不安装
`usr/share/rpcd/acl.d/luci-app-nx-charge.json`。上游 `charge.js` 与上游
`luci-app-mu300.json` ACL 保持原样。屏幕 UI 和 UFI 继续复用 core 返回的
`supported/available/capacity/current_ma/status/online/enabled/start/stop/`
`power_on/full_once/paused/stopped/reason/pending/nx_gate/charge_type` 字段。

## 生成目标

| 路径 | 模式 |
|---|---:|
| `usr/libexec/e5-charge-core.uc` | 0644 |
| `usr/libexec/e5-charge-cli.uc` | 0644 |
| `usr/lib/e5/e5_charge.py` | 0644 |
| `usr/libexec/e5-charge` | 0755 |
| `etc/init.d/e5-charge` | 0755 |
| `usr/libexec/rpcd/e5-charge` | 0755 |

`stage.py` 返回上述文件，`charge-stage.py` 是兼容委托入口。基础 e5 rootfs
提供 `/etc/config/e5-charge`，staging 保留现有用户配置。

## 保留的 NX302J 行为

- 使用 `sc27xx-fgu` 与 `bq256xx-charger`
- 达到 `stop` 写 `N/A`，回落到 `start` 恢复 `Fast`
- BQ256xx 带电源路径，单纯停充时 USB 仍给整机供电、电池长期停在 100%。
  停充期间将 `input_current_limit` 临时限到 100 mA，让电池承担系统负载并向
  `start` 放电；恢复正常充电时还原原限流。该板级行为对应上游
  `aw322xx_charger/high_impedance_enable` 在无电源路径充电器上的放电效果。
- 手动 `paused` 与恢复
- `full_once` 在 100% 充电持续 120 秒或状态为 `Full` 后恢复原上限
- OTG/ACA 或 Type-C `source` 角色下不启动充电，并记录 `pending`
- `power_on` 变化认领 `nx_gate=1`，门控缺失时失败关闭
- 启动门控保持 25 秒硬上限，不修改启动槽、`misc`、块设备或文件系统挂载

## 离线验证

```powershell
python -B -X utf8 -m unittest discover -s devices/nx302j/charge-rpc -p "test_*.py" -q
python -B -X utf8 devices/nx302j/test_identity.py -q
python -B -X utf8 devices/nx302j/test_stage_runtime.py -q
```

## 剩余风险

- 当前主机没有真实 `ucode` 可执行文件，离线测试验证 Python 分派、CLI
  argv、JSON 映射和既有 core 策略语义，最终仍须在目标机验证真实 ucode
  模块导入、rpcd 与 ubus ACL。
- 上游 `luci-app-mu300.json` ACL 只授权 `get`、`configure`、`full_once`。
  `pause` 与 `resume` 为 NX 板级扩展，上游网页不提供对应按钮。
- 仓库外旧的 Python 回退路径如果仍被独立工具调用，需要按各自所有权迁移。
- `tools/nx-display/build_native_ui.py` 仍负责组合板级策略与原生 UI；本目录
  不修改该上游公共打包脚本。
