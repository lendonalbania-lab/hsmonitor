#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 outputs/card.html 截图为钉钉 image 消息可接受的 PNG。

钉钉自定义机器人 image 消息对 base64 内容有 20000 bytes 上限，
本脚本从较高分辨率开始，逐步降低 device scale factor，直到
base64 长度 <= LIMIT（默认 18000，留足余量），确保任何内容
（状态切换、未确认信号等多行文字）都能塞进限制内。

纯标准库实现。用法：
  python screenshot.py                       # 输出 outputs/card.png
  python screenshot.py --limit 18000
  python screenshot.py --chrome /path/to/chrome.exe
"""
import argparse
import base64
import os
import struct
import subprocess
import sys
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
HTML = os.path.join(BASE, "outputs", "card.html")
OUT = os.path.join(BASE, "outputs", "card.png")

CHROME_CANDIDATES = [
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    "/usr/bin/google-chrome",
    "/usr/bin/chromium",
    "/usr/bin/chromium-browser",
]


def find_chrome(explicit=""):
    if explicit:
        return explicit
    for p in CHROME_CANDIDATES:
        if os.path.exists(p):
            return p
    return None


def png_size(path):
    with open(path, "rb") as f:
        head = f.read(24)
    if len(head) < 24 or head[:8] != b"\x89PNG\r\n\x1a\n":
        raise ValueError("不是合法的 PNG 文件")
    return struct.unpack(">II", head[16:24])


def recompress_png(path):
    """用 zlib level 9 无损重压缩 IDAT，通常再省 2-5%。"""
    with open(path, "rb") as f:
        data = f.read()
    pos, out, idat = 8, bytearray(data[:8]), b""
    n = len(data)
    while pos + 12 <= n:
        ln = struct.unpack(">I", data[pos:pos + 4])[0]
        typ = data[pos + 4:pos + 8]
        chunk = data[pos + 8:pos + 8 + ln]
        if pos + 12 + ln > n:
            break
        if typ == b"IDAT":
            idat += chunk
        else:
            out += struct.pack(">I", ln) + typ + chunk
            out += struct.pack(">I", zlib.crc32(typ + chunk) & 0xffffffff)
        pos += 12 + ln
    if not idat:
        return len(data)
    comp = zlib.compress(zlib.decompress(idat), 9)
    out += struct.pack(">I", len(comp)) + b"IDAT" + comp
    out += struct.pack(">I", zlib.crc32(b"IDAT" + comp) & 0xffffffff)
    out += struct.pack(">I", 0) + b"IEND" + struct.pack(">I", zlib.crc32(b"IEND") & 0xffffffff)
    with open(path, "wb") as f:
        f.write(out)
    return len(out)


def b64_len(path):
    with open(path, "rb") as f:
        return len(base64.b64encode(f.read()))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=OUT)
    ap.add_argument("--html", default=HTML)
    ap.add_argument("--limit", type=int, default=19000,
                    help="base64 长度上限，默认 19000（钉钉硬限 20000，留 1000 余量）")
    ap.add_argument("--scale-start", type=float, default=0.7)
    ap.add_argument("--scale-min", type=float, default=0.35)
    ap.add_argument("--chrome", default=os.environ.get("CHROME_PATH", ""))
    args = ap.parse_args()

    if not os.path.exists(args.html):
        raise SystemExit("未找到 %s，请先运行 python card.py" % args.html)
    chrome = find_chrome(args.chrome)
    if not chrome:
        raise SystemExit("未找到 Chrome/Chromium，请用 --chrome 指定路径")
    os.makedirs(os.path.dirname(os.path.abspath(args.out)), exist_ok=True)

    url = "file://" + os.path.abspath(args.html).replace("\\", "/")
    scale = args.scale_start
    last = None
    while scale >= args.scale_min - 1e-9:
        cmd = [chrome, "--headless", "--disable-gpu", "--no-sandbox",
               "--hide-scrollbars", "--disable-dev-shm-usage",
               "--force-device-scale-factor=%s" % scale,
               "--screenshot=%s" % args.out,
               "--window-size=820,560", url]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode != 0 or not os.path.exists(args.out):
            raise SystemExit("Chrome 截图失败")
        recompress_png(args.out)
        w, h = png_size(args.out)
        blen = b64_len(args.out)
        last = (scale, w, h, os.path.getsize(args.out), blen)
        print("scale=%.2f  %dx%d  png=%dB  base64=%dB" % (scale, w, h, last[3], blen))
        if blen <= args.limit:
            print("OK -> %s （base64 %dB，余量 %dB）" % (
                args.out, blen, 20000 - blen))
            return
        scale -= 0.05

    raise SystemExit("已降到最小 scale %.2f 仍超限（base64 %dB），请精简卡片内容" % (
        args.scale_min, last[4]))


if __name__ == "__main__":
    main()
