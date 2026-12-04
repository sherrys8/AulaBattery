# -*- coding: utf-8 -*-
"""
狼蛛无线设备电量 —— 桌面小窗口。

打开即用，自动刷新，无需命令行。

    python src/app.py          # 直接运行
    python src/app.py --test   # 只跑一次读取，不开窗口（自检用）

打包：
    python build_exe.py
"""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import json
import os
import queue
import sys
import threading
import time
import tkinter as tk

import hid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from battery import (  # noqa: E402
    AULA_VID,
    CMD_BATTERY,
    KB_FRAME_LEN,
    KB_QUERY_BATTERY,
    MOUSE_FLAG_CHARGING,
    MOUSE_PID_WIRED,
    PROTOCOL_USAGE_PAGE,
    WIRED_PID,
    build_compx,
    build_kb,
    find_aula_devices,
    kb_is_charging,
    parse_kb,
    wired_keyboard_present,
)

import rawinput_mon  # noqa: E402
import taskbar_meter as meter_mod  # noqa: E402
import tray as tray_mod  # noqa: E402

# --------------------------------------------------------------------------- #
# 配置
# --------------------------------------------------------------------------- #
APP_TITLE = "狼蛛设备电量"

# ---- 轮询策略 ------------------------------------------------------------- #
# 键盘的 30 秒自动休眠由固件按"空闲"计时，而**任何一次写入都会把计时器清零**。
# 所以定时戳它是行不通的：只要程序在写，它就永远攒不够 30 秒，灯一直亮着。
# 旧版正是每 15 秒写一次，于是出现"灯不灭 + 程序显示休眠"的矛盾。
#
# 关键事实（实测）：厂商接口（0xFF02）待机时**根本不推帧** —— 敲一天字，
# 这个接口上一条 0x41 都没有。所以"收到帧才查询"这个思路永远等不到信号，
# 键盘一睡就再也不会醒过来（旧版"唤醒后不刷新"就是这么来的）。
#
# 现在改用 Windows RawInput 判断活动：系统知道"这次按键来自哪个物理设备"，
# 而 RawInput 只需要读，一个字节都不写设备 → 不影响休眠计时。
# 判定 → 查询（只在真的在用时才写）→ 停手就不再写 → 30 秒后照常熄灯。
QUERY_COOLDOWN = 6.0     # 同一设备两次查询的最小间隔（用户持续操作时）
CHARGE_POLL = 10.0       # 充电中的刷新间隔：电量在涨，得盯着看，不等用户操作
CHARGE_MISS = 3          # 充电中连续读空这么多次 → 认为读不到了，停止定时刷新
CHARGE_FRESH = 180.0     # 充电读数的保鲜期：充满后停刷，超过这个时间就不再声称"充电中"
# 鼠标满电后充电器会在涓流区反复启停（实测 8 秒一个周期，`data[1]` 跟着
# 0x01/0x00 来回跳）。这时报"充电中"既不准也没意义，统一归到"已充满"；
# 这个时长内仍显示"已充满"，之后就跟普通在线一样。
MOUSE_FULL_HOLD = 60.0
# 鼠标在充电仓上会一直睡（实测连发 5 分钟查询也叫不醒，点一下按键才醒），
# 这期间读数会停在最后一次。超过这么久没有任何新证据，就不再宣称"充电中"。
MOUSE_CHARGE_STALE = 600.0
# 键盘有线身份（258A:010C）消失后，要多久才重新采信 RawInput 的旧按键记录。
# 那条记录不会过期，拔线后键盘一睡着就再没有新输入，判定会被它一直拉回有线。
WIRED_GONE_HOLD = 60.0
KB_PID = 0xFA09
# 鼠标有两个 USB 身份：2.4G 走接收器 FB35，切有线后变成鼠标本体 FB36。
# 协议相同，只有 PID 不同；两者不会同时"活着"，见 Poller.attach。
MOUSE_PID = 0xFB35          # 2.4G 接收器
MOUSE_PIDS = (MOUSE_PID, MOUSE_PID_WIRED)
MOUSE_FALLBACK = 300.0   # 鼠标兜底：5 分钟一次，防止长时间不动后再动却读不到
POLL_TICK = 0.25         # 线程主循环的节拍（秒），别空转烧 CPU

# 已知型号：中文名、角标字、角标配色、休眠判定时长（秒）
# 时长与官方驱动里设置的一致：键盘 30 秒无操作入睡，鼠标 60 秒。
DEVICE_META = {
    0xFA09: ("F75 键盘", "键", "#eef2ff", "#4f46e5", 30.0),
    0xFB35: ("V3 Pro 鼠标", "鼠", "#ecfdf5", "#059669", 60.0),
    0xFB36: ("V3 Pro 鼠标", "鼠", "#ecfdf5", "#059669", 60.0),   # 有线档
}
DEFAULT_FRESH = 45.0

# 这些设备一旦确认在充电，即使读数不再刷新也继续显示"充电中"：
# 鼠标放在充电仓上会直接睡死，软件叫不醒，能拿到证据的窗口只有"点按键"那几秒。
STICKY_CHARGE_PIDS = {MOUSE_PID, MOUSE_PID_WIRED}


def meta_for(pid: int, name: str = "") -> dict:
    m = DEVICE_META.get(pid)
    if m is None:
        return {"name": name or f"PID {pid:04X}", "badge": "设",
                "badge_bg": "#f3f4f6", "badge_fg": "#374151",
                "fresh": DEFAULT_FRESH, "sticky_charge": False}
    return {"name": m[0], "badge": m[1], "badge_bg": m[2],
            "badge_fg": m[3], "fresh": m[4],
            "sticky_charge": pid in STICKY_CHARGE_PIDS}

def mouse_on_wire() -> bool:
    """有线档的鼠标（FB36）是不是插着。"""
    try:
        for info in hid.enumerate():
            if (info.get("vendor_id") == AULA_VID
                    and info.get("product_id") == MOUSE_PID_WIRED):
                return True
    except Exception:
        pass
    return False


# 配色
BG = "#f4f5f7"
CARD_BG = "#ffffff"
BORDER = "#e5e7eb"
TEXT = "#111827"
TEXT_DIM = "#6b7280"
TRACK = "#eef0f3"
ACCENT = "#2563eb"
CHARGE_FG = "#0284c7"    # 充电中：用偏蓝的青，和"已连接(灰)/休眠(橙)"都不撞色
FULL_FG = "#059669"      # 已充满：绿色，别再和"正在充电"混在一起
WIRED_FG = "#7c3aed"     # 有线直连：紫色，区别于"充电中"的青色

S = 1.0  # DPI 缩放，运行时赋值


def px(v: float) -> int:
    return max(1, int(round(v * S)))


def resource_path(rel: str) -> str:
    """兼容源码运行与 PyInstaller 单文件解包目录。"""
    base = getattr(sys, "_MEIPASS", None)
    if base is None:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    return os.path.join(base, rel)


def _data_dir() -> str:
    """数据目录：打包后是 exe 所在目录，源码运行是项目根。"""
    if getattr(sys, "frozen", False):
        base = os.path.dirname(sys.executable)
    else:
        base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    d = os.path.join(base, "logs")
    try:
        os.makedirs(d, exist_ok=True)
    except Exception:
        pass
    return d


LOG_PATH = os.path.join(_data_dir(), "app.log")
STATE_PATH = os.path.join(_data_dir(), "last.json")
CONFIG_PATH = os.path.join(_data_dir(), "settings.json")


def load_config() -> dict:
    try:
        with open(CONFIG_PATH, encoding="utf-8") as fp:
            data = json.load(fp)
        return data if isinstance(data, dict) else {}
    except Exception:
        return {}


def save_config(cfg: dict) -> None:
    try:
        tmp = CONFIG_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(cfg, fp, ensure_ascii=False, indent=2)
        os.replace(tmp, CONFIG_PATH)
    except Exception:
        pass


# ---- 开机启动（HKCU Run，无需管理员权限）-------------------------------- #
AUTOSTART_NAME = "AulaBattery"
AUTOSTART_KEY = r"Software\Microsoft\Windows\CurrentVersion\Run"


