# -*- coding: utf-8 -*-
"""Windows 通知区域（右下角托盘）图标。

不引入 pystray：托盘这块直接调 `Shell_NotifyIconW`，打包体积一点不涨
（Pillow 只给任务栏电量用，和这里无关）。

    tray = TrayIcon(icon_path, "狼蛛设备电量",
                    on_left_click=show, on_open=show,
                    on_toggle_meter=set_meter,
                    on_toggle_autostart=set_autostart, on_quit=quit)
    tray.start()      # 后台线程跑消息循环，不阻塞 tkinter
    tray.stop()       # 退出时调用，把图标摘掉

回调都发生在托盘线程里，**不要直接碰 tkinter**，扔进队列让主线程处理。

单独测试图标本身（不开主程序）：

    python src/tray.py
"""

from __future__ import annotations

import ctypes
import os
import sys
import threading
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
shell32 = ctypes.WinDLL("shell32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
WM_NULL = 0x0000
WM_LBUTTONUP = 0x0202
WM_LBUTTONDBLCLK = 0x0203
WM_RBUTTONUP = 0x0205
WM_APP = 0x8000
WM_TRAY_CALLBACK = WM_APP + 1      # 托盘图标把鼠标事件发到这里
WM_SHOW_WINDOW = WM_APP + 2        # 第二个实例想唤起已有窗口

NIM_ADD, NIM_MODIFY, NIM_DELETE = 0, 1, 2
NIF_MESSAGE, NIF_ICON, NIF_TIP = 0x0001, 0x0002, 0x0004
IMAGE_ICON = 1
LR_LOADFROMFILE, LR_DEFAULTSIZE = 0x0010, 0x0040
MF_STRING, MF_SEPARATOR, MF_CHECKED = 0x0000, 0x0800, 0x0008
TPM_RIGHTBUTTON, TPM_RETURNCMD, TPM_NONOTIFY = 0x0002, 0x0100, 0x0080

CMD_OPEN = 1001
CMD_QUIT = 1002
CMD_METER = 1003
CMD_AUTOSTART = 1004
CLASS_NAME = "AulaBatteryTrayWnd"
TITLE = "AulaBatteryTray"

LRESULT = ctypes.c_ssize_t


class GUID(ctypes.Structure):
    _fields_ = [("Data1", wintypes.DWORD),
                ("Data2", wintypes.WORD),
                ("Data3", wintypes.WORD),
                ("Data4", ctypes.c_ubyte * 8)]


class NOTIFYICONDATAW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("hWnd", wintypes.HWND),
        ("uID", wintypes.UINT),
        ("uFlags", wintypes.UINT),
        ("uCallbackMessage", wintypes.UINT),
        ("hIcon", wintypes.HICON),
        ("szTip", wintypes.WCHAR * 128),
        ("dwState", wintypes.DWORD),
        ("dwStateMask", wintypes.DWORD),
        ("szInfo", wintypes.WCHAR * 256),
        ("uVersion", wintypes.UINT),
        ("szInfoTitle", wintypes.WCHAR * 64),
        ("dwInfoFlags", wintypes.DWORD),
        ("guidItem", GUID),
        ("hBalloonIcon", wintypes.HICON),
    ]


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT),
        ("style", wintypes.UINT),
        ("lpfnWndProc", ctypes.c_void_p),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
        ("hIconSm", wintypes.HICON),
    ]


WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

# ---- 全部函数签名都要写清楚：64 位下句柄会被截断，之前踩过 ----------------
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterClassExW.argtypes = [ctypes.POINTER(WNDCLASSEXW)]
user32.RegisterClassExW.restype = wintypes.WORD
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DestroyWindow.argtypes = [wintypes.HWND]
user32.DestroyWindow.restype = wintypes.BOOL
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT,
                                wintypes.WPARAM, wintypes.LPARAM]
user32.PostMessageW.restype = wintypes.BOOL
user32.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
user32.FindWindowW.restype = wintypes.HWND
user32.LoadImageW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR,
                              wintypes.UINT, ctypes.c_int, ctypes.c_int,
                              wintypes.UINT]
user32.LoadImageW.restype = wintypes.HANDLE
user32.LoadIconW.argtypes = [wintypes.HINSTANCE, wintypes.LPCWSTR]
user32.LoadIconW.restype = wintypes.HICON
user32.CreatePopupMenu.argtypes = []
user32.CreatePopupMenu.restype = wintypes.HMENU
user32.AppendMenuW.argtypes = [wintypes.HMENU, wintypes.UINT,
                               wintypes.UINT, wintypes.LPCWSTR]
user32.AppendMenuW.restype = wintypes.BOOL
user32.SetMenuDefaultItem.argtypes = [wintypes.HMENU, wintypes.UINT,
                                      wintypes.UINT]
