# NX302J 插电自动启动门控候选

日期：2026-12-18

本目录保存 NX302J 的门控候选、事务安装器、离线测试和实机证据。2026-12-21
已在真机写入门控文件、`S08nx-charge-mode` 与 UCI `nx_gate=1`，完成冷启动
回读和 `power_on` 双向写入验收。
2026-12-22 将门控脚本迁入板级目录 `/usr/libexec/nx302j/nx-charge-mode.py`，
并移除不再使用的 `/opt/nx-e5/nx-charge.uc` 兼容转发入口。

## 结论

当前实机可以正常读取 BQ256xx、SC27xx FGU 和 `gpio-keys` 的
`KEY_POWER`。迁移目标以原生 `e5-charge` 为唯一 RPC 和策略对象。实机只读快照中的充电配置为
`enabled=1,start=70,stop=80,power_on=0`，`nx_gate` 未设置。

2026-12-21 真机结果：`S08nx-charge-mode -> ../init.d/nx-charge-mode` 已安装；
`e5-charge.main.nx_gate=1`、`power_on=0`；`e5-charge.get` 返回
`available=true`、`capacity=100`、`status=Not charging`、`nx_gate=true`。
屏幕 API `/api/settings/charge` 的 `power_on` 已可写，HTTP POST true/false
均返回 200 并读回一致。部署同时修复了 `ubus call` JSON 参数传递与
`charge-dispatch.uc` 将整数 `0` 误当空字符串的问题。

## 上游对照

畅行 60 共用 `devices/t551m/charge-mode.py` 和
`S14e5-charge-mode`。它从原始 DT `chosen/bootargs` 识别
`sprdboot.mode=charger` 或 `androidboot.mode=charger`，在
`e5-charge.main.power_on=1` 时直接继续正常启动，在关闭时等待电源键。
上游充电等待会处理画面、触控、拔线关机、只读重挂根文件系统和
`e5-next-boot --rearm`。

NX302J 保留上游的模式识别、充电在线检测、`KEY_POWER` 识别和 1.5 秒按住
判定。它使用 25 秒硬上限，超时后继续正常启动。候选脚本不调用画面重绘、
`poweroff`、`reboot`、`nx-next-boot`、`misc`、块设备或重挂文件系统，
符合当前 Linux A 有界试启动条件。

上游 `e5-charge-mode` 文件和 `/usr/libexec/e5-charge-mode` 仍随共享 root
保留，但 NX302J 不启用 `S14e5-charge-mode`，避免与 25 秒有界门控形成双重
启动门禁。当前唯一启用项为 `S08nx-charge-mode -> ../init.d/nx-charge-mode`。

## 屏幕与 RPC 合同

`screen-power-control` 的固定合同如下。

| 项目 | 合同 |
|---|---|
| 屏幕 id | `charge_auto_start` |
| 兼容 id | `power_on` |
| 类型 | JSON boolean |
| 可写前置 | `/etc/rc.d/S08nx-charge-mode` 是可执行文件或有效链接 |
| 写入方式 | 读取 `enabled/start/stop/power_on` 后提交完整 `configure` |
| 成功条件 | 从 `e5-charge.get` 回读目标 `power_on`，且 `nx_gate=true` |
| 失败处理 | 恢复原阈值、原 `power_on` 和原 `nx_gate` |

候选策略在门控存在且 `power_on` 发生变化时写入
`e5-charge.main.power_on` 和 `e5-charge.main.nx_gate=1`。门控不存在
时返回 `charge_unavailable`，不保存假成功。

## 候选内容

| 目标路径 | 类型/模式 | SHA256 |
|---|---|---|
| `usr/libexec/nx302j/nx-charge-mode.py` | `0755` | `951553fd55ff2997594e815de5097ddc0e3bdc971005ca32386f7186201bbde0` |
| `usr/libexec/e5-charge-core.uc` | `0644` | `c1ce5f5e885aa2d72fb2a047b648447397c032ef4a068a88228394bfb0ae3a1e` |
| `etc/init.d/nx-charge-mode` | `0755` | `1790e680428fcab4079095c931d72f0f295ef88c90633168cd8c20be79e7846d` |
| `etc/rc.d/S08nx-charge-mode` | 链接到 `../init.d/nx-charge-mode` | 链接 |

生成器为 `build_candidate.py`，输出位于 `candidate/`。生成器固定上述输入
摘要，上游源码变化后要求人工重新审查并更新固定值。

`candidate/uci/e5-charge.baseline` 是本轮只读配置快照。
`candidate/uci/e5-charge.activation` 只演示安装后的最小差异，实际安装器
不会覆盖整份配置，只会添加或更新 `e5-charge.main.nx_gate=1`，并保留
`enabled/start/stop/paused/full_once/power_on`。

## 事务安装与回滚

`install_candidate.py` 只允许修改以下范围。

- 四个候选文件或链接（板级门控脚本、原生策略模块、门控 init 与 rc 链接）。
- `/etc/config/e5-charge` 中的 `main.nx_gate` 一项。
- `etc/nx-cx-screen/charge-boot-gate-*` 下的本次备份。

安装流程先执行设备、启动参数、运行依赖、BQ256xx、FGU、`KEY_POWER` 和
当前 UCI 校验。随后备份每个目标，使用同目录临时文件、`fsync` 和原子替换
提交，逐项回读摘要、模式和 UCI 保留字段。任一写入或回读失败时恢复全部原
文件、原链接和原 UCI 字节，并再次回读。

