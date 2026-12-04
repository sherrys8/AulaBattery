"""任务栏常驻电量条。

在通知区域（那个 ^ 箭头）左边贴两枚小胶囊，分别显示键盘 / 鼠标电量。
它不走系统托盘，所以不会被折叠进溢出区，也不受"显示所有图标"这类设置
影响。

为什么是分层窗口，而不是任务栏的子窗口：
    Win11 的任务栏整块是 XAML 合成的，还压着一层亚克力模糊。试过
    SetParent 挂成子窗口——位置和绘制都正常，但内容会被那层模糊"洗"
    成一片惨白，文字几乎看不见。所以改成独立的分层窗口：逐像素 alpha，
    背景半透明、文字实心，再靠 topmost 压在任务栏之上。

    GDI 不会给文字抗锯齿生成 alpha 通道，所以这里用 Pillow 渲染整块
    位图，再交给 UpdateLayeredWindow。
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os
import sys
import threading

from PIL import Image, ImageChops, ImageDraw, ImageFont

user32 = ctypes.WinDLL("user32", use_last_error=True)
gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

# -- 消息 ------------------------------------------------------------------- #
WM_PAINT = 0x000F
WM_TIMER = 0x0113
WM_DESTROY = 0x0002
WM_APP = 0x8000
WM_DATA = WM_APP + 1        # 电量变了，重画
WM_SHUTDOWN = WM_APP + 2    # 收摊

# -- 外观（都是逻辑像素，实际按 DPI 缩放） --------------------------------- #
HEIGHT = 24
GAP = 6                     # 两枚胶囊之间
MARGIN = 6                  # 一组右边缘离通知区左边的距离（没底块，可以贴紧些）
PAD = 7                     # 每组左右留白
ICON_GAP = 5                # 设备图标与数字之间
FLASH_GAP = 4               # 数字与闪电之间
ICON_H = 14                 # 设备图标高度
FLASH_H = 13                # 闪电高度

# 底色：默认全透明，直接把图标和数字画在任务栏上。
# 想回到"半透明胶囊"的样子，把 SHOW_PILL 改成 True 即可。
SHOW_PILL = False

# 苹方简中粗体（PingFang SC Semibold）。TTC 里 index 0 才是简体
# （1 = 繁体、2 = 香港），字体缺失时按顺序退回系统中文字体。
# 用户自行安装的字体放在 %LOCALAPPDATA%\Microsoft\Windows\Fonts，
# 用环境变量拼路径，避免写死某个用户的名字。
_USER_FONTS = os.path.join(
    os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local")),
    "Microsoft", "Windows", "Fonts",
)
FONT_CANDIDATES = (
    (os.path.join(_USER_FONTS, "PingFang-W6.ttc"), 0),
    (os.path.join(_USER_FONTS, "PingFang-W6.ttf"), 0),
    (r"C:\Windows\Fonts\msyhbd.ttc", 0),
    (r"C:\Windows\Fonts\msyh.ttc", 0),
)
FONT_PX = 12

ICON_KB = "keyboard.png"
ICON_MS = "mouse.png"
ICON_FLASH = "flash.png"
INIT_W = 140                # 建窗时的初始宽度，第一帧之后由内容决定

STATE_OK = "ok"
STATE_CHARGE = "charge"
STATE_FULL = "full"
STATE_STALE = "stale"       # 有读数但设备睡着了（超时没刷新）
STATE_OFF = "off"           # 根本没读数
STATE_WIRED = "wired"       # 仅有线连接：读不到电量，只报"有线"

LOW_BATTERY = 20            # ≤20% 显示为红色告警

# 数字配色。**不再跟随浅色/深色任务栏**：任务栏底下是壁纸的亚克力模糊，
# 颜色深浅不定，而"白色 = 常态、绿色 = 充电中"这套语义是用户定的，
# 换壁纸不该让颜色跟着变。深浅只影响图标是否反色（见 _icon）。
COLOR_FG = (255, 255, 255, 255)         # 常态：白
COLOR_CHARGE = (52, 211, 153, 255)      # 充电中：绿
COLOR_LOW = (255, 99, 99, 255)          # ≤20%：红
COLOR_MUTE = (255, 255, 255, 155)       # 没读数：半透明白

DARK = {"bg": (0, 0, 0, 84), "fg": COLOR_FG,
        "mute": COLOR_MUTE, "low": COLOR_LOW, "good": COLOR_CHARGE}
LIGHT = {"bg": (255, 255, 255, 140), "fg": COLOR_FG,
         "mute": COLOR_MUTE, "low": COLOR_LOW, "good": COLOR_CHARGE}


def _asset_dir() -> str:
    """兼容源码运行与 PyInstaller 单文件解包目录。"""
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, "assets")

# -- 窗口样式 --------------------------------------------------------------- #
WS_POPUP = 0x80000000
WS_EX_LAYERED = 0x00080000
WS_EX_TOOLWINDOW = 0x00000080
WS_EX_TOPMOST = 0x00000008
WS_EX_NOACTIVATE = 0x08000000
WS_EX_TRANSPARENT = 0x00000020   # 鼠标事件直接穿透给任务栏，不抢点击
ULW_ALPHA = 2
AC_SRC_OVER = 0
AC_SRC_ALPHA = 1
BI_RGB = 0
HWND_TOPMOST = -1
SWP_NOMOVE = 0x0002
SWP_NOSIZE = 0x0001
SWP_NOACTIVATE = 0x0010
TIMER_ID = 1
TIMER_MS = 700


class RECT(ctypes.Structure):
    _fields_ = [("left", ctypes.c_int), ("top", ctypes.c_int),
                ("right", ctypes.c_int), ("bottom", ctypes.c_int)]


class POINT(ctypes.Structure):
    _fields_ = [("x", ctypes.c_int), ("y", ctypes.c_int)]


class SIZE(ctypes.Structure):
    _fields_ = [("cx", ctypes.c_int), ("cy", ctypes.c_int)]


class BITMAPINFOHEADER(ctypes.Structure):
    _fields_ = [("biSize", ctypes.c_uint32), ("biWidth", ctypes.c_int32),
                ("biHeight", ctypes.c_int32), ("biPlanes", ctypes.c_uint16),
                ("biBitCount", ctypes.c_uint16),
                ("biCompression", ctypes.c_uint32),
                ("biSizeImage", ctypes.c_uint32),
                ("biXPelsPerMeter", ctypes.c_int32),
                ("biYPelsPerMeter", ctypes.c_int32),
                ("biClrUsed", ctypes.c_uint32),
                ("biClrImportant", ctypes.c_uint32)]


class BLENDFUNCTION(ctypes.Structure):
    _fields_ = [("BlendOp", ctypes.c_ubyte), ("BlendFlags", ctypes.c_ubyte),
                ("SourceConstantAlpha", ctypes.c_ubyte),
                ("AlphaFormat", ctypes.c_ubyte)]


class WNDCLASSW(ctypes.Structure):
    _fields_ = [("style", ctypes.c_uint), ("lpfnWndProc", ctypes.c_void_p),
                ("cbClsExtra", ctypes.c_int), ("cbWndExtra", ctypes.c_int),
                ("hInstance", ctypes.c_void_p), ("hIcon", ctypes.c_void_p),
                ("hCursor", ctypes.c_void_p), ("hbrBackground", ctypes.c_void_p),
                ("lpszMenuName", ctypes.c_wchar_p),
                ("lpszClassName", ctypes.c_wchar_p)]


WNDPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_void_p, ctypes.c_uint,
                             ctypes.c_size_t, ctypes.c_ssize_t)

# 64 位下不显式声明签名，lparam 会抛 OverflowError
user32.DefWindowProcW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                  ctypes.c_size_t, ctypes.c_ssize_t]
user32.DefWindowProcW.restype = ctypes.c_ssize_t
user32.FindWindowW.argtypes = [ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.FindWindowW.restype = ctypes.c_void_p
user32.FindWindowExW.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                 ctypes.c_wchar_p, ctypes.c_wchar_p]
user32.FindWindowExW.restype = ctypes.c_void_p
user32.CreateWindowExW.argtypes = [ctypes.c_uint, ctypes.c_wchar_p,
                                   ctypes.c_wchar_p, ctypes.c_uint,
                                   ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                   ctypes.c_int, ctypes.c_void_p,
                                   ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_void_p]
user32.CreateWindowExW.restype = ctypes.c_void_p
user32.GetWindowRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
user32.GetClientRect.argtypes = [ctypes.c_void_p, ctypes.POINTER(RECT)]
user32.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int,
                                ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                ctypes.c_uint]
user32.PostMessageW.argtypes = [ctypes.c_void_p, ctypes.c_uint,
                                ctypes.c_size_t, ctypes.c_ssize_t]
user32.SetTimer.argtypes = [ctypes.c_void_p, ctypes.c_size_t, ctypes.c_uint,
                            ctypes.c_void_p]
user32.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
user32.DestroyWindow.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.argtypes = [ctypes.c_void_p]
user32.RegisterClassW.restype = ctypes.c_ushort
user32.GetMessageW.argtypes = [ctypes.POINTER(wt.MSG), ctypes.c_void_p,
                               ctypes.c_uint, ctypes.c_uint]
user32.GetMessageW.restype = ctypes.c_int
user32.TranslateMessage.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.argtypes = [ctypes.POINTER(wt.MSG)]
user32.DispatchMessageW.restype = ctypes.c_ssize_t
user32.PostQuitMessage.argtypes = [ctypes.c_int]
user32.UpdateLayeredWindow.argtypes = [
    ctypes.c_void_p, ctypes.c_void_p, ctypes.POINTER(POINT),
    ctypes.POINTER(SIZE), ctypes.c_void_p, ctypes.POINTER(POINT),
    ctypes.c_uint32, ctypes.POINTER(BLENDFUNCTION), ctypes.c_uint32]
user32.GetDC.argtypes = [ctypes.c_void_p]
user32.GetDC.restype = ctypes.c_void_p
user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
user32.IsWindowVisible.argtypes = [ctypes.c_void_p]
user32.GetDpiForSystem.restype = ctypes.c_uint

gdi32.CreateCompatibleDC.argtypes = [ctypes.c_void_p]
gdi32.CreateCompatibleDC.restype = ctypes.c_void_p
gdi32.CreateDIBSection.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                   ctypes.c_uint, ctypes.POINTER(ctypes.c_void_p),
                                   ctypes.c_void_p, ctypes.c_uint32]
gdi32.CreateDIBSection.restype = ctypes.c_void_p
gdi32.SelectObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
gdi32.SelectObject.restype = ctypes.c_void_p
gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
gdi32.DeleteDC.argtypes = [ctypes.c_void_p]


def _uses_light_taskbar() -> bool:
    try:
        import winreg
        with winreg.OpenKey(
                winreg.HKEY_CURRENT_USER,
                r"Software\Microsoft\Windows\CurrentVersion\Themes\Personalize"
        ) as k:
            val, _ = winreg.QueryValueEx(k, "SystemUsesLightTheme")
        return bool(val)
    except Exception:
        return False


def _premultiply(img: Image.Image) -> Image.Image:
    """PIL 给的是「直通 alpha」，而 UpdateLayeredWindow(AC_SRC_ALPHA) 要
    **预乘 alpha**。不转的话，半透明的抗锯齿边缘会被系统按满亮度叠加，
    字边上就糊出一圈彩色描边——看着像加了描边，其实是算错了。"""
    r, g, b, a = img.split()
    return Image.merge("RGBA", (ImageChops.multiply(r, a),
                                ImageChops.multiply(g, a),
                                ImageChops.multiply(b, a), a))


def _load_font(px: int) -> ImageFont.FreeTypeFont:
    """按 FONT_CANDIDATES 的顺序找一个能用的字体。"""
    for path, index in FONT_CANDIDATES:
        if not os.path.exists(path):
            continue
        try:
            return ImageFont.truetype(path, px, index=index)
        except Exception:
            continue
    return ImageFont.load_default()


class TaskbarMeter:
    """任务栏上的电量胶囊。set() 可以从任意线程调用。"""

    def __init__(self, enabled: bool = True) -> None:
        # 这里不接点击：任务栏上的电量只是读数，弹窗只走托盘图标。
        # 窗口带 WS_EX_TRANSPARENT，鼠标事件直接穿透给底下的任务栏。
        self._data: dict[str, tuple[int | None, str]] = {
            "kb": (None, STATE_OFF), "ms": (None, STATE_OFF)}
        self._lock = threading.Lock()
        self._hwnd = 0
        self._ready = threading.Event()
        self._thread: threading.Thread | None = None
        self._wndproc = None            # 留引用，否则回调被 GC 掉会崩
        self.failed: str | None = None
        self._palette = LIGHT if _uses_light_taskbar() else DARK
        # 图标一律反白：数字已经是白色了，黑图标配白字会打架。
        # 素材本身是黑线，反色后正好变白线（鼠标那种「白底黑边」也一起翻成
        # 「黑底白边」，两层都对得上）。
        self._invert = True
        self._scale = 1.0
        self._font: ImageFont.FreeTypeFont | None = None
        self._icons: dict[tuple, Image.Image] = {}
        self._visible = True
        self._enabled = bool(enabled)   # 托盘菜单可以整体关掉

    # -- 对外 -------------------------------------------------------------
    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="taskbar-meter",
                                        daemon=True)
        self._thread.start()

    def set(self, key: str, battery: int | None, state: str) -> None:
        with self._lock:
            if self._data.get(key) == (battery, state):
                return
            self._data[key] = (battery, state)
        self._post(WM_DATA)

    def stop(self) -> None:
        self._post(WM_SHUTDOWN)

    def set_enabled(self, on: bool) -> None:
        """整体开关。关掉只是隐藏窗口，线程还在，随时能再打开。"""
        with self._lock:
            if self._enabled == on:
                return
            self._enabled = on
        self._post(WM_DATA)

    # -- 内部 -------------------------------------------------------------
    def _post(self, msg: int) -> None:
        hwnd = self._hwnd
        if hwnd:
            user32.PostMessageW(hwnd, msg, 0, 0)

    @property
    def _w(self) -> int:
        """建窗时的初始宽度；真实宽度每帧按内容重算（见 _render）。"""
        return int(round(INIT_W * self._scale))

    @property
    def _h(self) -> int:
        return int(round(HEIGHT * self._scale))

    def _run(self) -> None:
        try:
            k32 = ctypes.windll.kernel32
            hinst = k32.GetModuleHandleW(None)
            try:
                self._scale = max(1.0, user32.GetDpiForSystem() / 96.0)
            except Exception:
                self._scale = 1.0
            self._font = _load_font(int(round(FONT_PX * self._scale)))

            cls = "AulaBatteryMeterWnd"
            self._wndproc = WNDPROC(self._proc)
            wc = WNDCLASSW()
            wc.style = 0x0001 | 0x0002
            wc.lpfnWndProc = ctypes.cast(self._wndproc,
                                         ctypes.c_void_p).value
            wc.hInstance = hinst
            wc.lpszClassName = cls
            user32.RegisterClassW(ctypes.byref(wc))

            hwnd = user32.CreateWindowExW(
                WS_EX_LAYERED | WS_EX_TOOLWINDOW | WS_EX_TOPMOST
                | WS_EX_NOACTIVATE | WS_EX_TRANSPARENT,
                cls, "AulaBatteryMeter", WS_POPUP,
                0, 0, self._w, self._h, None, None, hinst, None)
            if not hwnd:
                self.failed = f"CreateWindowEx 失败 {ctypes.get_last_error()}"
                return
            self._hwnd = hwnd

            self._update()
            user32.SetTimer(hwnd, TIMER_ID, TIMER_MS, None)
            if self._enabled:
                user32.ShowWindow(hwnd, 5)
            self._ready.set()

            msg = wt.MSG()
            while user32.GetMessageW(ctypes.byref(msg), None, 0, 0) > 0:
                user32.TranslateMessage(ctypes.byref(msg))
                user32.DispatchMessageW(ctypes.byref(msg))
        except Exception as exc:
            self.failed = f"{type(exc).__name__}: {exc}"
        finally:
            self._ready.set()

    # -- 定位 -------------------------------------------------------------
    def _target(self, w: int, h: int) -> tuple[int, int] | None:
        """算出胶囊组左上角的屏幕坐标；任务栏不可用时返回 None。"""
        tray = user32.FindWindowW("Shell_TrayWnd", None)
        if not tray:
            return None
        if not user32.IsWindowVisible(tray):
            return None
        notify = user32.FindWindowExW(tray, None, "TrayNotifyWnd", None)
        if not notify:
            return None
        nr, cr, tr = RECT(), RECT(), RECT()
        user32.GetWindowRect(notify, ctypes.byref(nr))
        user32.GetClientRect(tray, ctypes.byref(cr))
        user32.GetWindowRect(tray, ctypes.byref(tr))

        cw = cr.right - cr.left
        ch = cr.bottom - cr.top
        if cw <= ch:                    # 任务栏竖着放，放不下
            return None
        if nr.bottom <= tr.top:         # 自动隐藏，已经滑出去了
            return None

        x = nr.left - w - int(round(MARGIN * self._scale))
        y = tr.top + (ch - h) // 2
        return max(0, x), y

    def _update(self) -> None:
        if not self._enabled:
            if self._visible:
                user32.ShowWindow(self._hwnd, 0)
                self._visible = False
            return
        img = self._render()
        pos = self._target(img.width, img.height)
        if pos is None:
            if self._visible:
                user32.ShowWindow(self._hwnd, 0)
                self._visible = False
            return
        if not self._visible:
            user32.ShowWindow(self._hwnd, 5)
            self._visible = True
        self._blit(img, *pos)

    def _blit(self, img: Image.Image, x: int, y: int) -> None:
        w, h = img.size
        data = _premultiply(img).tobytes("raw", "BGRA")

        screen_dc = user32.GetDC(0)
        mem_dc = gdi32.CreateCompatibleDC(screen_dc)
        bi = BITMAPINFOHEADER()
        bi.biSize = ctypes.sizeof(BITMAPINFOHEADER)
        bi.biWidth = w
        bi.biHeight = -h                # 负数 = 自上而下
        bi.biPlanes = 1
        bi.biBitCount = 32
        bi.biCompression = BI_RGB
        bits = ctypes.c_void_p()
        hbmp = gdi32.CreateDIBSection(screen_dc, ctypes.byref(bi), 0,
                                      ctypes.byref(bits), None, 0)
        if not hbmp:
            gdi32.DeleteDC(mem_dc)
            user32.ReleaseDC(0, screen_dc)
            return
        old = gdi32.SelectObject(mem_dc, hbmp)
        ctypes.memmove(bits, data, len(data))

        dst, src = POINT(x, y), POINT(0, 0)
        size = SIZE(w, h)
        blend = BLENDFUNCTION(AC_SRC_OVER, 0, 255, AC_SRC_ALPHA)
        user32.UpdateLayeredWindow(self._hwnd, screen_dc, ctypes.byref(dst),
                                   ctypes.byref(size), mem_dc,
                                   ctypes.byref(src), 0, ctypes.byref(blend),
                                   ULW_ALPHA)
        # 任务栏也是 topmost，谁后置顶谁在上；定时顶一下免得被压
        user32.SetWindowPos(self._hwnd, ctypes.c_void_p(HWND_TOPMOST), 0, 0, 0,
                            0, SWP_NOMOVE | SWP_NOSIZE | SWP_NOACTIVATE)

        gdi32.SelectObject(mem_dc, old)
        gdi32.DeleteObject(hbmp)
        gdi32.DeleteDC(mem_dc)
        user32.ReleaseDC(0, screen_dc)

    # -- 渲染 -------------------------------------------------------------
    def _icon(self, name: str, height: int, tint=None) -> Image.Image:
        """取一个按高度缩放好的图标。tint 给定时整块换成该颜色（闪电用）。"""
        key = (name, height, tint)
        hit = self._icons.get(key)
        if hit is not None:
            return hit
        try:
            img = Image.open(os.path.join(_asset_dir(), name)).convert("RGBA")
            img = img.crop(img.split()[3].getbbox())
            w, h = img.size
            img = img.resize((max(1, round(w * height / h)), height),
                             Image.LANCZOS)
            if tint is not None:
                solid = Image.new("RGBA", img.size, tint)
                solid.putalpha(img.split()[3])
                img = solid
            elif self._invert:
                # 素材是黑线，任务栏上要白的；整体反色而不是按 alpha 上色，
                # 否则鼠标那种「白底黑边」会糊成一个实心白块
                r, g, b, a = img.split()
                img = Image.merge("RGBA", (r.point(lambda v: 255 - v),
                                           g.point(lambda v: 255 - v),
                                           b.point(lambda v: 255 - v), a))
        except Exception:
            img = Image.new("RGBA", (height, height), (0, 0, 0, 0))
        self._icons[key] = img
        return img

    def _render(self) -> Image.Image:
        s = self._scale
        h = self._h
        pal = self._palette
        font = self._font
        radius = h // 2
        pad = int(round(PAD * s))
        gap = int(round(GAP * s))
        icon_gap = int(round(ICON_GAP * s))
        flash_gap = int(round(FLASH_GAP * s))
        icon_h = max(1, int(round(ICON_H * s)))
        flash_h = max(1, int(round(FLASH_H * s)))

        ruler = ImageDraw.Draw(Image.new("RGBA", (1, 1)))
        rows = []
        for key, icon_name in (("kb", ICON_KB), ("ms", ICON_MS)):
            battery, state = self._data.get(key, (None, STATE_OFF))
            icon = self._icon(icon_name, icon_h)
            if state == STATE_WIRED:
                # 仅有线连接：这时候手上没有可信的电量（键盘 USB 档问不出），
                # 只报"有线"，不拿切档前那次的旧读数充数
                text, color = "有线", pal["fg"]
            elif battery is None:
                text, color = "--", pal["mute"]
            elif state == STATE_CHARGE:
                text, color = f"{battery}%", pal["good"]
            elif battery <= LOW_BATTERY:
                text, color = f"{battery}%", pal["low"]
            else:
                text, color = f"{battery}%", pal["fg"]
            flash = None
            if state == STATE_CHARGE and battery is not None:
                flash = self._icon(ICON_FLASH, flash_h, tint=color)
            tw = int(round(ruler.textlength(text, font=font)))
            width = pad + icon.width + icon_gap + tw + pad
            if flash is not None:
                width += flash_gap + flash.width
            rows.append((width, icon, text, tw, color, flash))

        total = sum(r[0] for r in rows) + gap * (len(rows) - 1)
        img = Image.new("RGBA", (max(1, total), h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        texts = Image.new("RGBA", img.size, (0, 0, 0, 0))
        tdraw = ImageDraw.Draw(texts)

        mid = h // 2
        x = 0
        for width, icon, text, tw, color, flash in rows:
            if SHOW_PILL:
                draw.rounded_rectangle([x, 0, x + width, h], radius=radius,
                                       fill=pal["bg"])
            cx = x + pad
            img.alpha_composite(icon, (cx, mid - icon.height // 2))
            cx += icon.width + icon_gap
            tdraw.text((cx, mid), text, font=font, fill=color, anchor="lm")
            cx += tw
            if flash is not None:
                cx += flash_gap
                img.alpha_composite(flash, (cx, mid - flash.height // 2))
            x += width + gap

        img.alpha_composite(texts)      # 文字单独一层，半透明时才是"叠"不是"替"
        return img

    # -- 消息 -------------------------------------------------------------
    def _proc(self, hwnd, msg, wp, lp):
        try:
            if msg == WM_PAINT:
                # 分层窗口内容全靠 UpdateLayeredWindow，这里必须返回 0，
                # 否则 DefWindowProc 会拿背景刷子擦掉整块
                return 0
            if msg == WM_TIMER and wp == TIMER_ID:
                self._update()
                return 0
            if msg == WM_DATA:
                self._update()
                return 0
            if msg == WM_SHUTDOWN:
                user32.DestroyWindow(hwnd)
                return 0
            if msg == WM_DESTROY:
                user32.PostQuitMessage(0)
                return 0
        except Exception as exc:
            if self.failed is None:
                import traceback
                self.failed = f"{type(exc).__name__}: {exc}"
                traceback.print_exc()
        return user32.DefWindowProcW(hwnd, msg, wp, lp)
