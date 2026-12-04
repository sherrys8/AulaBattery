# -*- coding: utf-8 -*-
"""用 Windows RawInput 判断"用户是不是正在用这个设备"。

为什么非要用它：
  · 厂商接口（usage page 0xFF02）待机时**根本不推帧** —— 实测敲一天字，
    这个接口上一条 ``0x41`` 都没有，所以"收到帧才查询"永远不触发。
  · 标准集合（usage page 0x01）确实承载按键，但 hidapi 在 Windows 上读不了
    键盘/鼠标集合，``read()`` 立刻抛 ``read error``，会空转。
  · RawInput 是系统级通道：能拿到"这次输入来自哪个物理设备"，
    而且**只需要读**，一个字节都不写设备 —— 不会重置空闲计时器，不影响熄灯。

实现要点：
  · 独立线程 + 隐藏窗口 + 自己的消息循环，不去动 tkinter 的窗口过程
  · ``RIDEV_INPUTSINK``：窗口不在前台也能收到输入
  · 设备路径形如 ``\\\\?\\HID#VID_3554&PID_FA09&MI_00#...``，从中取 PID 归属
"""

from __future__ import annotations

import ctypes
import re
import threading
import time
from ctypes import wintypes

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

WM_INPUT = 0x00FF
WM_DESTROY = 0x0002
WM_CLOSE = 0x0010
RID_INPUT = 0x10000003
RIDI_DEVICENAME = 0x20000007
RIDEV_INPUTSINK = 0x00000100
RIM_TYPEKEYBOARD = 1
RIM_TYPEMOUSE = 0

LRESULT = ctypes.c_ssize_t
WNDPROC = ctypes.WINFUNCTYPE(LRESULT, wintypes.HWND, wintypes.UINT,
                             wintypes.WPARAM, wintypes.LPARAM)

_PID_RE = re.compile(r"PID_([0-9A-Fa-f]{4})")


class WNDCLASSEXW(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.UINT), ("style", wintypes.UINT),
        ("lpfnWndProc", WNDPROC), ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int), ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HANDLE), ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HANDLE), ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR), ("hIconSm", wintypes.HANDLE),
    ]


class MSG(ctypes.Structure):
    _fields_ = [
        ("hwnd", wintypes.HWND), ("message", wintypes.UINT),
        ("wParam", wintypes.WPARAM), ("lParam", wintypes.LPARAM),
        ("time", wintypes.DWORD), ("pt", wintypes.POINT),
    ]


class RAWINPUTDEVICE(ctypes.Structure):
    _fields_ = [
        ("usUsagePage", wintypes.USHORT), ("usUsage", wintypes.USHORT),
        ("dwFlags", wintypes.DWORD), ("hwndTarget", wintypes.HWND),
    ]


class RAWINPUTHEADER(ctypes.Structure):
    _fields_ = [
        ("dwType", wintypes.DWORD), ("dwSize", wintypes.DWORD),
        ("hDevice", wintypes.HANDLE), ("wParam", wintypes.WPARAM),
    ]


# 64 位下句柄是 8 字节：不声明 argtypes 会被截成 32 位，直接崩
kernel32.GetModuleHandleW.argtypes = [wintypes.LPCWSTR]
kernel32.GetModuleHandleW.restype = wintypes.HINSTANCE

user32.RegisterClassExW.argtypes = [ctypes.c_void_p]
user32.RegisterClassExW.restype = wintypes.WORD
user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, ctypes.c_void_p]
user32.CreateWindowExW.restype = wintypes.HWND
user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT,
                                  wintypes.WPARAM, wintypes.LPARAM]
user32.DefWindowProcW.restype = LRESULT
user32.RegisterRawInputDevices.argtypes = [ctypes.c_void_p, wintypes.UINT, wintypes.UINT]
user32.RegisterRawInputDevices.restype = wintypes.BOOL
user32.GetRawInputData.argtypes = [wintypes.HANDLE, wintypes.UINT, ctypes.c_void_p,
                                   ctypes.POINTER(wintypes.UINT), wintypes.UINT]
user32.GetRawInputData.restype = wintypes.UINT
user32.GetRawInputDeviceInfoW.argtypes = [wintypes.HANDLE, wintypes.UINT,
                                          ctypes.c_void_p, ctypes.POINTER(wintypes.UINT)]
user32.GetRawInputDeviceInfoW.restype = wintypes.UINT
user32.GetMessageW.argtypes = [ctypes.POINTER(MSG), wintypes.HWND,
                               wintypes.UINT, wintypes.UINT]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(MSG)]
user32.PostMessageW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM,
                                wintypes.LPARAM]
user32.PostQuitMessage.argtypes = [ctypes.c_int]


