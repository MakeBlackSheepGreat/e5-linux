# NX302J LuCI Aurora 左上角导航按钮修复

更新：2026-12-18。此目录只包含离线补丁、上游原文件、离线测试和 staging 脚本。本轮只读核对确认设备已运行 Linux c13，目标文件已在根文件系统中并可由 USB NCM 地址的 HTTP 访问；本轮未写入设备。登录后的手机页面点击验收仍需在浏览器会话中完成。

2026-12-21 对齐更新：当前 `e5-linux` 公共 rootfs 已切换到固定版本的
`luci-theme-argon` 2.4.7。NX302J staging 现在先接受并校验上游 Argon 文件，
不再向新镜像写入 Aurora 1.4.0 文件；本目录保留用于升级仍在使用 Aurora
1.4.0 的旧运行根。

## 结论

“左上角更多/彩点按钮无法点击”由两层独立问题组成：

1. NX302J 0.6 的 Aurora 部署包漏掉 `menu-aurora.js` 和 `router-aurora.js`。按钮 DOM 和 CSS 存在，`footer.ut` 也执行了 `L.require('menu-aurora')`，但静态模块返回 404，`#navigation-toggle` 没有 click listener。
2. 上游公共 `openwrt/luci-app-t551m/htdocs/luci-static/resources/mu300/common.js` 在 Aurora 样式之后注入 `.mud-toasts { top: 14px; z-index: 9999 }`，子项 `.mud-toast` 使用 `pointer-events: auto`。窄屏上的长提示或短信通知覆盖按钮中心，命中的目标变成 toast。

本目录的补丁恢复两个未经修改的 Aurora 1.4.0 运行时模块，并把 E5 toast 容器移到 Aurora 3.5rem 顶栏下方，保留 toast 自身的点击关闭能力。

## 固定的上游版本

| 组件 | 版本或提交 | 证据 |
| --- | --- | --- |
| Aurora | `v1.4.0`，源码提交 `84c27b66952e6fc4be60128067a6b88bfd34afb5` | 本地上游源码 `git rev-parse HEAD`、`git describe` |
| Aurora APK | `luci-theme-aurora-1.4.0-r20260920.apk`，SHA256 `05f9015e0a4e2859f6a153f69e472f2984481490d4ce6db19b8a41bba7264f1e` | `e5-linux/devices/t551m/ui.py`、APK 哈希 |
| LuCI | `128a7812f4be233c5dd7f7466f534fd888785caf` | 本地同版 LuCI 源码 `git rev-parse HEAD` |
| OpenWrt | `25.12.5 r33051-f5dae5ece4`，target `armsr/armv8`，arch `aarch64_generic` | NX302J 历史运行记录和 `etc/openwrt_release` 回读 |
| Aurora 配置插件 | `1.2.5`，默认模板 `option nav_type 'mega-menu'` | `luci-app-aurora-config-1.2.5` 的 `default.template` |

固定文件：

| 文件 | 字节 | SHA256 |
| --- | ---: | --- |
| `usr/share/ucode/luci/template/themes/aurora/header.ut` | 24378 | `05546e10118b6a0d99c2ee0fe307dc4df19b98b00a005644f98772c9ff98e863` |
| `usr/share/ucode/luci/template/themes/aurora/footer.ut` | 3779 | `05f4a1be8f5ac7ff6bfb63c353116c6296228bfc4bcfc47895c88e154250e6a4` |
| `www/luci-static/aurora/main.css` | 185262 | `e05e9834fd1c61e4760b02340c14555cb111a08b577722ffb3a6034cdeca6850` |
| `www/luci-static/resources/menu-aurora.js` | 22665 | `dfaea56baf3161a801d640c44e38e3f250ab5c6b3f37c2f077cbb6249f54b1f4` |
| `www/luci-static/resources/router-aurora.js` | 15771 | `d4500d31a150ea5a7eff9dd9e5a62262942a5debf4b82fbf62ff83ce4d0dd964` |

离线 fixture 和来源记录位于 `tests/fixtures/aurora-v1.4.0/`。

## 按钮 DOM、样式和事件路径

### 页面结构

- `header.ut` 输出 `button#navigation-toggle.navigation-toggle`，内部是三条 `line.navigation-toggle-line-*`。按钮原始尺寸由 Aurora 固定为 20×20 CSS px。
- `#mobile-menu-overlay` 在关闭状态使用 `visibility: hidden`，移动端 `z-index: 60`。
- 打开后，`body.mobile-navigation-open > header` 把顶栏提升到 `z-index: 70`，使顶栏位于移动菜单遮罩之上。

