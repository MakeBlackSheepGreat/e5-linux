# NX302J LuCI 对齐 staging 组件

本目录只包含离线 staging 脚本、NX302J 只读 NV 页面资产、离线测试和本报告。没有连接真机、写入设备、重启、重载服务，也没有提交或推送。

## 基准与边界

- 上游冻结基线：`e5-linux` 提交 `e12e6b0e0547cc3f54ddcdc0989f7214f15a9501`。
- 上游读取方式：本地 Git 对象库的 `e12e6b0:<path>`，不经工作树。CPU RPC、CPU 后端、菜单、ACL 和页面均采用该固定提交的上游公共实现。
- 发行基准：`devices/changxing60/stage.py` 实际调用 `devices/t551m/ui.py`，其 LuCI 源为 `openwrt/luci-app-t551m`。
- 真机基线：只读提取的 15 个 `/www/luci-static/resources/view/mu300` 文件，以及缺失的启动切换和只读 NV 适配。真机文件不进入本目录，也不作为 stage 运行时依赖。
- 输出范围：`--root` 只接受含 `etc/e5/device-profile=nx302j` 的普通离线目录。所有目标先校验父路径、符号链接、内容哈希与模式，再原子替换。
- 不覆盖：`mu300/common.js`、`buttons.js`、`nfc.js`、`product-form.js`、`wifi-ciphers.js`、`refresh.js`、现有 `luci-app-mu300` 菜单/ACL、音频和蓝牙路径。

## 生成文件清单

常规文件 19 个，符号链接 1 个，共 20 个归档条目。

