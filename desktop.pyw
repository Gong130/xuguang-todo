"""Windows desktop/tray launcher for 序光待办 (standard library only)."""

from __future__ import annotations

import ctypes
from ctypes import wintypes
import os
from pathlib import Path
import shutil
import sys
import threading
import time
import urllib.request
import webbrowser
import winreg


APP_NAME = "序光待办"
APP_URL = "http://127.0.0.1:8765"
RUN_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"
BASE_DIR = Path(getattr(sys, "_MEIPASS", Path(__file__).resolve().parent))
APP_DIR = Path(sys.executable).resolve().parent if getattr(sys, "frozen", False) else BASE_DIR
DATA_DIR = Path(os.getenv("LOCALAPPDATA", Path.home())) / "XuguangTodo"
if not getattr(sys, "frozen", False):
    DATA_DB = BASE_DIR / "todo.db"
elif (APP_DIR.parent / "backend.py").is_file():
    DATA_DB = APP_DIR.parent / "todo.db"
else:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    DATA_DB = DATA_DIR / "todo.db"


def migrate_database() -> None:
    if DATA_DB.exists():
        return
    candidates = [APP_DIR / "todo.db", APP_DIR.parent / "todo.db", BASE_DIR / "todo.db"]
    for source in candidates:
        if source.is_file() and source.resolve() != DATA_DB.resolve():
            shutil.copy2(source, DATA_DB)
            return


migrate_database()
os.environ["TODO_DB_PATH"] = str(DATA_DB)
os.environ["TODO_WEB_DIR"] = str(BASE_DIR)

import backend  # noqa: E402  (environment must be configured first)


def server_is_ready() -> bool:
    try:
        with urllib.request.urlopen(APP_URL + "/api/health", timeout=1.5) as response:
            return response.status == 200
    except Exception:
        return False


server = None
owns_server = False


def start_server() -> None:
    global server, owns_server
    if server_is_ready():
        return
    backend.init_db()
    try:
        server = backend.ThreadingHTTPServer(("127.0.0.1", 8765), backend.Handler)
    except OSError as exc:
        ctypes.windll.user32.MessageBoxW(None, f"无法启动本地服务：{exc}", APP_NAME, 0x10)
        raise SystemExit(1) from exc
    owns_server = True
    threading.Thread(target=server.serve_forever, name="TodoServer", daemon=True).start()
    for _ in range(30):
        if server_is_ready():
            return
        time.sleep(0.1)


def open_app() -> None:
    webbrowser.open(APP_URL)


def startup_command() -> str:
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    return f'"{pythonw}" "{Path(__file__).resolve()}"'


def startup_enabled() -> bool:
    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
            value, _ = winreg.QueryValueEx(key, APP_NAME)
        return value == startup_command()
    except OSError:
        return False


def toggle_startup() -> bool:
    enabled = startup_enabled()
    with winreg.CreateKey(winreg.HKEY_CURRENT_USER, RUN_KEY) as key:
        if enabled:
            try:
                winreg.DeleteValue(key, APP_NAME)
            except OSError:
                pass
        else:
            winreg.SetValueEx(key, APP_NAME, 0, winreg.REG_SZ, startup_command())
    return not enabled


# Minimal Win32 notification-area implementation, avoiding third-party tray packages.
WM_DESTROY = 0x0002
WM_COMMAND = 0x0111
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_CONTEXTMENU = 0x007B
WM_TRAY = 0x0400 + 20
NIM_ADD, NIM_DELETE = 0, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 1, 2, 4
MF_STRING, MF_SEPARATOR, MF_CHECKED = 0, 0x0800, 0x0008
TPM_RETURNCMD, TPM_NONOTIFY = 0x0100, 0x0080
IDI_APPLICATION = 32512
CMD_OPEN, CMD_STARTUP, CMD_EXIT = 1001, 1002, 1003

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class WNDCLASSW(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT), ("lpfnWndProc", WNDPROC),
        ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE), ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE), ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR), ("lpszClassName", wintypes.LPCWSTR),
    ]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD), ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT), ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT), ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128), ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD), ("szInfo", wintypes.WCHAR * 256),
        ("uTimeoutOrVersion", wintypes.UINT), ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD), ("guidItem", ctypes.c_byte * 16),
        ("hBalloonIcon", wintypes.HICON),
    ]


