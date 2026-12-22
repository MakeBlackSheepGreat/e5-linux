# NX302J 屏幕恢复组件

本目录提供一个可在离线环境完整测试的 NX302J 图形启动恢复组件。运行时负责五件事：

1. 先确认 USB NCM 和 SSH 管理通道可用。
2. 加载显示电源域和 DRM 模块，等待 DSI connector 达到 `connected`、`720x1612`、`enabled`、`dpms On`，并确认近期内核日志没有显示故障。
3. 仅在管理通道、connector 与内核日志硬门禁全部通过后启动现有图形服务，等待触摸与 Cage/Cog 健康状态连续回读通过。
4. 任一步失败时只停止图形服务及已知图形进程，保留 USB/SSH，不触发重启。
5. 仅在完整健康门禁通过后发布当前 boot ID 绑定的 `/run/.trial-guard/health-ok`，供有界试启动守卫确认屏幕恢复成功；失败或异常路径清除该标记。

## 上游依据

实现对照了以下现有逻辑：

- `tools/nx-display/nx-launch-session`：管理通道之外再启动显示；`unknown`/空 `modes` 时调用 KMS `GETCONNECTOR`；缺失触摸时设置 `WLR_LIBINPUT_NO_DEVICES=1`；检查 `omnivision_tcm_touch` 和 Cage 的触摸 fd。本次已在会话入口、启动前和加速回退重拉前加入同一显示硬门禁。
- `e5-linux/devices/nx302j/gpu-lts.py`：生成 `/usr/libexec/e5-infoscreen/session` 的 Panfrost 启动适配层，保留 `session.upstream`。本次在可执行入口及每次 exec `session.upstream` 前加入显示硬门禁，GPU 检查失败与回退路径都受约束。
- `tools/nx-display/nx-launch-probe`：通过 `libdrm` 的 `drmModeGetConnector` 查询 DSI connector，成功后调用 `drmModeFreeConnector`。
- `e5-linux/devices/nx302j/module-order-lts.txt` 与 `nx302j/display-lts.py`：`sprd_vpu_pw_domain` 先于 `sprd_drm`，目标模式为 `720x1612`。
- `tools/nx-display/nx-session.init`：图形入口为 `nx-e5`/`nx-session`，procd 启动方式与运行目录约定由其定义。
- `e5-linux/devices/changxing60/` 与 `e5-linux/devices/common/`：显示电源域、DPU/DSI、面板和触摸生命周期作为板级适配背景参考。

本次没有改动 `session.upstream` 或 `nx302j/stage.py`。`nx-launch-session` 与 `gpu-lts.py` 已同步实现独立门禁，避免内层直接启动或 GPU 回退绕过恢复组件。集成钩子见下文。

## 文件

- `screen_recovery.py`：标准库运行时。设备路径、命令执行、时钟、DRM 查询和进程信号均可注入，便于离线测试。
- `nx-screen-recovery.init`：procd init 脚本模板，执行一次恢复流程，不设置 `respawn`。
- `generate.py`：离线生成器，向目标 root 写入两个固件自有文件和唯一自启链接：
  - `usr/libexec/nx302j/screen-recovery`
  - `etc/init.d/nx-screen-recovery`
  - `etc/rc.d/S99nx-screen-recovery -> ../init.d/nx-screen-recovery`
- `test_runtime.py`：运行时策略、命令白名单、DRM 资源释放、故障停止与离线根测试。
- `test_generate.py`：生成、幂等、只读检查、板级校验、符号链接拒绝与 init 安全约束测试。
- `test_hard_gate.py`：管理通道、connector 四项状态、近期故障日志、健康期复查和启动前二次复核测试。

## 生成和检查

生成独立载荷树：

```powershell
python -B .\e5-linux\devices\nx302j\screen-recovery\generate.py --stage-empty <PAYLOAD_DIR>
```

写入带有 NX302J profile 的离线 root：

```powershell
python -B .\e5-linux\devices\nx302j\screen-recovery\generate.py --root <OFFLINE_ROOT>
```

只读检查离线 root 是否有待更新文件：

```powershell
python -B .\e5-linux\devices\nx302j\screen-recovery\generate.py --check <OFFLINE_ROOT>
```

`--root` 和 `--check` 要求 `<OFFLINE_ROOT>/etc/e5/device-profile` 内容严格为 `nx302j`。`--check` 当前一致时退出码为 `0`，存在缺失或内容不一致文件及自启链接时为 `2`，输入、板级校验或自启冲突错误时为 `1`，且不写文件。生成器拒绝托管路径上的非预期符号链接，采用同目录临时文件加 `os.replace` 写入普通文件，并只创建指向 `../init.d/nx-screen-recovery` 的 `S99nx-screen-recovery` 链接。若 `etc/rc.d` 存在 `S*nx-e5`、`S*e5-infoscreen`、`S*nx-session`、`S*nx-display` 或重复的 `S*nx-screen-recovery`，生成器会在写入前拒绝。`K*nx-e5` 等关机链接不影响唯一启动入口，予以保留。