### JavaScript 绑定

- `footer.ut` 执行：

  ```js
  L.require('menu-aurora').then(() => {
      if (window.navigation)
          L.require('router-aurora');
  })
  ```

- `menu-aurora.js` 在 `__init__()` 中同步调用 `initNavigationControls()`。
- `initNavigationControls()` 查询 `#mobile-menu-overlay` 和 `#navigation-toggle`，随后给按钮绑定一个非捕获 click listener。
- 单击逻辑切换 `mobile-menu-open`、`mobile-navigation-open`、`aria-expanded` 和页面 overflow。
- 本地浏览器通过 CDP `DOMDebugger.getEventListeners` 确认按钮恰好有一个非捕获 click listener。提示层出现前后，listener 集合没有变化。

### 补丁加载路径

- `header.ut` 扫描 `/www/luci-static/aurora/patches/`，把当前请求路径的逐级前缀与补丁文件名匹配。
- `/admin/...` 的首个前缀是 `admin`，因此 `patches/admin.css` 在所有管理页被加载。
- SPA 导航由 `router-aurora.js` 的 `data-luci-patch` / `applyPatches()` 路径继续匹配 `admin` 前缀。离线探针直接执行真实 `router-aurora.js` 并触发 `luci-navigate`、`luci-navigated`，确认既有 `admin.css` 保持启用，删除 link 后再次导航会按 `admin` 前缀重建并加载，短信通知和长提示都仍位于顶栏下方 16px。
- Aurora 1.4.0 的 `poisoned()` 会把 E5 `injectCss()` 注入的无数据属性 `<style id="mud-style">` 判为第三方全局样式，因此 E5 页面自动导航使用 MPA 回退。该路径每次由 `header.ut` 按 `admin` 前缀重新加载 `admin.css`。

## 根因一：0.6 部署包漏掉两个运行时模块

历史部署包 `backup/aurora-payload2.tar.gz` 的 SHA256 为 `1a0363224f31966bd46f3121e913abe665a35955a31170db5b79806bde7a1bb0`，共 53 个条目。直接读取该归档可以确认：

- `lib/apk/packages/luci-theme-aurora.list` 明确列出：
  - `/www/luci-static/resources/menu-aurora.js`
  - `/www/luci-static/resources/router-aurora.js`
- 归档实际没有这两个文件。
- 归档中的 `footer.ut` 仍引用两个模块。
- 归档中的 `header.ut` 仍输出 `#navigation-toggle`。

这形成“按钮可见、模块未加载、事件未绑定”的状态。离线浏览器把两个模块返回 404 时，复现结果为：

- 按钮中心 `(26, 28)` 正常命中按钮内部 SVG。
- `#navigation-toggle` 的 click listener 数量为 0。
- `window.menu` 未创建，页面记录 `HTTP error 404 while loading class file "/luci-static/resources/menu-aurora.js"`。
- 点击按钮后 `aria-expanded=false`，菜单和 body 状态均不变化。

该证据适用于历史 0.6 部署包。当前 Android 状态可只读确认，当前 Linux/OpenWrt 根目录是否仍保留该缺口需要下次启动 Linux 后复验。

## 根因二：E5 toast 覆盖按钮

E5 `e5-linux/openwrt/luci-app-t551m/htdocs/luci-static/resources/mu300/common.js`：

- `2320` 行：`.mud-toasts` 使用 `position: fixed`、`top: 14px`、`z-index: 9999`、`pointer-events: none`。
- `2321` 行：`.mud-toast` 使用 `pointer-events: auto`。
- `2357-2376` 行：`injectCss()` 把 `<style id="mud-style">` 追加到 `document.head` 末尾。
- `2452` 行和 `2546` 行：`toast()` 与 `notify()` 都创建并追加 `.mud-toast`。

设备当前部署的 `common.js` 为 216944 字节，SHA256 `5e95b89abed63b3e66c31e23c6e303643d0d32357855f64a14af67df624523f7`。该副本使用较早的行号，`1880-1892` 行的 `.mud-toasts`、`.mud-toast`、`pointer-events` 关键规则与仓库当前版本一致；`2017` 行和 `2115` 行的 `toast()`、`notify()` 也沿用相同的容器和点击关闭路径。

