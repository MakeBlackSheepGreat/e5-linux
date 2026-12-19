# NX302J 屏幕 USB 角色与 Host 开机意图 V1

本目录把共享信息屏的“USB 角色”和“开机启用主机模式”接到 NX302J 的 PMIC Type-C 策略，同时保持现有 NCM gadget 不变。目录外源码和主 staging 未修改。

## 合同

- `get` 从 PMIC `usb_role_policy` 和同级只读 `usb_role` 实时探测能力，只接受唯一、真实、可写、当前值安全的 Type-C 节点。
- `auto/device/host` 仅由已验证节点能力决定。`host-sink` 只在同目录 `usb_host_sink_supported` 明确等于 `1` 时出现；当前实机没有该节点，因此不会向屏幕宣传该模式。
- 持久 Host 意图写入 `unisoc_modem.usb.role_auto`。仅 `set-role host 1` 能开启，其他角色、`host-sink` 和非法值均拒绝。
- 写角色后立即回读。写失败、回读不匹配、UCI 保存失败或 NCM 指纹变化时，按已发生的步骤恢复旧角色和旧持久意图。
- 角色写合同不写 `UDC`、configfs、NCM/ECM/RNDIS 函数、函数链接、网桥或网络 UCI。每次事务前后比较 configfs gadget 指纹。
- 开机时读取持久意图。`role_auto=1` 应用 `host`，`role_auto=0` 应用 `auto`，均保留 NCM gadget，供切回设备模式时恢复 USB SSH。
- 共享屏幕在能力不足时把 Host 开机项显示为不可用；LuCI 和 `nxoverview.py` 继续使用现有能力字段。

## 文件

- `screen-usb-role`：能力探测、角色事务、回滚、持久意图和开机应用后端。
- `device-usb-wrapper.sh`：屏幕直接调用的 `/usr/libexec/unisoc-modem/device-usb` 包装层。`get`、`set-role`、`boot` 走新合同，其他动作透明转发原后端。
- `generate.py`：离线根生成器。保存原 `device-usb`，安装包装层和后端，并把既有 USB V3 `mu300dash` 与共享屏幕 Host 项接过来。
- `probe-readonly.sh`：本轮只读采集脚本。
- `test_screen_usb_role.py`：目录内离线夹具和生成器测试。

## 离线生成

该增量必须在现有 `usb-compat` V3 和共享信息屏 staging 之后运行。生成器只接受已登记的 NX302J `device-usb` 源哈希和带 `NX302J_USB_COMPAT_V3` 标记的 `mu300dash`，未知文件会拒绝覆盖。

```powershell
python -B e5-linux/devices/nx302j/screen-usb-role/generate.py --root <offline-root> --check
python -B e5-linux/devices/nx302j/screen-usb-role/generate.py --root <offline-root>
python -B e5-linux/devices/nx302j/screen-usb-role/generate.py --root <offline-root> --check
```

## 离线测试

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -m unittest discover -s e5-linux/devices/nx302j/screen-usb-role -p "test_*.py" -v
```

Node 或 Python 夹具不能代替目标机真实 `ucode`、rpcd、PMIC 驱动和物理 Type-C 行为。部署和角色切换不在本轮范围内。
