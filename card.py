#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
把 hs300_regime.py 的判定结果渲染成一张卡片 HTML，供无头浏览器截图。
纯标准库实现，零第三方依赖。

用法：
  python card.py                       # 生成 outputs/card.html
  python card.py --out path/to.html    # 指定输出路径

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


def render(m, switched, from_state, keyword=""):
    st = m.get("state", "range")
    color = SCOLOR.get(st, "#d99a2b")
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
    kw = (keyword or "").strip()
    # 关键词已含在「沪深300」内则不重复（如关键词就是「沪深300」）
    head = ("%s 沪深300 市场状态机" % kw) if kw and kw not in "沪深300" else "沪深300 市场状态机"
    return """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<style>
*{box-sizing:border-box;margin:0;padding:0}
body{width:820px;height:560px;font-family:"Microsoft YaHei","Noto Sans CJK SC","PingFang SC",sans-serif;
 background:#f5f6f8;color:#1f2328;overflow:hidden}
.bar{height:10px;background:%s}
.wrap{padding:30px 40px}
.hd{font-size:22px;font-weight:700;color:%s}
.dt{font-size:14px;color:#6b7280;margin-top:6px}
.badge{display:inline-block;margin-top:26px;padding:10px 22px;border-radius:12px;
 background:%s;color:#fff;font-size:26px;font-weight:700}
.switch{margin-top:14px;font-size:17px;color:#d94a3d;font-weight:700}
.pos{margin-top:26px;display:flex;align-items:baseline;gap:14px}
.pos .k{font-size:16px;color:#6b7280}
.pos .v{font-size:52px;font-weight:700;color:%s;letter-spacing:-1px}
.act{margin-top:16px;padding:14px 18px;background:#fff;border:1px solid #e5e7eb;
 border-radius:10px;font-size:18px}
.act b{color:%s}
.grid{margin-top:22px;display:grid;grid-template-columns:repeat(4,1fr);gap:12px}
.cell{background:#fff;border:1px solid #eef0f3;border-radius:10px;padding:12px}
.cell .l{font-size:12px;color:#8b939c}
.cell .n{font-size:20px;font-weight:700;margin-top:4px}
.pending{margin-top:16px;font-size:14px;color:#8a6116;background:#fff8e6;
 border:1px solid #f5e0a8;border-radius:8px;padding:8px 12px}
.warn{margin-top:10px;font-size:14px;color:#8a6116}
.ft{margin-top:24px;font-size:12px;color:#9aa3ad}
</style></head><body>
<div class="bar"></div>
<div class="wrap">
  <div class="hd">%s</div>
  <div class="dt">数据截至 %s　·　收盘判定 / 次日开盘执行</div>
  <div class="badge">%s</div>
  %s
  <div class="pos"><span class="k">目标仓位</span><span class="v">%s</span></div>
  <div class="act">次日开盘 <b>%s</b></div>
  <div class="grid">
    <div class="cell"><div class="l">收盘</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">MA20</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">MA60</div><div class="n">%s</div></div>
    <div class="cell"><div class="l">20日动量</div><div class="n">%s%%</div></div>
  </div>
  %s
  %s
  <div class="ft">仅判定汇报，未执行任何交易</div>
</div>
</body></html>""" % (
        color, color, color, color, color,
        head, m.get("date", "—"), STATE_CN.get(st, st), switch_html,
        m.get("pos", "?"), m.get("action", "见报告"),
        m.get("close", "?"), m.get("ma20", "?"), m.get("ma60", "?"), m.get("mom", "?"),
        pend_html, cache_html)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=os.path.join(BASE, "outputs", "card.html"))
    ap.add_argument("--prev", help="上一次提交的 daily_states.csv 路径")
    ap.add_argument("--keyword", default=os.environ.get("DINGTALK_KEYWORD", "沪深300").strip())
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
    html = render(m, switched, from_state, args.keyword)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    with open(args.out, "w", encoding="utf-8") as f:
        f.write(html)
    print("已生成", args.out)


if __name__ == "__main__":
    main()