def autostart_command() -> str:
    """写进 Run 项的命令行。打包后指向 exe 自身；源码运行用 pythonw 静默起。"""
    if getattr(sys, "frozen", False):
        return f'"{sys.executable}"'
    script = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app.py")
    pyw = os.path.join(os.path.dirname(sys.executable), "pythonw.exe")
    if os.path.exists(pyw):
        return f'"{pyw}" "{script}"'
    return f'"{sys.executable}" "{script}"'


def _norm_cmd(value: str) -> str:
    return value.strip().strip('"').lower().replace("/", "\\")


def is_autostart() -> bool:
    """当前 exe 是否已经登记为开机启动。换设备后路径变了会返回 False，
    菜单上就不打勾，重新勾一次即可抹掉旧机器的路径。"""
    try:
        import winreg
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY) as key:
            value, _ = winreg.QueryValueEx(key, AUTOSTART_NAME)
        return _norm_cmd(str(value)) == _norm_cmd(autostart_command())
    except Exception:
        return False


def set_autostart(on: bool) -> bool:
    try:
        import winreg
        if on:
            cmd = autostart_command()
            with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER,
                                    AUTOSTART_KEY, 0, winreg.KEY_SET_VALUE) as key:
                winreg.SetValueEx(key, AUTOSTART_NAME, 0, winreg.REG_SZ, cmd)
        else:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, AUTOSTART_KEY,
                                0, winreg.KEY_SET_VALUE) as key:
                try:
                    winreg.DeleteValue(key, AUTOSTART_NAME)
                except FileNotFoundError:
                    pass
        return True
    except Exception:
        return False


def save_state(battery: dict, ok_at: dict, charging: dict | None = None) -> None:
    """把读数落盘。设备睡沉后软件叫不醒，下次打开时先拿它垫着，
    免得一开程序满屏都是 `--`。"""
    charging = charging or {}
    try:
        data = {str(pid): {"battery": battery.get(pid),
                           "ok_at": ok_at.get(pid),
                           "charging": charging.get(pid)}
                for pid in battery}
        tmp = STATE_PATH + ".tmp"
        with open(tmp, "w", encoding="utf-8") as fp:
            json.dump(data, fp)
        os.replace(tmp, STATE_PATH)
    except Exception:
        pass


def load_state() -> dict:
    try:
        with open(STATE_PATH, encoding="utf-8") as fp:
            return json.load(fp)
    except Exception:
        return {}


def log(msg: str) -> None:
    """滚动日志，超过 1MB 换一个文件。写失败不影响主流程。"""
    try:
        if os.path.exists(LOG_PATH) and os.path.getsize(LOG_PATH) > 1_000_000:
            os.replace(LOG_PATH, LOG_PATH + ".1")
        with open(LOG_PATH, "a", encoding="utf-8") as fp:
            fp.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} {msg}\n")
    except Exception:
        pass


# --------------------------------------------------------------------------- #
# 读取层
# --------------------------------------------------------------------------- #
# 调试：鼠标每窗收到的原始 (电量, 标志) 列表，只用于打日志核对
LAST_FRAMES: dict[int, list[tuple[int, int]]] = {}


def quick_read(dev, tries: int = 1) -> tuple[int | None, int | None]:
    """只读电量，不发多余命令。

    返回 `(百分比, 标志字节)`，读失败返回 `(None, None)`。
    标志字节的口径按型号不同，统一交给 `flag_is_charging()` 翻译：
      · 键盘 `0x10` = 充电中，`0x01` = 未插线
      · 鼠标 bit0(0x01) = 充电器此刻在供电

    tries > 1 用于启动/手动刷新：对"浅睡"的设备多试两次有机会叫醒它。
    深度休眠的设备任何软件手段都叫不醒（实测连击 8 次也没反应），
    那种情况只能靠用户敲一下键盘 / 点一下鼠标。
    """
    # 键盘：19 字节帧，命令 0x4A
    if dev.out_len == KB_FRAME_LEN:
        for attempt in range(tries):
            dev._drain(120)
            latest = None
            for frame in dev._collect(
                build_kb(KB_QUERY_BATTERY, dev.report_id, KB_FRAME_LEN),
                window_ms=500,
            ):
                parsed = parse_kb(frame)
                if parsed and parsed["cmd"] == KB_QUERY_BATTERY and parsed["len"] >= 1:
                    latest = parsed
            if latest:
                data = latest["data"]
                flag = data[1] if len(data) >= 2 else None
                return data[0], flag
            if attempt + 1 < tries:
                time.sleep(0.18)
        return None, None

    # 鼠标：16 字节 Compx 帧，命令 0x04
    # 只读电量，不再顺带问连接类型/接收器版本 —— 每条都会多一次 2.4G 往返
    #
    # 注意一次查询可能收到**两帧自相矛盾**的 0x04（实测在充电仓上时同一窗口里
    # 既有 `100% / 未充电` 又有 `95% / 充电中`），只取第一帧会让界面在两种
    # 状态之间随机跳。所以这里把窗口内所有 0x04 帧合并：
    #   电量取最大值（两帧对得上时无差别，只在满电附近才不一致）
    #   充电标志按位或（只要有一帧说"充电器在供电"就算在充）
    if dev.out_len == 16:
        packet = build_compx(CMD_BATTERY, dev.report_id, 16)
        for attempt in range(max(1, tries)):
            hits = [
                f for f in dev._collect(packet, window_ms=380)
                if len(f) >= 8 and f[1] == CMD_BATTERY and not dev._is_echo(f)
            ]
            if hits:
                # 调试用：把这一窗收到的所有 (电量, 标志) 记下来，写进 query 日志
                LAST_FRAMES[dev.pid] = [(f[6], f[7]) for f in hits]
                level = max(f[6] for f in hits)
                flag = 0
                for f in hits:
                    flag |= f[7]
                return level, flag
            if attempt + 1 < max(1, tries):
                time.sleep(0.15)
        return None, None

    return None, None


def flag_is_charging(pid: int, flag: int | None) -> bool:
    """把原始标志字节翻译成"此刻是否在充电"。"""
    if pid == KB_PID:
        return kb_is_charging(flag)
    return bool(flag) and bool(flag & MOUSE_FLAG_CHARGING)


def next_charge_state(pid: int, flag: int | None, was: bool | None,
                      last_seen: float, now: float,
                      battery: int | None = None) -> tuple[bool | None, float]:
    """根据一次成功读数决定"当前是否在充电"，返回 (状态, 新的 last_seen)。

    键盘：标志位一翻就是翻了，直接采信。

    鼠标：`data[1] & 0x01` 表示"充电器此刻在供电"，但满电之后充电器会在
    涓流区反复启停（实测 8 秒一个周期），这时它既不是"在充电"也分不出
    "放在仓上"还是"拿在手里"，只能归到"已充满"。所以判据是：

        在充电 = 充电器在供电 且 电量还没满

    这样每一帧读数都能给出确定结论，不需要靠时间熬迟滞 —— 之前那版
    "读到 0x00 先按住 30 秒"在用户停手后就再没有查询来解冻，状态会一直
    冻在"充电中"（这就是"没放在仓上却显示在充电"的原因）。
    这个函数是纯的，方便拿抓包日志回放验证（见 tools/replay_charge.py）。
    """
    if flag is None:
        return was, last_seen
    if flag_is_charging(pid, flag):
        if pid != KB_PID and battery is not None and battery >= 100:
            # 满电：记下"此刻充电器还在推"，last_seen 留给"已充满"显示用
            return False, now
        return True, now
    return False, last_seen


def scan_once() -> dict:
    """扫描一轮，返回 {pid: {"battery": int|None, "name": str}}。"""
    found: dict = {}
    try:
        devices = find_aula_devices()
    except Exception as e:
        log(f"enumerate failed: {e}")
        return found

    for dev in devices:
        try:
            dev.open()
        except Exception as e:
            log(f"open pid=0x{dev.pid:04X} failed: {e}")
            continue
        t0 = time.monotonic()
        try:
            battery, flag = quick_read(dev)
        except Exception as e:
            battery, flag = None, None
            log(f"read pid=0x{dev.pid:04X} error: {e}")
        finally:
            dev.close()
        cost = (time.monotonic() - t0) * 1000

        log(f"pid=0x{dev.pid:04X} len={dev.out_len:2d} "
            f"battery={'-' if battery is None else battery:>3} "
            f"flag={'--' if flag is None else f'0x{flag:02X}'} "
            f"{cost:5.0f}ms {'OK' if battery is not None else 'NO-RESPONSE'}")

        label, badge, badge_bg, badge_fg = DEVICE_META.get(
            dev.pid, (dev.name, "设", "#f3f4f6", "#374151")
        )[:4]
        found[dev.pid] = {
            "battery": battery,
            "name": label,
            "badge": badge,
            "badge_bg": badge_bg,
            "badge_fg": badge_fg,
            "fresh": meta_for(dev.pid)["fresh"],
        }
    return found


