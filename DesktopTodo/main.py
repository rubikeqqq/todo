#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""桌面待办清单 (DesktopTodo)

一个轻量的 Windows 桌面 TODO 挂件：
- 无边框、可拖动、可切换始终置顶
- 整体透明度可调并自动记住
- 可设置开机自启动（写入当前用户注册表 Run 项，无需管理员权限）
- 数据保存在脚本同目录的 data.json

仅依赖 Python 标准库 (tkinter)。
"""

from __future__ import annotations

import calendar
import ctypes
import json
import os
import queue
import sys
import threading
import time
from datetime import date, timedelta
from pathlib import Path
import tkinter as tk
from tkinter import font as tkfont
from tkinter import messagebox

try:
    import winreg
except ImportError:  # 非 Windows 平台
    winreg = None

APP_NAME = "DesktopTodo"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def is_frozen() -> bool:
    """是否为 PyInstaller 等打包后的单文件 exe 运行环境。"""
    return bool(getattr(sys, "frozen", False))


def default_data_file() -> Path:
    """源码运行时数据放在脚本同目录；exe 运行时放到 %LOCALAPPDATA%\\DesktopTodo。"""
    if is_frozen():
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / "AppData" / "Local"
        return root / APP_NAME / "data.json"
    return Path(__file__).resolve().parent / "data.json"


DATA_FILE = default_data_file()

# ---------- 外观 ----------
COLOR_BG = "#202327"
COLOR_HEADER = "#181b1f"
COLOR_FIELD = "#2a2e34"
COLOR_FG = "#e8eaed"
COLOR_SUB = "#9aa0a6"
COLOR_ACCENT = "#4c8bf5"
COLOR_ACCENT_DARK = "#3b74d6"
COLOR_DANGER = "#f28b82"
COLOR_DANGER_BG = "#5a2f2c"
COLOR_HOVER = "#2f343a"
COLOR_BORDER = "#6b7385"

DEFAULT_DATA = {
    "todos": [],
    "attendance": {},  # "YYYY-MM-DD" -> 自由文本记录（如 "上海出差 3 天"）
    "expenses": [],  # 报销记录：{"date": "YYYY-MM-DD", "amount": 12.5, "note": "打车"}
    "alpha": 0.88,
    "topmost": True,
    "x": None,
    "y": None,
    "collapsed": False,
}

# 旧版本的预设状态代码 -> 文本（打开旧数据时自动转换，避免记录丢失）
LEGACY_ATTENDANCE_LABELS = {
    "work": "出勤",
    "late": "迟到",
    "leave": "请假",
    "absent": "缺勤",
    "rest": "休息",
}
NOTE_MAX_LEN = 300
DIM_FG = "#5b6170"

ALPHA_MIN = 0.35
SLIDER_WIDTH = 72
EXPENSE_MAX = 100000000.0

# 贴边自动隐藏（QQ 式）
EDGE_SNAP = 6          # 拖动松手时距屏幕边缘多少像素内视为贴边
EDGE_PEEK = 3          # 收起后留在屏幕边缘的可见细条宽度
EDGE_TRIGGER = 5       # 鼠标进入屏幕边缘多少像素内触发弹出
EDGE_HIDE_DELAY = 0.45  # 鼠标离开窗口多久后自动收起（秒）
EDGE_POLL_MS = 100     # 鼠标位置轮询间隔（毫秒）


def parse_amount(text) -> float | None:
    """把输入的金额解析成最多两位小数的正数；无效返回 None。"""
    s = str(text if text is not None else "").strip()
    for ch in ("¥", "￥", ",", "，", " "):
        s = s.replace(ch, "")
    if not s:
        return None
    try:
        value = float(s)
    except ValueError:
        return None
    if not (0 < value <= EXPENSE_MAX):
        return None
    return round(value, 2)


# ---------- 数据读写 ----------
def load_data(path: Path = DATA_FILE) -> dict:
    data = {**DEFAULT_DATA, "todos": [], "attendance": {}, "expenses": []}
    try:
        raw = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return data
    if not isinstance(raw, dict):
        return data

    todos = raw.get("todos")
    if isinstance(todos, list):
        for item in todos:
            if isinstance(item, dict) and isinstance(item.get("text"), str) and item["text"].strip():
                data["todos"].append({"text": item["text"].strip(), "done": bool(item.get("done"))})
            elif isinstance(item, str) and item.strip():
                data["todos"].append({"text": item.strip(), "done": False})

    attendance = raw.get("attendance")
    if isinstance(attendance, dict):
        for key, value in attendance.items():
            if not isinstance(key, str) or not isinstance(value, str):
                continue
            try:
                parsed = date.fromisoformat(key)
            except ValueError:
                continue
            if parsed.isoformat() != key:
                continue
            text = value.strip()
            text = LEGACY_ATTENDANCE_LABELS.get(text, text)
            if text:
                data["attendance"][key] = text[:NOTE_MAX_LEN]

    expenses = raw.get("expenses")
    if isinstance(expenses, list):
        for item in expenses:
            if not isinstance(item, dict):
                continue
            day_text = item.get("date")
            if not isinstance(day_text, str):
                continue
            try:
                parsed = date.fromisoformat(day_text)
            except ValueError:
                continue
            if parsed.isoformat() != day_text:
                continue
            raw_amount = item.get("amount")
            if isinstance(raw_amount, bool) or not isinstance(raw_amount, (int, float, str)):
                continue
            amount = parse_amount(raw_amount)
            if amount is None:
                continue
            note = item.get("note", "")
            if not isinstance(note, str):
                note = ""
            data["expenses"].append({"date": day_text, "amount": amount, "note": note.strip()[:NOTE_MAX_LEN]})

    alpha = raw.get("alpha")
    if isinstance(alpha, (int, float)) and not isinstance(alpha, bool):
        data["alpha"] = max(ALPHA_MIN, min(1.0, float(alpha)))

    if isinstance(raw.get("topmost"), bool):
        data["topmost"] = raw["topmost"]
    if isinstance(raw.get("collapsed"), bool):
        data["collapsed"] = raw["collapsed"]

    for key in ("x", "y"):
        val = raw.get(key)
        if isinstance(val, (int, float)) and not isinstance(val, bool):
            data[key] = int(val)
    return data


def save_data(data: dict, path: Path = DATA_FILE) -> None:
    path = Path(path)
    tmp = path.with_suffix(path.suffix + ".tmp")
    try:
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, path)
    except OSError:
        pass


# ---------- 开机自启动（当前用户注册表 Run 项） ----------
def autostart_command(script_path: Path | str | None = None, python_exe: str | None = None) -> str:
    # 打包成 exe 后直接启动 exe 自身
    if script_path is None and python_exe is None and is_frozen():
        return f'"{Path(sys.executable).resolve()}"'
    script = Path(script_path) if script_path else Path(__file__).resolve()
    exe = Path(python_exe) if python_exe else Path(sys.executable)
    pythonw = exe.with_name("pythonw.exe")
    runner = pythonw if pythonw.exists() else exe
    return f'"{runner}" "{script.resolve()}"'


def autostart_get(name: str = APP_NAME) -> str | None:
    """返回已注册的启动命令行；未启用时返回 None。"""
    if winreg is None:
        return None
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, name)
            return str(value)
    except OSError:
        return None


def autostart_set(enabled: bool, name: str = APP_NAME, command: str | None = None) -> None:
    if winreg is None:
        raise OSError("开机自启动仅支持 Windows")
    with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, RUN_KEY, 0, winreg.KEY_SET_VALUE) as key:
        if enabled:
            winreg.SetValueEx(key, name, 0, winreg.REG_SZ, command or autostart_command())
        else:
            try:
                winreg.DeleteValue(key, name)
            except FileNotFoundError:
                pass


def enable_dpi_awareness() -> None:
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass


# ---------- 系统托盘（Windows 通知区域图标，纯 ctypes 实现，无第三方依赖） ----------
try:
    from ctypes import wintypes
except (ImportError, ValueError):  # 非 Windows 平台
    wintypes = None

TRAY_AVAILABLE = wintypes is not None and hasattr(ctypes, "WINFUNCTYPE")

if TRAY_AVAILABLE:
    GWL_EXSTYLE = -20
    WS_EX_TOOLWINDOW = 0x00000080
    WS_EX_APPWINDOW = 0x00040000
    WM_CLOSE = 0x0010
    WM_DESTROY = 0x0002
    WM_LBUTTONUP = 0x0202
    WM_LBUTTONDBLCLK = 0x0203
    WM_RBUTTONUP = 0x0205
    WM_TRAY = 0x8000 + 0x51  # 自定义托盘回调消息
    NIM_ADD, NIM_DELETE = 0, 2
    NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x1, 0x2, 0x4
    TRAY_UID = 1

    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", wintypes.DWORD),
            ("Data2", wintypes.WORD),
            ("Data3", wintypes.WORD),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _NOTIFYICONDATAW(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("hWnd", ctypes.c_void_p),
            ("uID", wintypes.UINT),
            ("uFlags", wintypes.UINT),
            ("uCallbackMessage", wintypes.UINT),
            ("hIcon", ctypes.c_void_p),
            ("szTip", wintypes.WCHAR * 128),
            ("dwState", wintypes.DWORD),
            ("dwStateMask", wintypes.DWORD),
            ("szInfo", wintypes.WCHAR * 256),
            ("uVersion", wintypes.UINT),
            ("szInfoTitle", wintypes.WCHAR * 64),
            ("dwInfoFlags", wintypes.DWORD),
            ("guidItem", _GUID),
            ("hBalloonIcon", ctypes.c_void_p),
        ]

    _WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p)

    class _WNDCLASSW(ctypes.Structure):
        _fields_ = [
            ("style", ctypes.c_uint),
            ("lpfnWndProc", _WNDPROC),
            ("cbClsExtra", ctypes.c_int),
            ("cbWndExtra", ctypes.c_int),
            ("hInstance", ctypes.c_void_p),
            ("hIcon", ctypes.c_void_p),
            ("hCursor", ctypes.c_void_p),
            ("hbrBackground", ctypes.c_void_p),
            ("lpszMenuName", wintypes.LPCWSTR),
            ("lpszClassName", wintypes.LPCWSTR),
        ]

    _tray_api_ready = False

    def _configure_tray_api() -> None:
        """给 ctypes 函数声明参数/返回类型（64 位下句柄必须按指针传递）。"""
        global _tray_api_ready
        if _tray_api_ready:
            return
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        user32.DefWindowProcW.restype = ctypes.c_ssize_t
        user32.RegisterClassW.argtypes = [ctypes.POINTER(_WNDCLASSW)]
        user32.RegisterClassW.restype = ctypes.c_ushort
        user32.CreateWindowExW.argtypes = [
            wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
            ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p,
        ]
        user32.CreateWindowExW.restype = ctypes.c_void_p
        user32.DestroyWindow.argtypes = [ctypes.c_void_p]
        user32.PostQuitMessage.argtypes = [ctypes.c_int]
        user32.GetMessageW.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_uint, ctypes.c_uint]
        user32.GetMessageW.restype = ctypes.c_int
        user32.TranslateMessage.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.argtypes = [ctypes.c_void_p]
        user32.DispatchMessageW.restype = ctypes.c_ssize_t
        user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint, ctypes.c_void_p, ctypes.c_void_p]
        user32.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
        user32.GetAncestor.restype = ctypes.c_void_p
        user32.GetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int]
        user32.GetWindowLongW.restype = ctypes.c_long
        user32.SetWindowLongW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_long]
        user32.SetWindowLongW.restype = ctypes.c_long
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p, ctypes.c_void_p,
            ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_uint,
        ]
        user32.SetWindowPos.restype = wintypes.BOOL
        user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
        user32.RegisterWindowMessageW.restype = wintypes.UINT
        user32.LoadIconW.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        user32.LoadIconW.restype = ctypes.c_void_p
        user32.DestroyIcon.argtypes = [ctypes.c_void_p]
        kernel32 = ctypes.windll.kernel32
        kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
        kernel32.GetModuleHandleW.restype = ctypes.c_void_p
        shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.c_void_p]
        shell32.Shell_NotifyIconW.restype = wintypes.BOOL
        shell32.ExtractIconExW.argtypes = [
            wintypes.LPCWSTR, ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT,
        ]
        shell32.ExtractIconExW.restype = wintypes.UINT
        _tray_api_ready = True

    def hide_from_taskbar(root) -> None:
        """把窗口标记为工具窗口，使其不出现在任务栏 / Alt+Tab 中。"""
        try:
            _configure_tray_api()
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(ctypes.c_void_p(root.winfo_id()), 2)  # GA_ROOT
            if not hwnd:
                return
            ex = user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & 0xFFFFFFFF
            ex = (ex | WS_EX_TOOLWINDOW) & ~WS_EX_APPWINDOW
            user32.SetWindowLongW(hwnd, GWL_EXSTYLE, ex)
            # 刷新窗口框架，让任务栏按钮立即消失
            user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0001 | 0x0002 | 0x0004 | 0x0010 | 0x0020)
        except Exception:
            pass

    def _load_tray_icon():
        """取当前程序自带图标作为托盘图标；取不到则用系统默认图标。"""
        user32 = ctypes.windll.user32
        shell32 = ctypes.windll.shell32
        try:
            large = ctypes.c_void_p()
            small = ctypes.c_void_p()
            count = shell32.ExtractIconExW(sys.executable, 0, ctypes.byref(large), ctypes.byref(small), 1)
            if small.value:
                user32.DestroyIcon(small)
            if count and large.value:
                return large.value
        except Exception:
            pass
        return user32.LoadIconW(None, ctypes.c_void_p(32512))  # IDI_APPLICATION

    class TrayIcon:
        """系统托盘图标：独立线程运行 Win32 消息循环，把用户动作放进队列交给 Tk 主线程处理。"""

        def __init__(self, tooltip: str, actions: "queue.Queue") -> None:
            self.tooltip = tooltip
            self.actions = actions
            self._thread: threading.Thread | None = None
            self._hwnd = None
            self._nid = None
            self._added = False
            self._ready = threading.Event()
            self._wndproc_ref = None
            self._class_name = f"DesktopTodoTray_{id(self)}"
            self._icon = None
            self._taskbar_created_msg = 0

        def start(self) -> bool:
            _configure_tray_api()
            self._thread = threading.Thread(target=self._run, name="DesktopTodoTray", daemon=True)
            self._thread.start()
            self._ready.wait(timeout=3)
            return bool(self._hwnd)

        def stop(self) -> None:
            user32 = ctypes.windll.user32
            if self._hwnd and self._added:
                try:
                    ctypes.windll.shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                except Exception:
                    pass
                self._added = False
            if self._hwnd:
                try:
                    user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
                except Exception:
                    pass
            if self._thread is not None and self._thread.is_alive():
                self._thread.join(timeout=1.5)

        def _run(self) -> None:
            user32 = ctypes.windll.user32
            shell32 = ctypes.windll.shell32
            self._taskbar_created_msg = user32.RegisterWindowMessageW("TaskbarCreated")
            self._wndproc_ref = _WNDPROC(self._wnd_proc)
            wc = _WNDCLASSW()
            wc.lpfnWndProc = self._wndproc_ref
            hinstance = ctypes.windll.kernel32.GetModuleHandleW(None)
            wc.hInstance = hinstance
            wc.lpszClassName = self._class_name
            user32.RegisterClassW(ctypes.byref(wc))
            hwnd = user32.CreateWindowExW(0, self._class_name, self._class_name, 0,
                                          0, 0, 0, 0, None, None, hinstance, None)
            if not hwnd:
                self._ready.set()
                return
            self._hwnd = hwnd
            self._add_icon()
            self._ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))

            # 线程退出时确保托盘图标被移除
            if self._added:
                try:
                    shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(self._nid))
                except Exception:
                    pass
                self._added = False
            self._hwnd = None

        def _add_icon(self) -> None:
            """向系统托盘添加图标（explorer 重启后也用它重新添加）。"""
            if not self._hwnd:
                return
            shell32 = ctypes.windll.shell32
            if self._icon is None:
                self._icon = _load_tray_icon()
            nid = _NOTIFYICONDATAW()
            nid.cbSize = ctypes.sizeof(_NOTIFYICONDATAW)
            nid.hWnd = self._hwnd
            nid.uID = TRAY_UID
            nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
            nid.uCallbackMessage = WM_TRAY
            nid.hIcon = self._icon
            nid.szTip = self.tooltip[:127]
            self._nid = nid
            self._added = bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

        def _wnd_proc(self, hwnd, msg, wparam, lparam):
            user32 = ctypes.windll.user32
            if self._taskbar_created_msg and msg == self._taskbar_created_msg:
                # 资源管理器重启后托盘会被重建，需要重新添加图标
                self._add_icon()
                return 0
            if msg == WM_TRAY:
                event = (lparam or 0) & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    self.actions.put("show")
                elif event == WM_RBUTTONUP:
                    self.actions.put("menu")
                return 0
            if msg == WM_CLOSE:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
            return user32.DefWindowProcW(hwnd, msg, wparam, lparam)
else:
    def hide_from_taskbar(root) -> None:
        pass

    TrayIcon = None


# ---------- 主界面 ----------
class TodoApp:
    def __init__(self, root: tk.Tk, data_file: Path | str | None = None, autostart_name: str = APP_NAME) -> None:
        self.root = root
        self.data_file = Path(data_file) if data_file else DATA_FILE
        self.autostart_name = autostart_name
        self.data = load_data(self.data_file)
        self.scale = max(1.0, root.winfo_fpixels("1i") / 96.0)
        self.width = self.sp(330)
        self.height = self.sp(440)
        self.height_att = self.sp(580)
        self.header_h = self.sp(40)
        self.collapsed = False
        self._drag_off = (0, 0)
        self._vbar_drag = None
        self._rec_vbar_drag = None
        self.active_tab = "todo"
        today = date.today()
        self.view_year, self.view_month = today.year, today.month
        self.selected_date = today
        self.exp_view_year, self.exp_view_month = today.year, today.month
        self.exp_selected_date = today
        self._exp_vbar_drag = None
        self._exp_flash_after = None
        self.edge = None  # 贴边方向："left" / "right" / None
        self.auto_hidden = False  # 是否因贴边而收起在屏幕边缘
        self._edge_leave_at = None
        self._edge_after = None
        self._drag_moved = False

        root.withdraw()  # 构建完成前先隐藏，避免闪烁
        root.title(APP_NAME)
        root.configure(bg=COLOR_BG)
        root.overrideredirect(True)
        root.resizable(False, False)

        self._init_fonts()
        self._build_ui()
        self._refresh_tabs()
        self._restore_window()
        self._render_todos()
        self._draw_alpha_slider()

        # 开机自启状态以注册表为准；已启用则刷新命令行（程序被移动后路径仍有效）
        registered = autostart_get(self.autostart_name)
        self.var_autostart.set(registered is not None)
        if registered is not None and registered != autostart_command():
            try:
                autostart_set(True, self.autostart_name)
            except OSError:
                pass
        self._refresh_chips()

        root.protocol("WM_DELETE_WINDOW", self.close)
        root.bind_all("<MouseWheel>", self._on_mousewheel)
        self._focus_after = root.after(120, self._grab_focus)
        self._edge_after = root.after(EDGE_POLL_MS, self._edge_poll)

        # 系统托盘图标 + 右键菜单
        self._tray = None
        self._tray_after = None
        self._tray_actions: "queue.Queue[str]" = queue.Queue()
        self._tray_menu = tk.Menu(root, tearoff=0, font=self.f_btn)
        self._tray_menu.add_command(label="显示窗口", command=self.show_from_tray)
        self._tray_menu.add_command(label="隐藏窗口", command=self.hide_to_tray)
        self._tray_menu.add_separator()
        self._tray_menu.add_command(label="退出程序", command=self.close)
        if TRAY_AVAILABLE:
            try:
                self._tray = TrayIcon("桌面待办", self._tray_actions)
            except Exception:
                self._tray = None
            if self._tray is not None and self._tray.start():
                self._tray_after = root.after(150, self._tray_poll)
            else:
                self._tray = None

        if self.data.get("collapsed"):
            self.toggle_collapse(initial=True)

    # ----- 小工具 -----
    def sp(self, value: float) -> int:
        return int(round(value * self.scale))

    def _init_fonts(self) -> None:
        families = set(tkfont.families(self.root))
        family = next(
            (f for f in ("Microsoft YaHei UI", "Microsoft YaHei", "Segoe UI", "TkDefaultFont") if f in families),
            "TkDefaultFont",
        )
        self.family = family
        mk = lambda size, **kw: tkfont.Font(root=self.root, family=family, size=size, **kw)
        self.f_title = mk(10, weight="bold")
        self.f_item = mk(10)
        self.f_done = mk(10, overstrike=True)
        self.f_small = mk(8)
        self.f_btn = mk(9)
        self.f_check = mk(9, weight="bold")
        self.f_empty = mk(9)

    def _save(self) -> None:
        save_data(self.data, self.data_file)

    # ----- 界面构建 -----
    def _build_ui(self) -> None:
        root = self.root
        bg = COLOR_BG
        header_bg = COLOR_HEADER

        # ---- 标题栏 ----
        self.header = tk.Frame(root, bg=header_bg, height=self.header_h)
        self.header.pack(side="top", fill="x")
        self.header.pack_propagate(False)

        self.title_label = tk.Label(
            self.header, text="✓  待办事项", bg=header_bg, fg=COLOR_FG,
            font=self.f_title, padx=self.sp(12), anchor="w",
        )
        self.title_label.pack(side="left", fill="y")

        close_btn = self._make_button(self.header, "×", self.close, header_bg, COLOR_DANGER_BG, COLOR_SUB, COLOR_DANGER)
        close_btn.pack(side="right", fill="y", padx=(0, self.sp(4)))

        self.collapse_btn = self._make_button(self.header, "▾", self.toggle_collapse, header_bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        self.collapse_btn.pack(side="right", fill="y")

        for widget in (self.header, self.title_label):
            widget.bind("<ButtonPress-1>", self._drag_start)
            widget.bind("<B1-Motion>", self._drag_move)
            widget.bind("<ButtonRelease-1>", self._drag_end)

        # ---- 底栏（先 pack，固定底部）----
        self.footer = tk.Frame(root, bg=header_bg)
        self.footer.pack(side="bottom", fill="x")

        self.var_topmost = tk.BooleanVar(value=bool(self.data["topmost"]))
        self.var_autostart = tk.BooleanVar(value=False)
        self.var_alpha = tk.IntVar(value=int(round(self.data["alpha"] * 100)))

        self.chip_topmost = self._make_chip(self.footer, "置顶", self.var_topmost, self.on_toggle_topmost)
        self.chip_topmost.pack(side="left", padx=(self.sp(8), self.sp(3)), pady=self.sp(7))

        self.chip_autostart = self._make_chip(self.footer, "开机自启", self.var_autostart, self.on_toggle_autostart)
        self.chip_autostart.pack(side="left", padx=self.sp(3), pady=self.sp(7))

        # 透明度滑块（Canvas 自绘）
        self.alpha_label = tk.Label(self.footer, text=f"{self.var_alpha.get()}%", bg=header_bg, fg=COLOR_SUB,
                                    font=self.f_small, width=4)
        self.alpha_label.pack(side="right", padx=(0, self.sp(8)))

        self.alpha_canvas = tk.Canvas(
            self.footer, width=self.sp(SLIDER_WIDTH), height=self.sp(18),
            bg=header_bg, highlightthickness=0, bd=0, cursor="hand2",
        )
        self.alpha_canvas.pack(side="right", padx=self.sp(2))
        self.alpha_canvas.bind("<Button-1>", self._alpha_from_event)
        self.alpha_canvas.bind("<B1-Motion>", self._alpha_from_event)
        self.alpha_canvas.bind("<ButtonRelease-1>", self._alpha_release)

        # ---- 主体 ----
        self.body = tk.Frame(root, bg=bg)
        self.body.pack(side="top", fill="both", expand=True)

        # 视图切换（待办 / 考勤 / 报销）
        tab_bar = tk.Frame(self.body, bg=bg)
        tab_bar.pack(fill="x", padx=self.sp(10), pady=(self.sp(8), 0))
        self.tab_todo = self._make_tab(tab_bar, "待办", "todo")
        self.tab_todo.pack(side="left")
        self.tab_att = self._make_tab(tab_bar, "考勤", "att")
        self.tab_att.pack(side="left", padx=(self.sp(4), 0))
        self.tab_exp = self._make_tab(tab_bar, "报销", "exp")
        self.tab_exp.pack(side="left", padx=(self.sp(4), 0))

        self.content = tk.Frame(self.body, bg=bg)
        self.content.pack(fill="both", expand=True)

        self.todo_panel = tk.Frame(self.content, bg=bg)
        self.todo_panel.pack(fill="both", expand=True)

        # 输入行
        input_row = tk.Frame(self.todo_panel, bg=bg)
        input_row.pack(fill="x", padx=self.sp(10), pady=(self.sp(8), self.sp(6)))

        self.entry = tk.Entry(
            input_row, bg=COLOR_FIELD, fg=COLOR_FG, insertbackground=COLOR_FG,
            relief="flat", bd=0, highlightthickness=1, highlightbackground=COLOR_FIELD,
            highlightcolor=COLOR_ACCENT, font=self.f_item,
        )
        self.entry.pack(side="left", fill="x", expand=True, ipady=self.sp(5))
        self.entry.bind("<Return>", lambda e: self.add_todo())
        self.entry.bind("<KP_Enter>", lambda e: self.add_todo())
        self.entry.bind("<Escape>", lambda e: self.entry.delete(0, "end"))

        add_btn = tk.Label(input_row, text="添加", bg=COLOR_ACCENT, fg="#ffffff", font=self.f_btn,
                           padx=self.sp(10), pady=self.sp(6), cursor="hand2")
        add_btn.pack(side="left", padx=(self.sp(6), 0))
        add_btn.bind("<Button-1>", lambda e: self.add_todo())
        add_btn.bind("<Enter>", lambda e: add_btn.config(bg=COLOR_ACCENT_DARK))
        add_btn.bind("<Leave>", lambda e: add_btn.config(bg=COLOR_ACCENT))

        # 列表区域（Canvas + 内嵌 Frame + 自绘滚动条）
        list_wrap = tk.Frame(self.todo_panel, bg=bg)
        list_wrap.pack(fill="both", expand=True, padx=(self.sp(10), self.sp(2)), pady=(0, self.sp(6)))

        self.vbar = tk.Canvas(list_wrap, width=self.sp(8), bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.vbar.pack(side="right", fill="y")

        self.canvas = tk.Canvas(list_wrap, bg=bg, highlightthickness=0, bd=0, yscrollcommand=self._on_yscroll)
        self.canvas.pack(side="left", fill="both", expand=True)

        self.list_frame = tk.Frame(self.canvas, bg=bg)
        self._list_win = self.canvas.create_window((0, 0), window=self.list_frame, anchor="nw")
        self.list_frame.bind("<Configure>", lambda e: self._sync_scrollregion())
        self.canvas.bind("<Configure>", self._on_canvas_resize)
        self.vbar.bind("<Configure>", lambda e: self._draw_vbar())
        self.vbar.bind("<ButtonPress-1>", self._vbar_press)
        self.vbar.bind("<B1-Motion>", self._vbar_move)
        self.vbar.bind("<ButtonRelease-1>", lambda e: setattr(self, "_vbar_drag", None))

        # 考勤面板（默认隐藏，切到“考勤”标签时显示）
        self.att_panel = tk.Frame(self.content, bg=bg)
        self._build_attendance()

        # 报销面板（默认隐藏，切到“报销”标签时显示）
        self.exp_panel = tk.Frame(self.content, bg=bg)
        self._build_expenses()

    def _make_button(self, parent, text, command, bg, hover_bg, fg, hover_fg=None):
        lbl = tk.Label(parent, text=text, bg=bg, fg=fg, font=self.f_small, cursor="hand2",
                       padx=self.sp(8), pady=0)
        lbl.bind("<Enter>", lambda e: lbl.config(bg=hover_bg, fg=hover_fg or fg))
        lbl.bind("<Leave>", lambda e: lbl.config(bg=bg, fg=fg))
        lbl.bind("<Button-1>", lambda e: command())
        return lbl

    def _make_chip(self, parent, text, var, command):
        return tk.Checkbutton(
            parent, text=text, variable=var, command=command, indicatoron=False,
            bg=COLOR_FIELD, fg=COLOR_SUB, selectcolor=COLOR_ACCENT,
            activebackground=COLOR_HOVER, activeforeground=COLOR_FG,
            font=self.f_small, relief="flat", bd=0, offrelief="flat", overrelief="flat",
            highlightthickness=0, padx=self.sp(8), pady=self.sp(3), cursor="hand2", takefocus=0,
        )

    def _refresh_chips(self) -> None:
        self.chip_topmost.config(fg=COLOR_FG if self.var_topmost.get() else COLOR_SUB)
        self.chip_autostart.config(fg=COLOR_FG if self.var_autostart.get() else COLOR_SUB)

    # ----- 视图切换（待办 / 考勤） -----
    def _make_tab(self, parent, text, name):
        lbl = tk.Label(parent, text=text, bg=COLOR_BG, fg=COLOR_SUB, font=self.f_btn,
                       padx=self.sp(10), pady=self.sp(3), cursor="hand2")
        lbl.bind("<Button-1>", lambda e: self.switch_tab(name))
        return lbl

    def _refresh_tabs(self) -> None:
        for name, lbl in (("todo", self.tab_todo), ("att", self.tab_att), ("exp", self.tab_exp)):
            if name == self.active_tab:
                lbl.config(bg=COLOR_FIELD, fg=COLOR_FG)
            else:
                lbl.config(bg=COLOR_BG, fg=COLOR_SUB)

    def switch_tab(self, name: str) -> None:
        if name not in ("todo", "att", "exp") or name == self.active_tab:
            return
        self.active_tab = name
        panels = {"todo": self.todo_panel, "att": self.att_panel, "exp": self.exp_panel}
        for key, panel in panels.items():
            if key != name:
                panel.pack_forget()
        panels[name].pack(fill="both", expand=True)
        self.title_label.config(text={"todo": "✓  待办事项", "att": "考勤记录", "exp": "报销记录"}[name])
        self._resize_for_tab()
        if name == "todo":
            self.root.update_idletasks()
            self._sync_scrollregion()
            self.entry.focus_set()
        elif name == "att":
            self._render_calendar()
        else:
            self._render_expense_calendar()
        self._refresh_tabs()

    def _current_height(self) -> int:
        # 考勤与报销都有日历 + 列表，使用更高的窗口
        return self.height_att if self.active_tab in ("att", "exp") else self.height

    def _resize_for_tab(self) -> None:
        """切换视图时调整窗口高度（考勤页更高，能放下日历 + 记录列表）。"""
        if self.collapsed:
            return
        h = self._current_height()
        try:
            x, y = self.root.winfo_x(), self.root.winfo_y()
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
        except tk.TclError:
            return
        x = max(0, min(x, max(0, sw - self.width)))
        if y + h > sh - self.sp(8):
            y = max(0, sh - h - self.sp(8))
        self.root.geometry(f"{self.width}x{h}+{x}+{y}")
        self.root.update_idletasks()

    # ----- 窗口位置与属性 -----
    def _restore_window(self) -> None:
        sw = self.root.winfo_screenwidth()
        sh = self.root.winfo_screenheight()
        h = self._current_height()
        x, y = self.data.get("x"), self.data.get("y")
        if x is None or y is None:
            x = sw - self.width - self.sp(40)
            y = self.sp(70)
        # 保证整个窗口在屏幕内：显示缩放变化或旧位置失效时也不会跑到屏幕外点不到
        x = max(0, min(int(x), max(0, sw - self.width)))
        y = max(0, min(int(y), max(0, sh - h)))
        self.data["x"], self.data["y"] = int(x), int(y)

        self.root.geometry(f"{self.width}x{h}+{int(x)}+{int(y)}")
        self.root.attributes("-alpha", max(ALPHA_MIN, min(1.0, float(self.data["alpha"]))))
        self.root.attributes("-topmost", bool(self.data["topmost"]))
        self.root.deiconify()
        hide_from_taskbar(self.root)  # 不显示在任务栏，只留系统托盘图标

    def _grab_focus(self) -> None:
        try:
            self.root.focus_force()
            self.entry.focus_set()
        except tk.TclError:
            pass

    # ----- 系统托盘 -----
    def _tray_poll(self) -> None:
        """在 Tk 主线程里处理托盘动作（托盘线程只负责把动作放进队列）。"""
        try:
            while True:
                action = self._tray_actions.get_nowait()
                if action == "show":
                    self.show_from_tray()
                elif action == "hide":
                    self.hide_to_tray()
                elif action == "menu":
                    self._popup_tray_menu()
                elif action == "exit":
                    self.close()
                    return
        except queue.Empty:
            pass
        try:
            self._tray_after = self.root.after(150, self._tray_poll)
        except tk.TclError:
            pass

    def _popup_tray_menu(self) -> None:
        try:
            x, y = self.root.winfo_pointerxy()
            self._tray_menu.tk_popup(x, y)
        except tk.TclError:
            pass

    def hide_to_tray(self) -> None:
        """把窗口隐藏到系统托盘（单击托盘图标可重新显示）。"""
        try:
            self.root.withdraw()
        except tk.TclError:
            pass

    def show_from_tray(self) -> None:
        """从托盘重新显示窗口并置前（同时取消贴边隐藏）。"""
        try:
            if self.edge:
                self._release_edge()
            self._ensure_on_screen()
            self.root.deiconify()
            hide_from_taskbar(self.root)
            if bool(self.data.get("topmost", True)):
                self.root.attributes("-topmost", True)
            self.root.lift()
            self.root.focus_force()
            if self.active_tab == "todo":
                self.entry.focus_set()
            elif self.active_tab == "att":
                self._focus_note_entry()
            else:
                self._focus_expense_amount()
        except tk.TclError:
            pass

    # ----- 拖动窗口 -----
    def _drag_start(self, event) -> None:
        self._drag_off = (event.x_root - self.root.winfo_x(), event.y_root - self.root.winfo_y())
        self._drag_moved = False

    def _drag_move(self, event) -> None:
        ox, oy = self._drag_off
        self.root.geometry(f"+{event.x_root - ox}+{event.y_root - oy}")
        self._drag_moved = True

    def _drag_end(self, event) -> None:
        ox, oy = self._drag_off
        moved = self._drag_moved
        self._drag_moved = False
        x, y = event.x_root - ox, event.y_root - oy
        self.data["x"], self.data["y"] = x, y
        self._save()
        self.root.update_idletasks()
        if moved:
            # 松手时贴着屏幕上/左/右边缘 → 进入贴边自动隐藏；拖离边缘 → 取消贴边
            self._apply_edge_after_drag(x, y)

    # ----- 贴边自动隐藏（QQ 式） -----
    def _move_window(self, x: int, y: int) -> None:
        """把窗口移到屏幕坐标 (x, y)：优先 Win32 SetWindowPos（支持负坐标/屏幕外）。"""
        try:
            _configure_tray_api()  # 非 Windows 下未定义 → 走下面的兜底
            user32 = ctypes.windll.user32
            hwnd = user32.GetAncestor(ctypes.c_void_p(self.root.winfo_id()), 2)
            if hwnd:
                user32.SetWindowPos(hwnd, None, int(x), int(y), 0, 0, 0x0001 | 0x0004 | 0x0010)
                return
        except Exception:
            pass
        self.root.geometry(f"+{max(0, int(x))}+{int(y)}")

    def _ensure_on_screen(self) -> None:
        """把窗口拉回屏幕内（显示缩放变化或位置异常时保证鼠标点得到）。"""
        try:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            h = self.root.winfo_height()
            if h <= 1:
                h = self._current_height()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            cx = max(0, min(x, max(0, sw - self.width)))
            cy = max(0, min(y, max(0, sh - h)))
            if (cx, cy) != (x, y):
                self._move_window(cx, cy)
                self.data["x"], self.data["y"] = cx, cy
                self._save()
        except tk.TclError:
            pass

    def _visible_xy(self) -> tuple[int, int]:
        """窗口“对用户可见”的位置（贴边隐藏时返回展开后的位置，用于保存）。"""
        try:
            x, y = self.root.winfo_x(), self.root.winfo_y()
            if self.edge == "right":
                x = self.root.winfo_screenwidth() - self.width
            elif self.edge == "left":
                x = 0
            elif self.edge == "top":
                y = 0
            return x, y
        except tk.TclError:
            return 0, 0

    def _detect_edge(self, x: int | None = None, y: int | None = None) -> str | None:
        try:
            sw = self.root.winfo_screenwidth()
            if x is None:
                x = self.root.winfo_x()
            if y is None:
                y = self.root.winfo_y()
            snap = self.sp(EDGE_SNAP)
            if x <= snap:
                return "left"
            if x + self.width >= sw - snap:
                return "right"
            if y <= snap:
                return "top"
        except tk.TclError:
            pass
        return None

    def _apply_edge_after_drag(self, x: int | None = None, y: int | None = None) -> None:
        """拖动结束后：贴着屏幕上/左/右边缘就收起到边缘；否则把窗口限制在屏幕内。"""
        self.edge = self._detect_edge(x, y)
        self.auto_hidden = False
        self._edge_leave_at = None
        if self.edge:
            self._hide_to_edge()
            return
        # 没贴边：防止窗口被拖到屏幕外（例如显示缩放变化后底部/右侧点不到）
        try:
            sw = self.root.winfo_screenwidth()
            sh = self.root.winfo_screenheight()
            if x is None:
                x = self.root.winfo_x()
            if y is None:
                y = self.root.winfo_y()
            h = self.root.winfo_height()
            cx = max(0, min(int(x), max(0, sw - self.width)))
            cy = max(0, min(int(y), max(0, sh - h)))
            if (cx, cy) != (int(x), int(y)):
                self._move_window(cx, cy)
                self.data["x"], self.data["y"] = cx, cy
                self._save()
        except tk.TclError:
            pass

    def _hide_to_edge(self) -> None:
        """把窗口移到屏幕外，只在屏幕边缘留一条细边。"""
        if not self.edge or self.collapsed:
            return
        try:
            sw = self.root.winfo_screenwidth()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            peek = self.sp(EDGE_PEEK)
            if self.edge == "right":
                self._move_window(sw - peek, y)
            elif self.edge == "left":
                self._move_window(-(self.width - peek), y)
            else:  # 顶部：向上移出屏幕
                h = self.root.winfo_height()
                self._move_window(x, -(h - peek))
            self.auto_hidden = True
            self._edge_leave_at = None
        except tk.TclError:
            pass

    def _show_from_edge(self) -> None:
        """鼠标移到屏幕边缘时，把收起的窗口弹出来。"""
        if not self.edge or not self.auto_hidden:
            return
        try:
            sw = self.root.winfo_screenwidth()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            if self.edge == "right":
                x = sw - self.width
            elif self.edge == "left":
                x = 0
            else:  # 顶部
                y = 0
            self._move_window(x, y)
            self.root.lift()
            self.auto_hidden = False
            self._edge_leave_at = None
        except tk.TclError:
            pass

    def _release_edge(self) -> None:
        """取消贴边：把窗口挪回屏幕内正常显示。"""
        edge = self.edge
        if not edge:
            return
        self.edge = None
        self.auto_hidden = False
        self._edge_leave_at = None
        try:
            sw = self.root.winfo_screenwidth()
            x, y = self.root.winfo_x(), self.root.winfo_y()
            margin = self.sp(24)
            if edge == "right":
                x = sw - self.width - margin
            elif edge == "left":
                x = margin
            else:  # 顶部
                y = margin
            x = max(0, min(x, sw - self.width))
            self._move_window(x, y)
            self.data["x"], self.data["y"] = x, y
            self._save()
        except tk.TclError:
            pass

    def _edge_poll(self) -> None:
        """轮询鼠标位置：贴边收起时靠近屏幕边缘弹出，弹出后鼠标离开自动收回。"""
        try:
            if self.edge and not self.collapsed and self.root.state() != "withdrawn":
                px, py = self.root.winfo_pointerxy()
                sw = self.root.winfo_screenwidth()
                if self.auto_hidden:
                    trigger = self.sp(EDGE_TRIGGER)
                    if self.edge == "right":
                        near = px >= sw - trigger
                    elif self.edge == "left":
                        near = px <= trigger
                    else:  # 顶部
                        near = py <= trigger
                    if near:
                        self._show_from_edge()
                else:
                    wx, wy = self.root.winfo_x(), self.root.winfo_y()
                    ww, wh = self.root.winfo_width(), self.root.winfo_height()
                    inside = wx <= px < wx + ww and wy <= py < wy + wh
                    if inside:
                        self._edge_leave_at = None
                    else:
                        now = time.monotonic()
                        if self._edge_leave_at is None:
                            self._edge_leave_at = now
                        elif now - self._edge_leave_at >= EDGE_HIDE_DELAY:
                            self._hide_to_edge()
        except tk.TclError:
            return
        try:
            self._edge_after = self.root.after(EDGE_POLL_MS, self._edge_poll)
        except tk.TclError:
            pass

    # ----- 透明度滑块 -----
    def _slider_geometry(self) -> tuple[int, int, float]:
        pad = self.sp(6)
        w = self.sp(SLIDER_WIDTH)
        h = self.sp(18)
        return pad, w, h

    def _draw_alpha_slider(self) -> None:
        c = self.alpha_canvas
        c.delete("all")
        pad, w, h = self._slider_geometry()
        cy = h / 2
        r = self.sp(5)
        pct = int(self.var_alpha.get())
        frac = (pct - ALPHA_MIN * 100) / (100 - ALPHA_MIN * 100)
        x = pad + frac * (w - 2 * pad)
        c.create_line(pad, cy, w - pad, cy, fill=COLOR_SUB, width=self.sp(3), capstyle="round")
        if x > pad:
            c.create_line(pad, cy, x, cy, fill=COLOR_ACCENT, width=self.sp(3), capstyle="round")
        c.create_oval(x - r, cy - r, x + r, cy + r, fill="#ffffff", outline="")

    def _alpha_from_event(self, event) -> None:
        pad, w, _ = self._slider_geometry()
        x = max(pad, min(w - pad, event.x))
        pct = int(round(ALPHA_MIN * 100 + (x - pad) / (w - 2 * pad) * (100 - ALPHA_MIN * 100)))
        if pct == self.var_alpha.get():
            return
        self.var_alpha.set(pct)
        self._apply_alpha(pct)

    def _alpha_release(self, event) -> None:
        self._alpha_from_event(event)
        self._save()

    def _apply_alpha(self, pct: int) -> None:
        self.data["alpha"] = pct / 100.0
        self.root.attributes("-alpha", self.data["alpha"])
        self.alpha_label.config(text=f"{pct}%")
        self._draw_alpha_slider()

    # ----- 底栏开关 -----
    def on_toggle_topmost(self) -> None:
        val = bool(self.var_topmost.get())
        self.data["topmost"] = val
        self.root.attributes("-topmost", val)
        if val:
            self.root.lift()
        self._refresh_chips()
        self._save()

    def on_toggle_autostart(self) -> None:
        want = bool(self.var_autostart.get())
        try:
            autostart_set(want, self.autostart_name)
        except OSError as exc:
            self.var_autostart.set(not want)
            self._refresh_chips()
            messagebox.showerror("开机自启动", f"设置失败：{exc}", parent=self.root)
            return
        self._refresh_chips()

    def toggle_collapse(self, initial: bool = False) -> None:
        if not self.collapsed:
            self.collapsed = True
            self.body.pack_forget()
            self.footer.pack_forget()
            self.collapse_btn.config(text="▴")
            if initial:
                self.root.geometry(f"{self.width}x{self.header_h}")
            else:
                x, y = self.root.winfo_x(), self.root.winfo_y()
                self.root.geometry(f"{self.width}x{self.header_h}+{x}+{y}")
        else:
            self.collapsed = False
            self.footer.pack(side="bottom", fill="x")
            self.body.pack(side="top", fill="both", expand=True)
            self.collapse_btn.config(text="▾")
            if initial:
                self.root.geometry(f"{self.width}x{self._current_height()}")
            else:
                x, y = self.root.winfo_x(), self.root.winfo_y()
                self.root.geometry(f"{self.width}x{self._current_height()}+{x}+{y}")
            self.root.update_idletasks()
            self._sync_scrollregion()
            self._sync_rec_scrollregion()
            self._sync_exp_scrollregion()

    # ----- 列表滚动 -----
    def _sync_scrollregion(self) -> None:
        self.canvas.configure(scrollregion=self.canvas.bbox("all") or (0, 0, 0, 0))
        self._draw_vbar()

    def _on_canvas_resize(self, event) -> None:
        self.canvas.itemconfigure(self._list_win, width=event.width)
        self._draw_vbar()

    def _on_yscroll(self, first, last) -> None:
        self._draw_vbar()

    def _draw_scroll_thumb(self, vbar, canvas) -> None:
        """自绘细滚动条：内容超出可视区域时才显示。"""
        c = vbar
        try:
            c.delete("all")
            h = c.winfo_height()
            w = c.winfo_width()
            if h <= 1 or w <= 1:
                return
            first, last = canvas.yview()
        except tk.TclError:
            return
        if first <= 0.0 and last >= 1.0:
            return
        pad = self.sp(2)
        top = pad + first * (h - 2 * pad)
        bottom = pad + last * (h - 2 * pad)
        min_len = self.sp(26)
        if bottom - top < min_len:
            bottom = top + min_len
            if bottom > h - pad:
                bottom = h - pad
                top = max(pad, bottom - min_len)
        x = w / 2
        c.create_line(x, top, x, bottom, fill=COLOR_BORDER, width=self.sp(4), capstyle="round")

    def _draw_vbar(self) -> None:
        self._draw_scroll_thumb(self.vbar, self.canvas)

    def _vbar_press(self, event) -> None:
        self._vbar_drag = (event.y, self.canvas.yview()[0])

    def _vbar_move(self, event) -> None:
        if not self._vbar_drag:
            return
        y0, first = self._vbar_drag
        h = max(1, self.vbar.winfo_height())
        target = max(0.0, min(1.0, first + (event.y - y0) / h))
        self.canvas.yview_moveto(target)

    def _on_mousewheel(self, event) -> None:
        canvas = {"todo": self.canvas, "att": self.rec_canvas, "exp": self.exp_canvas}.get(self.active_tab, self.canvas)
        try:
            top, bottom = canvas.yview()
        except tk.TclError:
            return
        if top <= 0.0 and bottom >= 1.0:
            return
        delta = -int(event.delta / 120) if event.delta else 0
        if delta:
            canvas.yview_scroll(delta, "units")

    # ----- 考勤 -----
    def _build_attendance(self) -> None:
        p = self.att_panel
        bg = COLOR_BG

        # 月份导航
        nav = tk.Frame(p, bg=bg)
        nav.pack(fill="x", padx=self.sp(10), pady=(self.sp(8), self.sp(4)))

        prev_btn = self._make_button(nav, "◀", lambda: self._change_month(-1), bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        prev_btn.pack(side="left")
        next_btn = self._make_button(nav, "▶", lambda: self._change_month(1), bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        next_btn.pack(side="right")
        today_btn = self._make_button(nav, "今天", self._goto_today, bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        today_btn.pack(side="right", padx=(0, self.sp(4)))

        self.month_label = tk.Label(nav, text="", bg=bg, fg=COLOR_FG, font=self.f_title)
        self.month_label.pack(side="left", fill="x", expand=True, padx=self.sp(8))

        # 星期表头
        week_row = tk.Frame(p, bg=bg)
        week_row.pack(fill="x", padx=self.sp(10))
        for i, name in enumerate("一二三四五六日"):
            week_row.columnconfigure(i, weight=1, uniform="wd")
            tk.Label(week_row, text=name, bg=bg, fg=COLOR_SUB, font=self.f_small).grid(
                row=0, column=i, sticky="nsew")

        # 日历网格
        self.cal_frame = tk.Frame(p, bg=bg)
        self.cal_frame.pack(fill="x", padx=self.sp(10), pady=(self.sp(2), self.sp(2)))
        for c in range(7):
            self.cal_frame.columnconfigure(c, weight=1, uniform="cal")

        # 记录编辑行：选中日期 + 输入框 + 保存
        edit_row = tk.Frame(p, bg=bg)
        edit_row.pack(fill="x", padx=self.sp(10), pady=(self.sp(6), self.sp(4)))

        self.note_date_label = tk.Label(edit_row, text="选择日期", bg=bg, fg=COLOR_ACCENT,
                                        font=self.f_small, width=8, anchor="w")
        self.note_date_label.pack(side="left")

        save_btn = tk.Label(edit_row, text="保存", bg=COLOR_ACCENT, fg="#ffffff", font=self.f_btn,
                            padx=self.sp(8), pady=self.sp(4), cursor="hand2")
        save_btn.pack(side="right", padx=(self.sp(5), 0))
        save_btn.bind("<Button-1>", lambda e: self.save_note())
        save_btn.bind("<Enter>", lambda e: save_btn.config(bg=COLOR_ACCENT_DARK))
        save_btn.bind("<Leave>", lambda e: save_btn.config(bg=COLOR_ACCENT))

        self.note_entry = tk.Entry(
            edit_row, bg=COLOR_FIELD, fg=COLOR_FG, insertbackground=COLOR_FG,
            disabledbackground=COLOR_FIELD, disabledforeground=DIM_FG,
            relief="flat", bd=0, highlightthickness=1, highlightbackground=COLOR_FIELD,
            highlightcolor=COLOR_ACCENT, font=self.f_btn,
        )
        self.note_entry.pack(side="left", fill="x", expand=True, ipady=self.sp(4))
        self.note_entry.bind("<Return>", lambda e: self.save_note())
        self.note_entry.bind("<KP_Enter>", lambda e: self.save_note())

        # 当月记录列表
        self.rec_title = tk.Label(p, text="", bg=bg, fg=COLOR_SUB, font=self.f_small, anchor="w")
        self.rec_title.pack(fill="x", padx=self.sp(12), pady=(self.sp(2), self.sp(2)))

        rec_wrap = tk.Frame(p, bg=bg)
        rec_wrap.pack(fill="both", expand=True, padx=(self.sp(10), self.sp(2)), pady=(0, self.sp(6)))

        self.rec_vbar = tk.Canvas(rec_wrap, width=self.sp(8), bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.rec_vbar.pack(side="right", fill="y")

        self.rec_canvas = tk.Canvas(rec_wrap, bg=bg, highlightthickness=0, bd=0, yscrollcommand=self._on_rec_yscroll)
        self.rec_canvas.pack(side="left", fill="both", expand=True)

        self.rec_frame = tk.Frame(self.rec_canvas, bg=bg)
        self._rec_win = self.rec_canvas.create_window((0, 0), window=self.rec_frame, anchor="nw")
        self.rec_frame.bind("<Configure>", lambda e: self._sync_rec_scrollregion())
        self.rec_canvas.bind("<Configure>", self._on_rec_canvas_resize)
        self.rec_vbar.bind("<Configure>", lambda e: self._draw_rec_vbar())
        self.rec_vbar.bind("<ButtonPress-1>", self._rec_vbar_press)
        self.rec_vbar.bind("<B1-Motion>", self._rec_vbar_move)
        self.rec_vbar.bind("<ButtonRelease-1>", lambda e: setattr(self, "_rec_vbar_drag", None))

        self._sync_editor()
        self._render_records()

    def _render_calendar(self) -> None:
        for child in self.cal_frame.winfo_children():
            child.destroy()
        year, month = self.view_year, self.view_month
        self.month_label.config(text=f"{year} 年 {month} 月")
        first = date(year, month, 1)
        offset = first.weekday()  # 0 = 周一
        days = calendar.monthrange(year, month)[1]
        rows = (offset + days + 6) // 7
        for r in range(rows):
            for c in range(7):
                idx = r * 7 + c
                day = first + timedelta(days=idx - offset)  # 含相邻月补位日期
                cv = tk.Canvas(self.cal_frame, height=self.sp(26), bg=COLOR_BG,
                               highlightthickness=0, bd=0, cursor="hand2")
                cv.day = day
                cv.grid(row=r, column=c, sticky="nsew", padx=self.sp(1), pady=self.sp(1))
                cv.bind("<Configure>", lambda e, w=cv: self._draw_day_cell(w))
                cv.bind("<Button-1>", lambda e, d=day: self.select_day(d))
        self.cal_frame.update_idletasks()
        for cv in self.cal_frame.winfo_children():
            self._draw_day_cell(cv)
        self._sync_editor()
        self._render_records()

    def _round_rect(self, cv, x1, y1, x2, y2, r, **kw):
        r = max(0, min(r, (x2 - x1) / 2, (y2 - y1) / 2))
        pts = [
            x1 + r, y1, x2 - r, y1, x2, y1, x2, y1 + r,
            x2, y2 - r, x2, y2, x2 - r, y2, x1 + r, y2,
            x1, y2, x1, y2 - r, x1, y1 + r, x1, y1,
        ]
        return cv.create_polygon(pts, smooth=True, splinesteps=12, **kw)

    def _draw_day_cell(self, cv) -> None:
        day = getattr(cv, "day", None)
        if day is None:
            return
        try:
            w, h = cv.winfo_width(), cv.winfo_height()
            cv.delete("all")
        except tk.TclError:
            return
        if w <= 2 or h <= 2:
            return
        has_note = bool(self.data["attendance"].get(day.isoformat()))
        today = date.today()
        in_month = day.year == self.view_year and day.month == self.view_month
        selected = self.selected_date == day
        pad = self.sp(1)
        r = self.sp(6)
        x1, y1, x2, y2 = pad, pad, w - pad, h - pad

        if has_note:
            self._round_rect(cv, x1, y1, x2, y2, r, fill=COLOR_ACCENT, outline="")
            fg = "#ffffff"
        else:
            if selected or (day == today and in_month):
                self._round_rect(cv, x1, y1, x2, y2, r, fill=COLOR_FIELD, outline="")
            if not in_month:
                fg = DIM_FG
            elif day == today:
                fg = COLOR_ACCENT
            else:
                fg = COLOR_FG
        if selected:
            self._round_rect(cv, x1, y1, x2, y2, r, fill="",
                             outline=("#ffffff" if has_note else COLOR_ACCENT), width=max(1, self.sp(1)))
        cv.create_text(w / 2, h / 2, text=str(day.day), fill=fg, font=self.f_small)

    def _redraw_day_cells(self) -> None:
        try:
            children = self.cal_frame.winfo_children()
        except tk.TclError:
            return
        for cv in children:
            self._draw_day_cell(cv)

    def select_day(self, day: date) -> None:
        if day.year != self.view_year or day.month != self.view_month:
            self.view_year, self.view_month = day.year, day.month
            self.selected_date = day
            self._render_calendar()
            self._focus_note_entry()
            return
        self.selected_date = day
        self._redraw_day_cells()
        self._sync_editor()
        self._focus_note_entry()

    def _change_month(self, delta: int) -> None:
        year, month = self.view_year, self.view_month + delta
        if month < 1:
            year, month = year - 1, 12
        elif month > 12:
            year, month = year + 1, 1
        if year < 1 or year > 9999:
            return
        self.view_year, self.view_month = year, month
        self.selected_date = None
        self._render_calendar()

    def _goto_today(self) -> None:
        today = date.today()
        self.view_year, self.view_month = today.year, today.month
        self.selected_date = today
        self._render_calendar()
        self._focus_note_entry()

    def _focus_note_entry(self) -> None:
        try:
            if self.note_entry.cget("state") == "normal":
                self.note_entry.focus_set()
        except tk.TclError:
            pass

    def _sync_editor(self) -> None:
        """把选中日期的记录载入输入框；未选日期时禁用输入框并显示提示。"""
        entry = self.note_entry
        entry.config(state="normal")
        entry.delete(0, "end")
        if self.selected_date is None:
            self.note_date_label.config(text="选择日期")
            entry.insert(0, "点击上方日期后，在这里写记录")
            entry.config(state="disabled")
            return
        d = self.selected_date
        self.note_date_label.config(text=f"{d.month} 月 {d.day} 日")
        text = self.data["attendance"].get(d.isoformat(), "")
        if text:
            entry.insert(0, text)
        entry.icursor("end")

    def save_note(self) -> None:
        """保存选中日期的记录；输入框留空保存 = 删除该天的记录。"""
        if self.selected_date is None:
            return
        key = self.selected_date.isoformat()
        text = self.note_entry.get().strip()[:NOTE_MAX_LEN]
        if text:
            self.data["attendance"][key] = text
        else:
            self.data["attendance"].pop(key, None)
        self._save()
        self._redraw_day_cells()
        self._render_records()
        self._sync_editor()

    def delete_record(self, key: str) -> None:
        if key not in self.data["attendance"]:
            return
        del self.data["attendance"][key]
        self._save()
        self._redraw_day_cells()
        self._render_records()
        if self.selected_date is not None and self.selected_date.isoformat() == key:
            self._sync_editor()

    def _render_records(self) -> None:
        """下方列表：当前查看月份的全部记录，按日期排序。"""
        for child in self.rec_frame.winfo_children():
            child.destroy()
        bg = COLOR_BG
        prefix = f"{self.view_year:04d}-{self.view_month:02d}-"
        items = sorted((k, v) for k, v in self.data["attendance"].items() if k.startswith(prefix))
        self.rec_title.config(text=f"{self.view_month} 月记录（{len(items)}）")
        if not items:
            tk.Label(
                self.rec_frame,
                text="本月还没有记录\n点击上方日期，写下出差地点、时长等",
                bg=bg, fg=COLOR_SUB, font=self.f_empty, justify="center",
            ).pack(pady=self.sp(16))
        wrap = self.width - self.sp(110)
        for key, text in items:
            day = date.fromisoformat(key)
            row = tk.Frame(self.rec_frame, bg=bg)
            row.pack(fill="x", pady=self.sp(2))

            date_lbl = tk.Label(row, text=f"{day.month:02d}-{day.day:02d}", bg=bg, fg=COLOR_ACCENT,
                                font=self.f_small, width=5, anchor="w", cursor="hand2")
            date_lbl.pack(side="left", anchor="n", padx=(self.sp(4), self.sp(4)), pady=(self.sp(4), 0))
            date_lbl.bind("<Button-1>", lambda e, d=day: self.select_day(d))

            txt = tk.Label(
                row, text=text, bg=bg, fg=COLOR_FG, font=self.f_btn, justify="left", anchor="w",
                wraplength=wrap, cursor="hand2",
            )
            txt.pack(side="left", fill="x", expand=True, pady=self.sp(1))
            txt.bind("<Button-1>", lambda e, d=day: self.select_day(d))

            del_btn = tk.Label(row, text="×", bg=bg, fg=COLOR_SUB, font=self.f_small, cursor="hand2",
                               padx=self.sp(5))
            del_btn.pack(side="right", anchor="n", padx=(self.sp(2), 0))
            del_btn.bind("<Button-1>", lambda e, k=key: self.delete_record(k))
            del_btn.bind("<Enter>", lambda e, b=del_btn: b.config(fg=COLOR_DANGER, bg=COLOR_DANGER_BG))
            del_btn.bind("<Leave>", lambda e, b=del_btn: b.config(fg=COLOR_SUB, bg=bg))
        self.rec_frame.update_idletasks()
        self._sync_rec_scrollregion()

    # ----- 考勤记录列表滚动 -----
    def _sync_rec_scrollregion(self) -> None:
        try:
            self.rec_canvas.configure(scrollregion=self.rec_canvas.bbox("all") or (0, 0, 0, 0))
        except tk.TclError:
            return
        self._draw_rec_vbar()

    def _on_rec_canvas_resize(self, event) -> None:
        self.rec_canvas.itemconfigure(self._rec_win, width=event.width)
        self._draw_rec_vbar()

    def _on_rec_yscroll(self, first, last) -> None:
        self._draw_rec_vbar()

    def _draw_rec_vbar(self) -> None:
        self._draw_scroll_thumb(self.rec_vbar, self.rec_canvas)

    def _rec_vbar_press(self, event) -> None:
        self._rec_vbar_drag = (event.y, self.rec_canvas.yview()[0])

    def _rec_vbar_move(self, event) -> None:
        if not self._rec_vbar_drag:
            return
        y0, first = self._rec_vbar_drag
        h = max(1, self.rec_vbar.winfo_height())
        target = max(0.0, min(1.0, first + (event.y - y0) / h))
        self.rec_canvas.yview_moveto(target)

    # ----- 报销 -----
    def _build_expenses(self) -> None:
        p = self.exp_panel
        bg = COLOR_BG

        # 月份导航
        nav = tk.Frame(p, bg=bg)
        nav.pack(fill="x", padx=self.sp(10), pady=(self.sp(8), self.sp(4)))

        prev_btn = self._make_button(nav, "◀", lambda: self._change_expense_month(-1), bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        prev_btn.pack(side="left")
        next_btn = self._make_button(nav, "▶", lambda: self._change_expense_month(1), bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        next_btn.pack(side="right")
        today_btn = self._make_button(nav, "今天", self._goto_expense_today, bg, COLOR_HOVER, COLOR_SUB, COLOR_FG)
        today_btn.pack(side="right", padx=(0, self.sp(4)))

        self.exp_month_label = tk.Label(nav, text="", bg=bg, fg=COLOR_FG, font=self.f_title)
        self.exp_month_label.pack(side="left", fill="x", expand=True, padx=self.sp(8))

        # 星期表头
        week_row = tk.Frame(p, bg=bg)
        week_row.pack(fill="x", padx=self.sp(10))
        for i, name in enumerate("一二三四五六日"):
            week_row.columnconfigure(i, weight=1, uniform="expwd")
            tk.Label(week_row, text=name, bg=bg, fg=COLOR_SUB, font=self.f_small).grid(
                row=0, column=i, sticky="nsew")

        # 日历网格
        self.exp_cal_frame = tk.Frame(p, bg=bg)
        self.exp_cal_frame.pack(fill="x", padx=self.sp(10), pady=(self.sp(2), self.sp(2)))
        for c in range(7):
            self.exp_cal_frame.columnconfigure(c, weight=1, uniform="expcal")

        # 添加行：选中日期 + 金额 + 备注 + 添加
        edit_row = tk.Frame(p, bg=bg)
        edit_row.pack(fill="x", padx=self.sp(10), pady=(self.sp(6), self.sp(4)))

        self.exp_date_label = tk.Label(edit_row, text="选择日期", bg=bg, fg=COLOR_ACCENT,
                                       font=self.f_small, width=8, anchor="w")
        self.exp_date_label.pack(side="left")

        tk.Label(edit_row, text="¥", bg=bg, fg=COLOR_SUB, font=self.f_small).pack(side="left", padx=(self.sp(2), self.sp(2)))

        self.exp_amount_entry = tk.Entry(
            edit_row, bg=COLOR_FIELD, fg=COLOR_FG, insertbackground=COLOR_FG, width=6,
            disabledbackground=COLOR_FIELD, disabledforeground=DIM_FG,
            relief="flat", bd=0, highlightthickness=1, highlightbackground=COLOR_FIELD,
            highlightcolor=COLOR_ACCENT, font=self.f_btn,
        )
        self.exp_amount_entry.pack(side="left", ipady=self.sp(4))
        self.exp_amount_entry.bind("<Return>", lambda e: self.add_expense())
        self.exp_amount_entry.bind("<KP_Enter>", lambda e: self.add_expense())

        add_btn = tk.Label(edit_row, text="添加", bg=COLOR_ACCENT, fg="#ffffff", font=self.f_btn,
                           padx=self.sp(8), pady=self.sp(4), cursor="hand2")
        add_btn.pack(side="right", padx=(self.sp(5), 0))
        add_btn.bind("<Button-1>", lambda e: self.add_expense())
        add_btn.bind("<Enter>", lambda e: add_btn.config(bg=COLOR_ACCENT_DARK))
        add_btn.bind("<Leave>", lambda e: add_btn.config(bg=COLOR_ACCENT))

        self.exp_note_entry = tk.Entry(
            edit_row, bg=COLOR_FIELD, fg=COLOR_FG, insertbackground=COLOR_FG,
            disabledbackground=COLOR_FIELD, disabledforeground=DIM_FG,
            relief="flat", bd=0, highlightthickness=1, highlightbackground=COLOR_FIELD,
            highlightcolor=COLOR_ACCENT, font=self.f_btn,
        )
        self.exp_note_entry.pack(side="left", fill="x", expand=True, ipady=self.sp(4), padx=(self.sp(5), 0))
        self.exp_note_entry.bind("<Return>", lambda e: self.add_expense())
        self.exp_note_entry.bind("<KP_Enter>", lambda e: self.add_expense())

        # 当月记录列表
        self.exp_title = tk.Label(p, text="", bg=bg, fg=COLOR_SUB, font=self.f_small, anchor="w")
        self.exp_title.pack(fill="x", padx=self.sp(12), pady=(self.sp(2), self.sp(2)))

        exp_wrap = tk.Frame(p, bg=bg)
        exp_wrap.pack(fill="both", expand=True, padx=(self.sp(10), self.sp(2)), pady=(0, self.sp(6)))

        self.exp_vbar = tk.Canvas(exp_wrap, width=self.sp(8), bg=bg, highlightthickness=0, bd=0, cursor="hand2")
        self.exp_vbar.pack(side="right", fill="y")

        self.exp_canvas = tk.Canvas(exp_wrap, bg=bg, highlightthickness=0, bd=0, yscrollcommand=self._on_exp_yscroll)
        self.exp_canvas.pack(side="left", fill="both", expand=True)

        self.exp_frame = tk.Frame(self.exp_canvas, bg=bg)
        self._exp_win = self.exp_canvas.create_window((0, 0), window=self.exp_frame, anchor="nw")
        self.exp_frame.bind("<Configure>", lambda e: self._sync_exp_scrollregion())
        self.exp_canvas.bind("<Configure>", self._on_exp_canvas_resize)
        self.exp_vbar.bind("<Configure>", lambda e: self._draw_exp_vbar())
        self.exp_vbar.bind("<ButtonPress-1>", self._exp_vbar_press)
        self.exp_vbar.bind("<B1-Motion>", self._exp_vbar_move)
        self.exp_vbar.bind("<ButtonRelease-1>", lambda e: setattr(self, "_exp_vbar_drag", None))

        self._sync_expense_editor()
        self._render_expenses()

    def _render_expense_calendar(self) -> None:
        for child in self.exp_cal_frame.winfo_children():
            child.destroy()
        year, month = self.exp_view_year, self.exp_view_month
        self.exp_month_label.config(text=f"{year} 年 {month} 月")
        first = date(year, month, 1)
        offset = first.weekday()  # 0 = 周一
        days = calendar.monthrange(year, month)[1]
        rows = (offset + days + 6) // 7
        for r in range(rows):
            for c in range(7):
                idx = r * 7 + c
                day = first + timedelta(days=idx - offset)  # 含相邻月补位日期
                cv = tk.Canvas(self.exp_cal_frame, height=self.sp(26), bg=COLOR_BG,
                               highlightthickness=0, bd=0, cursor="hand2")
                cv.day = day
                cv.grid(row=r, column=c, sticky="nsew", padx=self.sp(1), pady=self.sp(1))
                cv.bind("<Configure>", lambda e, w=cv: self._draw_expense_day_cell(w))
                cv.bind("<Button-1>", lambda e, d=day: self.select_expense_day(d))
        self.exp_cal_frame.update_idletasks()
        for cv in self.exp_cal_frame.winfo_children():
            self._draw_expense_day_cell(cv)
        self._sync_expense_editor()
        self._render_expenses()

    def _draw_expense_day_cell(self, cv) -> None:
        day = getattr(cv, "day", None)
        if day is None:
            return
        try:
            w, h = cv.winfo_width(), cv.winfo_height()
            cv.delete("all")
        except tk.TclError:
            return
        if w <= 2 or h <= 2:
            return
        key = day.isoformat()
        has_record = any(item["date"] == key for item in self.data["expenses"])
        today = date.today()
        in_month = day.year == self.exp_view_year and day.month == self.exp_view_month
        selected = self.exp_selected_date == day
        pad = self.sp(1)
        r = self.sp(6)
        x1, y1, x2, y2 = pad, pad, w - pad, h - pad

        if has_record:
            self._round_rect(cv, x1, y1, x2, y2, r, fill=COLOR_ACCENT, outline="")
            fg = "#ffffff"
        else:
            if selected or (day == today and in_month):
                self._round_rect(cv, x1, y1, x2, y2, r, fill=COLOR_FIELD, outline="")
            if not in_month:
                fg = DIM_FG
            elif day == today:
                fg = COLOR_ACCENT
            else:
                fg = COLOR_FG
        if selected:
            self._round_rect(cv, x1, y1, x2, y2, r, fill="",
                             outline=("#ffffff" if has_record else COLOR_ACCENT), width=max(1, self.sp(1)))
        cv.create_text(w / 2, h / 2, text=str(day.day), fill=fg, font=self.f_small)

    def _redraw_expense_day_cells(self) -> None:
        try:
            children = self.exp_cal_frame.winfo_children()
        except tk.TclError:
            return
        for cv in children:
            self._draw_expense_day_cell(cv)

    def select_expense_day(self, day: date) -> None:
        if day.year != self.exp_view_year or day.month != self.exp_view_month:
            self.exp_view_year, self.exp_view_month = day.year, day.month
            self.exp_selected_date = day
            self._render_expense_calendar()
            self._focus_expense_amount()
            return
        self.exp_selected_date = day
        self._redraw_expense_day_cells()
        self._sync_expense_editor()
        self._focus_expense_amount()

    def _change_expense_month(self, delta: int) -> None:
        year, month = self.exp_view_year, self.exp_view_month + delta
        if month < 1:
            year, month = year - 1, 12
        elif month > 12:
            year, month = year + 1, 1
        if year < 1 or year > 9999:
            return
        self.exp_view_year, self.exp_view_month = year, month
        self.exp_selected_date = None
        self._render_expense_calendar()

    def _goto_expense_today(self) -> None:
        today = date.today()
        self.exp_view_year, self.exp_view_month = today.year, today.month
        self.exp_selected_date = today
        self._render_expense_calendar()
        self._focus_expense_amount()

    def _focus_expense_amount(self) -> None:
        try:
            if self.exp_amount_entry.cget("state") == "normal":
                self.exp_amount_entry.focus_set()
        except tk.TclError:
            pass

    def _sync_expense_editor(self) -> None:
        """未选日期时禁用输入框并显示提示；选中日期后清空等待输入。"""
        amount, note = self.exp_amount_entry, self.exp_note_entry
        for entry in (amount, note):
            entry.config(state="normal")
            entry.delete(0, "end")
        self._reset_amount_border()
        if self.exp_selected_date is None:
            self.exp_date_label.config(text="选择日期")
            amount.insert(0, "金额")
            note.insert(0, "点击日期后添加")
            for entry in (amount, note):
                entry.config(state="disabled")
            return
        d = self.exp_selected_date
        self.exp_date_label.config(text=f"{d.month} 月 {d.day} 日")

    def _reset_amount_border(self) -> None:
        try:
            self.exp_amount_entry.config(highlightbackground=COLOR_FIELD, highlightcolor=COLOR_ACCENT)
        except tk.TclError:
            pass

    def _expense_flash_done(self) -> None:
        self._exp_flash_after = None
        self._reset_amount_border()

    def _flash_amount_input(self) -> None:
        """金额无效时：输入框边框变红 0.6 秒并聚焦。"""
        entry = self.exp_amount_entry
        entry.config(highlightbackground=COLOR_DANGER, highlightcolor=COLOR_DANGER)
        entry.focus_set()
        if self._exp_flash_after:
            try:
                self.root.after_cancel(self._exp_flash_after)
            except (tk.TclError, ValueError):
                pass
        self._exp_flash_after = self.root.after(600, self._expense_flash_done)

    def add_expense(self) -> None:
        """把「选中日期 + 金额 + 备注」记为一笔报销。"""
        if self.exp_selected_date is None:
            return
        amount = parse_amount(self.exp_amount_entry.get())
        if amount is None:
            self._flash_amount_input()
            return
        note = self.exp_note_entry.get().strip()[:NOTE_MAX_LEN]
        self.data["expenses"].append({"date": self.exp_selected_date.isoformat(), "amount": amount, "note": note})
        self._save()
        self._redraw_expense_day_cells()
        self._render_expenses()
        self._sync_expense_editor()
        self._focus_expense_amount()

    def delete_expense(self, idx: int) -> None:
        expenses = self.data["expenses"]
        if 0 <= idx < len(expenses):
            del expenses[idx]
            self._save()
            self._redraw_expense_day_cells()
            self._render_expenses()

    def _render_expenses(self) -> None:
        """下方列表：当前查看月份的全部报销记录（按日期排序）+ 合计。"""
        for child in self.exp_frame.winfo_children():
            child.destroy()
        bg = COLOR_BG
        prefix = f"{self.exp_view_year:04d}-{self.exp_view_month:02d}-"
        items = sorted(
            ((i, item) for i, item in enumerate(self.data["expenses"]) if item["date"].startswith(prefix)),
            key=lambda pair: (pair[1]["date"], pair[0]),
        )
        if items:
            total = round(sum(item["amount"] for _, item in items), 2)
            self.exp_title.config(text=f"{self.exp_view_month} 月报销（{len(items)} 笔 · 合计 ¥{total:.2f}）")
        else:
            self.exp_title.config(text=f"{self.exp_view_month} 月报销（0）")
            tk.Label(
                self.exp_frame,
                text="本月还没有报销记录\n点击上方日期，填写金额和备注后点「添加」",
                bg=bg, fg=COLOR_SUB, font=self.f_empty, justify="center",
            ).pack(pady=self.sp(16))
        wrap = self.width - self.sp(156)
        for idx, item in items:
            day = date.fromisoformat(item["date"])
            row = tk.Frame(self.exp_frame, bg=bg)
            row.pack(fill="x", pady=self.sp(2))

            date_lbl = tk.Label(row, text=f"{day.month:02d}-{day.day:02d}", bg=bg, fg=COLOR_ACCENT,
                                font=self.f_small, width=5, anchor="w", cursor="hand2")
            date_lbl.pack(side="left", anchor="n", padx=(self.sp(4), self.sp(4)), pady=(self.sp(4), 0))
            date_lbl.bind("<Button-1>", lambda e, d=day: self.select_expense_day(d))

            del_btn = tk.Label(row, text="×", bg=bg, fg=COLOR_SUB, font=self.f_small, cursor="hand2",
                               padx=self.sp(4))
            del_btn.pack(side="right", anchor="n", padx=(self.sp(2), 0))
            del_btn.bind("<Button-1>", lambda e, i=idx: self.delete_expense(i))
            del_btn.bind("<Enter>", lambda e, b=del_btn: b.config(fg=COLOR_DANGER, bg=COLOR_DANGER_BG))
            del_btn.bind("<Leave>", lambda e, b=del_btn: b.config(fg=COLOR_SUB, bg=bg))

            amount_lbl = tk.Label(row, text=f"¥{item['amount']:.2f}", bg=bg, fg=COLOR_FG,
                                  font=self.f_btn, anchor="e", cursor="hand2")
            amount_lbl.pack(side="right", anchor="n", padx=(self.sp(4), self.sp(2)), pady=(self.sp(2), 0))
            amount_lbl.bind("<Button-1>", lambda e, d=day: self.select_expense_day(d))

            note_text = item["note"] if item["note"] else "（无备注）"
            note_lbl = tk.Label(
                row, text=note_text, bg=bg, fg=(COLOR_FG if item["note"] else DIM_FG),
                font=self.f_btn, justify="left", anchor="w", wraplength=wrap, cursor="hand2",
            )
            note_lbl.pack(side="left", fill="x", expand=True, pady=self.sp(1))
            note_lbl.bind("<Button-1>", lambda e, d=day: self.select_expense_day(d))
        self.exp_frame.update_idletasks()
        self._sync_exp_scrollregion()

    # ----- 报销记录列表滚动 -----
    def _sync_exp_scrollregion(self) -> None:
        try:
            self.exp_canvas.configure(scrollregion=self.exp_canvas.bbox("all") or (0, 0, 0, 0))
        except tk.TclError:
            return
        self._draw_exp_vbar()

    def _on_exp_canvas_resize(self, event) -> None:
        self.exp_canvas.itemconfigure(self._exp_win, width=event.width)
        self._draw_exp_vbar()

    def _on_exp_yscroll(self, first, last) -> None:
        self._draw_exp_vbar()

    def _draw_exp_vbar(self) -> None:
        self._draw_scroll_thumb(self.exp_vbar, self.exp_canvas)

    def _exp_vbar_press(self, event) -> None:
        self._exp_vbar_drag = (event.y, self.exp_canvas.yview()[0])

    def _exp_vbar_move(self, event) -> None:
        if not self._exp_vbar_drag:
            return
        y0, first = self._exp_vbar_drag
        h = max(1, self.exp_vbar.winfo_height())
        target = max(0.0, min(1.0, first + (event.y - y0) / h))
        self.exp_canvas.yview_moveto(target)

    # ----- 待办操作 -----
    def add_todo(self) -> None:
        text = self.entry.get().strip()
        if not text:
            return
        self.data["todos"].append({"text": text, "done": False})
        self.entry.delete(0, "end")
        self._render_todos()
        self._save()
        self.canvas.yview_moveto(1.0)

    def toggle_todo(self, idx: int) -> None:
        todos = self.data["todos"]
        if 0 <= idx < len(todos):
            todos[idx]["done"] = not todos[idx]["done"]
            self._render_todos()
            self._save()

    def delete_todo(self, idx: int) -> None:
        todos = self.data["todos"]
        if 0 <= idx < len(todos):
            del todos[idx]
            self._render_todos()
            self._save()

    def _render_todos(self) -> None:
        for child in self.list_frame.winfo_children():
            child.destroy()
        bg = COLOR_BG
        todos = self.data["todos"]
        if not todos:
            tk.Label(
                self.list_frame, text="还没有待办\n在上方输入内容，按回车或点“添加”",
                bg=bg, fg=COLOR_SUB, font=self.f_empty, justify="center",
            ).pack(pady=self.sp(46))
        wrap = self.width - self.sp(114)
        size = self.sp(18)
        for idx, item in enumerate(todos):
            done = item["done"]
            row = tk.Frame(self.list_frame, bg=bg)
            row.pack(fill="x", pady=self.sp(2))

            cb = tk.Canvas(row, width=size, height=size, bg=bg, highlightthickness=0, cursor="hand2")
            cb.pack(side="left", anchor="n", padx=(self.sp(4), self.sp(8)), pady=(self.sp(3), 0))
            if done:
                cb.create_rectangle(1, 1, size - 1, size - 1, outline=COLOR_ACCENT, fill=COLOR_ACCENT)
                cb.create_text(size / 2, size / 2, text="✓", fill="#ffffff", font=self.f_check)
            else:
                cb.create_rectangle(1, 1, size - 1, size - 1, outline=COLOR_BORDER, width=1)
            cb.bind("<Button-1>", lambda e, i=idx: self.toggle_todo(i))

            txt = tk.Label(
                row, text=item["text"], bg=bg, fg=(COLOR_SUB if done else COLOR_FG),
                font=(self.f_done if done else self.f_item), justify="left", anchor="w",
                wraplength=wrap, cursor="hand2",
            )
            txt.pack(side="left", fill="x", expand=True)
            txt.bind("<Button-1>", lambda e, i=idx: self.toggle_todo(i))

            del_btn = tk.Label(row, text="×", bg=bg, fg=COLOR_SUB, font=self.f_small, cursor="hand2",
                               padx=self.sp(5))
            del_btn.pack(side="right", anchor="n", padx=(self.sp(2), 0))
            del_btn.bind("<Button-1>", lambda e, i=idx: self.delete_todo(i))
            del_btn.bind("<Enter>", lambda e, b=del_btn: b.config(fg=COLOR_DANGER, bg=COLOR_DANGER_BG))
            del_btn.bind("<Leave>", lambda e, b=del_btn: b.config(fg=COLOR_SUB, bg=bg))
        self.list_frame.update_idletasks()
        self._sync_scrollregion()

    # ----- 关闭 -----
    def close(self) -> None:
        try:
            self.data["collapsed"] = self.collapsed
            x, y = self._visible_xy()
            self.data["x"], self.data["y"] = x, y
            self.root.after_cancel(self._focus_after)
            if self._exp_flash_after:
                self.root.after_cancel(self._exp_flash_after)
            if self._tray_after:
                self.root.after_cancel(self._tray_after)
            if self._edge_after:
                self.root.after_cancel(self._edge_after)
        except (tk.TclError, ValueError):
            pass
        if self._tray is not None:
            try:
                self._tray.stop()
            except Exception:
                pass
            self._tray = None
        self._save()
        self.root.destroy()


def main() -> None:
    enable_dpi_awareness()
    root = tk.Tk()
    TodoApp(root)
    root.mainloop()


if __name__ == "__main__":
    main()