| 目标路径 | 模式 | 上游/来源哈希 | 输出 SHA-256 | 权限边界 |
|---|---:|---|---|---|
| `usr/libexec/nx-boot-compat/nx-next-boot` | 0755 | `boot-compat/root`，LF `851890c5...` | `851890c5abf6d30349075287aa24619b6a3aa8954c61c37f955d5260001ef3f5` | 保留 NX 有界启动 helper |
| `usr/libexec/nx-boot-compat/nxboot.uc` | 0644 | `boot-compat/root`，LF `a7aacbc9...` | `a7aacbc9dc6684a3ab0d4fc7b61921fee0849a50f74503d9a7b651a494c6961a` | rpcd 仅 `status`/`act` |
| `usr/libexec/nx-boot-compat/boot-default.uc` | 0644 | `boot-compat/root`，LF `d658f475...` | `d658f475a33b73f040322a0e8add293670ad566c5ec9ce1ea4fed129d7f2f33a` | 一次性默认值与重新武装，无 Linux 成功位 |
| `etc/init.d/nx-boot-default` | 0755 | 当前 `boot-compat/root`，LF `8b99a5e6...` | `8b99a5e604db9cb35ba65bd51e49b5cd85de927cdc16c73fe3a90abe920da25d` | S99 启动一次性 helper |
| `etc/rc.d/S99nx-boot-default` | 0777 链接 | `../init.d/nx-boot-default` | 符号链接 | 仅启动服务链接 |
| `usr/libexec/rpcd/nxboot` | 0755 | `boot-compat/root`，LF `c2990eef...` | `c2990eef2c28449d404cba056bd0a489866d1a5f3ec9e59124a302f491007432` | 启动 RPC 入口 |
| `usr/share/luci/menu.d/luci-app-nxboot.json` | 0644 | `boot-compat/root`，LF `28b588e4...` | `28b588e412498080816a6bb278cb792fe74798396626ffe7a7228697e653956e` | `admin/system/nxboot` |
| `usr/share/rpcd/acl.d/luci-app-nxboot.json` | 0644 | `boot-compat/root`，LF `e6426a1a...` | `e6426a1abaf1e94b1d82fd4a106c1abd95247161168b895c7ec7fdd4693040a5` | 读 `nxboot.status`，写 `nxboot.act` |
| `www/luci-static/resources/view/nxboot/switch.js` | 0644 | `boot-compat/root`，LF `7c84d28c...` | `7c84d28ce7f5b6ebce20ba857b192c77a7f33e5be3d1a761b2d356695bba8353` | NX 启动切换页，保留 Android B |
| `usr/libexec/rpcd/e5-cpu` | 0755 | Git blob e12e，`f9df6131...` | `f9df61313aa58b6ef3659f1c0e2a0fcd354a170fe7290451153a9ae1ca52ed04` | 上游公共 `e5-cpu` RPC 入口 |
| `usr/libexec/unisoc-modem/cpu-control` | 0755 | Git blob e12e，`26e0ea26...` | `26e0ea264c1829c7a7c2fabe846e9dc6e03f6f6c4ebc74f847c83141e9bf86a3` | 上游公共 CPU 策略与温控后端 |
| `www/luci-static/resources/view/mu300/cpu.js` | 0644 | Git blob e12e，`722adfa6...` | `722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3` | 上游 `e5-cpu.get/apply/reset` 视图 |
| `usr/share/luci/menu.d/e5-cpu.json` | 0644 | Git blob e12e，`f9981196...` | `f9981196f59809cc33faf43b39d98b9a90f1d0e9fec92c1f3c4bb8c4b6d0c2b1` | `admin/modem/cpu`，依赖 `e5-cpu` ACL |
| `usr/share/rpcd/acl.d/e5-cpu.json` | 0644 | Git blob e12e，`eaef28c0...` | `eaef28c02738e0b4707fefcd2faf33d220be11176e8eef2031e24f30392f1ff7` | 读 `get`，写 `apply`/`reset` |
| `usr/libexec/rpcd/e5-nv` | 0755 | `nv-compat/e5_nv.py`，LF `92505bce...` | `92505bcebcb8cd8848d32631287bc6ff830b2990d2cb669bce216c2ab62b5367` | NX 只读适配，不读 NV 或块设备 |
| `www/luci-static/resources/view/mu300/nv.js` | 0644 | 本目录 `assets/nv-readonly.js` | `7145ce3efcd6749a016acfe233f0d2e841b16cd2016a4d39df3872564d4d67d4` | 仅声明 `e5-nv.status` |
| `usr/share/luci/menu.d/e5-nv.json` | 0644 | Git blob e12e，`12de7f65...` | `12de7f651d968339a74cf058ce0e4d5740c835824df8fb7d58b4ef71e10ebf70` | `admin/modem/nv`，依赖 `e5-nv` ACL |
| `usr/share/rpcd/acl.d/e5-nv.json` | 0644 | `nv-compat/acl.json`，LF `daafbf77...` | `daafbf77eb143680b67fd510f41a15649015dc575e9fee886be8ec3aadea2770` | 仅读 `e5-nv.status`，`write` 为空 |
| `www/luci-static/resources/view/mu300/forward.js` | 0644 | Git blob e12e `348f18a4...`，仅改默认 Bark 组名 | `c17d47afc1e3dadc175d6e546ffe6f9f8807bceb7d4da40200adb3d9dc7ff2e9` | 保留 `NX302J` 身份并采用上游保存钩子 |
| `www/luci-static/resources/view/mu300/forward.css` | 0644 | Git blob e12e，`07375ba1...` | `07375ba1777753ba02572fa93d317de9fdc084e4739190c665776f80c3058ca9` | 补齐真机缺失样式资产 |

`stage.py` 在构建时再次核对上表所有固定哈希。任一来源、Git 对象或本目录 NV 资产漂移都会停止生成。

## 最小 ACL

| 角色 | 文件 | 读取 | 写入 | 明确未授予 |
|---|---|---|---|---|
| `luci-app-nxboot` | `acl.d/luci-app-nxboot.json` | `nxboot.status` | `nxboot.act` | UCI、文件、其他 ubus 对象 |
| `e5-cpu` | `acl.d/e5-cpu.json` | `e5-cpu.get` | `e5-cpu.apply`、`e5-cpu.reset` | 文件、UCI、其他 ubus 对象 |
| `e5-nv` | `acl.d/e5-nv.json` | `e5-nv.status` | 空 | `e5-nv.backups`、六个变更方法、`cgi-io.download`、`/tmp/e5-nv-download/export-*.tar.gz` 文件读取 |

