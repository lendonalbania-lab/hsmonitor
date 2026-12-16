#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
沪深300 市场状态机（trend / range / bear）—— 收盘判定，次日开盘执行
纯标准库实现，零第三方依赖。数据源：东方财富（000300.SH 日线，前复权）。

判定规则（收盘后计算）：
  trend : close > MA60  and MA20 > MA60 and mom20 > 0
  bear  : close < MA60*0.97 and MA20 < MA60 and mom20 < 0
  range : 其余（含动量不确认的趋势/熊市）

状态防抖：新状态必须连续 N 个交易日（默认 3）才确认切换。
执行：第 t 日收盘确认 → 第 t+1 日开盘调仓（回测按 open→open 计收益，无未来函数）。

用法：
  python hs300_regime.py                 # 拉最新数据 + 出报告
  python hs300_regime.py --offline       # 只用本地缓存
  python hs300_regime.py --weights 1,0.5,0
"""

import argparse
import csv
import json
import os
import sys
import urllib.request
from datetime import datetime

BASE = os.path.dirname(os.path.abspath(__file__))
DATA_DIR = os.path.join(BASE, "data")
OUT_DIR = os.path.join(BASE, "outputs")
CACHE = os.path.join(DATA_DIR, "hs300_daily.csv")

SECID = "1.000300"          # 沪市 000300
STATE_CN = {"trend": "趋势", "range": "震荡", "bear": "熊市"}
STATE_LBL = {"trend": "趋势市", "range": "震荡市", "bear": "熊市"}
ORDER = ["trend", "range", "bear"]

# ---------------------------------------------------------------- 数据层


def fetch_eastmoney(beg="20050101"):
    url = ("https://push2his.eastmoney.com/api/qt/stock/kline/get?"
           "secid=%s&ut=fa5fd1943c7b386f172d6893dbfba10b"
           "&fields1=f1,f2,f3,f4,f5,f6"
           "&fields2=f51,f52,f53,f54,f55,f56,f57"
           "&klt=101&fqt=1&beg=%s&end=20500101&lmt=100000" % (SECID, beg))
    req = urllib.request.Request(url, headers={
        "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64)",
        "Referer": "https://quote.eastmoney.com/",
    })
    with urllib.request.urlopen(req, timeout=25) as r:
        payload = json.loads(r.read().decode("utf-8"))
    lines = ((payload.get("data") or {}).get("klines")) or []
    bars = []
    for ln in lines:
        p = ln.split(",")
        bars.append({
            "date": p[0],
            "open": float(p[1]),
            "close": float(p[2]),
            "high": float(p[3]),
            "low": float(p[4]),
            "vol": float(p[5]),
            "amt": float(p[6]),
        })
    return bars


def load_cache():
    if not os.path.exists(CACHE):
        return []
    bars = []
    with open(CACHE, "r", encoding="utf-8") as f:
        for row in csv.DictReader(f):
            bars.append({
                "date": row["date"], "open": float(row["open"]),
                "close": float(row["close"]), "high": float(row["high"]),
                "low": float(row["low"]), "vol": float(row["vol"]),
                "amt": float(row["amt"]),
            })
    return bars


def save_cache(bars):
    os.makedirs(DATA_DIR, exist_ok=True)
    with open(CACHE, "w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(["date", "open", "close", "high", "low", "vol", "amt"])
        for b in bars:
            w.writerow([b["date"], b["open"], b["close"], b["high"],
                        b["low"], b["vol"], b["amt"]])


# ------------------------------------------------------------ 指标与状态

def sma(vals, n, i):
    if i + 1 < n:
        return None
    return sum(vals[i - n + 1:i + 1]) / n


def build_states(bars, mom_n=20, ma_fast=20, ma_slow=60, bear_buf=0.97):
    closes = [b["close"] for b in bars]
    rows = []
    for i in range(len(bars)):
        ma_s = sma(closes, ma_fast, i)
        ma_l = sma(closes, ma_slow, i)
        if ma_s is None or ma_l is None or i < mom_n:
            continue
        mom = closes[i] / closes[i - mom_n] - 1.0
        if closes[i] > ma_l and ma_s > ma_l and mom > 0:
            raw = "trend"
        elif closes[i] < ma_l * bear_buf and ma_s < ma_l and mom < 0:
            raw = "bear"
        else:
            raw = "range"
        rows.append({
            "i": i, "date": bars[i]["date"], "close": closes[i],
            "open": bars[i]["open"], "ma20": ma_s, "ma60": ma_l,
            "mom20": mom, "raw": raw,
        })
    return rows


def confirm(rows, need=3):
    """新状态连续 need 个交易日才确认切换。返回 (rows, 切换日志)。"""
    if not rows:
        return rows, []
    confirmed = rows[0]["raw"]
    rows[0]["state"] = confirmed
    rows[0]["raw_streak"] = 1
    pending, cnt = None, 0
    log = [{"date": rows[0]["date"], "frm": None, "to": confirmed,
            "note": "初始化", "idx": 0}]
    for r in rows[1:]:
        if r["raw"] == confirmed:
            pending, cnt = None, 0
        else:
            if r["raw"] == pending:
                cnt += 1
            else:
                pending, cnt = r["raw"], 1
            if cnt >= need:
                log.append({"date": r["date"], "frm": confirmed, "to": r["raw"],
                            "note": "确认切换", "idx": r["i"]})
                confirmed = r["raw"]
                pending, cnt = None, 0
        r["state"] = confirmed
        r["raw_streak"] = cnt
        r["pending"] = pending if (pending and pending != confirmed) else None
    return rows, log


# ---------------------------------------------------------------- 回测

def backtest(rows, bars, weights, fee=0.0005, days_per_year=244):
    """严格无未来函数：
    第 t 日收盘确认状态 -> 第 t+1 日开盘调仓 -> 持有到 t+2 开盘。
    因此 open[i_k] -> open[i_{k+1}] 这段区间的仓位，只能取 seg[k-1] 的收盘状态。
    """
    pos_of = lambda s: weights[s]
    seg = rows
    recs = []
    prev_pos = None
    for k in range(1, len(seg) - 1):
        i0, i1 = seg[k]["i"], seg[k + 1]["i"]
        if i1 != i0 + 1:
            continue
        o0, o1 = bars[i0]["open"], bars[i1]["open"]
        if o0 <= 0:
            continue
        r = o1 / o0 - 1.0
        pos = pos_of(seg[k - 1]["state"])      # 前一日收盘已确认，今日开盘可执行
        turnover = 0.0 if prev_pos is None else abs(pos - prev_pos)
        recs.append({
            "date": bars[i1]["date"], "r": r, "pos": pos,
            "ret": pos * r - turnover * fee, "bh": r,
            "state": seg[k - 1]["state"], "turnover": turnover,
        })
        prev_pos = pos
    return recs


def perf(recs, key="ret", days_per_year=244):
    if not recs:
        return {}
    eq, peak, mdd = 1.0, 1.0, 0.0
    curve = []
    rets = []
    for x in recs:
        v = x[key]
        eq *= (1 + v)
        rets.append(v)
        peak = max(peak, eq)
        mdd = min(mdd, eq / peak - 1)
        curve.append(eq)
    n = len(rets)
    yrs = n / days_per_year
    cagr = eq ** (1 / yrs) - 1 if yrs > 0 and eq > 0 else 0.0
    mu = sum(rets) / n
    sd = (sum((v - mu) ** 2 for v in rets) / (n - 1)) ** 0.5 if n > 1 else 0.0
    sharpe = (mu * days_per_year) / (sd * (days_per_year ** 0.5)) if sd > 0 else 0.0
    win = sum(1 for v in rets if v > 0) / n
    calmar = cagr / abs(mdd) if mdd < 0 else 0.0
    return {"total": eq - 1, "cagr": cagr, "vol": sd * (days_per_year ** 0.5),
            "sharpe": sharpe, "mdd": mdd, "win": win, "calmar": calmar,
            "curve": curve, "n": n}


# ---------------------------------------------------------------- 输出

def w(s):
    """中文按 2 宽计算"""
    import unicodedata
    return sum(2 if unicodedata.east_asian_width(c) in "WF" else 1 for c in str(s))


def pad(s, n, align=">"):
    s = str(s)
    gap = max(0, n - w(s))
    if align == ">":
        return " " * gap + s
    if align == "<":
        return s + " " * gap
    l = gap // 2
    return " " * l + s + " " * (gap - l)


def pct(x, d=2):
    return ("%." + str(d) + "f%%") % (x * 100)


SCOLOR = {"trend": "#d94a3d", "range": "#d99a2b", "bear": "#1f9d6b"}


def _runs(rows):
    """把连续同状态压成片段：[(start_idx, end_idx, state)]"""
    out = []
    if not rows:
        return out
    s, cur = 0, rows[0]["state"]
    for i in range(1, len(rows)):
        if rows[i]["state"] != cur:
            out.append((s, i - 1, cur))
            s, cur = i, rows[i]["state"]
    out.append((s, len(rows) - 1, cur))
    return out


def _nice_linear_ticks(lo, hi, count=5):
    import math
    raw = (hi - lo) / count
    mag = 10 ** math.floor(math.log10(raw)) if raw > 0 else 1
    step = 10 * mag
    for m in (1, 2, 2.5, 5, 10):
        if raw <= m * mag:
            step = m * mag
            break
    v = math.ceil(lo / step) * step
    ticks = []
    while v <= hi + 1e-9:
        ticks.append(v)
        v += step
    return ticks


def _nice_log_ticks(lo, hi):
    import math
    ticks = []
    for k in range(-2, 6):
        for m in (1, 2, 5):
            v = m * 10.0 ** k
            if lo * 1.0001 <= v <= hi * 0.9999:
                ticks.append(v)
    if len(ticks) < 3:
        ticks = [10 ** (math.log10(lo) + (math.log10(hi) - math.log10(lo)) * i / 3)
                 for i in range(4)]
    return ticks


def _svg_price(rows, W=1080, H=400):
    pl, pr, pt, pb = 62, 18, 26, 30
    n = len(rows)
    lo = min(min(r["close"] for r in rows), min(r["ma60"] for r in rows))
    hi = max(max(r["close"] for r in rows), max(r["ma60"] for r in rows))
    pad = (hi - lo) * 0.06
    lo, hi = lo - pad, hi + pad

    def X(i):
        return pl + i * (W - pl - pr) / max(1, n - 1)

    def Y(v):
        return pt + (hi - v) / (hi - lo) * (H - pt - pb)

    g = ['<svg viewBox="0 0 %d %d" width="100%%" style="display:block">' % (W, H)]
    for a, b, s in _runs(rows):
        x0, x1 = X(a) - 6, X(b) + 6
        g.append('<rect x="%.1f" y="%d" width="%.1f" height="%d" fill="%s" '
                 'fill-opacity="0.13"/>' % (x0, pt, max(1.0, x1 - x0),
                                            H - pt - pb, SCOLOR[s]))
    for v in _nice_linear_ticks(lo, hi, 5):
        y = Y(v)
        g.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="currentColor" '
                 'stroke-opacity="0.12"/>' % (pl, y, W - pr, y))
        g.append('<text x="%d" y="%.1f" font-size="11" fill="currentColor" '
                 'fill-opacity="0.55" text-anchor="end">%d</text>'
                 % (pl - 8, y + 4, round(v)))

    def poly(key, color, width, dash=""):
        pts = " ".join("%.1f,%.1f" % (X(i), Y(r[key])) for i, r in enumerate(rows))
        d = ' stroke-dasharray="%s"' % dash if dash else ""
        g.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s"%s '
                 'stroke-linejoin="round"/>' % (pts, color, width, d))

    poly("ma60", "#4a7bd0", 1.6)
    poly("ma20", "#8a63c9", 1.2, "5 4")
    poly("close", "#22262b", 2.0)

    step = max(1, n // 6)
    idxs = list(range(0, n, step))
    if n - 1 - idxs[-1] < step * 0.6:
        idxs[-1] = n - 1
    else:
        idxs.append(n - 1)
    for i in idxs:
        anc = "middle" if X(i) < W - pr - 34 else "end"
        g.append('<text x="%.1f" y="%d" font-size="11" fill="currentColor" '
                 'fill-opacity="0.55" text-anchor="%s">%s</text>'
                 % (X(i), H - 10, anc, rows[i]["date"][2:]))
    g.append('</svg>')
    return "".join(g)


def _svg_equity(dates, eq, bh, W=1080, H=280):
    pl, pr, pt, pb = 62, 18, 20, 30
    n = len(eq)
    vals = eq + bh
    lo, hi = min(vals), max(vals)
    lo = max(lo, 0.05)
    import math
    lg_lo, lg_hi = math.log10(lo), math.log10(hi)
    pad = (lg_hi - lg_lo) * 0.08 or 0.1
    lg_lo, lg_hi = lg_lo - pad, lg_hi + pad

    def X(i):
        return pl + i * (W - pl - pr) / max(1, n - 1)

    def Y(v):
        return pt + (lg_hi - math.log10(max(v, 0.05))) / (lg_hi - lg_lo) * (H - pt - pb)

    g = ['<svg viewBox="0 0 %d %d" width="100%%" style="display:block">' % (W, H)]
    for v in _nice_log_ticks(lo, hi):
        y = Y(v)
        g.append('<line x1="%d" y1="%.1f" x2="%d" y2="%.1f" stroke="currentColor" '
                 'stroke-opacity="0.12"/>' % (pl, y, W - pr, y))
        lab = ("%.0f" % v) if v >= 1 else ("%.2f" % v)
        g.append('<text x="%d" y="%.1f" font-size="11" fill="currentColor" '
                 'fill-opacity="0.55" text-anchor="end">%s</text>'
                 % (pl - 8, y + 4, lab))
    for series, color, width in ((bh, "#9aa3ad", 1.6), (eq, "#d94a3d", 2.2)):
        pts = " ".join("%.1f,%.1f" % (X(i), Y(v)) for i, v in enumerate(series))
        g.append('<polyline points="%s" fill="none" stroke="%s" stroke-width="%s" '
                 'stroke-linejoin="round"/>' % (pts, color, width))
    step = max(1, n // 6)
    idxs = list(range(0, n, step))
    if n - 1 - idxs[-1] < step * 0.6:
        idxs[-1] = n - 1
    else:
        idxs.append(n - 1)
    for i in idxs:
        anc = "middle" if X(i) < W - pr - 34 else "end"
        g.append('<text x="%.1f" y="%d" font-size="11" fill="currentColor" '
                 'fill-opacity="0.55" text-anchor="%s">%s</text>'
                 % (X(i), H - 10, anc, dates[i][2:]))
    g.append('</svg>')
    return "".join(g)


def render_dashboard(rows, p_s, p_b, weights, log, data_end, path, args):
    last = rows[-1]
    st = last["state"]
    hold = 0
    for r in reversed(rows):
        if r["state"] == st:
            hold += 1
        else:
            break
    cur_start = rows[len(rows) - hold]["date"]
    price_rows = rows[-250:]
    # 全样本净值（抽样 ~420 点）
    d_all = [x["date"] for x in p_s["recs"]]
    e_all, b_all = p_s["curve"], p_b["curve"]
    stp = max(1, len(d_all) // 420)
    ds, es_, bs_ = d_all[::stp], e_all[::stp], b_all[::stp]
    if ds and ds[-1] != d_all[-1]:
        ds = ds + [d_all[-1]]
        es_ = es_ + [e_all[-1]]
        bs_ = bs_ + [b_all[-1]]

    badges = "".join(
        '<span class="bd" style="background:%s">%s %s</span>'
        % (SCOLOR[s], STATE_CN[s], weights[s]) for s in ORDER)

    pend = ""
    if last.get("pending"):
        pend = ('<div class="warn">未确认信号：%s 已连续 %d 日（需 %d 日连续），'
                '暂不切换</div>' % (STATE_LBL[last["pending"]],
                                 last["raw_streak"], args.confirm))

    def kpi(label, val, sub=""):
        return ('<div class="kpi"><div class="l">%s</div><div class="v">%s</div>'
                '<div class="s">%s</div></div>' % (label, val, sub))

    kpis = "".join([
        kpi("确认状态", STATE_LBL[st], "自 %s，已 %d 日" % (cur_start, hold)),
        kpi("目标仓位", str(weights[st]), "次日开盘执行"),
        kpi("收盘 / MA20", "%.0f / %.0f" % (last["close"], last["ma20"]),
            "MA60 %.0f" % last["ma60"]),
        kpi("20日动量", pct(last["mom20"], 2),
            "MA20-MA60 %s" % pct(last["ma20"] / last["ma60"] - 1, 2)),
        kpi("策略年化", pct(p_s["cagr"], 2), "夏普 %.2f" % p_s["sharpe"]),
        kpi("策略回撤", pct(p_s["mdd"], 1), "买入持有 %s" % pct(p_b["mdd"], 1)),
    ])

    th = ["日期", "收盘", "MA20", "MA60", "20日动量", "原始", "已确认", "仓位"]
    trs = []
    for r in reversed(rows[-10:]):
        trs.append(
            "<tr><td>%s</td><td>%.2f</td><td>%.2f</td><td>%.2f</td><td>%s</td>"
            "<td><i class=\"dot\" style=\"background:%s\"></i>%s</td>"
            "<td><i class=\"dot\" style=\"background:%s\"></i>%s</td><td>%s</td></tr>"
            % (r["date"], r["close"], r["ma20"], r["ma60"], pct(r["mom20"], 1),
               SCOLOR[r["raw"]], r["raw"], SCOLOR[r["state"]], r["state"],
               weights[r["state"]]))

    _sw = [y for y in log if y["frm"]][::-1][:8]
    swi = "".join("<li>%s　%s → %s</li>" % (x["date"], STATE_CN[x["frm"]], STATE_CN[x["to"]])
                  for x in _sw)

    css = """