## 运行时流程

0. `preflight`：取得独占锁后读取 `/proc/sys/kernel/random/boot_id`，缺失或格式非法时失败关闭；随后清除旧 `health-ok`，并在已有 `nx-e5`、`e5-infoscreen`、`nx-session` 且当前实时健康回读通过时原子重写标记并直接返回成功，避免重复调用再次 stop/start 图形服务。实时健康不成立时进入完整恢复流程。
1. `management_wait`：等待 `/sys/class/net/usb0` 的 `carrier=1`、`operstate=up|unknown`，同时要求 `/proc/net/tcp` 或 `/proc/net/tcp6` 中存在状态 `0A` 的 22 端口监听。超时前未就绪则直接失败，不加载模块，不启动图形。
2. `module_prepare`：按顺序确保 `sprd_vpu_pw_domain`、`sprd_drm` 已加载；`modprobe` 会按本机 `modules.dep` 带入 `unisoc_iommu` 等依赖。已出现在 `/proc/modules` 时跳过 `modprobe`。
3. `display_wait`：发现 `card*-DSI-*`。当 `status` 为 `unknown`、为空或 `modes` 为空时，在受限子进程中执行 `_drm-query`，直接调用一次 `drmModeGetConnector`，成功后释放返回值。查询失败或 sysfs 仍未更新时按 `query_retry` 重试，总时长受 `display_timeout` 和总超时限制。硬门禁就绪条件为：USB NCM 与 22 端口监听仍可用；DSI connector 同时满足 `status=connected`、包含 `720x1612`、`enabled=enabled`、`dpms=On`；内核日志可读且时间窗内没有显示故障记录。
4. `graphics_select` 与 `graphics_start`：按 `nx-e5`、`e5-infoscreen`、`nx-session` 顺序选择存在的 init 脚本；也可用环境变量指定其中一个。启动前先停止旧 `nx-display`，随后再次读取完整硬门禁，任一项失败都直接退出且不调用图形 `start`。门禁通过后，若还没有触摸节点，向子进程环境加入 `WLR_LIBINPUT_NO_DEVICES=1`。
5. `health_wait`：连续 `health_confirmations` 次检查均满足以下条件才判定成功：
   - USB NCM 与 22 端口监听仍可用；
   - DSI connector 为 `connected`、含 `720x1612`、`enabled=enabled`、`dpms=On`；
   - `/dev/kmsg` 可读且时间窗内仍无 IRQ54、DPHY、TE、ESD、underflow、hard lockup、DSI FIFO 故障；
   - `omnivision_tcm_touch` 输入节点存在，且某个 `cage` 进程持有对应 `/dev/input/eventN` fd；
   - `cage` 与 `cog` 进程同时存在；
   - 当前阶段耗时不超过总超时。
6. 启动命令失败、健康回读超时、标记发布失败或运行期异常时，停止所选图形服务、`nx-display` 以及存在的其他已知图形 init 服务。所有存在的停止脚本共享一份 `NX_SCREEN_RECOVERY_SERVICE_TIMEOUT` 预算，每项按脚本数量均分；进程兜底等待上限为 `min(2, service_timeout)` 秒。若仍有残留，只向进程名为 `cage`、`cog`、`WPEWebProcess`、`WPENetworkProce`（内核 `/proc/<pid>/comm` 的 15 字符截断名）的进程发送 `SIGTERM`，等待有界时间后再发送 `SIGKILL`。回退动作不会停止 Dropbear、USB NCM 或网络服务，并在结束前清除 `health-ok`。

运行时禁止 `reboot`、`poweroff`、`halt`、`shutdown`、`rmmod`、`delete_module` 以及 `modprobe -r`/`--remove` 形式命令，所有外部命令使用固定 argv 与 `shell=False`。`ensure_modules` 在 `/proc/modules` 已列出 `sprd_vpu_pw_domain` 或 `sprd_drm` 时跳过对应 `modprobe`，不会在线卸载或热重载已加载的 `sprd-drm`。init 模板不配置 `respawn`，因此失败后不会自动循环重启图形或手机。

## 显示硬门禁