class RawInputMonitor(threading.Thread):
    """记录"每个 PID 最后一次收到真实输入"的时刻。"""

    def __init__(self, on_event=None):
        super().__init__(daemon=True)
        self.on_event = on_event          # 回调 (pid, kind)，kind: "kb"/"mouse"
        self._last: dict = {}             # pid -> monotonic
        self._count: dict = {}
        self._path_of: dict = {}          # hDevice -> pid
        self.ready = threading.Event()
        self.failed: str | None = None
        self._proc = WNDPROC(self._wndproc)   # 必须留引用，否则被回收
        self._hwnd = None

    # -- 查询 ---------------------------------------------------------------
    def last_seen(self, pid: int) -> float:
        return self._last.get(pid, -1e9)

    def count(self, pid: int) -> int:
        return self._count.get(pid, 0)

    # -- 线程 ---------------------------------------------------------------
    def run(self) -> None:
        try:
            hinst = kernel32.GetModuleHandleW(None)
            cls = "AulaRawInputWnd"
            wc = WNDCLASSEXW()
            wc.cbSize = ctypes.sizeof(WNDCLASSEXW)
            wc.lpfnWndProc = self._proc
            wc.hInstance = hinst
            wc.lpszClassName = cls
            user32.RegisterClassExW(ctypes.byref(wc))   # 已注册时返回 0，忽略

            self._hwnd = user32.CreateWindowExW(
                0, cls, "aula-rawinput", 0, 0, 0, 0, 0,
                None, None, hinst, None)
            if not self._hwnd:
                self.failed = f"CreateWindowEx failed: {ctypes.get_last_error()}"
                self.ready.set()
                return

            rids = (RAWINPUTDEVICE * 2)(
                RAWINPUTDEVICE(0x01, 0x06, RIDEV_INPUTSINK, self._hwnd),  # 键盘
                RAWINPUTDEVICE(0x01, 0x02, RIDEV_INPUTSINK, self._hwnd),  # 鼠标
            )
            if not user32.RegisterRawInputDevices(
                    rids, 2, ctypes.sizeof(RAWINPUTDEVICE)):
                self.failed = "RegisterRawInputDevices failed: %d" % ctypes.get_last_error()
                self.ready.set()
                return

            self.ready.set()
            msg = MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as e:      # 线程里绝不能把异常抛出去
            self.failed = repr(e)
            self.ready.set()

    def _wndproc(self, hwnd, msg, wparam, lparam):
        if msg == WM_INPUT:
            try:
                self._handle_input(lparam)
            except Exception:
                pass
            return 0
        if msg == WM_DESTROY:
            user32.PostQuitMessage(0)
            return 0
        return user32.DefWindowProcW(hwnd, msg, wparam, lparam)

    def _handle_input(self, hraw) -> None:
        size = wintypes.UINT(0)
        hdr_size = ctypes.sizeof(RAWINPUTHEADER)
        if user32.GetRawInputData(hraw, RID_INPUT, None,
                                  ctypes.byref(size), hdr_size) != 0:
            return
        if not size.value:
            return
        buf = ctypes.create_string_buffer(size.value)
        got = user32.GetRawInputData(hraw, RID_INPUT, buf,
                                     ctypes.byref(size), hdr_size)
        if got != size.value:
            return
        header = ctypes.cast(buf, ctypes.POINTER(RAWINPUTHEADER)).contents
        dev = header.hDevice
        pid = self._path_of.get(dev)
        if pid is None:
            pid = self._resolve_pid(dev)
            if pid is None:
                return
            self._path_of[dev] = pid

        now = time.monotonic()
        self._last[pid] = now
        self._count[pid] = self._count.get(pid, 0) + 1
        if self.on_event:
            try:
                kind = "kb" if header.dwType == RIM_TYPEKEYBOARD else "mouse"
                self.on_event(pid, kind)
            except Exception:
                pass

    def _resolve_pid(self, dev):
        need = wintypes.UINT(0)
        user32.GetRawInputDeviceInfoW(dev, RIDI_DEVICENAME, None, ctypes.byref(need))
        if not need.value:
            return None
        buf = ctypes.create_unicode_buffer(need.value + 1)
        if user32.GetRawInputDeviceInfoW(dev, RIDI_DEVICENAME, buf,
                                         ctypes.byref(need)) <= 0:
            return None
        m = _PID_RE.search(buf.value)
        return int(m.group(1), 16) if m else None

    def stop(self) -> None:
        if self._hwnd:
            try:
                user32.PostMessageW(self._hwnd, WM_CLOSE, 0, 0)
            except Exception:
                pass


# --------------------------------------------------------------------------- #
# 自检：跑 25 秒，打印每个设备收到了多少次输入
# --------------------------------------------------------------------------- #
def _main() -> int:
    mon = RawInputMonitor(on_event=lambda pid, kind: print(
        f"{time.strftime('%H:%M:%S')} pid=0x{pid:04X} {kind}  "
        f"累计 {mon.count(pid)}", flush=True))
    mon.start()
    mon.ready.wait(3)
    if mon.failed:
        print("启动失败:", mon.failed)
        return 1
    print("监听中，25 秒内随便按键/动鼠标……\n")
    try:
        for _ in range(25):
            time.sleep(1)
            print(f"  t+{_ + 1}s  键盘 {mon.count(0xFA09)} 次, "
                  f"鼠标 {mon.count(0xFB35)} 次", flush=True)
    finally:
        mon.stop()
    print("\n最终：键盘", mon.count(0xFA09), "鼠标", mon.count(0xFB35))
    return 0


if __name__ == "__main__":
    raise SystemExit(_main())
