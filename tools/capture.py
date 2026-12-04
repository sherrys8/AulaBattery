"""
抓官方网页驱动的 WebHID 报文。

思路：用带调试端口的 Edge 打开 hub.aulacn.com，在页面加载前注入钩子，
包一层 HIDDevice 的 sendReport / sendFeatureReport / receiveFeatureReport
以及 inputreport 事件，把收发全部记到 window.__hidlog，再由本脚本轮询取回。

用法：
  python tools/capture.py                # 打开官方驱动，抓到 Ctrl+C
  python tools/capture.py --seconds 120  # 抓 2 分钟

之后在浏览器窗口里：点「选择设备」→ 选狼蛛 F75 → 进入设备信息页停留十几秒
（官方每 10 秒轮询一次电量，停一会儿就能抓到）。

注意：抓的是官方自己的报文，本脚本不向设备发送任何内容。
"""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket

HUB_URL = "https://hub.aulacn.com/checkDevice"
DEBUG_PORT = 9222

EDGE_CANDIDATES = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
]

HOOK_JS = r"""
(() => {
  if (window.__hidHooked) return;
  window.__hidHooked = true;
  window.__hidlog = window.__hidlog || [];
  const log = window.__hidlog;

  const push = (dir, kind, rid, data) => {
    try {
      log.push({
        t: Date.now(),
        dir: dir,
        kind: kind,
        rid: rid,
        data: Array.from(new Uint8Array(data || [])),
      });
    } catch (e) {}
  };

  const hookDevice = (d) => {
    if (!d || d.__hooked) return d;
    d.__hooked = true;
    try {
      d.addEventListener('inputreport', (e) => {
        push('in', 'input', e.reportId, new Uint8Array(e.data.buffer));
      });
    } catch (e) {}
    return d;
  };

  const install = () => {
    if (typeof HIDDevice === 'undefined') { setTimeout(install, 20); return; }
    const P = HIDDevice.prototype;
    const oSend = P.sendReport, oSendF = P.sendFeatureReport;
    const oGetF = P.getFeatureReport, oRecvF = P.receiveFeatureReport;

    P.sendReport = function (rid, data) { push('out', 'report', rid, data); return oSend.call(this, rid, data); };
    P.sendFeatureReport = function (rid, data) { push('out', 'feature', rid, data); return oSendF.call(this, rid, data); };
    P.getFeatureReport = async function (rid) { const r = await oGetF.call(this, rid); push('in', 'feature', rid, r); return r; };
    P.receiveFeatureReport = async function (rid) { const r = await oRecvF.call(this, rid); push('in', 'featrx', rid, r); return r; };

    if (navigator.hid) {
      const oReq = navigator.hid.requestDevice.bind(navigator.hid);
      navigator.hid.requestDevice = async (opts) => {
        const devs = await oReq(opts);
        (devs || []).forEach(hookDevice);
        return devs;
      };
      const oGet = navigator.hid.getDevices.bind(navigator.hid);
      navigator.hid.getDevices = async () => {
        const devs = await oGet();
        (devs || []).forEach(hookDevice);
        return devs;
      };
      oGet().then((devs) => (devs || []).forEach(hookDevice)).catch(() => {});
    }
  };
  install();
})();
"""


def find_browser() -> str | None:
    for path in EDGE_CANDIDATES:
        if os.path.isfile(path):
            return path
    return None