本组件不修改现有 `usr/share/rpcd/acl.d/luci-app-mu300.json`，也不把新权限并入该角色。NV 上游 ACL `015d7100...` 的读写和下载授权被 `daafbf77...` 完整替换。CPU RPC 与后端保持上游公共实现；旧 NX CPU 兼容 helper `ab893f83...` 仅保留为可识别、可升级的已有哈希。

## `view/mu300` 15 文件差异矩阵

“保留 NX”表示该路径不在 staging 输出中，现有字节保持不动。真机和上游均无 CRLF/LF 等价差异的项目只有已完全一致的 `battery.js`、`ttl.js`。其余差异是实际内容差异。

| 文件 | 真机基线 SHA-256 | 上游 e12e Git blob SHA-256 | 处理 | 结果或原因 |
|---|---|---|---|---|
| `apn.js` | `28db2b66a75ad369587d744d937800029751d5e756b89b273b71a6bd464abca4` | `59468de915a5c9250414b88c7fffdf5210256c933ac84b5461e3902cd49dc836` | 保留 NX | 上游 e12e 删除 IPv6 选项并禁用漫游协议和初始附着编辑；NX 页面保留这些能力，直接覆盖会退化 |
| `at.js` | `3848756a60e87cd664bc2be87fa247f7317a7e347c3e586fd29df004a5592236` | `8b38229d6dea76064312189711d0be3d3afdeac020a31c772932740744844e05` | 保留 NX | 仅一行后端注释不同，NX 注释标明实际 AT 后端 |
| `battery.js` | `760ca6f711738fc9bb455bd429203453261078d277b7a0b16339d230f9bc6130` | `760ca6f711738fc9bb455bd429203453261078d277b7a0b16339d230f9bc6130` | 已一致 | 原始字节相同，不写回 |
| `cpu.js` | `39ae5408e327b920dfdad103ceda59cd9e69dd718f81d3fc3a8db4c4016ef485` | `722adfa6439ecfe57db5b7bfe481255231f5b6cf94a003f9a8a69fac89e445b3` | **对齐上游** | 输出 `722adfa6...`，配套上游 `e5-cpu` RPC、`cpu-control` 后端、菜单和 ACL |
| `device.js` | `ae59e6a8256365b6107a20b3a7a11030cfb0b9e3265ce4e78d2b831b6e887f0d` | `a69d72233ed46380d48cbd4aec246815b9319d29c49cc22461697a4a8f19588a` | 保留 NX | 真机含 `NFC.mount`、`Buttons.mount` 和 NX USB/LAN 策略；上游及当前 `common.js` 合并成本高，未覆盖 |
| `euicc.js` | `d78dacc88804abeb5e0f98effa60f40eb22240befb4d16f14fe9ba5f86b5badc` | `909a0a06f72b9e523a4a74f17b6cb6f08d3eaf2df3f8ad1f1aeacafad700e5b2` | 保留 NX | 真机含 `crypto.getRandomValues` 任务令牌、取消和通知细化逻辑；上游版本缺少这些 NX 功能 |
| `forward.js` | `05d9743cb18f9d35f06ac96f79059a18ee050a943263d3d1074e86f18043eaf6` | `348f18a4ca28dcf11c666d8636bbec5d492f71e7de789f1cb2258dc5e081329b` | **对齐并保留身份** | 采用上游 `handleSave*` 钩子，仅把默认 Bark `group` 从 `SMS` 改为 `NX302J`，输出 `c17d47af...` |
| `home.js` | `b3030e237526c5d89d98422540ccf666382909ee841bb7c455b34146c879e938` | `ebf3515d27edcd6d60046b5e791b3015c3fce1d5fa4ecf916983ee746427ffac` | 保留 NX | 上游看板已部署公共 `boot-controls.js`，其 `callBootAct` 经安全 `/opt/e5/e5-next-boot` 软链接到 NX helper；NX 看板继续保留 `selectedSlot`、`mergeCell` 和有界启动扩展 |
| `locks.js` | `4d686911bcc34e4efbea05ffbc446129831bb62633140e877790dcf24e432547` | `46c1e8d91192440c258c377a8e6ac2f27588f73f9a100c14f2df5e2496847998` | 保留 NX | 真机含 `selectedSlot` 操作前后校验、`mergeCell` 和清除锁定二次确认；上游基于全局 `simSlot` |
| `settings.js` | `30a76141150b2759cae5c35b0549a42b2ea8232b3057480ab072b36fed608dd6` | `ec911eb680e111487dfa146da346e2ade33e9d807938154d88ebbd2b0f2b619e` | 保留 NX | 真机含 `product-form` 产品表单、双卡设置和 `refresh`；上游覆盖会丢 NX 专有扩展 |
| `sim.js` | `a46eeaa1cc3ea37e01ee6235f0ae29d0b01cbaf937435b5becc973779510f89e` | `22d47a9681fc32a29c271d14abed81387feee57132248f76ab2f91f749d67c08` | 保留 NX | 真机为 NX 双卡与 V50 物理卡源页面；上游 `data-sim.js`、`sim-pin.js` 尚未纳入本 overlay |
| `sms.css` | `2aad0616c72734d26d7d10f1dd8887bd91a98f82b1b6d04cc819f7ef057aa1e2` | `3fbf839274f0db043c0d1395d045fe232417a93c796885fc8131728de6924a96` | 保留 NX | 上游新增过滤器样式，对应上游 `sms.js`；NX 短信页没有该过滤器并保留换行保护 |
| `sms.js` | `8d0e96adada93dd2b6bb31c2b623aebbf6d39a4bba98b638450a6d4dd6db982c` | `91692cac6f8339645d28f3d70056308fb9126e451edf2374c741fbf36574b986` | 保留 NX | 真机含 `selectedSlot`、`callSmsJob` 和本地池清空流程；上游使用 `callSmsSend` 和全局卡槽 |
| `traffic.js` | `f75893512d177a6c22a7e98fda40daf7e4b1c0bcc0a354810fd1ac3cc7891b5b` | `12ad50c1ad23eb968726ba286b9499bb156ce059bbd5f99a2796b3a6ca077546` | 保留 NX | 真机含 `selectedSlot`、`slotName`、清空确认和并发互斥；上游使用 `simSlot` |
| `ttl.js` | `4d22ae1e457360908eac0b0cd603c31cc9a0a9ed454a1e181005c6ad746793f1` | `4d22ae1e457360908eac0b0cd603c31cc9a0a9ed454a1e181005c6ad746793f1` | 已一致 | 原始字节相同，不写回 |