进程被终止时，可从持久备份执行一次完整恢复。

```sh
python3 install_candidate.py --candidate candidate --root / \
  --rollback /etc/nx-cx-screen/charge-boot-gate-YYYYMMDDTHHMMSSZ
```

安装器不会重启服务或机器。新链接只参与下一次启动，策略文件由后续 RPC
进程按需读取。

## 部署条件

1. 只在正常启动中部署，`chosen/bootargs` 含 `androidboot.mode=charger` 或
   `sprdboot.mode=charger` 时安装器拒绝写入。
2. `/etc/e5/device-profile` 的现有值必须为 `nx302j`。
3. `/usr/bin/python3`、`/usr/bin/ucode` 和 `/usr/bin/flock` 必须存在。
4. BQ256xx 的 `type` 必须为 `USB`，`online` 必须可读，SC27xx FGU 的
   `type` 必须为 `Battery`，容量必须可读。
5. 至少一个输入设备声明 Linux bitmap 的 `KEY_POWER=116`。
6. 当前 `e5-charge` UCI 必须可通过策略校验，安装器保持所有既有选项。
7. 先运行 `--dry-run`，确认目标设备身份、待改路径和 UCI 差异。
8. 部署后记录启动 ID、文件摘要、权限、链接目标、UCI 和 `e5-charge.get` 回读。
9. 充电模式、长按 1.5 秒、25 秒上限、拔线、开机顺序和自动回退必须另开
   重启级窗口验收。

部署命令只能由后续经授权的真机窗口执行。本轮没有执行下列命令。

```sh
python3 install_candidate.py --candidate candidate --root / --dry-run
python3 install_candidate.py --candidate candidate --root /
```

## 只读实机证据

证据文件为 `evidence/live-readonly-20261218.json`。

| 项目 | 实机结果 |
|---|---|
| 启动 ID | `26b05348-7e51-49d7-9f9a-f196e75a1a30` |
| 内核 | `6.18.54-nx302j-lts3` |
| 当前启动模式 | `androidboot.mode=normal` |
| `S08nx-charge-mode` | 不存在 |
| `nx-charge-mode.py` | 已存在且摘要与候选一致 |
| `nx-charge-mode` init | 已存在且摘要与候选一致 |
| 策略（历史实机） | 原始 `e80c14c1...` |
| e5 RPC helper（历史实机） | `9d7e3f57...` |
| BQ256xx | `type=USB`、`online=1`、驱动 `bq256xx-charger` |
| FGU | `type=Battery`、容量 92、驱动 `sc27xx-fgu` |
| 电源键 | `event0 gpio-keys` 的 bitmap 含 `KEY_POWER=116` |
| `/api/settings/charge` | `power_on` 为只读，错误 `screen_power_boot_gate_missing` |

只读查询通过 `tools/nx302j-ssh.ps1` 的 USB NCM 通道完成，未输出序列号、
密钥、SIM 数据或无线口令。

## 测试

离线门控与合成根事务测试共 26 项。

```powershell
$env:PYTHONDONTWRITEBYTECODE = '1'
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/charge-boot-gate `
  -p 'test_*.py' -v
```

相邻合同回归如下。

| 套件 | 结果 |
|---|---:|
| `charge-boot-gate` | 24/24 |
| `charge-rpc` | 23/23 |
| `screen-power-control` | 15/15 |
| `screen-settings-contract` | 37/37 |
| `tools/nx-display/test_nx_charger_boot.py` | 4/4 |
| `tools/nx-display/test_nx_charge_main.py` | 12/12 |
| `tools/nx-display/test_nx_charge_ui.py` | 9/9 |

测试覆盖构建可重复性、归档链接、原始 DT 模式识别、正常启动旁路、充电在线、
电源键能力、1.5 秒按住、25 秒上限、禁止启动链写入、UCI 最小差异、真实旧
RPC helper 摘要、门控缺失时失败关闭、写入成功回读、关闭恢复、安装幂等、
每个写入阶段的故障回滚、回滚失败显式上报，以及
`screen_power_control` 从缺失门控到开关读写往返的完整合同。部署回归还核对
`build_native_ui.py` 打包的 `nx-charge-mode` 与本候选一致、`stage-runtime.py`
选择 `S08nx-charge-mode -> ../init.d/nx-charge-mode`，并模拟旧部署升级后再次
执行只读 `--dry-run` 所需的完整回读。

Windows 的 `chmod` 不能证明 POSIX 可执行位。候选清单固定了
`0755/0644`，Linux 安装器会检查实际模式，最终部署仍须回读模式和链接目标。

## 尚不能证明

- 候选尚未进入实机，不能证明当前设备上的 `charge.power_on` 已经是可写。
- 当前只读到 `androidboot.mode=normal`，尚未取得 NX302J 的真实 charger
  启动参数和 `S08nx-charge-mode` 实际执行顺序。
- 未验证真实关机插电、长按 1.5 秒、25 秒自动继续、拔线、屏幕状态和 Android
  B 回退。
- 未验证 UFI Panel 或受限 rpcd 会话中的实际 toggle 请求。
- 未验证模型切换后 RPC 和屏幕页面即时刷新，因为本轮禁止服务操作和重启。