因此 E5 样式晚于 Aurora 的 `main.css` 和 `admin.css` 出现在 DOM 中，toast 自身可以接收触摸事件。Aurora 顶栏高度为 3.5rem，按钮位于 `x=16..36, y=18..38`，中心点为 `(26, 28)`。toast 从 `top: 14px` 开始，覆盖了这个中心点。

未打补丁的浏览器实测：

| 场景 | toast/wrapper 几何 | 按钮中心命中 | 结果 |
| --- | --- | --- | --- |
| 360px 长提示 | `left≈14.4, top=14, right≈345.6, bottom≈76.7` | `div.mud-toast.info` | Playwright click 400ms 超时，菜单不展开 |
| 360px 短信通知 | `left≈14.4, top=14, right≈345.6, bottom≈96.8` | `div.mud-toast.notify.success` | 点击命中通知并关闭通知 |
| 390px 短信通知 | 左边界约 `25px` | `div.mud-toast` | 覆盖按钮中心，菜单不展开 |
| 412px 短信通知 | 左边界约 `36px` | 按钮内部 | 这组宽度下通知未覆盖中心 |

宽度、文案和动效会改变 toast 的实际边界。长提示在 412px 下仍能覆盖按钮，短信通知在更窄宽度下稳定覆盖。`pointer-events` 没有被错误全局关闭，失败点是 toast 自身位于按钮上方并取得了命中。

`inert` 只由缓存菜单恢复代码加在 `[data-restored]` 菜单项上，`menu-aurora.js` 在菜单渲染后会清除它。该路径没有作用到 `#navigation-toggle`。

## 补丁内容

| 目标文件 | 内容 | 说明 |
| --- | --- | --- |
| `www/luci-static/aurora/patches/admin.css` | `body .mud-toasts { top: calc(3.5rem + 1rem); }` | 把提示放到 56px 顶栏下方，保留 16px 间隔 |
| `www/luci-static/resources/menu-aurora.js` | Aurora 1.4.0 原文件 | 恢复导航按钮的事件绑定 |
| `www/luci-static/resources/router-aurora.js` | Aurora 1.4.0 原文件 | 恢复 SPA 导航和按需补丁加载 |

CSS 选择器使用 `body .mud-toasts`，特异度高于 E5 晚注入的 `.mud-toasts`，因此不需要 `!important`。补丁没有修改 `pointer-events`、`z-index`、按钮尺寸或菜单遮罩，也没有拦截点击。

## Staging

`stage.py` 读取一个离线解包 root，先校验固定的 Aurora 1.4.0 文件，再写入三个目标文件。脚本不调用进程、不访问网络、不执行 init 脚本、不重载服务。

检查：

```powershell
python -B -X utf8 e5-linux\devices\nx302j\luci-aurora\stage.py PATH_TO_ROOT --check
```

写入离线 root：

```powershell
python -B -X utf8 e5-linux\devices\nx302j\luci-aurora\stage.py PATH_TO_ROOT
```

`menu-aurora.js` 和 `router-aurora.js` 在已部署 NX302J root 中允许缺失，由本 overlay 补齐。如果它们已经存在，则必须与 Aurora 1.4.0 固定哈希一致。基线模板或 CSS 不匹配、目标为符号链接、父级类型异常时，脚本拒绝写入。

## 离线验证

静态和合同测试：

```powershell
python -B -X utf8 -m unittest discover -s e5-linux\devices\nx302j\luci-aurora\tests -p "test_*.py" -v
```

直接执行 JavaScript 事件合同：

```powershell
node e5-linux\devices\nx302j\luci-aurora\tests\contract_navigation.js
```

浏览器与 DOM 回归：

```powershell
python -B -X utf8 e5-linux\devices\nx302j\luci-aurora\tests\probe_navigation.py
```

设备只读 HTTP 合同探针：

```powershell
python -B -X utf8 e5-linux\devices\nx302j\luci-aurora\tests\probe_http_contract.py `
  192.168.77.1 --interface 192.168.77.200 --boundary-path /cgi-bin/luci/
