"""
狼蛛 (AULA) 无线外设电量读取 —— 2.4G 接收器直读。

目前已实测确认：
  · 鼠标 V3 Pro（接收器 3554:FB35 "Compx"）：Compx 16 字节帧，命令 0x04 返回
    电量 + 充电标志 + 毫伏电压（详见 MOUSE_FLAG_CHARGING 处的对照实验）
  · 键盘 F75（接收器 3554:FA09 "CX"）：19 字节帧，命令 0x4A 返回电量 + 充电标志

用法：
  python src/battery.py                # 读一次
  python src/battery.py --json         # JSON 输出
  python src/battery.py --watch 30     # 每 30 秒读一次
  python src/battery.py --verbose      # 打印收发原始报文

注意：2.4G 设备空闲会休眠，休眠时不回应答。读不到时请先动一下鼠标 / 敲一下键盘。
"""

from __future__ import annotations

import argparse
import json
import os
import sys
import time

import hid

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from hid_desc import parse_report_descriptor  # noqa: E402

AULA_VID = 0x3554
PROTOCOL_USAGE_PAGE = 0xFF02
PROTOCOL_USAGE = 0x02

# 键盘切到「有线」档之后，完全换了身份：不再走 3554:FA09 接收器，
# 而是作为一个独立的 USB 键盘出现 —— 258A:010C "Gaming Keyboard"（BY Tech）。
# 实测（2026-12-03）：
#   · 接收器还在，但一问三不应（射频链路已断）
#   · 按键的 RawInput 来源从 PID_FA09 变成 PID_010C
#   · 厂商集合在 usage_page 0xFF00，报文格式与 2.4G 完全不同（无 19 字节通道），
#     所以有线模式下读不到电量，只能确认"有线连接"
WIRED_VID = 0x258A
WIRED_PID = 0x010C

# 鼠标切到「有线」档时换了 PID，但**协议一模一样**（2026-12-04 实测）：
#   · 2.4G：接收器 3554:FB35 "2.4G Wireless 8K Receiver"
#   · 有线：鼠标本体 3554:FB36 "2.4G Dual Mode Mouse"
# 两者的厂商接口都是 usage_page 0xFF02、Report ID 0x08、16 字节收发，
# 命令 0x04 同样回 `08 04 00 00 00 02 <电量> <标志> <电压高> <电压低>`。
# 有线实测：95% / 标志 0x01（USB 供电，一直在充）/ 4185mV。
#
# 注意：切有线后接收器 FB35 仍然枚举得到，但射频链路已经不走它了，
# 界面上不能同时显示这两台 —— 见 app.Poller.attach 的处理。
MOUSE_PID_WIFI = 0xFB35
MOUSE_PID_WIRED = 0xFB36


def wired_keyboard_present() -> bool:
    """有线档的键盘是不是插着（存在即枚举出来了）。"""
    try:
        return any(True for _ in hid.enumerate(WIRED_VID, WIRED_PID))
    except Exception:
        return False

# Compx 命令（来自 cobanov/atkctl docs/PROTOCOL.md，已在 FB35 上实测）
CMD_BATTERY = 0x04
CMD_ONLINE = 0x03
CMD_CHARGING = 0x0F      # 本机固件不支持：只回 status=0x01 的空包，别用它判充电
CMD_CONN_TYPE = 0x1A
CMD_RECEIVER_VER = 0x1D

# 鼠标 0x04 应答的真实结构（2026-12-03 三轮对照实测定稿）：
#   08 04 00 00 00 02 <电量> <标志> <电压高> <电压低> ...
#   · 帧里声明的长度只有 2，但后面还跟着两个字节 —— 是 16 位毫伏电压，
#     大端，实测 4133 ~ 4179mV，与电量对得上（满电 4.1V 级）
#   · 标志字节与电压严格同向：充电时 0x01 且电压偏高；不充电恒为 0x00
#
# 对照实验（同一晚，只有"在不在充电仓上"这一个变量）：
#   桌上晃着、未充电 : bat=100% d1=0x00 v=4133~4143mV  （连续 20 秒无例外）
#   放回充电仓、点键 : bat= 95% d1=0x01 v=4164~4174mV
#   放回充电仓（充满）：bat=100% d1=0x00 v=4143~4148mV  ← 充电器歇了，读数与"未充电"完全一样
#
# 所以 d1 == 0x01 是"正在充电"，但它是**脉冲式**的：充电器到 100% 附近会
# 周期性暂停（实测每 8 秒左右翻转一次，暂停期最长观测到 50 秒以上）。
# 判"拔线"必须留迟滞，不能一见 0x00 就改判，否则界面会跟着充电器一起抖。
MOUSE_FLAG_CHARGING = 0x01


