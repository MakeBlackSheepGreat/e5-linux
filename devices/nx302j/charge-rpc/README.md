# NX302J 原生 e5-charge 充电后端

## 设计

本目录只安装上游 `e5-charge` 对象和 NX302J 板级策略：

- UCI：`e5-charge.main`，配置文件 `/etc/config/e5-charge`
- 原生服务：`/etc/init.d/e5-charge`、`/usr/libexec/e5-charge`
- 运行状态：`/run/e5-charge.json`
- 写锁：`/run/e5-charge.lock`
- 板级策略：`/usr/libexec/e5-charge-core.uc`
- 策略 CLI：`/usr/libexec/e5-charge-cli.uc`
- RPC helper：`/usr/libexec/rpcd/e5-charge`

`tools/nx-display/nx-charge.uc` 是唯一包含 NX302J bq256xx/sc27xx-fgu 策略和
硬件写入逻辑的板级实现。原生 `/usr/libexec/e5-charge`、RPC helper、屏幕 UI 和
薄别名 `/opt/nx-e5/nx-charge.uc` 都进入同一个控制器。RPC 只注册
`e5-charge` 一个对象；ACL 不再声明旧对象名，状态和锁也不再使用旧路径。

## 生成目标

| 路径 | 模式 |
|---|---:|
| `usr/libexec/e5-charge-core.uc` | 0644 |
| `usr/libexec/e5-charge-cli.uc` | 0644 |
| `opt/nx-e5/nx-charge.uc` | 0644 |
| `usr/libexec/e5-charge` | 0755 |
| `etc/init.d/e5-charge` | 0755 |
| `usr/libexec/rpcd/e5-charge` | 0755 |
| `usr/share/rpcd/acl.d/luci-app-nx-charge.json` | 0644 |
| `www/luci-static/resources/mu300/charge.js` | 0644 |

`stage.py` 返回这些目标文件，`charge-stage.py` 是兼容委托入口。基础 e5 rootfs
提供 `/etc/config/e5-charge`，staging 保留现有用户配置。

## 保留的 NX302J 行为

- 使用 `sc27xx-fgu` 与 `bq256xx-charger`
- 达到 `stop` 写 `N/A`，回落到 `start` 恢复 `Fast`
- 手动 `paused` 与恢复
- `full_once` 在 100% 充电持续 120 秒或状态为 `Full` 后恢复原上限
- OTG/ACA 或 Type-C `source` 角色下不启动充电，并记录 `pending`
- `power_on` 变化认领 `nx_gate=1`，门控缺失时失败关闭
- 启动门控保持 25 秒硬上限，不修改启动槽、`misc`、块设备或文件系统挂载

## 离线验证

```powershell
python -B -X utf8 -m unittest discover -s devices/nx302j/charge-rpc -p "test_*.py" -q
python -B -X utf8 -m unittest discover -s devices/nx302j/charge-boot-gate -p "test_*.py" -q
```

## 剩余风险

- 当前主机没有真实 `ucode` 可执行文件，Node harness 只验证语义，最终仍须在目标机
  验证真实 ucode 模块导入、rpcd 与 ubus ACL。
- 仓库外旧的 Python 回退路径如果仍被独立工具调用，需要按各自所有权迁移。
- `tools/nx-display/build_native_ui.py` 仍负责组合板级策略与原生 UI；本目录不修改
  该上游公共打包脚本。
