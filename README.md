# DesktopTodo — 桌面待办 / 考勤 / 报销

一个可以贴在桌面上的 Windows 小工具：

- **待办清单**：添加、勾选完成、删除
- **考勤**：按日期自由记录（如「上海出差 3 天」），按月查看当月全部记录
- **报销**：按日期记录每笔花销的金额和备注，按月查看明细与合计
- **桌面体验**：半透明（可调并记忆）、始终置顶、无边框可拖动、不占任务栏、系统托盘图标
- **贴边自动隐藏**：像 QQ 一样，拖到屏幕上/左/右边缘自动收起，鼠标靠边自动弹出
- **开机自启动**：写入当前用户注册表 Run 项（无需管理员权限）

只依赖 Python 3 标准库（tkinter），无需安装任何第三方包。

## 目录

| 文件 | 说明 |
| --- | --- |
| [`DesktopTodo/main.py`](DesktopTodo/main.py) | 主程序（待办 / 考勤 / 报销 / 系统托盘 / 贴边隐藏） |
| [`DesktopTodo/install.py`](DesktopTodo/install.py)、[`DesktopTodo/install.bat`](DesktopTodo/install.bat) | 从源码运行：安装到 `%LOCALAPPDATA%\DesktopTodo` 并设置开机自启 |
| [`DesktopTodo/desktop_todo.ico`](DesktopTodo/desktop_todo.ico) | 应用图标（打包 exe 用） |
| [`DesktopTodo/README.md`](DesktopTodo/README.md) | 详细使用说明 |

## 直接运行

```bat
python DesktopTodo\main.py
```

数据保存在脚本同目录的 `data.json`（安装版/ exe 版则保存在 `%LOCALAPPDATA%\DesktopTodo\data.json`）。

## 打包单文件 exe

需要 [PyInstaller](https://pyinstaller.org/)（`pip install pyinstaller`）：

```bat
cd DesktopTodo
python -m PyInstaller --onefile --windowed --name DesktopTodo --icon desktop_todo.ico main.py
```

生成 `dist\DesktopTodo.exe`，可重命名为 `桌面待办.exe` 放在桌面使用；exe 版会在 `%LOCALAPPDATA%\DesktopTodo\data.json` 保存数据。