### 真机缺失或额外文件

| 文件 | 上游 SHA-256 | 处理 |
|---|---|---|
| `view/mu300/boot.js` | `c53c7e39accdb873e2a467d797abc01765e551c8914bdba214a7a6e9a7e24a6c` | 不采用。上游使用 `Boot.permanent/temporary` 和 `M.callBootAct`，与 NX 有界启动合同冲突。启动切换由 `view/nxboot/switch.js` 提供。 |
| `view/mu300/nv.js` | `1829b3c79843dc38865745261abc30cff41c648f6f3bd23d9f59f19ec6cdc29a` | 不采用。上游页面会调用备份、比较、同步、删除、压缩、手工备份和准备下载。改为只调用 `e5-nv.status` 的 NX 只读页。 |
| `view/mu300/forward.css` | `07375ba1777753ba02572fa93d317de9fdc084e4739190c665776f80c3058ca9` | 原样补齐。 |
| `view/mu300/sounds.js` | `68bb181042ab1a1363ee89b2280388891ff2fdd993fa6d0efb1ac80f64d93ea4` | 排除。属于音频范围，本次不修改音频或蓝牙。 |

真机 `/www/luci-static/resources/mu300/vendor/jsQR.js` 与上游同为 `bc40c8a1...`，许可文件同为 `c6596eb7...`，无需覆盖。公共 `boot-controls.js` 已随 `luci-runtime` 部署，`data-sim.js`、`sim-pin.js`、`traffic-alert.js` 也已在真机资源目录中，需继续逐页核对浏览器行为与后端合同。