user32.SetMenuDefaultItem.restype = wintypes.BOOL
user32.DestroyMenu.argtypes = [wintypes.HMENU]
user32.DestroyMenu.restype = wintypes.BOOL
user32.TrackPopupMenu.argtypes = [wintypes.HMENU, wintypes.UINT,
                                  ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                  wintypes.HWND, ctypes.c_void_p]
user32.TrackPopupMenu.restype = ctypes.c_int
user32.GetMessageW.argtypes = [ctypes.POINTER(wintypes.MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wintypes.MSG)]
user32.DispatchMessageW.restype = LRESULT
user32.RegisterWindowMessageW.argtypes = [wintypes.LPCWSTR]
user32.RegisterWindowMessageW.restype = wintypes.UINT
user32.SetForegroundWindow.argtypes = [wintypes.HWND]
user32.SetForegroundWindow.restype = wintypes.BOOL
user32.GetCursorPos.argtypes = [ctypes.POINTER(wintypes.POINT)]
user32.GetCursorPos.restype = wintypes.BOOL
shell32.Shell_NotifyIconW.argtypes = [wintypes.DWORD,
                                      ctypes.POINTER(NOTIFYICONDATAW)]
shell32.Shell_NotifyIconW.restype = wintypes.BOOL
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HMODULE


class TrayIcon:
    """托盘图标：左键唤起窗口，右键给打开/任务栏电量/开机启动/退出四项。"""

    def __init__(self, icon_path: str | None, tooltip: str = "狼蛛设备电量",
                 on_left_click=None, on_open=None, on_quit=None,
                 on_toggle_meter=None, on_toggle_autostart=None,
                 menu_open: str = "打开设备电量",
                 menu_meter: str = "在任务栏显示电量",
                 menu_autostart: str = "开机启动",
                 menu_quit: str = "关闭设备电量") -> None:
        self.icon_path = icon_path
        self.tooltip = tooltip
        self.on_left_click = on_left_click
        self.on_open = on_open
        self.on_quit = on_quit
        self.on_toggle_meter = on_toggle_meter
        self.on_toggle_autostart = on_toggle_autostart
        self.menu_open = menu_open
        self.menu_meter = menu_meter
        self.menu_autostart = menu_autostart
        self.menu_quit = menu_quit
        self.meter_on = True            # 菜单里的勾，随时可从外部改
        self.autostart_on = False

        self.hwnd = None
        self.hicon = None
        self.failed: str | None = None
        self.ready = threading.Event()

        self._thread: threading.Thread | None = None
        self._proc_ref = WNDPROC(self._wndproc)
        self._taskbar_created = 0
        self._quit = False

    # -- 对外 ---------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="tray",
                                        daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._quit = True
        if self.hwnd:
            try:
                user32.PostMessageW(self.hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass

    def set_meter_on(self, on: bool) -> None:
        """同步菜单里的勾（外部改了状态时调一下，比如启动时读配置）。"""
        self.meter_on = bool(on)

    def set_autostart_on(self, on: bool) -> None:
        """同步开机启动菜单里的勾。"""
        self.autostart_on = bool(on)

    # -- 内部 ---------------------------------------------------------------
    def _run(self) -> None:
        try:
            hinst = kernel32.GetModuleHandleW(None)
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = ctypes.cast(self._proc_ref, ctypes.c_void_p)
            wc.hInstance = hinst
            wc.lpszClassName = CLASS_NAME
            user32.RegisterClassExW(ctypes.byref(wc))

            self.hwnd = user32.CreateWindowExW(
                0, CLASS_NAME, TITLE, 0, 0, 0, 0, 0,
                None, None, hinst, None)
            if not self.hwnd:
                self.failed = f"CreateWindowEx failed: {ctypes.get_last_error()}"
                self.ready.set()
                return

            self._taskbar_created = user32.RegisterWindowMessageW("TaskbarCreated")
            self.hicon = self._load_icon()
            if not self._add_icon():
                self.failed = f"Shell_NotifyIcon failed: {ctypes.get_last_error()}"
                self.ready.set()
                return
            self.ready.set()

            msg = wintypes.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:                    # noqa: BLE001
            self.failed = f"{type(exc).__name__}: {exc}"
            self.ready.set()
        finally:
            try:
                if self.hwnd:
                    self._del_icon()
            except Exception:
                pass

    def _load_icon(self):
        if self.icon_path and os.path.exists(self.icon_path):
            h = user32.LoadImageW(None, self.icon_path, IMAGE_ICON, 0, 0,
                                  LR_LOADFROMFILE | LR_DEFAULTSIZE)
            if h:
                return h
        return user32.LoadIconW(None, ctypes.cast(32512, wintypes.LPCWSTR))

    def _nid(self) -> NOTIFYICONDATAW:
        nid = NOTIFYICONDATAW()
        nid.cbSize = ctypes.sizeof(NOTIFYICONDATAW)
        nid.hWnd = self.hwnd
        nid.uID = 1
        nid.uFlags = NIF_MESSAGE | NIF_ICON | NIF_TIP
        nid.uCallbackMessage = WM_TRAY_CALLBACK
        nid.hIcon = self.hicon
        nid.szTip = self.tooltip[:127]
        return nid

    def _add_icon(self) -> bool:
        nid = self._nid()
        return bool(shell32.Shell_NotifyIconW(NIM_ADD, ctypes.byref(nid)))

    def _del_icon(self) -> None:
        nid = self._nid()
        nid.uFlags = 0
        shell32.Shell_NotifyIconW(NIM_DELETE, ctypes.byref(nid))

    def _build_menu(self):
        """搭一份右键菜单。勾选态每次现读，不缓存，免得和实际状态对不上。"""
        menu = user32.CreatePopupMenu()
        if not menu:
            return None
        # 打开项加粗，回车/双击默认走它
        user32.AppendMenuW(menu, MF_STRING, CMD_OPEN, self.menu_open)
        flags = MF_STRING | (MF_CHECKED if self.meter_on else 0)
        user32.AppendMenuW(menu, flags, CMD_METER, self.menu_meter)
        flags = MF_STRING | (MF_CHECKED if self.autostart_on else 0)
        user32.AppendMenuW(menu, flags, CMD_AUTOSTART, self.menu_autostart)
        user32.AppendMenuW(menu, MF_SEPARATOR, 0, None)
        user32.AppendMenuW(menu, MF_STRING, CMD_QUIT, self.menu_quit)
        user32.SetMenuDefaultItem(menu, CMD_OPEN, 0)
        return menu

    def _show_menu(self) -> None:
        menu = self._build_menu()
        if not menu:
            return

        pt = wintypes.POINT()
        user32.GetCursorPos(ctypes.byref(pt))
        # 不先抢前台，菜单点了外面不会消失（Win32 的老毛病）
        user32.SetForegroundWindow(self.hwnd)
        cmd = user32.TrackPopupMenu(
            menu, TPM_RIGHTBUTTON | TPM_RETURNCMD | TPM_NONOTIFY,
            pt.x, pt.y, 0, self.hwnd, None)
        user32.PostMessageW(self.hwnd, WM_NULL, 0, 0)
        user32.DestroyMenu(menu)

        if cmd == CMD_OPEN and self.on_open:
            self.on_open()
        elif cmd == CMD_METER:
            # 先翻本地状态再回调，菜单下次展开立刻就是新勾选态
            self.meter_on = not self.meter_on
            if self.on_toggle_meter:
                self.on_toggle_meter(self.meter_on)
        elif cmd == CMD_AUTOSTART:
            self.autostart_on = not self.autostart_on
            if self.on_toggle_autostart:
                self.on_toggle_autostart(self.autostart_on)
        elif cmd == CMD_QUIT and self.on_quit:
            self.on_quit()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        try:
            if msg == WM_TRAY_CALLBACK:
                event = lparam & 0xFFFF
                if event in (WM_LBUTTONUP, WM_LBUTTONDBLCLK):
                    if self.on_left_click:
                        self.on_left_click()
                    return 0
                if event == WM_RBUTTONUP:
                    self._show_menu()
                    return 0
            elif msg == self._taskbar_created and self._taskbar_created:
                # explorer 崩了重启，图标会消失，得自己加回去
                self._add_icon()
                return 0
            elif msg == WM_SHOW_WINDOW:
                if self.on_open:
                    self.on_open()
                return 0
            elif msg == WM_CLOSE:
                self._del_icon()
                user32.DestroyWindow(hwnd)
                return 0
            elif msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception:
            pass
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)