- 日志来源为 `/dev/kmsg`，以非阻塞、有界读取方式采集，不消费或清空内核日志；文件缺失、权限不足或读取错误按失败关闭处理。
- 时间基准为 `/proc/uptime`，默认窗口 120 秒。带时间戳且早于 `uptime - window` 的故障记录允许通过；无时间戳或无法计算时间的故障记录按近期处理。
- 阻断类别包括 `Unbalanced enable for IRQ 54`、DPHY 错误/PLL 未锁定、TE 超时/错误、ESD 恢复/错误、DPU underflow、hard lockup、DSI FIFO 非空/错误。`dphy driver probe success`、`esd check ok` 等正常记录不触发阻断。
- 驱动输出完整的 `esd recovery end` 且带有时间戳时，会清除同一时间点之前的 DPHY、TE、ESD、DPU underflow 和 DSI FIFO 瞬时故障记录，因为内核已经完成本次 ESD 恢复；恢复结束后再次出现的故障，以及 IRQ 54、hard lockup 等非显示瞬时故障仍保持阻断。缺少时间戳的恢复结束记录不会清除故障，继续按失败关闭处理。
- `nx-launch-session` 在调用 `wait_display_prereqs` 前等待 USB NCM+SSH，随后等待完整显示门禁；每次 `launch_lts_web`/`launch_web`（包括 GPU 加速失败后的回退重拉）重新检查门禁，失败返回 2，阻止旧 `e5-session.py` 回退绕过。
- `gpu-lts.py` 生成的可执行入口在 GPU 探测前检查门禁，并在每次 exec `session.upstream` 前复检；GPU 检查失败或环境设置异常时仍先通过门禁才允许回退。

## 配置

运行时从环境变量读取配置，非法值会让程序以退出码 `2` 拒绝运行。

| 环境变量 | 默认值 | 允许范围 |
| --- | ---: | --- |
| `NX_SCREEN_RECOVERY_SYSROOT` | `/` | 离线测试用根目录 |
| `NX_SCREEN_RECOVERY_STATE_DIR` | `/run/nx302j-screen-recovery` | 状态与锁目录 |
| `NX_SCREEN_RECOVERY_MANAGEMENT_TIMEOUT` | 25 秒 | 0.01 到 300 |
| `NX_SCREEN_RECOVERY_MODULE_TIMEOUT` | 6 秒 | 0.01 到 60 |
| `NX_SCREEN_RECOVERY_DISPLAY_TIMEOUT` | 20 秒 | 0.01 到 180 |
| `NX_SCREEN_RECOVERY_SERVICE_TIMEOUT` | 10 秒 | 0.01 到 60 |
| `NX_SCREEN_RECOVERY_TOUCH_TIMEOUT` | 45 秒 | 0.01 到 240 |
| `NX_SCREEN_RECOVERY_TOTAL_TIMEOUT` | 105 秒 | 0.05 到 600 |
| `NX_SCREEN_RECOVERY_POLL_INTERVAL` | 0.5 秒 | 0.01 到 10 |
| `NX_SCREEN_RECOVERY_QUERY_TIMEOUT` | 3 秒 | 0.1 到 15 |
| `NX_SCREEN_RECOVERY_QUERY_RETRY` | 2 秒 | 0.1 到 30 |
| `NX_SCREEN_RECOVERY_LOG_WINDOW` | 120 秒 | 1 到 3600 |
| `NX_SCREEN_RECOVERY_CONFIRMATIONS` | 2 | 1 到 10 的整数 |
| `NX_SCREEN_RECOVERY_GRAPHICS_SERVICE` | 自动选择 | `nx-e5`、`e5-infoscreen` 或 `nx-session` |

命令行 `--sysroot` 和 `--state-dir` 优先于对应环境变量。

## 状态和日志

每次运行在状态目录占用互斥锁 `run.lock`。目标 Linux 使用 `fcntl.flock`，进程异常退出后锁由内核自动释放；非 POSIX 离线测试环境使用同名目录锁。运行同时创建：

- `status.json`：原子更新当前阶段、结果、管理通道、模块、connector、触摸、图形进程、健康快照与停止结果。
- `run.log`：逐行 JSON 事件，包含 `display_gate_state`、`display_gate_blocked`、`display_gate_blocked_before_start`、`connector_query`、`graphics_start`、`health_ready`、`graphics_stopped` 等现场。
- `/run/.trial-guard/health-ok`：内容严格为 `NX302J_SCREEN_RECOVERY_HEALTH_OK_V1 boot=<当前 boot_id>`，仅在完整健康门禁通过后原子发布；运行开始、健康失败、启动失败、异常与旧标记清理均不会留下有效租约。

查询当前状态：

```sh
/usr/bin/python3 -B /usr/libexec/nx302j/screen-recovery status
```

成功退出码为 `0`；任何启动或健康失败退出码为 `1`；配置错误退出码为 `2`。并发启动第二个实例时返回 `outcome=busy`，不会覆盖正在运行实例的状态。

## 集成钩子

当前没有改动 `stage.py` 或设备文件；`gpu-lts.py` 与 `nx-launch-session` 已内置同一硬门禁。后续集成需要：

