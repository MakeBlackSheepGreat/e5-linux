# LuCI 离线夹具

这三个文件来自 2026-12-18 c13 只读真机，按 LF 字节保存，并作为安装器的固定哈希输入。

| 文件 | 设备路径 | SHA256 |
|---|---|---|
| `wireless.js` | `/www/luci-static/resources/view/network/wireless.js` | `ba2be366d1e42afb6c7473a09f0bbb12f0ac22593241c26b3ce8f6dea766828e` |
| `luci-mod-network.menu.json` | `/usr/share/luci/menu.d/luci-mod-network.json` | `8a21b253587d246218c1614d576d4001c451b69b63c920cdb3e0663e3aeb77f4` |
| `luci-mod-network.acl.json` | `/usr/share/rpcd/acl.d/luci-mod-network.json` | `38ba28adae3cfd5fc9241b7abacc8b441078cc9ff57da70a85241fdaa63b426b` |

文件不含 Wi-Fi 密码、设备凭据或用户数据。安装器只接受这些固定版本，避免在未知 LuCI 源码上盲打补丁。