def wake_existing(retries: int = 12, delay: float = 0.2) -> bool:
    """把已经在跑的那个实例叫出来（第二个实例启动时用）。"""
    import time
    for _ in range(retries):
        hwnd = user32.FindWindowW(CLASS_NAME, None)
        if hwnd:
            user32.PostMessageW(hwnd, WM_SHOW_WINDOW, 0, 0)
            return True
        time.sleep(delay)
    return False


if __name__ == "__main__":
    base = os.path.join(os.path.dirname(os.path.dirname(
        os.path.abspath(__file__))), "assets", "icon.ico")

    def say(what: str):
        print(what, flush=True)

    t = TrayIcon(base, "狼蛛设备电量（测试）",
                 on_left_click=lambda: say("左键"),
                 on_open=lambda: say("打开"),
                 on_toggle_meter=lambda on: say(f"任务栏电量 {'开' if on else '关'}"),
                 on_toggle_autostart=lambda on: say(f"开机启动 {'开' if on else '关'}"),
                 on_quit=lambda: say("关闭"))
    t.start()
    t.ready.wait(3)
    if t.failed:
        print("失败:", t.failed, flush=True)
        sys.exit(1)
    print("托盘图标已出现，左键/右键试试；Ctrl+C 结束", flush=True)
    try:
        while True:
            threading.Event().wait(1)
    except KeyboardInterrupt:
        t.stop()
