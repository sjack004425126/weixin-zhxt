#!/usr/bin/env python3
"""微信开发者工具 CLI 调用包装器。

背景
----
开发者工具装在 ``D:\\Program Files (x86)\\Tencent\\微信web开发者工具``，
路径既含空格又含中文。Git Bash 直接调 ``./wechatide.cmd`` 会把参数拆坏
（报 ``'D:\\Program' 不是内部或外部命令``）。

本脚本用 Python 的 subprocess 正确处理引号，把 ``wechatide.cmd`` 的
stdout/stderr 原样透出，并透传退出码。

用法
----
    python scripts/wxcli.py -c Cursor check_wechatide_status --skill-version 0.3.11
    python scripts/wxcli.py -c Cursor simulator_screenshot --project <path> --path <out.png>
"""
from __future__ import annotations

import subprocess
import sys

DEVTOOLS = r"D:\Program Files (x86)\Tencent\微信web开发者工具"
CLI = DEVTOOLS + r"\wechatide.cmd"


def main() -> int:
    args = sys.argv[1:]
    if not args:
        print(__doc__)
        return 2

    cmd = [CLI] + args
    try:
        proc = subprocess.run(
            cmd,
            cwd=DEVTOOLS,
            shell=True,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
        )
    except Exception as e:  # pragma: no cover
        print(f"[wxcli] 调用失败: {e}", file=sys.stderr)
        return 1

    if proc.stdout:
        sys.stdout.write(proc.stdout)
    if proc.stderr:
        sys.stderr.write(proc.stderr)
    return proc.returncode


if __name__ == "__main__":
    sys.exit(main())
