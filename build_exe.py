# -*- coding: utf-8 -*-
"""把 src/app.py 打包成单文件 exe。

    python build_exe.py

需要带 tkinter 的 Python 3.12+。
产物：dist/AulaBattery.exe
"""

import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))


def main() -> int:
    try:
        import tkinter  # noqa: F401
    except ImportError:
        print("当前 Python 没有 tkinter，请用完整安装的 Python 运行本脚本")
        return 1

    try:
        import PyInstaller  # noqa: F401
    except ImportError:
        print("缺少 PyInstaller，请先：python -m pip install pyinstaller")
        return 1

    # 图标要打进包里：窗口图标 + 托盘图标 + 任务栏胶囊用的设备/闪电图标
    datas: list[str] = []
    for name in ("icon.ico", "tray.ico", "keyboard.png", "mouse.png",
                 "flash.png"):
        path = os.path.join(HERE, "assets", name)
        if os.path.exists(path):
            datas += ["--add-data", f"{path}{os.pathsep}assets"]

    cmd = [
        sys.executable, "-m", "PyInstaller",
        "--noconfirm", "--onefile", "--windowed",
        "--name", "AulaBattery",
        "--icon", os.path.join(HERE, "assets", "icon.ico"),
        *datas,
        "--distpath", os.path.join(HERE, "dist"),
        "--workpath", os.path.join(HERE, "build"),
        "--specpath", os.path.join(HERE, "build"),
        os.path.join(HERE, "src", "app.py"),
    ]
    print(" ".join(cmd))
    rc = subprocess.run(cmd).returncode
    if rc != 0:
        return rc

    # 把产物复制到项目根目录，方便直接双击
    src = os.path.join(HERE, "dist", "AulaBattery.exe")
    dst = os.path.join(HERE, "AulaBattery.exe")
    try:
        shutil.copy2(src, dst)
        print(f"已复制到 {dst}")
    except PermissionError:
        print("复制失败：根目录的 AulaBattery.exe 正在运行。"
              "先关掉它（或 taskkill /IM AulaBattery.exe /F）再重跑本脚本。")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
