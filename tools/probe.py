"""
诊断工具：列出本机全部 HID 接口，重点展开狼蛛(0x3554)设备的用途页与报告长度。

在协议摸底阶段用这个，不要用它读电量（读电量用 src/battery.py）。

用法：
  python tools/probe.py
"""

from __future__ import annotations

import os
import sys

import hid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "src"))
from hid_desc import parse_report_descriptor  # noqa: E402

AULA_VID = 0x3554

PAGE_HINT = {
    0x0001: "标准桌面",
    0x000C: "消费类控制",
    0xFF02: "厂商自定义（协议通道）",
    0xFF03: "厂商自定义（通知）",
    0xFF04: "厂商自定义（配置/特征）",
    0xFF05: "厂商自定义（备用）",
}


def main() -> int:
    devices = hid.enumerate()
    print(f"本机 HID 接口共 {len(devices)} 个\n")

    grouped: dict[tuple[int, int], list[dict]] = {}
    for d in devices:
        grouped.setdefault((d["vendor_id"], d["product_id"]), []).append(d)

    for (vid, pid), items in sorted(grouped.items()):
        head = items[0]
        is_aula = vid == AULA_VID
        tag = "   ← 狼蛛 AULA" if is_aula else ""
        print(f"[{vid:04X}:{pid:04X}] {head.get('product_string') or '(无产品名)'}"
              f" / {head.get('manufacturer_string') or '(无厂商)'}{tag}")

        for it in sorted(items, key=lambda x: (x.get("interface_number", -1),
                                               x.get("usage_page", 0),
                                               x.get("usage", 0))):
            page = it.get("usage_page", 0)
            hint = PAGE_HINT.get(page, "")
            print(f"   if{it.get('interface_number'):<2} "
                  f"usagePage=0x{page:04X} usage=0x{it.get('usage', 0):02X}  {hint}")

            if not is_aula:
                continue
            # 只有狼蛛设备才展开描述符
            try:
                dev = hid.device()
                dev.open_path(it["path"])
                desc = bytes(dev.get_report_descriptor())
                dev.close()
            except Exception as e:
                print(f"        读取描述符失败: {e}")
                continue

            for rs in parse_report_descriptor(desc):
                parts = []
                if rs.input_bytes:
                    parts.append(f"输入 {rs.input_bytes}B")
                if rs.output_bytes:
                    parts.append(f"输出 {rs.output_bytes}B")
                if rs.feature_bytes:
                    parts.append(f"特征 {rs.feature_bytes}B")
                print(f"        Report ID 0x{rs.report_id:02X}: " + " / ".join(parts))
        print()

    return 0


if __name__ == "__main__":
    sys.exit(main())
