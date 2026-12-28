# 旧版启动控制样本

`test_boot_compat.py` 的 `test_stage_boot_compat_cleans_only_known_legacy_artifacts`
需要两个已被移除的旧文件，用来验证 staging 只清理已知遗留项。样本取自本分支历史：

| 文件 | 来源 |
| --- | --- |
| `nx-boot-default` | 提交 `7236fd1` 的 `devices/nx302j/boot-compat/root/etc/init.d/nx-boot-default` |
| `boot-default.uc` | 提交 `0243b72` 的 `devices/nx302j/boot-compat/root/usr/libexec/nx-boot-compat/boot-default.uc` |

两个提交在新克隆中不可达，测试改为读取这里的固定样本，避免依赖历史对象。