class Poller(threading.Thread):
    """后台线程：只在用户真的在操作某个设备时才发一次查询。

    绝不定时写入 —— 写一帧就会重置键盘的 30 秒空闲计时器，让它永远进不了休眠。
    "用户在用"由 Windows RawInput 提供（只读，不碰设备），比在协议口等帧可靠得多。
    """

    def __init__(self, out: queue.Queue, monitor: "rawinput_mon.RawInputMonitor | None" = None):
        super().__init__(daemon=True)
        self.out = out
        self.monitor = monitor
        self.stop_flag = threading.Event()
        self.force = threading.Event()

    def last_input(self, pid: int) -> float:
        if self.monitor is None:
            return -1e9
        try:
            return self.monitor.last_seen(pid)
        except Exception:
            return -1e9

    def run(self) -> None:
        opened: dict = {}
        last_query: dict = {}
        last_ok: dict = {}
        battery: dict = {}
        # pid -> True/False/None，插线充电中为 True（目前只有键盘能判定）
        charging: dict = {}
        meta: dict = {}
        pending: set = set()
        # pid -> (补查时刻, 剩余次数)。用户正在打字时键盘偶尔不回话
        # （输入报文把厂商应答挤到后面去了），立刻补一次比空等 6 秒冷却好
        retry: dict = {}
        charge_miss: dict = {}
        charge_done: set = set()   # 已充满，不再定时刷新
        # pid -> 最近一次"确实看到充电标志"的时刻（monotonic）。
        # 鼠标满电后充电器还在涓流补电，这个时刻决定要不要显示"已充满"。
        charge_seen: dict = {}
        # 键盘当前的链路："wifi"（2.4G 接收器）/ "wired"（USB 数据线直连）。
        # 判断依据只有一个：按键的 RawInput 来自哪个 PID —— 2.4G 是 FA09，
        # 有线是 010C（切档后键盘换了整套 USB 身份，接收器还在但一言不发）。
        mode: dict = {}
        next_push = 0.0
        next_scan = 0.0

        # 用上次落盘的值起底：设备睡沉时软件叫不醒，至少别让界面空着
        for key, item in load_state().items():
            try:
                pid = int(key)
            except (TypeError, ValueError):
                continue
            if item.get("battery") is not None:
                battery[pid] = item["battery"]
            if item.get("ok_at"):
                last_ok[pid] = item["ok_at"]
            if item.get("charging") is not None:
                charging[pid] = item["charging"]
                # 把"上次读到充电"的墙钟时刻换算成 monotonic，接上迟滞计时；
                # 否则重启后 charge_seen 是空的，会被误判成"很久没证据"
                if item["charging"]:
                    ok = item.get("ok_at") or 0
                    age = max(0.0, time.time() - ok) if ok else 0.0
                    # 关程序时还在充电，隔了半天再开就别接着声称"充电中"了
                    if pid != KB_PID and age > MOUSE_CHARGE_STALE:
                        charging[pid] = False
                    else:
                        charge_seen[pid] = time.monotonic() - age

        def attach() -> None:
            try:
                devices = find_aula_devices()
            except Exception as e:
                log(f"enumerate failed: {e}")
                return
            # 鼠标切到有线档后，接收器 FB35 仍然枚举得到，但射频链路已经
            # 不走它了。两个都开会多出一台永远"休眠中"的假设备 ——
            # 只留有线的那个，接收器的句柄和状态一并收掉。
            if any(d.pid == MOUSE_PID_WIRED for d in devices):
                if MOUSE_PID in opened:
                    log(f"detach pid=0x{MOUSE_PID:04X}"
                        f"（鼠标已切有线，接收器空转）")
                    try:
                        opened.pop(MOUSE_PID).close()
                    except Exception:
                        pass
                    for table in (battery, last_ok, last_query, retry,
                                  charging, charge_miss, charge_seen):
                        table.pop(MOUSE_PID, None)
                    charge_done.discard(MOUSE_PID)
                devices = [d for d in devices if d.pid != MOUSE_PID]

            for dev in devices:
                if dev.pid in opened:
                    continue
                try:
                    dev.open()
                except Exception as e:
                    log(f"open pid=0x{dev.pid:04X} failed: {e}")
                    continue
                opened[dev.pid] = dev
                pending.add(dev.pid)
                meta[dev.pid] = meta_for(dev.pid, dev.name)
                log(f"attach pid=0x{dev.pid:04X} frame={dev.out_len}")
                if dev.pid == KB_PID and wired_keyboard_present():
                    # 有线身份在场就说明开关在 USB 档（见协议笔记 3.8）
                    log("检测到有线键盘 USB 身份 258A:010C")

        def reattach(pid: int, reason: str) -> bool:
            """句柄坏了就换一个。接收器一直插着不会重新枚举，
            所以只能靠"写出异常"发现它已经失效。"""
            fresh = None
            try:
                for d in find_aula_devices():
                    if d.pid == pid:
                        d.open()
                        fresh = d
                        break
            except Exception as e:
                log(f"reopen pid=0x{pid:04X} failed: {e}")
                return False
            if fresh is None:
                return False
            old = opened.pop(pid, None)
            if old is not None:
                old.close()
            opened[pid] = fresh
            last_query.pop(pid, None)
            retry.pop(pid, None)
            log(f"reopen pid=0x{pid:04X} ok ({reason})")
            return True

        def present_pids() -> set:
            try:
                return {d["product_id"] for d in hid.enumerate()
                        if d["vendor_id"] == AULA_VID
                        and d.get("usage_page") == PROTOCOL_USAGE_PAGE}
            except Exception:
                return set(opened)

        attach()
        # 258A:010C 这个 USB 身份**只在键盘开关拨到 USB 档时**才出现
        # （插上线但开关还在 2.4G，是不会有它的）。所以"它存在"本身就是
        # "已切有线"的铁证，不必等用户按键 —— 之前就是在这里慢了几十秒，
        # 接收器先静默、界面掉进"休眠中"，然后才跳到有线。
        kb_wired = wired_keyboard_present()
        # 有线身份（258A:010C）最后一次"消失"的时刻。RawInput 记的是历史最后一次
        # 按键，拔了线那个时间戳也还在，不加这个抑制会把判定一直拉回有线。
        wired_gone_at = -1e9

        while not self.stop_flag.is_set():
            if self.force.is_set():
                self.force.clear()
                pending.update(opened.keys())

            # 键盘现在走哪条链路？
            #   首选：`258A:010C` 这个 USB 身份在不在（只有拨到 USB 档才出现）
            #   兜底：按键是从哪个设备报上来的（2.4G → FA09，有线 → 010C）
            # 兜底必须带抑制期：RawInput 记的是"历史最后一次"按键，拔线之后
            # 那个时间戳依然留着；而键盘一睡着 in_wifi 就是 0，于是
            # `in_wired > in_wifi` 永远成立 —— 实测拔线后判定被它反复拉回
            # 有线，界面上就一直挂着"🔌 有线充电"。
            now = time.monotonic()
            in_wired = self.last_input(WIRED_PID)
            in_wifi = self.last_input(KB_PID)
            raw_ok = (now - wired_gone_at) > WIRED_GONE_HOLD
            if kb_wired:
                # 有线身份在场：立刻判定，不用等按键
                if mode.get(KB_PID) != "wired":
                    log("mode 键盘 -> 有线（检测到 258A:010C 身份）")
                mode[KB_PID] = "wired"
            elif mode.get(KB_PID) == "wired":
                # 010C 已经不在了，等 5 秒扫描复核后清除；这段空窗期
                # 不许 RawInput 的旧记录把判定拉回去
                pass
            elif raw_ok and in_wired > 0 and in_wired > in_wifi:
                if mode.get(KB_PID) != "wired":
                    log("mode 键盘 -> 有线（USB 直连）")
                mode[KB_PID] = "wired"
            elif in_wifi > 0 and in_wifi > in_wired:
                if mode.get(KB_PID) == "wired":
                    log("mode 键盘 -> 2.4G")
                mode[KB_PID] = "wifi"

            # 用户是不是正在用它？问 RawInput，不问设备。
            for pid, dev in list(opened.items()):
                # 有线档下接收器还在，但射频链路已经断了，问它纯属白写。
                # 例外：手点"刷新"时允许试一次 —— 用户可能刚把开关拨回 2.4G，
                # 那次试探若得到应答，就顺手把判定改回来。
                if mode.get(pid) == "wired" and pid not in pending:
                    continue
                since = now - last_query.get(pid, -1e9)
                last_in = self.last_input(pid)
                # 上次查询之后又出现过真实输入 => 有"还没消化"的活动
                woke = last_in > last_query.get(pid, -1e9)
                # 已确认切有线（010C 在场）时，接收器那边一个字都不必发
                forced = pid in pending and not (pid == KB_PID and kb_wired)
                # 上一次读空了，且用户还在动 => 已经排好了补查
                plan = retry.get(pid)
                due = bool(plan) and now >= plan[0]
                # RawInput 挂了才退回定时兜底；否则设备睡着时一次都不写
                fallback = self.monitor is None or bool(self.monitor.failed)
                # 充电中：电量在往上走，"实时显示"只能靠定时问。
                # 插着线时灯本来就亮着，写帧不会影响什么；拔线后第一次
                # 询问就会读到标志翻转，随即退出这个模式。
                # 鼠标不适用：它在充电仓上会直接睡死（实测连发 5 分钟查询
                # 也叫不醒，只有点按键能叫醒），定时问纯属白写；而用户一点
                # 按键 RawInput 就会把它叫醒，走 woke 那条路自然会读到。
                on_cable = (charging.get(pid) is True
                            and pid not in charge_done
                            and pid == KB_PID
                            # 有线档接收器问不出任何东西，别每 10 秒白写一次
                            and mode.get(pid) != "wired")
                want = (forced
                        or due
                        or (woke and since > QUERY_COOLDOWN)
                        or (on_cable and since > CHARGE_POLL)
                        or (fallback and pid in MOUSE_PIDS
                            and since > MOUSE_FALLBACK))
                if not want:
                    continue
                # 键盘刚被叫醒的头一两秒偶尔不应答，多给一次机会；
                # 只有第一次真的没应答才会重发，所以不会平白多写
                tries = 3 if forced else (2 if dev.out_len == KB_FRAME_LEN else 1)
                flag = None
                try:
                    value, flag = quick_read(dev, tries=tries)
                except Exception as e:
                    value = None
                    log(f"read pid=0x{pid:04X} error: {e}")
                last_query[pid] = time.monotonic()
                pending.discard(pid)
                if value is not None:
                    # 鼠标在充电仓上时，两帧应答的电量本身就不一致
                    # （95% / 100%），不按住的话数字和状态会一起跳。
                    # 充电期间（含刚充满的那几分钟）只允许涨、不允许小回跳。
                    raw = value
                    prev = battery.get(pid)
                    warm = (charging.get(pid)
                            or now - charge_seen.get(pid, -1e9) < 90.0)
                    if (pid != KB_PID and warm and prev is not None
                            and 0 <= prev - value <= 5):
                        value = prev
                    battery[pid] = value
                    last_ok[pid] = time.time()
                    charge_miss.pop(pid, None)
                    # 有线判定还挂着，但接收器居然回话了 => 已经切回 2.4G
                    if mode.get(pid) == "wired":
                        log("mode 键盘 -> 2.4G（接收器恢复应答）")
                        mode[pid] = "wifi"
                    if flag is not None:
                        was = charging.get(pid)
                        now_chg, seen = next_charge_state(
                            pid, flag, was, charge_seen.get(pid, -1e9), now,
                            battery=value)
                        charge_seen[pid] = seen
                        charging[pid] = now_chg
                        # 满了就不必再每 10 秒戳它 —— 让它按 30 秒正常熄灯
                        if now_chg and value >= 100:
                            if pid not in charge_done:
                                log(f"charge pid=0x{pid:04X} 已充满，停止实时刷新")
                            charge_done.add(pid)
                        else:
                            charge_done.discard(pid)
                        if was is not None and was != now_chg:
                            log(f"charge pid=0x{pid:04X} -> "
                                f"{'充电中' if now_chg else '已停止充电'} "
                                f"(flag=0x{flag:02X} battery={raw})")
                    save_state(battery, last_ok, charging)
                    retry.pop(pid, None)
                else:
                    # 查询失败通常是"设备其实在睡"，但也可能是写句柄坏了 ——
                    # 后者要换句柄，否则会一直静默失败下去
                    err = getattr(dev, "last_error", None)
                    if err:
                        log(f"write pid=0x{pid:04X} 异常: {err}")
                        reattach(pid, "写入异常")
                    # 充电中一直读空说明链路断了（拔线后睡沉 / 接收器掉了），
                    # 及时停掉定时刷新，别让"每 10 秒写一帧"把它撑醒到永远
                    if on_cable:
                        miss = charge_miss.get(pid, 0) + 1
                        charge_miss[pid] = miss
                        if miss >= CHARGE_MISS:
                            log(f"charge pid=0x{pid:04X} 连续 {miss} 次无应答，"
                                f"暂停实时刷新")
                            if pid == KB_PID:
                                charging[pid] = None
                            charge_miss.pop(pid, None)
                    # 只在"用户确实在动"时补查：此刻设备本来就醒着，
                    # 多写一帧不会影响它休眠，反而能避免界面空一格
                    left = retry.get(pid, (0.0, 2))[1]
                    if left > 0 and time.monotonic() - last_in < 2.5:
                        retry[pid] = (time.monotonic() + 0.8, left - 1)
                    else:
                        retry.pop(pid, None)
                shown = "  -" if value is None else f"{value:>3}"
                age_in = ("-" if last_in <= 0
                          else f"{max(0.0, now - last_in):.1f}s")
                chg = charging.get(pid)
                chg_txt = ("充电中" if chg else "未充电" if chg is False
                           else "?")
                frames = LAST_FRAMES.get(pid)
                fr_txt = ("" if not frames else
                          "  frames=" + ",".join(f"{l}/{fl:02X}"
                                                 for l, fl in frames))
                log(f"query pid=0x{pid:04X} battery={shown} "
                    f"flag={'--' if flag is None else f'0x{flag:02X}'} "
                    f"{chg_txt} input={age_in} "
                    f"forced={'y' if forced else 'n'}{fr_txt}")

            # 每秒推一次快照给 UI
            now = time.monotonic()
            # 鼠标在充电仓上会一直睡，读数停在最后一次；太久没有任何新证据
            # 就不再声称"充电中"，把它交回普通的"休眠中"。
            for pid in list(charging):
                if (pid != KB_PID and charging.get(pid)
                        and now - charge_seen.get(pid, -1e9) > MOUSE_CHARGE_STALE):
                    log(f"charge pid=0x{pid:04X} 超过 "
                        f"{MOUSE_CHARGE_STALE / 60:.0f} 分钟无充电证据，取消充电态")
                    charging[pid] = False
            if now >= next_push:
                next_push = now + 1.0
                snap = {}
                for pid in opened:
                    item = dict(meta.get(pid) or meta_for(pid))
                    item["battery"] = battery.get(pid)
                    item["ok_at"] = last_ok.get(pid)
                    item["charging"] = charging.get(pid)
                    # 鼠标满电后充电器还在涓流推，这时不叫"充电中"，
                    # 但短时间内仍值得标一句"已充满"
                    item["full"] = bool(
                        pid != KB_PID
                        and (battery.get(pid) or 0) >= 100
                        and now - charge_seen.get(pid, -1e9) < MOUSE_FULL_HOLD)
                    item["mode"] = mode.get(pid)
                    # 有线档：鼠标以 FB36 出现，协议与接收器相同但链路不同
                    item["wire"] = pid == MOUSE_PID_WIRED
                    snap[pid] = item
                self.out.put(snap)

            # 4) 每 5 秒核对一次拔插
            if now >= next_scan:
                next_scan = now + 5.0
                was_wired = kb_wired
                kb_wired = wired_keyboard_present()
                if was_wired and not kb_wired:
                    # 有线身份刚消失：从这里起一段时间内，RawInput 里那条
                    # 旧的 010C 按键记录不再采信
                    wired_gone_at = now
                    log("有线身份 258A:010C 消失")
                present = present_pids()
                for pid in list(opened):
                    if pid not in present:
                        log(f"detach pid=0x{pid:04X}")
                        try:
                            opened.pop(pid).close()
                        except Exception:
                            pass
                        battery.pop(pid, None)
                        last_ok.pop(pid, None)
                        last_query.pop(pid, None)
                        retry.pop(pid, None)
                        charging.pop(pid, None)
                        charge_miss.pop(pid, None)
                        charge_done.discard(pid)
                        charge_seen.pop(pid, None)
                    if pid == KB_PID and mode.get(pid) == "wired":
                        # 数据线被拔 / 有线键盘消失 => 有线判定作废，回到常态
                        if not kb_wired:
                            log("mode 键盘 -> 有线设备已消失，恢复默认")
                            mode.pop(pid, None)
                            # 有线期间充电态是"数据线供电"推出来的，拔线后
                            # 这个结论就没有依据了，别让它挂着"⚡ 充电中"
                            charging.pop(pid, None)
                            charge_seen.pop(pid, None)
                            charge_done.discard(pid)
                            charge_miss.pop(pid, None)
                            # 立刻问一次接收器：键盘若已回到 2.4G，
                            # 这一问就能把真实电量和充电状态捞回来，
                            # 不用等用户碰键盘
                            pending.add(pid)
                if present - set(opened):
                    attach()

            time.sleep(POLL_TICK)   # 别空转，0.25 秒一拍足够

        for dev in opened.values():
            try:
                dev.close()
            except Exception:
                pass
        log("==== 退出 ====")

    def trigger(self) -> None:
        self.force.set()

    def stop(self) -> None:
        self.stop_flag.set()
        self.force.set()


