# NX302J 原生 e5-charge 充电后端

## 设计

本目录把 NX302J 充电控制迁移到上游原生 `e5-charge`，并保持单一策略实现：

- UCI：`e5-charge.main`，配置文件 `/etc/config/e5-charge`
- 原生服务：`/etc/init.d/e5-charge`、`/usr/libexec/e5-charge`
- 启动门控：`/etc/rc.d/S08nx-charge-mode`
- 运行状态：`/run/e5-charge.json`
- 写锁：`/run/e5-charge.lock`
- 策略模块：`/usr/libexec/e5-charge-core.uc`
- CLI 适配器：`/usr/libexec/e5-charge-cli.uc`

`nx-charge.uc` 导出 `controller(root, config)`，是唯一包含策略和硬件写入逻辑的文件。
原生 `e5-charge` 守护进程、RPC helper、屏幕 UI 和 `/opt/nx-e5/nx-charge.uc`
兼容入口都调用同一控制器。`nx-charge-main.uc` 只负责参数解析、命令分派和 JSON
输出，不包含第二套策略。

`mu300-charge` 只保留为 RPC 对象名兼容别名：`/usr/libexec/rpcd/mu300-charge`
与 `/usr/libexec/rpcd/e5-charge` 字节一致，ACL 同时声明两个对象，调用最终进入
同一个控制器。NX302J 策略不再读取 `/etc/config/mu300-charge`、
`/run/mu300-charge.json` 或 `/run/mu300-charge.lock`。

## 生成目标

| 路径 | 模式 | SHA256 |
|---|---:|---|
| `usr/libexec/e5-charge-core.uc` | 0644 | `d456b9913cf87c68ad97d0e83fa263fee301e92c2c7d222892e83975f76fa7c8` |
| `usr/libexec/e5-charge-cli.uc` | 0644 | `a15a76fa6b3c79232b5fd51349ca369a1572167ad9913fed75126cefa25cd86c` |
| `opt/nx-e5/nx-charge.uc` | 0644 | `a15a76fa6b3c79232b5fd51349ca369a1572167ad9913fed75126cefa25cd86c` |
| `usr/libexec/e5-charge` | 0755 | `7382377fa51214498cc5084437c2bbea7974298061ec1fe162b6cbb3341aae00` |
| `etc/init.d/e5-charge` | 0755 | `7d5d536ecd79fd869e2b768798a4496befa53a87c405ffdf705e477ffd8c67a2` |
| `usr/libexec/rpcd/e5-charge` | 0755 | `da6edf8cd0fb51096f9d2aaa24e6c282c47c1eddac70b4c2872ca21a887d5e9d` |
| `usr/libexec/rpcd/mu300-charge` | 0755 | `da6edf8cd0fb51096f9d2aaa24e6c282c47c1eddac70b4c2872ca21a887d5e9d` |
| `usr/share/rpcd/acl.d/luci-app-nx-charge.json` | 0644 | `5c95a61b834996afe1a14e095853eb035a1e48c40959311f6c2d7e13d7cb549c` |
| `www/luci-static/resources/mu300/charge.js` | 0644 | `6fdbae35cde79299961cf31d1a72dc48a72ca1d02499e619ad54e595e492b2df` |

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
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/charge-rpc -p "test_*.py" -q
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/charge-boot-gate -p "test_*.py" -q
python -B -X utf8 -m unittest discover -s tools/nx-display -p "test_nx_charge*.py" -q
python -B -X utf8 tools/nx-display/test_nx_charger_boot.py -q
```

## 剩余风险

- 当前主机没有真实 `ucode` 可执行文件，Node harness 只验证语义，最终仍须在目标机
  验证真实 ucode 模块导入、rpcd 与 ubus ACL。
- 旧 Python 路径 `tools/nx-display/nxcharge.py`、`nxpowerpolicy.py`、`nxstatus.py`
  不在本目录所有权内，仍使用 `mu300-charge` 配置与状态名；它们属于遗留 Python
  回退层，需由对应所有者迁移或确认不再启用。
- `tools/nx-display/build_native_ui.py` 的增量包只放 CLI 适配器，核心模块与
  `/usr/libexec/e5-charge` 由主 staging 的 `charge-rpc/stage.py` 安装。单独使用
  `stage-runtime.py` 更新旧 root 时须确认核心已同步。
- 旧的 `e5-linux/devices/nx302j/charge-dispatch.uc`、`verify_charge_native.py`
  与 `verify_full_once.py` 仍保留历史路径，未在本次所有权内修改。