*{box-sizing:border-box}
body{margin:0;padding:24px;background:#f5f6f8;color:#1f2328;
 font-family:-apple-system,"Segoe UI","Microsoft YaHei",sans-serif}
.wrap{max-width:1140px;margin:0 auto}
.card{background:#fff;border:1px solid #e5e7eb;border-radius:14px;padding:18px 22px;
 margin-bottom:16px;box-shadow:0 1px 2px rgba(16,24,40,.04)}
h1{font-size:19px;margin:0 0 4px}
.sub{color:#6b7280;font-size:12.5px;margin-bottom:14px}
.bd{display:inline-block;padding:3px 10px;border-radius:8px;color:#fff;font-size:12px;
 font-weight:600;margin-right:6px}
.kpis{display:grid;grid-template-columns:repeat(auto-fit,minmax(160px,1fr));gap:12px;margin-top:14px}
.kpi{background:#fafbfc;border:1px solid #eef0f3;border-radius:10px;padding:10px 12px}
.kpi .l{font-size:11.5px;color:#6b7280}
.kpi .v{font-size:19px;font-weight:650;margin:3px 0 1px;letter-spacing:-.2px}
.kpi .s{font-size:11.5px;color:#8b939c}
.warn{margin-top:12px;background:#fff8e6;border:1px solid #f5e0a8;color:#8a6116;
 padding:8px 12px;border-radius:8px;font-size:13px}
.legend{font-size:12px;color:#6b7280;margin:10px 0 0}
.legend span{margin-right:14px}
.legend i{display:inline-block;width:14px;height:3px;vertical-align:middle;margin-right:5px}
table{border-collapse:collapse;width:100%;font-size:12.5px;margin-top:6px}
th,td{padding:7px 8px;border-bottom:1px solid #f0f2f4;text-align:right}
th{color:#6b7280;font-weight:500;background:#fafbfc}
th:first-child,td:first-child{text-align:left}
.dot{display:inline-block;width:7px;height:7px;border-radius:50%;margin-right:5px}
h2{font-size:14.5px;margin:0 0 10px;font-weight:650}
ul{margin:0;padding-left:18px;font-size:12.5px;color:#4b5563;line-height:1.9}
.two{display:grid;grid-template-columns:1.6fr 1fr;gap:16px}
@media(max-width:860px){.two{grid-template-columns:1fr}}
"""

    html = """<!DOCTYPE html>
<html lang="zh-CN"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>沪深300 市场状态机</title><style>%s</style></head><body><div class="wrap">

<div class="card">
  <h1>沪深300 市场状态机</h1>
  <div class="sub">数据截至 %s　|　收盘判定，次日开盘执行　|　新状态连续 %d 个交易日确认切换</div>
  <div><span class="bd" style="background:%s;font-size:13px;padding:5px 14px">当前 %s</span>
  &nbsp;目标仓位 <b>%s</b>　<span class="sub" style="margin:0">原始信号 %s</span></div>
  %s
  <div class="kpis">%s</div>
</div>

<div class="card">
  <h2>近一年走势与状态带</h2>
  <div style="color:#333">%s</div>
  <div class="legend">
    <span><i style="background:#22262b"></i>收盘</span>
    <span><i style="background:#8a63c9"></i>MA20</span>
    <span><i style="background:#4a7bd0"></i>MA60</span>
    <span><i style="background:%s;opacity:.35"></i>趋势</span>
    <span><i style="background:%s;opacity:.35"></i>震荡</span>
    <span><i style="background:%s;opacity:.35"></i>熊市</span>
  </div>
</div>

<div class="card">
  <h2>策略净值 vs 买入持有（全样本，对数轴）</h2>
  <div style="color:#333">%s</div>
  <div class="legend">
    <span><i style="background:#d94a3d"></i>策略</span>
    <span><i style="background:#9aa3ad"></i>买入持有</span>
    <span>全样本：策略 %s / 买入持有 %s（%s–%s 年化，最大回撤 %s / %s）</span>
  </div>
</div>

<div class="two">
  <div class="card">
    <h2>最近 10 个交易日</h2>
    <table><tr>%s</tr>%s</table>
  </div>
  <div class="card">
    <h2>最近状态切换</h2>
    <ul>%s</ul>
  </div>
</div>

<div class="card">
  <div class="sub" style="margin:0">生成于 %s　·　仓位映射 趋势 %s / 震荡 %s / 熊市 %s
  　·　单边费率 %s　·　数据源 东方财富 000300.SH 前复权</div>
</div>
</div></body></html>""" % (
        css, data_end, args.confirm, SCOLOR[st], STATE_LBL[st], weights[st],
        last["raw"], pend, kpis,
        _svg_price(price_rows),
        SCOLOR["trend"], SCOLOR["range"], SCOLOR["bear"],
        _svg_equity(ds, es_, bs_),
        pct(p_s["total"], 1), pct(p_b["total"], 1),
        pct(p_s["cagr"], 2), pct(p_b["cagr"], 2),
        pct(p_s["mdd"], 1), pct(p_b["mdd"], 1),
        "".join("<th>%s</th>" % h for h in th), "".join(trs), swi,
        datetime.now().strftime("%Y-%m-%d %H:%M"),
        weights["trend"], weights["range"], weights["bear"], args.fee,
    )
    with open(path, "w", encoding="utf-8") as f:
        f.write(html)
    return path


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="只用本地缓存")
    ap.add_argument("--weights", default="1,0.5,0",
                    help="trend,range,bear 仓位，默认 1,0.5,0")
    ap.add_argument("--confirm", type=int, default=3, help="确认所需连续交易日")
    ap.add_argument("--fee", type=float, default=0.0005, help="单边费率")
    ap.add_argument("--days", type=int, default=12, help="明细展示最近 N 日")
    ap.add_argument("--no-cache", action="store_true", help="不回写缓存")
    args = ap.parse_args()

    wv = [float(x) for x in args.weights.split(",")]
    if len(wv) != 3:
        sys.exit("--weights 需要 3 个值：trend,range,bear")
    weights = dict(zip(ORDER, wv))

    bars = [] if args.offline else []
    if not args.offline:
        try:
            bars = fetch_eastmoney()
        except Exception as e:
            print("[warn] 拉取失败(%s)，回退本地缓存" % e)
    if not bars:
        bars = load_cache()
    if len(bars) < 90:
        sys.exit("数据不足（%d 条），请先联网运行一次" % len(bars))
    if not args.offline and not args.no_cache:
        save_cache(bars)

    rows = build_states(bars)
    rows, log = confirm(rows, need=args.confirm)
    recs = backtest(rows, bars, weights, fee=args.fee)

    last = rows[-1]
    st = last["state"]
    hold = 0
    for r in reversed(rows):
        if r["state"] == st:
            hold += 1
        else:
            break
    cur_start = rows[len(rows) - hold]["date"]
    line = "=" * 78
    out = []
    A = out.append

    A(line)
    A("沪深300 市场状态机  |  数据截至 %s  |  收盘判定 / 次日开盘执行" % last["date"])
    A(line)

    # 1) 当日结论
    A("")
    A("【今日收盘判定】")
    A("  收盘 %.2f   MA20 %.2f   MA60 %.2f   20日动量 %s"
      % (last["close"], last["ma20"], last["ma60"], pct(last["mom20"])))
    A("  原始信号 %-6s   已确认状态 %-6s（%s，自 %s 起，已 %d 个交易日）"
      % (last["raw"], st, STATE_LBL[st], cur_start, hold))
    A("  条件核对  收盘>MA60 %s | MA20>MA60 %s | 动量>0 %s || 收盘<MA60*0.97 %s | MA20<MA60 %s | 动量<0 %s"
      % ("是" if last["close"] > last["ma60"] else "否",
         "是" if last["ma20"] > last["ma60"] else "否",
         "是" if last["mom20"] > 0 else "否",
         "是" if last["close"] < last["ma60"] * 0.97 else "否",
         "是" if last["ma20"] < last["ma60"] else "否",
         "是" if last["mom20"] < 0 else "否"))
    A("  仓位映射  趋势 %s / 震荡 %s / 熊市 %s   ->  目标仓位 %s"
      % (weights["trend"], weights["range"], weights["bear"], weights[st]))

    if last["pending"]:
        need = args.confirm
        have = min(last["raw_streak"], need)
        A("  ! 未确认信号：%s 已连续 %d 日（需 %d 日）"
          % (STATE_LBL[last["pending"]], have, need))
        A("    若明日收盘仍为%s，则确认切换，后日开盘调仓" % STATE_LBL[last["pending"]]
          if have + 1 >= need else
          "    尚需 %d 个交易日连续确认，暂不动作" % (need - have))

    A("")
    A("【次日开盘动作】")
    if args.offline:
        A("  数据来自本地缓存（%s），实盘前请联网重跑确认" % last["date"])
    act = "维持" if hold > 1 else "调仓"
    A("  %s当前仓位至 %s（%s）" % (act, weights[st], STATE_LBL[st]))
    if weights[st] == 0:
        A("  空仓，等待状态切换确认")

    # 2) 状态分布
    A("")
    A("【状态分布 %s ~ %s】" % (rows[0]["date"], rows[-1]["date"]))
    cnt = {k: 0 for k in ORDER}
    for r in rows:
        cnt[r["state"]] += 1
    tot = len(rows)
    for k in ORDER:
        A("  %-6s %5d 日  %6s" % (STATE_CN[k], cnt[k], pct(cnt[k] / tot, 1)))

    # 3) 回测
    p_s = perf(recs, "ret")
    p_b = perf(recs, "bh")
    p_s["recs"] = recs
    p_b["recs"] = recs
    expo = [x for x in recs if x["pos"] > 0]
    win_s = sum(1 for x in expo if x["r"] > 0) / len(expo) if expo else 0.0
    A("")
    A("【回测（次日开盘执行，单边费率 %s）】" % args.fee)
    A("  %-14s %10s %10s" % ("指标", "策略", "买入持有"))
    A("  " + "-" * 36)
    for label, k, f in [
        ("累计收益", "total", pct), ("年化收益", "cagr", pct),
        ("年化波动", "vol", pct), ("最大回撤", "mdd", pct),
        ("夏普(0rf)", "sharpe", lambda x: "%.2f" % x),
        ("Calmar", "calmar", lambda x: "%.2f" % x),
        ("全日胜率", "win", pct),
    ]:
        A("  %-14s %10s %10s" % (label, f(p_s.get(k, 0)), f(p_b.get(k, 0))))
    A("  持仓日胜率 %s（空仓日不计）" % pct(win_s, 1))
    switches = len([x for x in log if x["frm"]])
    A("  切换次数 %d 次  |  平均每段 %d 个交易日  |  平均仓位 %.1f%%"
      % (switches, round(p_s["n"] / max(1, switches)),
         sum(x["pos"] for x in recs) / len(recs) * 100 if recs else 0))

    # 4) 分状态表现
    A("")
    A("【分状态表现（该状态下的指数收益，策略仓位另乘）】")
    A("  " + pad("状态", 7, "<") + pad("天数", 7) + pad("占比", 8)
      + pad("日均", 10) + pad("年化", 11) + pad("上涨占比", 10))
    for k in ORDER:
        sub = [x for x in recs if x["state"] == k]
        if not sub:
            A("  %-6s 无样本" % STATE_CN[k])
            continue
        avg = sum(x["r"] for x in sub) / len(sub)
        winr = sum(1 for x in sub if x["r"] > 0) / len(sub)
        A("  " + pad(STATE_CN[k], 7, "<") + pad(len(sub), 7)
          + pad(pct(len(sub) / len(recs), 1), 8)
          + pad(pct(avg, 3), 10)
          + pad(pct((1 + avg) ** 244 - 1, 1), 11)
          + pad(pct(winr, 1), 10))

    # 5) 明细
    A("")
    A("【最近 %d 个交易日明细】" % args.days)
    cols = [(11, "<"), (10, ">"), (10, ">"), (10, ">"), (10, ">"),
            (9, "<"), (9, "<"), (6, ">")]
    A("  " + " ".join(pad(h, wd, al) for h, (wd, al) in zip(
        ["日期", "收盘", "MA20", "MA60", "动量%", "原始", "已确认", "仓位"], cols)))
    for r in rows[-args.days:]:
        cells = [r["date"], "%.2f" % r["close"], "%.2f" % r["ma20"],
                 "%.2f" % r["ma60"], pct(r["mom20"], 1),
                 r["raw"], r["state"], weights[r["state"]]]
        A("  " + " ".join(pad(c, wd, al)
                          for c, (wd, al) in zip(cells, cols)))

    # 6) 切换日志
    A("")
    A("【最近 10 次状态切换】")
    for x in log[-10:]:
        if x["frm"] is None:
            A("  %s  初始化 -> %s" % (x["date"], STATE_CN[x["to"]]))
        else:
            A("  %s  %s -> %s" % (x["date"], STATE_CN[x["frm"]], STATE_CN[x["to"]]))

    A("")
    A(line)
    txt = "\n".join(out)
    print(txt)

    # ---- 落盘
    os.makedirs(OUT_DIR, exist_ok=True)
    stamp = last["date"].replace("-", "")
    md = os.path.join(OUT_DIR, "regime_%s.md" % stamp)
    with open(md, "w", encoding="utf-8") as f:
        f.write("```\n" + txt + "\n```\n")
    sc = os.path.join(OUT_DIR, "daily_states.csv")
    with open(sc, "w", encoding="utf-8", newline="") as f:
        wq = csv.writer(f)
        wq.writerow(["date", "close", "ma20", "ma60", "mom20",
                     "raw", "state", "pos"])
        for r in rows:
            wq.writerow([r["date"], "%.2f" % r["close"], "%.2f" % r["ma20"],
                         "%.2f" % r["ma60"], "%.4f" % r["mom20"],
                         r["raw"], r["state"], weights[r["state"]]])
    js = os.path.join(OUT_DIR, "chart_data.json")
    keep = rows[-500:]
    eq_map, bh_map = {}, {}
    for x, es, bs in zip(recs, p_s["curve"], p_b["curve"]):
        eq_map[x["date"]] = es
        bh_map[x["date"]] = bs
    eqs, bhs, last_e, last_b = [], [], 1.0, 1.0
    for r in keep:
        last_e = eq_map.get(r["date"], last_e)
        last_b = bh_map.get(r["date"], last_b)
        eqs.append(round(last_e, 4))
        bhs.append(round(last_b, 4))
    with open(js, "w", encoding="utf-8") as f:
        json.dump({
            "dates": [r["date"] for r in keep],
            "close": [round(r["close"], 2) for r in keep],
            "ma20": [round(r["ma20"], 2) for r in keep],
            "ma60": [round(r["ma60"], 2) for r in keep],
            "state": [r["state"] for r in keep],
            "equity": eqs, "bh": bhs,
        }, f, ensure_ascii=False)
    html_path = os.path.join(OUT_DIR, "dashboard.html")
    try:
        render_dashboard(rows, p_s, p_b, weights, log, last["date"],
                         html_path, args)
        print("[输出] %s" % html_path)
    except Exception as e:
        print("[warn] 看板生成失败：%s" % e)
    print("\n[输出] %s\n[输出] %s\n[输出] %s" % (md, sc, js))


if __name__ == "__main__":
    main()