# --------------------------------------------------------------------------- #
# 卡片
# --------------------------------------------------------------------------- #
class DeviceCard(tk.Frame):
    def __init__(self, master, info: dict):
        super().__init__(master, bg=CARD_BG,
                         highlightbackground=BORDER, highlightthickness=1)
        self.info = info
        self._bar_w = 0

        inner = tk.Frame(self, bg=CARD_BG)
        inner.pack(fill="x", padx=px(14), pady=px(12))
        inner.columnconfigure(1, weight=1)

        self.badge = tk.Label(
            inner, text=info["badge"], bg=info["badge_bg"], fg=info["badge_fg"],
            font=("Microsoft YaHei UI", 12, "bold"), width=2, height=1,
        )
        self.badge.grid(row=0, column=0, sticky="w", padx=(0, px(10)))

        self.name = tk.Label(
            inner, text=info["name"], bg=CARD_BG, fg=TEXT,
            font=("Microsoft YaHei UI", 11, "bold"), anchor="w",
        )
        self.name.grid(row=0, column=1, sticky="w")

        self.pct = tk.Label(
            inner, text="--", bg=CARD_BG, fg=TEXT_DIM,
            font=("Segoe UI", 20, "bold"),
        )
        self.pct.grid(row=0, column=2, sticky="e", padx=(px(8), 0))

        self.bar = tk.Canvas(inner, height=px(10), bg=CARD_BG,
                             highlightthickness=0, bd=0)
        self.bar.grid(row=1, column=0, columnspan=3, sticky="ew",
                      pady=(px(10), px(6)))
        self.bar.bind("<Configure>", self._on_resize)

        self.status = tk.Label(
            inner, text="正在读取…", bg=CARD_BG, fg=TEXT_DIM,
            font=("Microsoft YaHei UI", 8), anchor="w",
        )
        self.status.grid(row=2, column=0, columnspan=3, sticky="w")

        self._pct: int | None = None
        self._last_ok: float | None = None
        self._stale = False

    def _on_resize(self, event) -> None:
        self._bar_w = event.width
        self._draw_bar(self._pct)

    def _draw_bar(self, pct: int | None) -> None:
        self.bar.delete("all")
        w = self._bar_w or self.bar.winfo_width()
        if w <= 2:
            return
        h = px(10)
        y = h / 2
        pad = px(1)
        self.bar.create_line(pad, y, w - pad, y, width=max(2, h - px(2)),
                             fill=TRACK, capstyle="round")
        if not pct:
            return
        end = pad + (w - 2 * pad) * min(100, max(0, pct)) / 100.0
        # 数据旧了只把数字和时间置灰，进度条仍用真实颜色 ——
        # 否则看不出电量水平，一眼扫过去像"没有数据"
        self.bar.create_line(pad, y, max(pad + 1, end), y,
                             width=max(2, h - px(2)),
                             fill=level_color(pct), capstyle="round")

    def update_missing(self) -> None:
        """这一轮根本枚举不到该设备（拔掉 / 固件升级后重连 / 打开失败）。"""
        self._stale = True
        if self._pct is not None:
            self.pct.configure(text=f"{self._pct}%", fg="#9ca3af")
            self.status.configure(text="未检测到设备 · 请检查接收器", fg="#b45309")
        else:
            self.pct.configure(text="--", fg="#9ca3af")
            self.status.configure(text="未检测到设备", fg="#b45309")
        self._draw_bar(self._pct)

    def update_data(self, battery: int | None, ok_at: float | None,
                    charging: bool | None = None,
                    mode: str | None = None,
                    full: bool = False,
                    wire: bool = False) -> None:
        """ok_at 是最后一次成功读到电量的时刻（epoch）。

        读数是否"新鲜"由它决定：超过该设备的休眠时长没更新就说明它睡了，
        这时保留读数并置灰 —— 设备睡着时电量本来也不会变。
        时长按型号区分：键盘 30 秒（和驱动里的设置一致），鼠标 60 秒。

        charging 为 True 时优先显示"充电中"：插着线时电量在涨，
        状态行不该再写"休眠中"，那会让人以为没充上。

        mode == "wired" 表示键盘切到了 USB 直连档：此时它换了套 USB 身份，
        接收器问不出电量，只能确认"有线供电"，所以不显示百分比的新鲜度。
        """
        limit = self.info.get("fresh", DEFAULT_FRESH)
        sticky = bool(self.info.get("sticky_charge"))
        if mode == "wired":
            # 有线档读不到电量（258A:010C 的厂商通道拿不到数据，见协议笔记 3.7），
            # 电量只能沿用切档前那次读数。但"插着数据线"就等于"在供电充电"，
            # 所以状态照实写成"有线充电"，别退化成干巴巴的"有线连接"。
            self._stale = True
            if battery is not None:
                self._pct = battery
                stamp = (time.strftime("%H:%M:%S", time.localtime(ok_at))
                         if ok_at else "")
                self.pct.configure(text=f"{battery}%", fg=level_color(battery))
                # 有线档问不出电量，这个百分比是**切档前那一刻**的快照。
                # 不写"上次"的话，时间戳一直不动会让人以为程序卡死了。
                if battery >= 100:
                    self.status.configure(
                        text=f"🔌 有线 · 已充满 · 上次 {stamp}",
                        fg=FULL_FG)
                else:
                    self.status.configure(
                        text=f"🔌 有线充电 · 上次 {stamp}",
                        fg=CHARGE_FG)
            else:
                self.pct.configure(text="--", fg="#9ca3af")
                self.status.configure(text="🔌 有线连接 · 数据线供电", fg=WIRED_FG)
            self._draw_bar(battery if battery is not None else self._pct)
            return
        if battery is not None and ok_at is not None:
            self._pct = battery
            self._last_ok = ok_at
            age = time.time() - ok_at
            stamp = time.strftime("%H:%M:%S", time.localtime(ok_at))
            if charging and (age < CHARGE_FRESH or sticky):
                # 充电时电量每几十秒就变，时间戳意义不大，只给"实时"感；
                # 鼠标在仓上会睡死，时间戳反而有用 —— 它是"最后一次读到的时刻"
                self._stale = False
                self.pct.configure(text=f"{battery}%", fg=CHARGE_FG)
                self.status.configure(
                    text=(f"🔌 有线充电 · {stamp}" if wire
                          else f"⚡ 充电中 · {stamp}"),
                    fg=CHARGE_FG)
            elif full or (charging and battery >= 100):
                # 满了就不再说"正在充电"：鼠标满电后充电器还在涓流反复启停，
                # 说"充电中"会让人以为没充满
                self._stale = False
                self.pct.configure(text=f"{battery}%", fg=FULL_FG)
                self.status.configure(
                    text=(f"🔌 有线 · 已充满 · {stamp}" if wire
                          else f"✓ 已充满 · {stamp}"),
                    fg=FULL_FG)
            elif age < limit:
                self._stale = False
                self.pct.configure(text=f"{battery}%", fg=level_color(battery))
                self.status.configure(
                    text=(f"🔌 有线连接 · {stamp}" if wire
                          else f"已连接 · {stamp}"),
                    fg=WIRED_FG if wire else TEXT_DIM)
            else:
                self._stale = True
                self.pct.configure(text=f"{battery}%", fg="#9ca3af")
                self.status.configure(text=f"休眠中 · 上次 {stamp}", fg="#b45309")
        elif self._pct is not None and self._last_ok is not None:
            # 有历史读数但这一轮没拿到新值
            self._stale = True
            self.pct.configure(text=f"{self._pct}%", fg="#9ca3af")
            self.status.configure(
                text="休眠中 · 上次 "
                     f"{time.strftime('%H:%M:%S', time.localtime(self._last_ok))}",
                fg="#b45309")
        else:
            self.pct.configure(text="--", fg="#9ca3af")
            hint = ("敲一下键盘即可读取" if self.info.get("badge") == "键"
                    else "动一下鼠标即可读取")
            self.status.configure(text=hint, fg="#b45309")
        self._draw_bar(self._pct)


