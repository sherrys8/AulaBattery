"""
HID 报告描述符解析 —— 从原始字节里取出 Report ID / 输入长度 / 输出长度。

狼蛛(0x3554)这批接收器的报告长度并不统一，实测：
  F75 键盘接收器 FA09 : reportId=0x13, 19 字节
  V3 Pro 鼠标接收器 FB35: reportId=0x08, 16 字节
写死 64 字节是错的，必须按描述符来。
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass
class ReportSet:
    report_id: int = 0
    input_bytes: int = 0
    output_bytes: int = 0
    feature_bytes: int = 0


def parse_report_descriptor(desc: bytes) -> list[ReportSet]:
    """解析 HID Report Descriptor，返回每个 Report ID 的报告长度。

    只实现本项目需要的最小集合：Report ID / Report Size / Report Count /
    Input / Output / Feature。其余条目按长度跳过。
    """
    reports: dict[int, ReportSet] = {}
    report_id = 0
    report_size = 0
    report_count = 0

    i = 0
    n = len(desc)
    while i < n:
        prefix = desc[i]
        if prefix == 0xFE:  # 长条目，本项目用不到
            if i + 2 >= n:
                break
            size = desc[i + 1]
            i += 3 + size
            continue

        size_code = prefix & 0x03
        size = 4 if size_code == 3 else size_code
        tag = (prefix >> 4) & 0x0F
        item_type = (prefix >> 2) & 0x03
        data = desc[i + 1 : i + 1 + size]
        value = int.from_bytes(data, "little") if data else 0

        if item_type == 0x1:  # Global
            if tag == 0x8:  # Report ID
                report_id = value
                reports.setdefault(report_id, ReportSet(report_id=report_id))
            elif tag == 0x7:  # Report Size（位）
                report_size = value
            elif tag == 0x9:  # Report Count
                report_count = value
        elif item_type == 0x0:  # Main
            if tag in (0x8, 0x9, 0xB):  # Input / Output / Feature
                total = (report_size * report_count + 7) // 8
                rs = reports.setdefault(report_id, ReportSet(report_id=report_id))
                if tag == 0x8:
                    rs.input_bytes += total
                elif tag == 0x9:
                    rs.output_bytes += total
                else:
                    rs.feature_bytes += total

        i += 1 + size

    return [r for r in reports.values() if r.input_bytes or r.output_bytes or r.feature_bytes]