```

该探针只发送普通 HTTP GET，不读取或传递 cookie，不创建登录会话，不写
设备。它校验 `menu-aurora.js`、`router-aurora.js`、`main.css` 和
`patches/admin.css` 的状态码、MIME、长度和 SHA256，并单独记录未认证
`/cgi-bin/luci/` 的边界响应。

浏览器探针使用固定 Aurora 1.4.0 CSS、真实 `menu-aurora.js` HTTP 加载、E5 `common.js` 的 toast 实现和 Chrome CDP，覆盖：

- 360、390、412px。
- light、dark。
- 正常动效、减少动效。
- 干净页、短提示、长提示、长错误、busy、短信通知。
- 未打补丁与打补丁两组。
- toucher tap、Playwright actionability、SVG/button 命中、toast 点击关闭、页面错误和 listener 数量。
- 真实 `router-aurora.js` 的 SPA 补丁保留、删除后重建、SPA 后 toast 位置与按钮点击，以及 Aurora `poisoned()` 对 `#mud-style` 的 MPA 回退判定。

最后一次完整运行的结果：

```text
status=ok
checks=144
patchedChecks=72
baselineBlockedCount=32
failures=0
missingModuleProbe.listeners=[]
missingModuleProbe.moduleError=HTTP error 404 while loading class file
spaNavigationProbe.setup.routerPoisonedByMudStyle=true
spaNavigationProbe.recreatedLink.loaded=true
spaNavigationProbe.smsToastTop=72
spaNavigationProbe.longToastTop=72
```

当前已验证：

- 21 项 Python 静态/合同测试通过。`test_aurora_contracts.py` 实际运行 `menu-aurora.js` 并验证非捕获单监听、开合状态、`aria-expanded` 和页面滚动锁；`test_aurora_http_contract.py` 固定登录态资源图和四份 HTTP 期望哈希。Chromium 计算样式验证 toast 容器位于 header 下方 16px、按钮命中保持在按钮内部，并执行真实 `router-aurora.js` 的 SPA 补丁保留与重建路径。
- `contract_navigation.js` 单独运行输出 `listenerCount=1`、`bubblePhase=true`、`buttonToggle=true`、`overlayClose=true`。
- 两个覆盖 JS 通过 `node --check`。
- 补丁后所有矩阵场景按钮中心命中 button/SVG，tap 和 Playwright click 均能打开菜单。
- 补丁后 toast 仍保留 `pointer-events: auto`，短信通知点击关闭能力未丢失。
- DOM 样式顺序为 `aurora-main`、`aurora-admin-patch`、后注入的 `mud-style`。
- toast 顶边位于 Aurora header 底边之下，未超出视口。
- SPA 探针验证删除 `admin.css` link 后再次触发 `luci-navigate`，`router-aurora.js` 会按 `admin` 前缀重建 link 并加载，短信通知与长提示的 wrapper 顶边均为 `72px`，按钮中心命中按钮内部。

## 实机只读核对（2026-12-18）

通过 `.\tools\nx302j-ssh.ps1` 绑定 USB NCM 源地址读取设备状态，未写入设备：

- 运行环境为 `Linux nx302j 6.18.54-nx302j-lts3 aarch64`、OpenWrt `25.12.5 r33051-f5dae5ece4`，最新只读核对 `boot_id=26b05348-7e51-49d7-9f9a-f196e75a1a30`。
- `uhttpd` PID `2094`、`rpcd` PID `1074` 正在运行，`/etc/openwrt_release` 与 LuCI 媒体目录 `/luci-static/aurora` 正常。
- 设备上的 `header.ut`、`footer.ut`、`main.css` 与固定 Aurora 1.4.0 哈希一致。
- 设备上的 `menu-aurora.js`、`router-aurora.js`、`patches/admin.css` 为普通文件、权限 `0644`，SHA256 分别为 `dfaea56b...9f54b1f4`、`d4500d31...0dd964`、`2e6840fd...d00ee1`。
- 显式绑定 USB NCM 源地址执行 HTTP GET，四个静态资源均返回 `HTTP/1.1 200 OK`，MIME 分别为 `text/javascript`、`text/javascript`、`text/css`、`text/css`，响应内容 SHA256 与上述文件一致。
- `/cgi-bin/luci/` 返回 `403 Forbidden` 和 `x-luci-login-required: yes`。本轮未创建登录会话，因此没有抓取登录后的管理页 DOM；离线 Chromium 回归使用与设备哈希一致的模板、CSS、JS 以及相同的 E5 toast 规则。
- 未绑定 `--interface 192.168.77.200` 时，同一 `192.168.77.1` 地址的请求会走到另一条路由，曾对 `patches/admin.css` 返回 404，而绑定 USB NCM 后返回 200。实机 HTTP 验收必须显式绑定 USB NCM 源地址，或在设备本机对 `127.0.0.1` 请求。