def level_color(pct: int | None) -> str:
    if pct is None:
        return "#cbd5e1"
    if pct <= 20:
        return "#ef4444"
    if pct <= 50:
        return "#f59e0b"
    return "#22c55e"


# --------------------------------------------------------------------------- #
# 主窗口
# --------------------------------------------------------------------------- #
class App:
    def __init__(self) -> None:
        self.root = tk.Tk()
        self.root.title(APP_TITLE)
        self.root.configure(bg=BG)
        self.root.resizable(False, False)
        # 无边框：做成托盘面板的样子，不占任务栏、也没有系统标题栏
        self.root.overrideredirect(True)
        self._apply_dpi()
        self._apply_icon()
        self.root.withdraw()          # 先藏着，等数据到齐再弹一次

        self.queue: queue.Queue = queue.Queue()
        self.ui_queue: queue.Queue = queue.Queue()
        self.cards: dict = {}
        self.last_ok: float | None = None
        self._placed = False
        self._last_state: dict = {}
        self._last_msg = time.monotonic()
        self._closing = False
        self._drag_off: tuple[int, int] | None = None

        self._build_ui()
        self._preload()

        # 只读的输入监听：告诉线程"用户是不是正在用这个设备"。
        # 它不碰 HID 句柄，所以对设备休眠零影响。
        self.monitor = rawinput_mon.RawInputMonitor()
        self.monitor.start()
        self.monitor.ready.wait(2.0)
        if self.monitor.failed:
            log(f"rawinput 不可用，退回定时兜底: {self.monitor.failed}")
        else:
            log("rawinput 已就绪（按设备识别输入）")

        self.poller = Poller(self.queue, self.monitor)
        self.poller.start()
        self.root.after(80, self._drain_queue)

        # 右下角托盘图标。回调跑在托盘线程里，一律扔进队列交给主线程，
        # 直接碰 tkinter 会偶发崩溃。
        self.cfg = load_config()
        self.meter_on = bool(self.cfg.get("taskbar_meter", True))
        self.tray = tray_mod.TrayIcon(
            resource_path(os.path.join("assets", "tray.ico")),
            APP_TITLE,
            on_left_click=lambda: self.ui_queue.put(self.toggle_window),
            on_open=lambda: self.ui_queue.put(self.show_window),
            on_toggle_meter=lambda on: self.ui_queue.put(
                lambda: self.set_meter_enabled(on)),
            on_toggle_autostart=lambda on: self.ui_queue.put(
                lambda: self.set_autostart_enabled(on)),
            on_quit=lambda: self.ui_queue.put(self.request_quit),
        )
        self.tray.set_meter_on(self.meter_on)
        self.autostart_on = is_autostart()
        self.tray.set_autostart_on(self.autostart_on)
        self.tray.start()
        self.tray.ready.wait(2.0)
        if self.tray.failed:
            log(f"托盘图标不可用: {self.tray.failed}")
        else:
            log("托盘图标已就绪")

        # 任务栏上常驻的电量条（贴在 ^ 左边）。和托盘图标是两套东西：
        # 托盘可能被折叠进溢出区，这个不会；而且它纯读数，不接受点击，
        # 弹窗只走托盘图标那一路。
        self.meter = meter_mod.TaskbarMeter(enabled=self.meter_on)
        self.meter.start()
        self.meter._ready.wait(2.0)
        if self.meter.failed:
            log(f"任务栏电量条不可用: {self.meter.failed}")
        else:
            log(f"任务栏电量条已就绪（{'显示' if self.meter_on else '已关闭'}）")

        self.root.bind("<Escape>", lambda e: self.hide_window())
        # 启动弹一次让人知道它在，之后收起就只剩托盘图标
        self.root.after(900, self.show_window)

    # -- 显示 / 隐藏 ---------------------------------------------------------
    def _toplevel_hwnd(self) -> int:
        """拿 overlay（无边框）窗口真正的顶层句柄。

        `winfo_id()` 拿到的是 tk 内部子窗口，直接对它 ShowWindow 没反应。
        """
        try:
            u = ctypes.windll.user32
            u.GetParent.argtypes = [ctypes.c_void_p]
            u.GetParent.restype = ctypes.c_void_p
            u.GetAncestor.argtypes = [ctypes.c_void_p, ctypes.c_uint]
            u.GetAncestor.restype = ctypes.c_void_p
            h = self.root.winfo_id()
            top = u.GetAncestor(ctypes.c_void_p(h), 2)   # GA_ROOT
            return top or u.GetParent(ctypes.c_void_p(h)) or h
        except Exception:
            return 0

    def _native_show(self) -> None:
        """tk 的 deiconify 在 overrideredirect 窗口上时灵时不灵，
        这里用 Win32 兜一次，保证"点了图标一定看得见"。"""
        try:
            u = ctypes.windll.user32
            u.ShowWindow.argtypes = [ctypes.c_void_p, ctypes.c_int]
            u.SetWindowPos.argtypes = [ctypes.c_void_p, ctypes.c_void_p,
                                       ctypes.c_int, ctypes.c_int,
                                       ctypes.c_int, ctypes.c_int,
                                       ctypes.c_uint]
            hwnd = self._toplevel_hwnd()
            if not hwnd:
                return
            u.ShowWindow(ctypes.c_void_p(hwnd), 5)       # SW_SHOW
            # 顶一下，免得被别的窗口压住；300ms 后放掉
            u.SetWindowPos(ctypes.c_void_p(hwnd), ctypes.c_void_p(-1),
                           0, 0, 0, 0, 0x0003)           # NOMOVE|NOSIZE|TOPMOST
            self.root.after(300, lambda: u.SetWindowPos(
                ctypes.c_void_p(hwnd), ctypes.c_void_p(-2),
                0, 0, 0, 0, 0x0003))                     # NOTOPMOST
        except Exception:
            pass

    def show_window(self) -> None:
        if self._closing:
            return
        self.root.update_idletasks()
        self._place(force=True)
        self.root.deiconify()
        self._native_show()
        self.root.lift()
        try:
            self.root.focus_force()
        except Exception:
            pass

    def hide_window(self) -> None:
        self.root.withdraw()

    def toggle_window(self) -> None:
        if self.root.winfo_viewable():
            self.hide_window()
        else:
            self.show_window()

    def request_quit(self) -> None:
        self._on_close()

    def set_meter_enabled(self, on: bool) -> None:
        """托盘菜单「在任务栏显示电量」的开关。主线程调用。"""
        self.meter_on = bool(on)
        meter = getattr(self, "meter", None)
        if meter is not None:
            meter.set_enabled(self.meter_on)
        try:
            self.tray.set_meter_on(self.meter_on)
        except Exception:
            pass
        cfg = getattr(self, "cfg", None)
        if cfg is None:
            cfg = self.cfg = {}
        cfg["taskbar_meter"] = self.meter_on
        save_config(cfg)
        log(f"任务栏电量：{'显示' if self.meter_on else '隐藏'}")

    def set_autostart_enabled(self, on: bool) -> None:
        """托盘菜单「开机启动」开关。主线程调用。"""
        ok = set_autostart(bool(on))
        self.autostart_on = bool(on) if ok else is_autostart()
        try:
            self.tray.set_autostart_on(self.autostart_on)
        except Exception:
            pass
        log(f"开机启动：{'开启' if self.autostart_on else '关闭'}"
            + ("" if ok else "（写入注册表失败）"))

    def _push_meter(self, pid: int, info: dict, now: float) -> None:
        """把某一台设备的最新状态同步到任务栏胶囊。"""
        meter = getattr(self, "meter", None)
        if meter is None:
            return
        if pid == KB_PID:
            key = "kb"
        elif pid in MOUSE_PIDS:
            key = "ms"
        else:
            return

        battery = info.get("battery")
        ok_at = info.get("ok_at")
        limit = info.get("fresh", DEFAULT_FRESH)
        alive = (battery is not None and ok_at is not None
                 and now - ok_at < limit)

        if info.get("full"):
            state = meter_mod.STATE_FULL
        elif info.get("mode") == "wired":
            # 键盘拨到 USB 档：换了套 USB 身份，接收器问不出电量，
            # 只剩"接了线"这一个事实 —— 任务栏上就写"有线"，
            # 别把切档前的旧百分比当成当前电量挂在那儿
            state = meter_mod.STATE_WIRED
        elif info.get("wire"):
            # 鼠标的有线档（FB36）能正常读电量：在充电就报充电，
            # 只是插着线没充就报"有线"
            state = (meter_mod.STATE_CHARGE if info.get("charging")
                     else meter_mod.STATE_WIRED)
        elif alive and info.get("charging"):
            state = meter_mod.STATE_CHARGE
        elif alive:
            state = meter_mod.STATE_OK
        elif battery is not None:
            state = meter_mod.STATE_STALE
        else:
            state = meter_mod.STATE_OFF
        meter.set(key, battery, state)

    def _clear_meter(self, data: dict) -> None:
        """这一轮没枚举到的设备，胶囊上要退回 `--`，别停在旧读数上。"""
        meter = getattr(self, "meter", None)
        if meter is None:
            return
        if KB_PID not in data:
            meter.set("kb", None, meter_mod.STATE_OFF)
        if not any(p in data for p in MOUSE_PIDS):
            meter.set("ms", None, meter_mod.STATE_OFF)

    def _drag_start(self, event) -> None:
        self._drag_off = (event.x_root - self.root.winfo_x(),
                          event.y_root - self.root.winfo_y())

    def _drag_move(self, event) -> None:
        if not self._drag_off:
            return
        self.root.geometry(f"+{event.x_root - self._drag_off[0]}"
                           f"+{event.y_root - self._drag_off[1]}")

    # -- 外观 ---------------------------------------------------------------
    def _apply_dpi(self) -> None:
        global S
        try:
            dpi = self.root.winfo_fpixels("1i")
            S = max(1.0, dpi / 96.0)
            self.root.tk.call("tk", "scaling", dpi / 72.0)
        except Exception:
            S = 1.0

    def _apply_icon(self) -> None:
        try:
            path = resource_path(os.path.join("assets", "icon.ico"))
            if os.path.exists(path):
                self.root.iconbitmap(path)
        except Exception:
            pass

    def _build_ui(self) -> None:
        # 无边框窗口没有系统边框，这里自己画一圈 1px 的边，不然贴在桌面上
        # 背景一浅就看不见边界
        self.shell = tk.Frame(self.root, bg=BG, highlightthickness=1,
                              highlightbackground=BORDER)
        self.shell.pack(fill="both", expand=True)

        # 自绘标题栏：既是视觉上的"面板头"，也是拖动窗口的抓手
        bar = tk.Frame(self.shell, bg=BG)
        bar.pack(fill="x", padx=px(16), pady=(px(10), 0))

        title = tk.Label(bar, text=APP_TITLE, bg=BG, fg=TEXT,
                         font=("Microsoft YaHei UI", 9, "bold"))
        title.pack(side="left")

        close = tk.Label(bar, text="✕", bg=BG, fg=TEXT_DIM,
                         font=("Segoe UI", 9), cursor="hand2")
        close.pack(side="right")
        close.bind("<Button-1>", lambda e: self.hide_window())

        for w in (bar, title):
            w.bind("<Button-1>", self._drag_start)
            w.bind("<B1-Motion>", self._drag_move)

        head = tk.Frame(self.shell, bg=BG)
        head.pack(fill="x", padx=px(16), pady=(px(6), px(10)))

        self.headline = tk.Label(
            head, text="正在检测设备…", bg=BG, fg=TEXT_DIM,
            font=("Microsoft YaHei UI", 9), anchor="w",
        )
        self.headline.pack(side="left", fill="x", expand=True)

        self.btn = tk.Button(
            head, text="刷新", command=self.refresh,
            bg="#ffffff", fg=TEXT_DIM, activebackground="#eef2ff",
            activeforeground=ACCENT, relief="flat", bd=0,
            font=("Microsoft YaHei UI", 9), cursor="hand2",
            padx=px(10), pady=px(2),
        )
        self.btn.pack(side="right")

        self.body = tk.Frame(self.shell, bg=BG)
        self.body.pack(fill="both", expand=True, padx=px(16))

        self.empty = tk.Label(
            self.body, text="未发现狼蛛设备\n请确认 2.4G 接收器已插入",
            bg=BG, fg=TEXT_DIM, font=("Microsoft YaHei UI", 9), pady=px(20),
        )

        foot = tk.Frame(self.shell, bg=BG)
        foot.pack(fill="x", padx=px(16), pady=(0, px(12)))

        self.hint = tk.Label(
            foot,
            text="按需读取 · 设备睡着时一帧都不发，绝不影响它熄灯",
            bg=BG, fg=TEXT_DIM, font=("Microsoft YaHei UI", 8),
        )
        self.hint.pack(side="left")

        self.stamp = tk.Label(foot, text="", bg=BG, fg=TEXT_DIM,
                              font=("Microsoft YaHei UI", 8))
        self.stamp.pack(side="right")

    # -- 数据 ---------------------------------------------------------------
    def _preload(self) -> None:
        """用上次落盘的读数先把卡片填上，避免一开程序满屏 `--`。"""
        st = load_state()
        if not st:
            return
        self.empty.pack_forget()
        # 鼠标两个身份不会同时活着：有线档下不显示接收器那张卡
        wired = mouse_on_wire()
        for pid_s, item in st.items():
            try:
                pid = int(pid_s)
            except ValueError:
                continue
            if pid == MOUSE_PID and wired:
                continue
            meta = DEVICE_META.get(pid)
            if not meta or item.get("battery") is None:
                continue
            info = meta_for(pid)
            card = DeviceCard(self.body, info)
            card.pack(fill="x", pady=(0, px(10)))
            self.cards[pid] = card
            card.update_data(item["battery"], item.get("ok_at"))

    def _drain_queue(self) -> None:
        # 托盘回调不能直接碰 tkinter，排队到这里由主线程执行
        try:
            while True:
                self.ui_queue.get_nowait()()
        except queue.Empty:
            pass
        except Exception as exc:                    # noqa: BLE001
            log(f"托盘动作失败: {type(exc).__name__}: {exc}")

        got = False
        try:
            while True:
                data = self.queue.get_nowait()
                self._apply(data)
                got = True
        except queue.Empty:
            pass

        now = time.monotonic()
        if got:
            self._last_msg = now
        elif now - self._last_msg > 60.0:
            # 设备重连时 hidapi 偶尔会卡在调用里不返回，线程就哑了。
            # 换一个新线程继续，旧线程是 daemon，卡着也不影响退出。
            log("watchdog: 轮询超过 1 分钟无结果，重启读取线程")
            try:
                self.poller.stop()
            except Exception:
                pass
            self.poller = Poller(self.queue, self.monitor)
            self.poller.start()
            self._last_msg = now

        self.root.after(120, self._drain_queue)

    def _apply(self, data: dict) -> None:
        if "__error__" in data:
            self.stamp.configure(text="读取异常")
            return

        if not data:
            if not self.cards:
                self.empty.pack()
            else:
                for pid, card in self.cards.items():
                    card.update_missing()
                    self._last_state[pid] = False
            self.headline.configure(text="未发现设备", fg="#b45309")
            self.stamp.configure(text="设备已断开？")
            self._clear_meter(data)
            return

        if not self.cards:
            self.empty.pack_forget()

        now = time.time()
        fresh = 0
        newest = 0.0
        charging_n = 0
        full_n = 0
        wired_n = 0
        for pid, info in data.items():
            card = self.cards.get(pid)
            if card is None:
                card = DeviceCard(self.body, info)
                card.pack(fill="x", pady=(0, px(10)))
                self.cards[pid] = card
            ok_at = info.get("ok_at")
            charging = info.get("charging")
            dev_mode = info.get("mode")
            card.update_data(info["battery"], ok_at, charging, dev_mode,
                             bool(info.get("full")), bool(info.get("wire")))
            self._push_meter(pid, info, now)
            is_full = bool(info.get("full")) or bool(
                charging and (info.get("battery") or 0) >= 100)
            if is_full:
                full_n += 1
            elif charging and ok_at and now - ok_at < CHARGE_FRESH:
                charging_n += 1
            if dev_mode == "wired":
                wired_n += 1

            # "新鲜"才算在线：设备睡着但保留旧读数时，不能算在线
            limit = info.get("fresh", DEFAULT_FRESH)
            alive = (info["battery"] is not None and ok_at is not None
                     and now - ok_at < limit)
            if alive:
                fresh += 1
                newest = max(newest, ok_at)

            # 状态翻转是排查休眠问题的关键线索，单独记一行
            prev = self._last_state.get(pid)
            if prev is not None and prev != alive:
                log(f"state pid=0x{pid:04X} -> "
                    f"{'活动' if alive else '休眠'}")
            self._last_state[pid] = alive
        # 这一轮没枚举到的设备也要有反馈，否则卡片会冻在旧值上
        for pid, card in list(self.cards.items()):
            if pid not in data:
                # 鼠标的 2.4G / 有线是同一只鼠标的两个身份，换档时
                # 旧身份那张卡不该留着当"第二台设备"
                if pid in MOUSE_PIDS and any(
                        p in data for p in MOUSE_PIDS if p != pid):
                    card.destroy()
                    self.cards.pop(pid, None)
                    self._last_state.pop(pid, None)
                    continue
                card.update_missing()
                if self._last_state.get(pid) is not False:
                    log(f"state pid=0x{pid:04X} -> 未检测到")
                self._last_state[pid] = False
        self._clear_meter(data)
        self._place()

        total = len(data)
        if wired_n:
            rest = total - wired_n
            head = "键盘有线直连 · 读不到电量"
            self.headline.configure(
                text=(head if not rest else f"{head} · 其余 {rest} 台在线"),
                fg=WIRED_FG)
        elif charging_n or full_n:
            rest = total - charging_n - full_n
            if charging_n:
                head = f"{charging_n} 台设备充电中"
                if full_n:
                    head += f" · {full_n} 台已充满"
            else:
                head = f"{full_n} 台已充满"
                if not rest:
                    head += " · 可以拔线了"
            tail = "" if not rest else f" · 其余 {rest} 台休眠中"
            self.headline.configure(
                text=head + tail, fg=CHARGE_FG if charging_n else FULL_FG)
        elif fresh == total:
            self.headline.configure(text=f"{total} 个设备在线", fg=TEXT_DIM)
        elif fresh:
            self.headline.configure(
                text=f"{fresh}/{total} 个设备在线 · 其余休眠中", fg="#b45309")
        else:
            self.headline.configure(
                text="设备休眠中 · 按键或移动鼠标即刷新", fg="#b45309")

        if fresh:
            self.last_ok = newest
            self.stamp.configure(
                text=f"更新于 {time.strftime('%H:%M:%S', time.localtime(newest))}")
        elif self.last_ok:
            self.stamp.configure(
                text=f"最后成功 {time.strftime('%H:%M:%S', time.localtime(self.last_ok))}")
        else:
            self.stamp.configure(text="等待设备活动")

    def refresh(self) -> None:
        self.btn.configure(text="刷新中")
        self.root.after(600, lambda: self.btn.configure(text="刷新"))
        self.poller.trigger()

    def _on_close(self) -> None:
        if self._closing:
            return
        self._closing = True
        try:
            self.meter.stop()       # 任务栏胶囊先撤掉
        except Exception:
            pass
        try:
            self.tray.stop()        # 先把图标摘掉，别留个点不动的残影
        except Exception:
            pass
        self.poller.stop()
        log("==== 退出 ====")
        try:
            self.root.after(60, self.root.destroy)
        except Exception:
            pass

    def _place(self, force: bool = False) -> None:
        """贴到右下角、任务栏上方。

        用 `SPI_GETWORKAREA` 而不是 `winfo_screenheight`：后者把任务栏也算进去，
        窗口底边会被任务栏压住。
        """
        if self._placed and not force:
            return
        self._placed = True
        self.root.update_idletasks()
        w = max(px(400), self.root.winfo_reqwidth())
        h = self.root.winfo_reqheight()
        try:
            rect = wt.RECT()
            ctypes.windll.user32.SystemParametersInfoW(
                0x0030, 0, ctypes.byref(rect), 0)     # SPI_GETWORKAREA
            right, bottom = rect.right, rect.bottom
        except Exception:
            right = self.root.winfo_screenwidth()
            bottom = self.root.winfo_screenheight()
        x = max(0, right - w - px(16))
        y = max(0, bottom - h - px(14))
        self.root.geometry(f"{w}x{h}+{x}+{y}")

    def run(self) -> None:
        self.root.mainloop()