1. 在离线 root 的 `etc/e5/device-profile` 已为 `nx302j` 后运行 `generate.py --root <OFFLINE_ROOT>`，把生成的两个文件和 `etc/rc.d/S99nx-screen-recovery -> ../init.d/nx-screen-recovery` 纳入固件。该链接是唯一图形自启入口。
2. 保留现有 `/etc/init.d/nx-e5`（或 `e5-infoscreen`、`nx-session`）脚本，因为运行时通过它们的 `start`/`stop` 管理图形；镜像中不得同时保留 `S*nx-e5`、`S*e5-infoscreen`、`S*nx-session`、`S*nx-display`。`K*` 关机链接可以保留。当前范围外 `e5-linux/devices/nx302j/stage-runtime.py` 的 `SERVICE_LINKS` 仍会创建 `S99nx-e5`，接入屏幕恢复前必须由该文件的所有者移除或改为不启用该 `S*` 链接，否则 `generate.py` 会按设计拒绝构建。
3. 不通过 `/etc/init.d/nx-screen-recovery start` 的额外包装脚本再次拉起图形。`nx-screen-recovery.init` 为单实例 procd 服务，`START=99`，与 `S99nx-screen-recovery` 对应，不配置 `respawn`。
4. 若现有板级 init 继续作为启动入口，可让其在前台同步调用 `/usr/bin/python3 -B /usr/libexec/nx302j/screen-recovery run`，再把原图形启动逻辑下沉为运行时内部调用的服务脚本。调用包装层不得添加 `respawn`。
5. 非 procd 环境直接以 `/usr/bin/python3 -B /usr/libexec/nx302j/screen-recovery run` 启动一次即可。运行环境需提供 Python 3 标准库、`/etc/init.d/nx-e5` 或其兼容入口，以及以下任一 libdrm 路径：`/usr/lib/libdrm.so.2`、`/opt/nx-e5/usr/lib/libdrm.so.2`、`libdrm.so.2`。
6. 有界试启动守卫同时要求 `/run/stay` 与 `health-ok`：`/run/stay` 可由早期板级服务创建，单独出现不会取消 180 秒回退；`health-ok` 只由完整健康门禁发布，且必须匹配当前 kernel boot ID。默认 Linux 模式忽略守卫；`trial`/`nx_trial` 模式缺少 `/etc/e5/trial-guard` 或值非 180 时失败关闭。重复启动只复用同一 boot ID、`/run/.trial-guard/busybox` 可执行文件、`/run` 工作目录和携带 `.trial-guard/run` 的存活守卫；状态目录或健康标记为符号链接时失败关闭。掉电后 `/run` 为临时文件系统，旧 PID、旧标记和旧 boot ID 都会失效。

## 当前设备只读采集

2026-12-18 通过 `tools/nx302j-ssh.ps1` 执行只读 `cat`、`grep`、`ls`、`pidof` 采集，未部署组件、未写入设备：

- 内核 `6.18.54-nx302j-lts3`，`/etc/e5/device-profile` 为 `nx302j`。
- `/proc/modules` 已含 `sprd_vpu_pw_domain`、`unisoc_iommu`、`sprd_drm`、`spi_sprd`，其中 `unisoc_iommu` 由 `sprd_drm` 依赖持有。
- `/sys/class/drm/card0-DSI-1`：`status=unknown`、`modes` 为空、`enabled=disabled`、`dpms=Off`、`connector_id=119`；`/dev/dri/card0` 存在。该状态复现了 `unknown` 加空 `modes` 门禁场景。
- `usb0`：`carrier=1`、`operstate=up`；`/proc/net/tcp` 与 `/proc/net/tcp6` 均监听端口 22，Dropbear 进程存在。
- 采集时无 `cage`、`cog`、`seatd` 进程。
- `/etc/init.d/nx-e5` 与 `/etc/init.d/nx-display` 存在且可执行；`/etc/rc.d` 中只看到 `K09nx-e5`，没有 `nx-e5` 的 `S*` 启动链接。
- 当前已存在 `/sys/class/input/event2/device/name=omnivision_tcm_touch`。

这些只读事实用于验证门禁与离线夹具方向，不能替代实机部署后的屏幕可见性、触摸事件和回退验收。当前组件仅通过离线测试，尚未部署到手机，也未进行真机试启动。

## 离线测试

在工作目录执行：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s 'e5-linux\devices\nx302j\screen-recovery' -p 'test_*.py' -v
```

测试不执行真实 `modprobe`、init 脚本、`reboot`、网络操作或设备写入。DRM ioctl 和子进程通过注入或 mock 验证调用参数、超时、资源释放；离线 sysroot 缺少显式信号注入时会跳过宿主机进程信号，防止测试误伤主机进程。

补充门禁回归：

```powershell
python -B .\e5-linux\devices\nx302j\test_gpu_display_gate.py -v
python -B .\tools\nx-display\test_display_hard_gate.py -v
```