def mouse_is_charging(flag: int | None) -> bool:
    """标志字节 bit0 表示"充电器此刻在供电"。None / 未知一律当作未充电。"""
    return bool(flag) and bool(flag & MOUSE_FLAG_CHARGING)

# HFD 命令（官方网页驱动，用于 Sonix 系键盘）
HFD_GET_DEVICE_INFO = 0x10
HFD_DEVICE_INFO_SIZE = 56
HFD_COMM_START = 0x01

# 键盘 F75（19 字节帧，抓包确认的实际命令）
KB_QUERY_STATUS = 0x05
KB_QUERY_BATTERY = 0x4A

# 0x4A 应答是 `4A 01 00 02 <电量> <标志>`，标志字节的位含义（2026-12-03 实测）：
#   0x01 = 未插线，纯电池供电
#   0x10 = 已插线，充电中
# 插拔瞬间即翻转（22:46:19 拔线，标志 0x10 → 0x01，窗口 < 2 秒）。
# 状态块 0x05 里的字节全程不变，别指望它。
KB_FLAG_CHARGING = 0x10


def kb_is_charging(flag: int | None) -> bool:
    """标志字节里 bit4 表示"正在充电"。None / 未知一律当作未充电。"""
    return bool(flag) and bool(flag & KB_FLAG_CHARGING)

# 只有这些命令代表"用户真的在操作键盘"，可以用来判断它醒着。
# 实测（1158 条抓包 + 75 秒被动监听）：
#   0x41 按键矩阵上报 —— 一按键就连续推，空闲时一帧都没有（判断活动的唯一可靠信号）
#   0x05 状态块       —— 上电/切换连接时推
#   0x44 灯效配置     —— 唤醒时推一次
#   0x0A / 0x4A       —— 应答残留与积压帧，键盘睡着时也会冒出来，绝不能当活动信号
KB_ACTIVITY_CMDS = (0x41, 0x05, 0x44)

KB_FRAME_LEN = 19

CONN_TYPE_TEXT = {
    0: "接收器 1K", 1: "接收器 4K", 2: "有线 1K", 3: "有线 8K",
    4: "接收器 2K", 5: "接收器 8K", 6: "有线 2K", 7: "有线 4K",
}


def hexs(data) -> str:
    return " ".join(f"{b:02X}" for b in data) if data else "(空)"


class HidError(Exception):
    pass


# --------------------------------------------------------------------------- #
# 协议帧
# --------------------------------------------------------------------------- #
def build_compx(cmd: int, report_id: int, frame_len: int = 16,
                addr: int = 0, data: bytes = b"") -> bytes:
    """Compx 帧：命令(1) 状态(1) 地址(2,大端) 长度(1) 数据(N) ... 校验(1)。

    校验：含 Report ID 在内整帧求和 ≡ 0x55 (mod 256)。
    frame_len 是数据部分长度（不含 Report ID）。
    """
    frame = bytearray(frame_len)
    frame[0] = cmd
    frame[1] = 0x00
    frame[2] = (addr >> 8) & 0xFF
    frame[3] = addr & 0xFF
    frame[4] = len(data)
    frame[5:5 + len(data)] = data[: frame_len - 6]
    frame[frame_len - 1] = (0x55 - (report_id + sum(frame[: frame_len - 1]))) & 0xFF
    return bytes([report_id]) + bytes(frame)


def build_kb(cmd: int, report_id: int, frame_len: int = 19,
             addr: int = 0, length: int = 0) -> bytes:
    """键盘 19 字节帧：命令(1) 状态(1) 地址(2,大端) 长度(1) 数据(13) 校验(1)。

    校验实测为 `sum(bytes[0..17]) & 0xFF`，与鼠标的 0x55 规则不同。
    """
    frame = bytearray(frame_len)
    frame[0] = cmd
    frame[1] = 0x01
    frame[2] = (addr >> 8) & 0xFF
    frame[3] = addr & 0xFF
    frame[4] = length & 0xFF
    frame[frame_len - 1] = sum(frame[: frame_len - 1]) & 0xFF
    return bytes([report_id]) + bytes(frame)


def parse_kb(report: bytes) -> dict | None:
    """解析键盘应答。

    report[0] 是 Report ID，之后才是帧，帧结构：
        [0]=命令 [1]=状态 [2]=序号/行号 [3]=数据长度 [4..]=数据 ... [18]=校验
    """
    if len(report) < 5:
        return None
    body = report[1:]
    length = body[3]
    return {
        "cmd": body[0],
        "status": body[1],
        "index": body[2],
        "len": length,
        "data": list(body[4:4 + length]),
    }


