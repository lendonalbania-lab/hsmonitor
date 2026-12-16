#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把卡片 HTML 截图为钉钉 image 消息可接受的 PNG（支持多张分块）。

钉钉自定义机器人 image 消息对单张 base64 有 20000 bytes 上限。
本脚本不依赖 --force-device-scale-factor（云端 Chrome 可能忽略），
改用注入 CSS zoom 缩放页面 + 同步缩小截图窗口，所有 Chrome 行为一致。
从 zoom=1.0 逐步降低，直到每张 base64 <= LIMIT。

纯标准库实现。用法：
  python screenshot.py                                  # 单张 card.html -> card.png
  python screenshot.py --html outputs/card_top.html --out outputs/card_top.png \
                       --html outputs/card_bottom.html --out outputs/card_bottom.png
  python screenshot.py --chrome /usr/bin/google-chrome --limit 19000
"""
import argparse
import base64
import os
import re
import struct
import subprocess
import sys
import tempfile
import zlib

BASE = os.path.dirname(os.path.abspath(__file__))
DEFAULT_HTML = os.path.join(BASE, "outputs", "card.html")
DEFAULT_OUT = os.path.join(BASE, "outputs", "card.png")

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


def html_size(path):
    """从 body{width:Wpx;height:Hpx} 解析原始画布尺寸。"""
    with open(path, encoding="utf-8") as f:
        txt = f.read()
    m = re.search(r"body\s*\{[^}]*width\s*:\s*(\d+)px[^}]*height\s*:\s*(\d+)px", txt, re.S)
    if m:
        return int(m.group(1)), int(m.group(2))
    return 820, 560


def inject_zoom(src, dst, zoom):
    """在 </head> 前注入 CSS zoom，让整个页面按比例缩小。"""
    with open(src, encoding="utf-8") as f:
        txt = f.read()
    css = "<style>html,body{zoom:%.4f !important;}</style>" % zoom
    if "</head>" in txt:
        txt = txt.replace("</head>", css + "</head>", 1)
    else:
        txt = css + txt
    with open(dst, "w", encoding="utf-8") as f:
        f.write(txt)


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


def shoot_one(chrome, html, out, limit, zoom_start, zoom_min, step, tmpdir):
    if not os.path.exists(html):
        raise SystemExit("未找到 %s，请先运行 python card.py --split" % html)
    W, H = html_size(html)
    tmp_html = os.path.join(tmpdir, "zoom_" + os.path.basename(html))
    url = "file://" + os.path.abspath(tmp_html).replace("\\", "/")
    out_abs = os.path.abspath(out)
    os.makedirs(os.path.dirname(out_abs), exist_ok=True)

    zoom = zoom_start
    last = None
    while zoom >= zoom_min - 1e-9:
        inject_zoom(html, tmp_html, zoom)
        win_w, win_h = max(1, int(W * zoom)), max(1, int(H * zoom))
        cmd = [chrome, "--headless", "--disable-gpu", "--no-sandbox",
               "--hide-scrollbars", "--disable-dev-shm-usage",
               "--screenshot=%s" % out_abs,
               "--window-size=%d,%d" % (win_w, win_h), url]
        r = subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if r.returncode != 0 or not os.path.exists(out):
            raise SystemExit("Chrome 截图失败：%s" % html)
        recompress_png(out)
        w, h = png_size(out)
        blen = b64_len(out)
        last = (zoom, w, h, os.path.getsize(out), blen)
        print("[%s] zoom=%.2f  %dx%d  png=%dB  base64=%dB" % (
            os.path.basename(out), zoom, w, h, last[3], blen))
        if blen <= limit:
            print("OK -> %s （base64 %dB，余量 %dB）" % (out, blen, 20000 - blen))
            return True
        zoom -= step
    print("[warn] %s 已降到 zoom %.2f 仍超限（base64 %dB）" % (
        os.path.basename(out), zoom_min, last[4]), file=sys.stderr)
    return False


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--html", action="append", default=None,
                    help="输入 HTML，可重复多次（与 --out 一一对应）")
    ap.add_argument("--out", action="append", default=None,
                    help="输出 PNG，可重复多次（与 --html 一一对应）")
    ap.add_argument("--limit", type=int, default=19000,
                    help="单张 base64 上限，默认 19000（钉钉硬限 20000）")
    ap.add_argument("--zoom-start", type=float, default=1.0)
    ap.add_argument("--zoom-min", type=float, default=0.35)
    ap.add_argument("--step", type=float, default=0.05)
    ap.add_argument("--chrome", default=os.environ.get("CHROME_PATH", ""))
    args = ap.parse_args()

    htmls = args.html or [DEFAULT_HTML]
    outs = args.out or [DEFAULT_OUT]
    if len(htmls) != len(outs):
        raise SystemExit("--html 与 --out 数量必须一致")
    chrome = find_chrome(args.chrome)
    if not chrome:
        raise SystemExit("未找到 Chrome/Chromium，请用 --chrome 指定路径")

    ok = True
    with tempfile.TemporaryDirectory() as tmpdir:
        for html, out in zip(htmls, outs):
            if not shoot_one(chrome, html, out, args.limit,
                             args.zoom_start, args.zoom_min, args.step, tmpdir):
                ok = False
    if not ok:
        raise SystemExit("至少一张图片压缩后仍超限，请进一步精简卡片内容")


if __name__ == "__main__":
    main()