# --------------------------------------------------------------------------- #
_MUTEX = None


def acquire_single_instance() -> bool:
    """同一时间只允许一个实例。

    两个进程同时打开同一个接收器会互相抢输入报告 —— 一方发出的查询，
    应答可能被另一方读走，表现为"刚还好好的，突然读不到"。
    这个坑实测踩过，所以用命名互斥量直接挡住第二份。
    """
    global _MUTEX
    try:
        k32 = ctypes.windll.kernel32
        k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
        k32.CreateMutexW.restype = ctypes.c_void_p
        _MUTEX = k32.CreateMutexW(None, False, "Local\\AulaBatterySingleInstance")
        return k32.GetLastError() != 183  # ERROR_ALREADY_EXISTS
    except Exception:
        return True


def self_test() -> int:
    t0 = time.time()
    data = scan_once()
    print(f"扫描耗时 {time.time() - t0:.2f}s")
    if not data:
        print("未发现设备")
        return 1
    for pid, info in data.items():
        b = info["battery"]
        print(f"  PID 0x{pid:04X}  {info['name']:<14} {b if b is not None else '无应答'}")
    return 0


def main() -> int:
    if "--test" in sys.argv:
        return self_test()
    # 后台线程一旦抛异常会静默死掉（GUI 程序没控制台，什么都看不到），
    # 表现就是"界面冻结、日志停在半截"。挂个钩子把栈打进日志，
    # 下次再出问题能直接看到是哪一行。
    def _thread_hook(args) -> None:
        name = args.thread.name if args.thread else "?"
        log(f"线程 {name} 异常终止: {args.exc_type.__name__}: {args.exc_value}")
        try:
            import traceback
            for line in traceback.format_exception(
                    args.exc_type, args.exc_value, args.exc_traceback):
                for part in line.rstrip().splitlines():
                    log(f"  {part}")
        except Exception:
            pass

    threading.excepthook = _thread_hook
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:
            pass
    if not acquire_single_instance():
        # 已经在跑了：别再弹错误框，直接把那个隐藏的窗口叫出来。
        # 两份同时开还会互抢接收器应答，所以这里只做唤起、自己退出。
        log("已有实例在运行，唤起它的窗口")
        tray_mod.wake_existing()
        return 0
    log("==== 启动（RawInput 判断活动，按需查询） ====")
    App().run()
    return 0


if __name__ == "__main__":
    sys.exit(main())
