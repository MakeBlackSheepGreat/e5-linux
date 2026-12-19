# NX302J LuCI 屏幕控件增量

本目录只处理上游 `form.Map` 的 LuCI 表单层。输入是
`../luci-screen.py` 生成的管理文件，输出只改变
`www/luci-static/resources/view/e5-infoscreen/settings.js`。

## 接口

表单继续使用 `e5-infoscreen.main` UCI 段，新增或恢复以下字段：

| 字段 | 类型 | 范围 | 说明 |
|---|---|---|---|
| `brightness` | `form.Value` | 13..255 | 原始背光等级，默认 102 |
| `idle` | `form.Value` | 0..600 秒，15 秒倍数 | 0 表示常亮，默认 60 |
| `touch` | `form.Flag` | 0/1 | 默认启用；关闭后最多 30 秒恢复 |

`touch` 的 30 秒上限写在界面说明中。UCI 到
`/opt/nx-e5` 运行值和 `nx-screen.uc` 控制链的联动由
`tools/nx-display` 负责，本目录不添加 rpcd、服务或设备写入。

## 使用

在已有 `luci-screen.py` 产物根目录上增量执行：

```sh
python3 devices/nx302j/screen-controls/generate.py --root ROOT
```

从空目录重新生成完整 LuCI 产物并应用增量：

```sh
python3 devices/nx302j/screen-controls/generate.py --stage-empty OUT
```

只检查是否已应用，不写文件：

```sh
python3 devices/nx302j/screen-controls/generate.py --check ROOT
```

## 离线验证

在 `e5-linux` 根目录执行：

```sh
python -B -X utf8 -m unittest discover \
  -s devices/nx302j/screen-controls -p 'test_*.py' -v
```