### 登录态左上角按钮资源合同（HTTP 只读复核）

对 `/cgi-bin/luci/admin/home`，固定 Aurora 1.4.0 的登录态资源合同为：

- `header.ut` 输出 `#navigation-toggle`，首段路径 `admin` 命中
  `/luci-static/aurora/patches/admin.css`。
- 非 blank 页面固定加载 `/luci-static/aurora/main.css`、上述 admin 补丁和
  `/luci-static/resources/menu-aurora.js`。
- `/luci-static/resources/router-aurora.js` 由 `footer.ut` 在
  `window.navigation` 与 `NavigateEvent.intercept` 可用时条件加载。
- `menu-aurora.js` 的 `initNavigationControls()` 为 `#navigation-toggle`
  注册一个冒泡阶段 click listener；即使设备经明文 HTTP 访问时没有
  Navigation API，`menu-aurora.js` 仍会加载并绑定按钮。

本轮仅用 `probe_http_contract.py` 经源地址 `192.168.77.200` 请求
`192.168.77.1:80`，结果如下：

| 路径 | HTTP | MIME | 字节 | SHA256 |
| --- | ---: | --- | ---: | --- |
| `/luci-static/resources/menu-aurora.js` | 200 | `text/javascript` | 22665 | `dfaea56b...9f54b1f4` |
| `/luci-static/resources/router-aurora.js` | 200 | `text/javascript` | 15771 | `d4500d31...0dd964` |
| `/luci-static/aurora/main.css` | 200 | `text/css` | 185262 | `e05e9834...ca6850` |
| `/luci-static/aurora/patches/admin.css` | 200 | `text/css` | 484 | `2e6840fd...d00ee1` |

四项均与本地固定文件逐字节一致。未认证 `/cgi-bin/luci/` 返回 403，
响应头 `x-luci-login-required: yes`。本轮没有凭据或登录会话，因此登录后的
实际 DOM、`document.elementFromPoint(26,28)` 和按钮交互仍归入下方实机
待验收项；离线 Chromium 回归已使用相同模板、资源和 E5 toast 规则覆盖该
路径。

## Linux/OpenWrt 真机复验清单

以下交互验收仍需在已登录的浏览器中完成：

1. 部署前先对离线解包 root 执行 `python -B -X utf8 e5-linux\devices\nx302j\luci-aurora\stage.py PATH_TO_ROOT --check`，确认只报告预期缺口，再按授权流程写入目标 root。
2. 只读确认 `/www/luci-static/resources/menu-aurora.js`、`router-aurora.js` 和 `/www/luci-static/aurora/patches/admin.css` 存在且 SHA256 与目录一致。
3. 使用 `curl.exe --noproxy '*' --interface 192.168.77.200 -sS -D - -o NUL http://192.168.77.1/luci-static/aurora/patches/admin.css` 及同样的 `menu-aurora.js`、`router-aurora.js`、`main.css` 请求，确认 HTTP 200 和正确 MIME。
4. 登录后强制刷新页面，在 360、390、412px 视口检查 `document.elementFromPoint(26, 28)` 命中 `#navigation-toggle` 或其 SVG。
5. 触发长提示和短信通知后点击按钮，确认 `aria-expanded=true`、`mobile-menu-open` 与 `mobile-navigation-open` 被添加。
6. 点击 toast 本身，确认短信通知仍可关闭。
7. 通过 LuCI 内部导航进入另一个 admin 页面，确认 `link[data-luci-patch="admin"]` 保持启用，重新出现提示后 toast 顶边位于 56px 顶栏下方且按钮仍可点击。若 E5 页面触发 `poisoned()` 的 MPA 回退，完整刷新后同样复核该状态。

## 本轮边界

- 新增的 HTTP 合同复核只使用显式绑定 `192.168.77.200` 的普通 HTTP GET；历史 SSH 只读核对数据保留在前节，不再新增 SSH 操作。
- 未读取或传递凭据、cookie；未登录 LuCI、未写入运行设备、未重载服务或重启。
- 未提交或推送。
- 修改范围仅限 `e5-linux/devices/nx302j/luci-aurora/` 与本目录离线测试。