## 使用方式

在仓库根目录运行，离线生成确定性归档：

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
python -B -X utf8 e5-linux/devices/nx302j/luci-align/stage.py --archive "$env:TEMP\nx302j-luci-align.tar.gz"
```

对已有离线 NX302J 根目录增量 staging、复验：

```powershell
python -B -X utf8 e5-linux/devices/nx302j/luci-align/stage.py --root D:\offline-root
python -B -X utf8 e5-linux/devices/nx302j/luci-align/stage.py --root D:\offline-root --check
```

`--archive` 当前构建结果：19 个常规文件，1 个符号链接，20 个条目，gzip 头 mtime=0，tar 成员按路径排序且 mtime/uid/gid 全为 0，归档 SHA-256 为 `7a74af2aee86788f32561ab2fe94dd84dfa97ef9813b84b90082ea98c79dfd3d`。重复构建字节一致。

## 离线测试结果

```powershell
python -B -X utf8 -m unittest discover -s e5-linux/devices/nx302j/luci-align -p "test_*.py" -v
```

环境为 Windows PowerShell、Python 3.11.4、Node v24.11.1。测试覆盖：

- 固定提交和 Git blob 哈希、19 个输出路径与模式、CPU/NV/启动 ACL 最小权限。
- `battery.js`/`ttl.js` 不写回，音频、蓝牙、NX 扩展、`common.js`、`luci-app-mu300` ACL 和其他页面不被触碰。
- NV 只读页只声明 `e5-nv.status`，无备份、同步、下载或设备接口；危险上游 ACL/helper 被安全版本替换。
- 启动服务、S99 链接、Android B 页面和“不设置 Linux 成功位”合同。
- 未知现有内容原子拒绝、已知上游旧内容升级、幂等、篡改检测、路径与符号链接拒绝。
- 归档可重复、gzip/tar 元数据固定、两次 CLI 输出相同，以及 4 个 staged JS 的 `node --check`。

实测结果：**24 tests passed, OK**。`node --check` 通过 4 个文件：`cpu.js`、`forward.js`、`nv.js`、`nxboot/switch.js`。

## 未解决项与验收边界

- 11 个 NX 页面差异选择保留现有真机版本，尚未做上游增量与 NX 扩展的三向合并。它们是 `apn.js`、`at.js`、`device.js`、`euicc.js`、`home.js`、`locks.js`、`settings.js`、`sim.js`、`sms.css`、`sms.js`、`traffic.js`。直接覆盖会分别丢失 IPv6/附着、NFC/按键、crypto 任务令牌、有界启动、产品表单、双卡或操作前后卡槽校验。
- 上游 `boot-controls.js` 已通过安全 `e5-next-boot` 链接接入。`data-sim.js`、`sim-pin.js`、`traffic-alert.js` 的真实浏览器操作与后端结果仍待逐页验收。
- 本 overlay 仍不写 `sounds.js`；音频由独立 `audio-stage.py`、`sound-lts.py` 与上游公共 `e5-sounds` 组件处理。
- `e5-cpu` 采用独立 `e5-cpu` ACL，未并入现有 `luci-app-mu300` 角色。若目标使用只获 `luci-app-mu300` 权限的非 root LuCI 会话，需要在部署方案中单独决定授权组。
- 本组件是增量 overlay，归档不携带真机已有 NX 扩展、`common.js` 或上游未采用的页面；应用到现有 NX 根目录后保持这些文件原位。
- 所有验证均为本地源码、哈希、临时离线根目录和 JS 语法测试。没有进行 LuCI 浏览器渲染、rpcd 加载、ubus ACL 生效、CPU `apply/reset` 后端调用、NV helper 真机调用、启动切换或跨重启验收。