user32 = ctypes.windll.user32
shell32 = ctypes.windll.shell32
kernel32 = ctypes.windll.kernel32
user32.DefWindowProcW.restype = LRESULT
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.RegisterClassW.argtypes = [ctypes.POINTER(WNDCLASSW)]
user32.CreateWindowExW.restype = wintypes.HWND
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT, ctypes.c_size_t, wintypes.LPCWSTR]
user32.TrackPopupMenu.restype = wintypes.UINT
user32.FindWindowW.restype = wintypes.HWND
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
user32.LoadIconW.restype = wintypes.HICON
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE
kernel32.CreateMutexW.restype = wintypes.HANDLE
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD, ctypes.POINTER(NOTIFYICONDATAW)]
tray_data = NOTIFYICONDATAW()


def show_menu(hwnd: int) -> None:
    menu = user32.CreatePopupMenu()
    user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, "打开序光待办")
    startup_flags = MF_STRING | (MF_CHECKED if startup_enabled() else 0)
    user32.AppendMenuW(menu, startup_flags, CMD_STARTUP, "开机自动启动")
    user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
    user32.AppendMenuW(menu, MF_STRING, CMD_EXIT, "退出")
    point = wintypes.POINT()
    user32.GetCursorPos(ctypes.byref(point))
    user32.SetForegroundWindow(hwnd)
    command = user32.TrackPopupMenu(menu, TPM_RETURNCMD | TPM_NONOTIFY, point.x, point.y, 0, hwnd, None)
    user32.DestroyMenu(menu)
    if command == CMD_OPEN:
        open_app()
    elif command == CMD_STARTUP:
        toggle_startup()
    elif command == CMD_EXIT:
        user32.DestroyWindow(hwnd)


@WNDPROC
def window_proc(hwnd, message, wparam, lparam):
    if message == WM_TRAY:
        if lparam == WM_LBUTTONDBLCLK:
            open_app()
        elif lparam in (WM_RBUTTONUP, WM_CONTEXTMENU):
            show_menu(hwnd)
        return 0
    if message == WM_COMMAND:
        return 0
    if message == WM_DESTROY:
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(tray_data))
        if owns_server and server:
            threading.Thread(target=server.shutdown, daemon=True).start()
        user32.PostQuitMessage(0)
        return 0
    return user32.DefWindowProcW(hwnd, message, wparam, lparam)


def run_tray() -> None:
    instance = kernel32.GetModuleHandleW(None)
    class_name = "XuguangTodoTrayWindow"
    window_class = WNDCLASSW()
    window_class.lpfnWndProc = window_proc
    window_class.hInstance = instance
    window_class.lpszClassName = class_name
    window_class.hIcon = user32.LoadIconW(None, IDI_APPLICATION)
    user32.RegisterClassW(ctypes.byref(window_class))
    hwnd = user32.CreateWindowExW(0, class_name, APP_NAME, 0, 0, 0, 0, 0, None, None, instance, None)
    tray_data.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
    tray_data.hWnd = hwnd
    tray_data.uID = 1
    tray_data.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
    tray_data.uCallbackMessage = WM_TRAY
    tray_data.hIcon = user32.LoadIconW(None, IDI_APPLICATION)
    tray_data.szTip = APP_NAME
    if not shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(tray_data)):
        ctypes.windll.user32.MessageBoxW(None, "无法创建系统托盘图标。", APP_NAME, 0x10)
    message = wintypes.MSG()
    while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        user32.TranslateMessage(ctypes.byref(message))
        user32.DispatchMessageW(ctypes.byref(message))


def main() -> None:
    mutex = kernel32.CreateMutexW(None, False, "Local\\XuguangTodoSingleInstance")
    if kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
        open_app()
        return
    start_server()
    open_app()
    run_tray()
    kernel32.CloseHandle(mutex)


if __name__ == "__main__":
    main()
