# NX302J PWM0 背光门控

`nx302j_bl.c` 用于没有 `CONFIG_PWM` 的 NX302J 内核。它只接管 bootloader
留下的 PWM0 使能位，并提供：

```text
/sys/bus/platform/devices/64030000.pwm/pwm0_gate
```

正式候选由 `devices/nx302j/build-kernel.py` 在同一份内核输出中自动编译
该模块、校验 vermagic、剥离调试段并加入完整模块清单。仓库不保存预编译
`.ko`，避免内核提交、编译器或配置变化后误用旧二进制。

单独构建方式：

```sh
make -C <linux-lts-e5-source> O=<kernel-output> \
  M=<this-directory> ARCH=arm64 CROSS_COMPILE=aarch64-linux-gnu- modules
```

服务 `nx-pwm-gate` 在确认设备为 `nx302j`、模块 vermagic 与运行内核一致，
且内核没有启用或绑定上游 PWM 驱动后加载该模块。模块拒绝覆盖非预期 PWM0
状态，避免和未来的 `pwm-sprd` 争用。信息屏公共 `output-power` 保持原样，
NX302J staging 保存为 `output-power.upstream`，只由板级入口在息屏前和
亮屏后同步 PWM0 门控。