def wait_for_debugger(timeout: float = 20.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json/version", timeout=1):
                return True
        except Exception:
            time.sleep(0.3)
    return False


def get_page_target(timeout: float = 20.0) -> dict | None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{DEBUG_PORT}/json", timeout=2) as r:
                targets = json.load(r)
            pages = [t for t in targets if t.get("type") == "page"]
            if pages:
                return pages[0]
        except Exception:
            pass
        time.sleep(0.3)
    return None


class CDP:
    def __init__(self, ws_url: str):
        self.ws = websocket.create_connection(ws_url, timeout=15,
                                              suppress_origin=True)
        self._id = 0

    def call(self, method: str, params: dict | None = None):
        self._id += 1
        msg_id = self._id
        self.ws.send(json.dumps({"id": msg_id, "method": method,
                                 "params": params or {}}))
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            raw = self.ws.recv()
            if not raw:
                continue
            try:
                msg = json.loads(raw)
            except Exception:
                continue
            if msg.get("id") == msg_id:
                return msg.get("result", {})
        return {}

    def close(self):
        try:
            self.ws.close()
        except Exception:
            pass


def hexs(data) -> str:
    return " ".join(f"{b:02X}" for b in data) if data else "(空)"


def kill_previous(profile: str) -> None:
    """结束上一次用同一个临时配置目录启动的浏览器，避免端口/配置目录被占用。"""
    key = os.path.basename(profile)
    ps = (
        "Get-CimInstance Win32_Process -Filter \"Name='msedge.exe' or Name='chrome.exe'\" "
        f"| Where-Object {{ $_.CommandLine -like '*{key}*' }} "
        "| ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
    )
    try:
        subprocess.run(["powershell", "-NoProfile", "-Command", ps],
                       capture_output=True, timeout=20)
        time.sleep(1.0)
    except Exception:
        pass


def main() -> int:
    global DEBUG_PORT

    ap = argparse.ArgumentParser(description="抓取官方驱动的 WebHID 报文")
    ap.add_argument("--seconds", type=int, default=0, help="抓取时长，0 表示直到 Ctrl+C")
    ap.add_argument("--port", type=int, default=DEBUG_PORT)
    args = ap.parse_args()

    DEBUG_PORT = args.port

    browser = find_browser()
    if not browser:
        print("未找到 Edge / Chrome，无法抓包。")
        return 1

    profile = os.path.join(tempfile.gettempdir(), "aulacap_profile")
    kill_previous(profile)
    cmd = [
        browser,
        f"--remote-debugging-port={DEBUG_PORT}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-features=Translate",
        "about:blank",
    ]
    print(f"启动浏览器：{os.path.basename(browser)}")
    proc = subprocess.Popen(cmd)

    if not wait_for_debugger():
        print("调试端口未就绪，已退出。")
        proc.terminate()
        return 1

    target = get_page_target()
    if not target:
        print("没找到页面目标，已退出。")
        proc.terminate()
        return 1

    cdp = CDP(target["webSocketDebuggerUrl"])
    cdp.call("Page.enable")
    cdp.call("Runtime.enable")
    # 页面加载前注入钩子，确保抓到最初握手
    cdp.call("Page.addScriptToEvaluateOnNewDocument", {"source": HOOK_JS})
    cdp.call("Page.navigate", {"url": HUB_URL})

    print()
    print("=" * 72)
    print("浏览器已打开官方驱动。请在窗口里完成：")
    print("  1. 点「选择设备」，选中狼蛛 F75（键盘）")
    print("  2. 等它进入设备信息页，停留 15 秒左右")
    print("  3. 官方每 10 秒轮询一次电量，停一会儿就能抓到")
    print("抓包中……按 Ctrl+C 结束")
    print("=" * 72)
    print()

    seen = 0
    t0 = time.monotonic()
    out_dir = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "captures")
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, time.strftime("capture-%Y%m%d-%H%M%S.jsonl"))
    fp = open(out_path, "w", encoding="utf-8")
    print(f"报文同时写入 {out_path}\n")

    try:
        while True:
            time.sleep(0.4)
            try:
                res = cdp.call("Runtime.evaluate", {
                    "expression": "JSON.stringify(window.__hidlog||[])",
                    "returnByValue": True,
                })
            except Exception:
                # 页面被关闭 / 导航导致连接中断，收尾退出
                print("(调试连接已断开，抓包结束)")
                break
            raw = res.get("result", {}).get("value")
            if not raw:
                continue
            try:
                logs = json.loads(raw)
            except Exception:
                continue
            for entry in logs[seen:]:
                arrow = "<<" if entry["dir"] == "in" else ">>"
                kind = entry["kind"].upper()
                ts = time.strftime("%H:%M:%S", time.localtime(entry["t"] / 1000))
                print(f"[{ts}] {arrow} {kind:8s} rid=0x{entry['rid']:02X}  {hexs(entry['data'])}")
                fp.write(json.dumps(entry, ensure_ascii=False) + "\n")
            if len(logs) > seen:
                print(f"    (累计 {len(logs)} 条)")
            fp.flush()
            seen = len(logs)

            if args.seconds and time.monotonic() - t0 > args.seconds:
                break
    except KeyboardInterrupt:
        pass
    finally:
        fp.close()
        cdp.close()
        print(f"\n共捕获 {seen} 条报文，已保存到 {out_path}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
