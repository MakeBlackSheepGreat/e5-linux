# NX302J 屏幕“通知 · 通知测试”后端

本目录只处理信息屏 `通知` 页的通知测试动作。偏好仍由现有
`tools/nx-display/nxupstream.py` 的 `/api/settings/notify` 读写，短信、
音量、振动和测试入口沿用畅行 60 上游接口，不启动第二套短信监听器。

## 后端合同

`nx_notify_control.NotifyController` 提供三个入口：

| 入口 | 用途 |
|---|---|
| `view()` | 返回原通知页 items，并用本模块的门控结果替换 `test` item |
| `capabilities()` | 返回声音、振动、测试状态，以及 `hci0`、振动器和蜂鸣器只读诊断 |
| `post(body)` | `{id:"test"}` 执行受限测试，其余通知偏好原样委托 `nxupstream.post` |

公开结构见 `schema.json`，版本为 `schema_version: 1`。`view()` 保持上游：

```json
{
  "id": "notify",
  "items": [
    {"id": "vibrate", "type": "toggle", "label": "短信震动", "value": true},
    {"id": "screen", "type": "toggle", "label": "短信亮屏", "value": false},
    {"id": "sound", "type": "toggle", "label": "短信提示音", "value": true},
    {"id": "alert_status", "type": "info", "label": "短信震动与提示音"},
    {"id": "test", "type": "info", "label": "测试短信提醒"}
  ],
  "diagnostics": {},
  "schema_version": 1
}
```

测试成功只表示上游入口退出码为 0。响应固定包含
`physical_verified:false`、`verified:false` 和
`status:"executed"`，不会写成“已响”“已播放”或“已振动”。

## 静默策略

1. 声音通道只有在真实 ALSA 卡存在、存在真实 playback PCM、状态不是
   `loopback_only` 或 `dummy_dai`，且 `e5-notification-sound` 与
   `e5-volume` 均存在时可用。
2. 当前启用的任一通道硬件不可用时，`POST {"id":"test"}` 在进入
   `e5-sms-notify test` 前返回 `notification_hardware_unavailable`。
3. 震动和声音偏好都关闭时返回 `notification_channels_disabled`，同时
   在 `hardware_unavailable_channels` 和 `channel_errors` 中保留实测硬
   件缺口。
4. 测试进程使用固定 argv、`shell=False` 默认值、15 秒上限和最小
   `PATH`，stdout/stderr 去除控制字符并截断到 400 字符。
5. `hci0` 只作为诊断信息。它既不能让本机声卡变为可用，也不会触发
   BlueZ、蓝牙连接或音频路由操作。
6. `e5-volume play beep` 只作为声音输出面诊断。当前没有独立的 PWM
   蜂鸣器设备或专用蜂鸣器服务，`dedicated_pwm_buzzer` 固定为 `false`。

## 回滚与错误路径

- 声音、震动、亮屏开关继续走原 `nxupstream.post`。原实现的
  `request -> 严格回读 -> 更新缓存` 不变，回读失败返回
  `native_readback_failed`，缓存不更新。
- 测试动作不写 UCI、不写文件、不重启服务。任何硬件或服务门控失败
  都发生在 `subprocess.run` 之前。
- 测试超时返回 `native_test_timeout`。非零退出返回
  `native_test_failed`。入口缺失返回
  `sms_notify_service_unavailable`。三者均不声明物理效果。
- 回滚时只需停止调用本模块，继续使用原 `nxupstream._post_notify_test`。
  本模块没有新增持久配置或服务状态。

## 集成点

目标 root 中将 `nx_notify_control.py` 放为
`/opt/nx-e5/nx_notify_control.py`。在现有
`tools/nx-display/nxupstream.py` 内将：

```python
import nx_notify_control
_notify_control = nx_notify_control.NotifyController()
```

然后把现有 `get("/api/settings/notify")` 的返回值和 `post()` 中
`with LOCK:return _post_notify_test()` 替换为：

```python
if key == "/settings/notify":
    return _notify_control.view()

if group == "notify" and body == {"id": "test"}:
    with LOCK:
        return _notify_control.post(body)
```

`tools/nx-display/build_native_ui.py` 的 `assets()` 需要把本文件加入
`opt/nx-e5/` 文件表。现有 `nxupstream` 对声音、震动、服务、超时和
偏好回滚的测试继续保留，本目录测试覆盖替换后的门控和错误边界。

## 测试

在仓库根目录执行：

```powershell
python -B -X utf8 -m unittest discover `
  -s e5-linux/devices/nx302j/screen-notify-control `
  -p "test_*.py" -v
```

测试不连接设备，不执行 `e5-sms-notify`，不播放声音，不振动，不读写
UCI，不重启服务。

