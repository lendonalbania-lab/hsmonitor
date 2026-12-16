#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 hs300_regime.py 的判定结果渲染成卡片 HTML，供无头浏览器截图。
纯标准库实现，零第三方依赖。

用法：
  python card.py                       # 生成 outputs/card.html（整张）
  python card.py --split               # 拆成 card_top.html / card_bottom.html 两张
                                       # 规避钉钉 image 消息 20KB 上限

截图（本地/云端任选其一）：
  本地 Windows:  chrome.exe --headless --disable-gpu --hide-scrollbars \
                   --screenshot=outputs/card.png --window-size=820,560 \
                   "file:///D:/hs300/outputs/card.html"
  云端 Ubuntu:   google-chrome --headless --disable-gpu --no-sandbox \
                   --hide-scrollbars --screenshot=outputs/card.png \
                   --window-size=820,560 "file://$PWD/outputs/card.html"
"""
import argparse
import os

from notify import (BASE, latest_report, parse_report, read_last,
                    STATES_CSV, STATE_CN, derive_pages_url)

SCOLOR = {"trend": "#d94a3d", "range": "#d99a2b", "bear": "#1f9d6b"}

_CSS = """
*{box-sizing:border-box;margin:0;padding:0}
body{width:%(W)dpx;height:%(H)dpx;font-family:"Microsoft YaHei","Noto Sans CJK SC","PingFang SC",sans-serif;
 background:#f5f6f8;color:#1f2328;overflow:hidden}
.bar{height:10px;background:%(color)s}
.wrap{padding:30px 40px}
.hd{font-size:22px;font-weight:700;color:%(color)s}
.hd-sm{font-size:18px;font-weight:700;color:%(color)s}
.dt{font-size:14px;color:#6b7280;margin-top:6px}
.badge{display:inline-block;margin-top:26px;padding:10px 22px;border-radius:12px;
 background:%(color)s;color:#fff;font-size:26px;font-weight:700}
.switch{margin-top:14px;font-size:17px;color:#d94a3d;font-weight:700}
.pos{margin-top:26px;display:flex;align-items:baseline;gap:14px}
.pos .k{font-size:16px;color:#6b7280}
.pos .v{font-size:52px;font-weight:700;color:%(color)s;letter-spacing:-1px}
.act{margin-top:16px;padding:14px 18px;background:#fff;border:1px solid #e5e7eb;
 border-radius:10px;font-size:18px}
.act b{color:%(color)s}
.grid{margin-top:22px;display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.cell{background:#fff;border:1px solid #eef0f3;border-radius:10px;padding:12px}
.cell .l{font-size:12px;color:#8b939c}
.cell .n{font-size:20px;font-weight:700;margin-top:4px}
.pending{margin-top:16px;font-size:14px;color:#8a6116;background:#fff8e6;
 border:1px solid #f5e0a8;border-radius:8px;padding:8px 12px}
.warn{margin-top:10px;font-size:14px;color:#8a6116}
.ft{margin-top:24px;font-size:12px;color:#9aa3ad}
"""


def _page(css, body):
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<style>%s</style></head><body>
%s
</body></html>""" % (css, body)


def _header(keyword):
    kw = (keyword or "").strip()
    if kw and kw not in "沪深300":
        return "%s 沪深300 市场状态机" % kw
    return "沪深300 市场状态机"


def render(m, switched, from_state, keyword="", part="full"):
    st = m.get("state", "range")
    color = SCOLOR.get(st, "#d99a2b")
    head = _header(keyword)
    date = m.get("date", "—")

    switch_html = ""
    if switched:
        switch_html = ('<div class="switch">状态切换：%s → %s</div>' % (
            STATE_CN.get(from_state, from_state), STATE_CN.get(st, st)))
    pend_html = ""
    if m.get("pending"):
        pend_html = '<div class="pending">%s</div>' % m["pending"]
    cache_html = ""
    if m.get("from_cache"):
        cache_html = '<div class="warn">数据来自缓存，实盘前需联网确认</div>'

    top_body = """  <div class="hd">%s</div>
  <div class="dt">数据截至 %s　·　收盘判定 / 次日开盘执行</div>
  <div class="badge">%s</div>
  %s
  <div class="pos"><span class="k">目标仓位</span><span class="v">%s</span></div>
  <div class="act">次日开盘 <b>%s</b></div>
  %s""" % (head, date, STATE_CN.get(st, st), switch_html,
           m.get("pos", "?"), m.get("action", "见报告"), cache_html)

    bottom_body = """  <div class="hd-sm">%s · 行情数据</div>
  <div class="grid">
    <div class="cell"><div class="l">收盘</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">MA20</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">MA60</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">20日动量</div><div class="n">%s%%</div></div>
  </div>
  %s""" % (head, m.get("close", "?"), m.get("ma20", "?"),
           m.get("ma60", "?"), m.get("mom", "?"), pend_html)

    if part == "top":
        W, H = 820, 400
        body = ('<div class="bar"></div>\n<div class="wrap">\n%s\n'
                '  <div class="ft">仅判定汇报，未执行任何交易</div>\n</div>' % top_body)
    elif part == "bottom":
        W, H = 820, 300
        body = ('<div class="bar"></div>\n<div class="wrap">\n%s\n'
                '  <div class="dt">数据截至 %s　·　仅判定汇报，未执行任何交易</div>\n</div>'
                % (bottom_body, date))
    else:
        W, H = 820, 560
        body = ('<div class="bar"></div>\n<div class="wrap">\n%s\n%s\n'
                '  <div class="ft">仅判定汇报，未执行任何交易</div>\n</div>'
                % (top_body, bottom_body))

    css = _CSS % {"W": W, "H": H, "color": color}
    return _page(css, body)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(BASE, "outputs", "card.html"))
    ap.add_argument("--prev", help="上一次提交的 daily_states.csv 路径")
    ap.add_argument("--keyword", default=os.environ.get("DINGTALK_KEYWORD", "沪深300").strip())
    ap.add_argument("--split", action="store_true", help="拆成 top/bottom 两张卡片")
    args = ap.parse_args()
    _, txt = latest_report()
    if not txt:
        raise SystemExit("未找到 outputs/regime_*.md，请先运行 hs300_regime.py")
    m = parse_report(txt)
    cur = read_last(STATES_CSV)
    if cur:
        m["state"] = cur.get("state") or m.get("state")
        m["date"] = cur.get("date") or m.get("date")
        m["pos"] = cur.get("pos") or m.get("pos")
    prev = read_last(getattr(args, "prev", None))
    switched = bool(prev and cur and prev.get("date") != cur.get("date")
                    and prev.get("state") != cur.get("state"))
    from_state = prev.get("state") if prev else None
    if prev is None and m.get("last_switch") and m["last_switch"][0] == m.get("date"):
        switched, from_state = True, m["last_switch"][1]

    outdir = os.path.dirname(os.path.abspath(args.out))
    os.makedirs(outdir, exist_ok=True)
    if args.split:
        for part, name in (("top", "card_top.html"), ("bottom", "card_bottom.html")):
            path = os.path.join(outdir, name)
            with open(path, "w", encoding="utf-8") as f:
                f.write(render(m, switched, from_state, args.keyword, part))
            print("已生成", path)
    else:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(render(m, switched, from_state, args.keyword, "full"))
        print("已生成", args.out)


if __name__ == "__main__":
    main()