def is_kb_activity(report: bytes, report_id: int = 0x13) -> bool:
    """这一帧能否证明键盘此刻醒着。

    只有按键矩阵等主动上报才算；电量应答、积压帧一律不算 ——
    否则键盘睡着时读到一条残留帧，就会误判成"醒着"去戳它，
    既拿不到数据，又可能把它从浅睡里捅醒。
    """
    if not report or len(report) < 2:
        return False
    if report_id and report[0] != report_id:
        return False
    return report[1] in KB_ACTIVITY_CMDS


def build_hfd(cmd: int, report_id: int, frame_len: int,
              length: int, addr: int = 0, is_last: bool = True) -> bytes:
    """HFD 请求帧：0xAA 命令 长度 地址(2) 保留 是否末包 保留 [数据...]"""
    frame = bytearray(frame_len)
    frame[0] = 0xAA
    frame[1] = cmd
    frame[2] = length & 0xFF
    frame[3] = addr & 0xFF
    frame[4] = (addr >> 8) & 0xFF
    frame[6] = 0x01 if is_last else 0x00
    return bytes([report_id]) + bytes(frame)


# --------------------------------------------------------------------------- #
# 设备
# --------------------------------------------------------------------------- #
class AulaDevice:
    def __init__(self, info: dict):
        self.info = info
        self.path = info["path"]
        self.pid = info["product_id"]
        self.name = info.get("product_string") or f"PID {self.pid:04X}"
        self.manufacturer = info.get("manufacturer_string") or ""
        self.report_id = 0x00
        self.in_len = 0
        self.out_len = 0
        self.feature_len = 0
        self._dev = None
        self.last_error: str | None = None

    # -- 会话 ---------------------------------------------------------------
    def open(self):
        dev = hid.device()
        dev.open_path(self.path)
        try:
            desc = bytes(dev.get_report_descriptor())
            for rs in parse_report_descriptor(desc):
                self.report_id = rs.report_id
                self.in_len = rs.input_bytes
                self.out_len = rs.output_bytes
                self.feature_len = rs.feature_bytes
                break
        except Exception:
            pass
        self._dev = dev
        return self

    def close(self):
        if self._dev:
            try:
                self._dev.close()
            except Exception:
                pass
            self._dev = None

    def __enter__(self):
        return self.open()

    def __exit__(self, *exc):
        self.close()

    # -- 收发 ---------------------------------------------------------------
    def transact(self, packet: bytes, timeout_ms: int = 600, retries: int = 2,
                 verbose: bool = False, expect: int | None = None) -> bytes | None:
        """写一帧并等一帧应答。写成功但无应答时重试（设备可能刚被唤醒）。

        expect 给定时只认"命令字对得上"的那一帧：接收器会顺手把设备主动
        推上来的事件帧（0x0A）一起丢给上层，不筛的话会把事件帧的数据段
        当成电量读出来（实测读到过一次 0%）。
        """
        if not self._dev:
            raise HidError("设备未打开")

        for _ in range(retries + 1):
            try:
                self._dev.write(packet)
            except Exception as e:
                self.last_error = f"write: {e}"
                if verbose:
                    print(f"      写入失败: {e}")
                continue
            self.last_error = None
            if verbose:
                print(f"      TX {hexs(packet)}")

            deadline = time.monotonic() + timeout_ms / 1000
            while time.monotonic() < deadline:
                try:
                    report = self._dev.read(64, 120)
                except Exception:
                    continue
                if not report:
                    continue
                if verbose:
                    print(f"      RX {hexs(report)}")
                # 回显帧（内容全零）不算应答
                if self._is_echo(report):
                    continue
                if expect is not None and (len(report) < 2 or report[1] != expect):
                    continue
                return bytes(report)
        return None

    def _is_echo(self, report: bytes) -> bool:
        """接收器会把不认识的写操作回显回来，数据段全零。这类帧没有信息量。"""
        if len(report) < 6:
            return True
        if self.report_id and report[0] != self.report_id:
            return True
        return all(b == 0 for b in report[2:len(report) - 1])

    def _collect(self, packet: bytes, window_ms: int = 400,
                 verbose: bool = False) -> list[bytes]:
        """写一帧，在时间窗内收集所有输入报告（不做回显过滤）。"""
        if not self._dev:
            raise HidError("设备未打开")
        try:
            self._dev.write(packet)
        except Exception as e:
            self.last_error = f"write: {e}"
            if verbose:
                print(f"      写入失败: {e}")
            return []
        self.last_error = None
        if verbose:
            print(f"      TX {hexs(packet)}")

        frames: list[bytes] = []
        deadline = time.monotonic() + window_ms / 1000
        while time.monotonic() < deadline:
            try:
                report = self._dev.read(64, 80)
            except Exception:
                continue
            if not report:
                continue
            if verbose:
                print(f"      RX {hexs(report)}")
            frames.append(bytes(report))
        return frames

    def read_raw(self, timeout_ms: int = 150) -> bytes | None:
        """只读一次，**绝不写入**。

        用于判断设备是否醒着：设备醒着时会自己推帧（按键、状态变化），
        完全睡着时这个接口上一个字节都不会来 —— 此时返回 None，属正常。

        注意区分两种"没数据"：
          · 超时返回 None —— 设备在睡，一切正常
          · 抛 HidError    —— 句柄本身坏了（接收器重插/USB 挂起），必须重开
        """
        if not self._dev:
            raise HidError("设备未打开")
        try:
            report = self._dev.read(64, timeout_ms)
        except Exception as e:
            self.last_error = f"read: {e}"
            raise HidError(str(e)) from e
        self.last_error = None
        return bytes(report) if report else None

    def _drain(self, window_ms: int = 250) -> None:
        """排空输入缓冲区里积压的旧帧。

        键盘会周期性推送状态帧，不排空的话会读到几分钟前的旧值 ——
        这是本项目踩过的坑：曾把积压帧逐条排出误判为"数值每秒在变"。
        """
        deadline = time.monotonic() + window_ms / 1000
        while time.monotonic() < deadline:
            try:
                if not self._dev.read(64, 30):
                    break
            except Exception:
                break

    # -- 读取 ---------------------------------------------------------------
    def _read_keyboard(self, result: dict, verbose: bool) -> None:
        """键盘 19 字节帧：用命令 0x4A 读电量。

        应答形如 `4A 01 00 02 <电量> <标志> …`，即 data = [电量, 标志]。
        已与官方驱动显示值逐字节对照确认（官方显示 83% 时读数为 0x53）。
        标志字节 0x10 = 充电中，0x01 = 未插线（见 KB_FLAG_CHARGING）。
        """
        self._drain()
        reply = None
        for _ in range(3):
            for frame in self._collect(build_kb(KB_QUERY_BATTERY, self.report_id,
                                               KB_FRAME_LEN),
                                       window_ms=400, verbose=verbose):
                parsed = parse_kb(frame)
                if parsed and parsed["cmd"] == KB_QUERY_BATTERY and parsed["len"] >= 1:
                    reply = parsed
            if reply:
                break

        if not reply:
            result["error"] = "无应答（请先敲一下键盘唤醒）"
            return

        result["battery"] = reply["data"][0]
        result["online"] = True
        if len(reply["data"]) >= 2:
            # 实测：0x10 = 插线充电中，0x01 = 未插线
            result["link_flag"] = reply["data"][1]
            result["charging"] = kb_is_charging(reply["data"][1])
            result["conn_type"] = None

    def read_battery(self, verbose: bool = False) -> dict:
        result = {
            "name": self.name,
            "pid": f"0x{self.pid:04X}",
            "manufacturer": self.manufacturer,
            "report_id": f"0x{self.report_id:02X}",
            "frame_len": self.out_len,
            "battery": None,
            "charging": None,
            "voltage": None,
            "online": None,
            "conn_type": None,
            "receiver_version": None,
            "error": None,
        }

        if self.out_len < 6:
            result["error"] = "该接口没有可用的输出报告"
            return result

        # 策略一：Compx（16 字节帧）—— 鼠标已验证
        if self.out_len == 16:
            reply = self.transact(build_compx(CMD_BATTERY, self.report_id, 16),
                                  verbose=verbose, expect=CMD_BATTERY)
            if reply and len(reply) >= 7:
                result["battery"] = reply[6]
                result["online"] = True
                # data[1] 是充电标志（见 MOUSE_FLAG_CHARGING 处的对照实验）
                if len(reply) >= 8 and reply[5] >= 2:
                    result["charging"] = mouse_is_charging(reply[7])
                # 帧尾还塞了一个 16 位大端毫伏值，虽然不在声明的长度里
                if len(reply) >= 10:
                    result["voltage"] = reply[8] << 8 | reply[9]

            conn = self.transact(build_compx(CMD_CONN_TYPE, self.report_id, 16),
                                 verbose=verbose)
            if conn and len(conn) >= 6:
                result["conn_type"] = conn[6] if conn[5] else None

            ver = self.transact(build_compx(CMD_RECEIVER_VER, self.report_id, 16),
                                verbose=verbose)
            if ver and len(ver) >= 8 and ver[5] >= 2:
                result["receiver_version"] = f"{ver[6]}.{ver[7]:02d}"

        # 策略二：键盘 19 字节帧（抓包确认的协议）
        elif self.out_len == KB_FRAME_LEN:
            self._read_keyboard(result, verbose)

        # 策略三：HFD（Sonix 系键盘，56 字节设备信息里含电量）
        elif self.out_len >= 8:
            payload_size = self.out_len - 8
            if payload_size > 0:
                self.transact(build_hfd(HFD_COMM_START, self.report_id, self.out_len, 0),
                              timeout_ms=300, retries=0, verbose=verbose)
                packets = max(1, -(-HFD_DEVICE_INFO_SIZE // payload_size))
                data = b""
                for i in range(packets):
                    addr = i * payload_size
                    length = (HFD_DEVICE_INFO_SIZE - addr
                              if i == packets - 1 else payload_size)
                    reply = self.transact(
                        build_hfd(HFD_GET_DEVICE_INFO, self.report_id, self.out_len,
                                  length, addr, i == packets - 1),
                        timeout_ms=400, retries=1, verbose=verbose)
                    if reply is None:
                        break
                    body = reply[2:]  # 去掉 Report ID 与命令字
                    data += body[:payload_size]
                if len(data) >= 19:
                    result["battery"] = data[17]
                    charge_status = data[18]
                    result["charging"] = charge_status in (1, 2)
                    result["online"] = True

        if result["battery"] is None and result["error"] is None:
            result["error"] = "无应答（设备可能已休眠，请先操作一下该设备）"
        return result


def find_aula_devices() -> list[AulaDevice]:
    """按 (pid, 协议接口) 归并，每个物理设备返回一个条目。"""
    seen = set()
    devices = []
    for info in hid.enumerate():
        if info["vendor_id"] != AULA_VID:
            continue
        if info.get("usage_page") != PROTOCOL_USAGE_PAGE:
            continue
        key = info["product_id"]
        if key in seen:
            continue
        seen.add(key)
        devices.append(AulaDevice(info))
    return devices


def format_line(r: dict) -> str:
    if r["battery"] is None:
        line = f"  ? {r['name']:<28} {r.get('error', '')}"
        for raw in r.get("raw_replies", []):
            line += f"\n      {raw}"
        return line

    pct = r["battery"]
    bar_len = 20
    filled = max(0, min(bar_len, round(pct / 100 * bar_len)))
    bar = "█" * filled + "░" * (bar_len - filled)

    flags = []
    if r["charging"]:
        flags.append("充电中")
    if r["online"]:
        flags.append("已连接")
    if r["conn_type"] is not None:
        flags.append(CONN_TYPE_TEXT.get(r["conn_type"], f"类型{r['conn_type']}"))
    if r["receiver_version"]:
        flags.append(f"接收器 {r['receiver_version']}")

    return (f"  {r['name']:<28} {bar} {pct:3d}%"
            + ("  " + " · ".join(flags) if flags else ""))


def main() -> int:
    ap = argparse.ArgumentParser(description="读取狼蛛无线设备电量")
    ap.add_argument("--json", action="store_true", help="以 JSON 输出")
    ap.add_argument("--watch", type=int, metavar="秒", help="持续轮询")
    ap.add_argument("--verbose", action="store_true", help="打印原始报文")
    args = ap.parse_args()

    def once() -> list[dict]:
        results = []
        for dev in find_aula_devices():
            try:
                with dev:
                    results.append(dev.read_battery(verbose=args.verbose))
            except Exception as e:
                results.append({
                    "name": dev.name, "pid": f"0x{dev.pid:04X}",
                    "battery": None, "error": f"打开失败: {e}",
                })
        return results

    if args.watch:
        try:
            while True:
                results = once()
                if args.json:
                    print(json.dumps(results, ensure_ascii=False))
                else:
                    print(f"\n[{time.strftime('%H:%M:%S')}]")
                    for r in results:
                        print(format_line(r))
                time.sleep(args.watch)
        except KeyboardInterrupt:
            return 0

    results = once()
    if args.json:
        print(json.dumps(results, ensure_ascii=False, indent=2))
    else:
        print("狼蛛无线设备电量")
        print("=" * 66)
        if not results:
            print("  未发现 0x3554 的狼蛛设备")
        for r in results:
            print(format_line(r))
        print()
    return 0


if __name__ == "__main__":
    sys.exit(main())
