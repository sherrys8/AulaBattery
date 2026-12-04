"""用 Chrome 打开官方驱动，读取页面上显示的电量百分比。

首次运行可能需要在窗口里点一次设备（WebHID 授权按浏览器配置保存，
之后会自动连接）。脚本会自动点击设备卡片并持续轮询页面上的百分比。
"""
import json
import os
import re
import subprocess
import sys
import tempfile
import time
import urllib.request

import websocket

CANDIDATES = [
    r"C:\Program Files\Google\Chrome Beta\Application\chrome.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    os.path.join(
        os.environ.get("LOCALAPPDATA", os.path.expanduser("~\\AppData\\Local")),
        "ms-playwright", "chromium-1254", "chrome-win64", "chrome.exe",
    ),
]

PORT = 9225
PROFILE = os.path.join(tempfile.gettempdir(), "aulachrome_profile")

READ_JS = r"""
(() => {
  const out = {path: location.pathname, pct: null, all: [], text: ''};
  for (const el of document.querySelectorAll('*')) {
    if (el.children.length) continue;
    const t = (el.textContent || '').trim();
    if (!t || t.length > 10) continue;
    if (/%/.test(t)) out.all.push(t);
    const m = t.match(/^(\d{1,3})\s*%$/);
    if (m) out.pct = Number(m[1]);
  }
  out.text = (document.body.innerText || '').replace(/\n{2,}/g, '\n').slice(0, 800);
  return JSON.stringify(out);
})()
"""

CLICK_JS = r"""
(() => {
  const hit = [...document.querySelectorAll('*')].find(
    e => e.children.length === 0 && /^F75/.test(e.textContent.trim()));
  if (!hit) return 'no-card';
  let n = hit;
  for (let i = 0; i < 5 && n; i++) { n.click(); n = n.parentElement; }
  return 'clicked';
})()
"""


def find_browser() -> str | None:
    for p in CANDIDATES:
        if os.path.isfile(p):
            return p
    return None


def cdp_eval(ws, expr, msg_id=1):
    ws.send(json.dumps({"id": msg_id, "method": "Runtime.evaluate",
                        "params": {"expression": expr, "returnByValue": True}}))
    for _ in range(60):
        m = json.loads(ws.recv())
        if m.get("id") == msg_id:
            return m.get("result", {}).get("result", {}).get("value")
    return None


def read_once(port: int) -> dict | None:
    """每轮重新连接，避免页面导航导致长连接断开。"""
    try:
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3))
    except Exception:
        return None
    pages = [t for t in targets if t["type"] == "page" and "aulacn" in t.get("url", "")]
    if not pages:
        return None
    try:
        ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"],
                                         timeout=8, suppress_origin=True)
    except Exception:
        return None
    try:
        raw = cdp_eval(ws, READ_JS, 1)
    except Exception:
        return None
    finally:
        try:
            ws.close()
        except Exception:
            pass
    if not raw:
        return None
    try:
        return json.loads(raw)
    except Exception:
        return None


def click_card(port: int) -> str:
    try:
        targets = json.load(urllib.request.urlopen(f"http://127.0.0.1:{port}/json", timeout=3))
        pages = [t for t in targets if t["type"] == "page" and "aulacn" in t.get("url", "")]
        if not pages:
            return "no-page"
        ws = websocket.create_connection(pages[0]["webSocketDebuggerUrl"],
                                         timeout=8, suppress_origin=True)
        try:
            return cdp_eval(ws, CLICK_JS, 2) or "no-result"
        finally:
            ws.close()
    except Exception as e:
        return f"error:{e}"


def main() -> int:
    browser = find_browser()
    if not browser:
        print("未找到 Chrome")
        return 1
    print("使用:", browser)

    subprocess.Popen([
        browser,
        f"--remote-debugging-port={PORT}",
        f"--user-data-dir={PROFILE}",
        "--no-first-run", "--no-default-browser-check",
        "--window-size=1700,1000",
        "https://hub.aulacn.com/checkDevice",
    ])

    for _ in range(60):
        try:
            urllib.request.urlopen(f"http://127.0.0.1:{PORT}/json/version", timeout=1)
            break
        except Exception:
            time.sleep(0.4)

    time.sleep(10)
    print("窗口已打开。如果页面停在设备列表，请点一下 F75。\n")

    deadline = time.monotonic() + 150
    clicked = False
    last_pct = None
    while time.monotonic() < deadline:
        data = read_once(PORT)
        if data is None:
            time.sleep(3)
            continue

        if data.get("pct") is None and not clicked and "checkDevice" in data.get("path", ""):
            print("自动点击设备卡片:", click_card(PORT))
            clicked = True
            time.sleep(8)
            continue

        if data.get("pct") is not None and data["pct"] != last_pct:
            last_pct = data["pct"]
            print(f"[{time.strftime('%H:%M:%S')}] 页面显示电量 = {data['pct']}%  路径={data['path']}")
            cap = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                               "..", "captures", "hub_battery.txt")
            os.makedirs(os.path.dirname(cap), exist_ok=True)
            with open(cap, "a", encoding="utf-8") as fp:
                fp.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')}\t{data['pct']}\n")
        time.sleep(3)

    print("\n结束。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
