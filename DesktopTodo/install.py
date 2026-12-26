#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""安装 DesktopTodo：复制到 %LOCALAPPDATA%\\DesktopTodo，写入开机自启动并启动。

用法：
    python install.py              # 安装 + 设置开机自启 + 启动
    python install.py --no-start   # 只安装并设置开机自启，不启动
    python install.py --uninstall  # 移除开机自启（保留程序与数据，便于手动删除）
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

SRC_DIR = Path(__file__).resolve().parent
DEST_DIR = Path(os.environ.get("LOCALAPPDATA", Path.home() / "AppData" / "Local")) / "DesktopTodo"

sys.path.insert(0, str(SRC_DIR))
import main as app  # noqa: E402


def pythonw_path() -> Path:
    exe = Path(sys.executable)
    candidate = exe.with_name("pythonw.exe")
    return candidate if candidate.exists() else exe


def install() -> int:
    DEST_DIR.mkdir(parents=True, exist_ok=True)
    dst = DEST_DIR / "main.py"
    if (SRC_DIR / "main.py").resolve() != dst.resolve():
        shutil.copy2(SRC_DIR / "main.py", dst)
    # 已存在的数据文件（任务列表、透明度、位置）保持不变

    command = app.autostart_command(dst, python_exe=str(pythonw_path()))
    app.autostart_set(True, command=command)
    print(f"已安装到：{dst}")
    print(f"已设置开机自启动：{command}")
    return 0


def uninstall() -> int:
    app.autostart_set(False)
    print("已移除开机自启动。")
    print(f"如需彻底删除，请关闭程序后删除文件夹：{DEST_DIR}")
    return 0


def start_app() -> int:
    dst = DEST_DIR / "main.py"
    flags = 0
    if os.name == "nt":
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
    subprocess.Popen([str(pythonw_path()), str(dst)], creationflags=flags, close_fds=True)
    print("已启动。")
    return 0


def main() -> int:
    args = set(sys.argv[1:])
    if "--uninstall" in args:
        return uninstall()
    rc = install()
    if rc == 0 and "--no-start" not in args:
        rc = start_app()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
