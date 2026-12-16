#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
沪深300 判定结果推送（钉钉自定义机器人）
纯标准库实现，零第三方依赖。

输入：hs300_regime.py 生成的 outputs/regime_YYYYMMDD.md（即完整运行文本）
      outputs/daily_states.csv
      --prev  上一次提交里的 daily_states.csv（用于判断状态切换）

用法：
  python notify.py --dry-run                       # 本地预览消息，不推送
  python notify.py --prev /tmp/daily_states_prev.csv   # 云端正式推送

环境变量：
  DINGTALK_WEBHOOK  钉钉机器人完整 URL（含 access_token）
  DINGTALK_SECRET   加签密钥（若机器人设为"加签"安全模式则必填）
  DINGTALK_KEYWORD  自定义关键词（若机器人设为关键词模式则必填）
  GITHUB_REPOSITORY GitHub 自动注入，用于推导 Pages 看板地址
  PAGES_URL         手动指定看板地址，优先级高于自动推导
"""
import argparse
import base64
import csv
import glob
import hashlib
import hmac
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

BASE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(BASE, "outputs")
STATES_CSV = os.path.join(OUT_DIR, "daily_states.csv")
STATE_CN = {"trend": "趋势市", "range": "震荡市", "bear": "熊市"}


def latest_report():
    files = sorted(glob.glob(os.path.join(OUT_DIR, "regime_*.md")))
    if not files:
        return None, None
    path = files[-1]
    with open(path, "r", encoding="utf-8") as f:
        return path, f.read()


def read_last(csv_path):
    if not csv_path or not os.path.exists(csv_path):
        return None
    with open(csv_path, "r", encoding="utf-8", newline="") as f:
        rows = list(csv.DictReader(f))
    return rows[-1] if rows else None


def parse_report(txt):
    m = {}
    m["date"] = (re.search(r"数据截至\s*(\d{4}-\d{2}-\d{2})", txt) or [None, ""])[1] if re.search(r"数据截至\s*(\d{4}-\d{2}-\d{2})", txt) else ""
    g = re.search(r"收盘\s+([\d.]+)\s+MA20\s+([\d.]+)\s+MA60\s+([\d.]+)\s+20日动量\s+([\-\d.]+)%", txt)
    if g:
        m["close"], m["ma20"], m["ma60"], m["mom"] = g.group(1), g.group(2), g.group(3), g.group(4)
    g = re.search(r"原始信号\s+(\w+)\s+已确认状态\s+(\w+)", txt)
    if g:
        m["raw"], m["state"] = g.group(1), g.group(2)
    g = re.search(r"已\s+(\d+)\s+个交易日", txt)
    m["hold"] = g.group(1) if g else "?"
    g = re.search(r"目标仓位\s+([\d.]+)", txt)
    m["pos"] = g.group(1) if g else "?"
    g = re.search(r"【次日开盘动作】\s*\n\s*(.+)", txt)
    m["action"] = g.group(1).strip() if g else "见报告"
    g = re.search(r"未确认信号：(.+)", txt)
    m["pending"] = g.group(1).strip() if g else None
    m["from_cache"] = "数据来自本地缓存" in txt or "回退本地缓存" in txt
    # 最近一次状态切换（含日期与 from->to）
    g = re.findall(r"^\s*(\d{4}-\d{2}-\d{2})\s+(\S+)\s+->\s+(\S+)\s*$", txt, re.M)
    m["last_switch"] = g[-1] if g else None
    return m


def kw_lead(keyword=""):
    """关键词若已包含在固定文案「沪深300」内则不重复加前缀。"""
    kw = (keyword or "").strip()
    return (kw + " ") if kw and kw not in "沪深300" else ""


def build_message(m, switched, from_state, keyword=""):
    head = "### %s沪深300 状态机 · %s" % (kw_lead(keyword), m.get("date") or "—")
    lines = [head]
    if switched:
        lines.append("**状态切换：%s → %s**" % (STATE_CN.get(from_state, from_state), STATE_CN.get(m["state"], m["state"])))
    lines.append("- 状态：**%s**（%s），已 %s 个交易日" % (STATE_CN.get(m["state"], m["state"]), m.get("state", "?"), m.get("hold", "?")))
    lines.append("- 原始信号：%s ｜ 目标仓位：**%s**" % (m.get("raw", "?"), m.get("pos", "?")))
    lines.append("- 次日开盘：**%s**" % m.get("action", "见报告"))
    if m.get("pending"):
        lines.append("- %s" % m["pending"])
    lines.append("- 收盘 %s ｜ MA20 %s ｜ MA60 %s ｜ 动量 %s%%" % (
        m.get("close", "?"), m.get("ma20", "?"), m.get("ma60", "?"), m.get("mom", "?")))
    if m.get("from_cache"):
        lines.append("> 数据来自缓存，实盘前需联网确认")
    lines.append("> 仅判定汇报，未执行任何交易")
    return "\n".join(lines)


def derive_pages_url():
    """优先用显式 PAGES_URL；否则由 GitHub 仓库推导 Pages 地址。"""
    url = os.environ.get("PAGES_URL", "").strip()
    if url:
        return url.rstrip("/") + "/"
    repo = os.environ.get("GITHUB_REPOSITORY", "").strip()
    if "/" not in repo:
        return ""
    owner, name = repo.split("/", 1)
    if name.lower().endswith(".github.io"):
        return "https://%s/" % name.lower()
    return "https://%s.github.io/%s/" % (owner, name)


def build_image_payload(image_path):
    """钉钉 image 消息：base64 不含 data 前缀，md5 为原始字节的哈希。"""
    with open(image_path, "rb") as f:
        raw = f.read()
    return {
        "msgtype": "image",
        "image": {
            "base64": base64.b64encode(raw).decode("ascii"),
            "md5": hashlib.md5(raw).hexdigest(),
        },
    }


def _post(url, payload):
    req = urllib.request.Request(url, data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
                                 headers={"Content-Type": "application/json; charset=utf-8"})
    with urllib.request.urlopen(req, timeout=20) as r:
        return r.read().decode("utf-8", "replace")


def _ok(resp):
    """钉钉响应是否成功：errcode==0。解析失败按成功处理，避免误判重发。"""
    try:
        return json.loads(resp).get("errcode") == 0
    except Exception:
        return True


def _action_card_payload(title, text, pages_url):
    return {
        "msgtype": "actionCard",
        "actionCard": {
            "title": title,
            "text": text,
            "btnOrientation": "0",
            "singleTitle": "查看看板",
            "singleURL": pages_url,
        },
    }


def dingtalk_send(webhook, secret, title, text, pages_url="", image_path="", keyword=""):
    url = webhook
    if secret:
        ts = str(round(time.time() * 1000))
        sign_str = "%s\n%s" % (ts, secret)
        sign = urllib.parse.quote_plus(base64.b64encode(
            hmac.new(secret.encode("utf-8"), sign_str.encode("utf-8"), hashlib.sha256).digest()))
        sep = "&" if "?" in url else "?"
        url = "%s%stimestamp=%s&sign=%s" % (url, sep, ts, sign)

    # 图片模式：钉钉自定义关键词只校验 text.content / markdown.text，
    # image 消息没有文本字段会报 310000。故先发一条含关键词的 markdown 让校验通过，
    # 再逐张发图片（支持分块多图）；群内看到一次文字摘要 + 一张或多张卡片图。
    if image_path:
        images = [image_path] if isinstance(image_path, str) else list(image_path)
        kw = kw_lead(keyword)
        lead = {"msgtype": "markdown",
                "markdown": {"title": title, "text": "%s%s\n\n判定卡片见下图" % (kw, text)}}
        r1 = _post(url, lead)
        results = []
        all_ok = True
        for img in images:
            r = _post(url, build_image_payload(img))
            results.append(r)
            if not _ok(r):
                all_ok = False
        joined = " | ".join("image%d: %s" % (i + 1, r) for i, r in enumerate(results))
        if all_ok:
            return "markdown: %s | %s" % (r1, joined)
        # 任一图片失败 → 自动降级为交互卡片（带看板按钮）；无看板地址则退回纯 markdown
        print("[warn] 图片推送存在失败，降级为交互网页卡片：%s" % joined, file=sys.stderr)
        if pages_url:
            r3 = _post(url, _action_card_payload(title, text + "\n\n> 图片超限，已改用交互看板", pages_url))
            return "markdown: %s | %s | actionCard: %s" % (r1, joined, r3)
        r3 = _post(url, {"msgtype": "markdown", "markdown": {"title": title, "text": text}})
        return "markdown: %s | %s | markdown-fallback: %s" % (r1, joined, r3)

    if pages_url:
        payload = _action_card_payload(title, text, pages_url)
    else:
        payload = {"msgtype": "markdown", "markdown": {"title": title, "text": text}}
    return _post(url, payload)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--prev", help="上一次提交的 daily_states.csv 路径")
    ap.add_argument("--dry-run", action="store_true", help="仅打印消息，不推送")
    ap.add_argument("--webhook", help="临时指定 webhook（本地自测用，优先级高于环境变量）")
    ap.add_argument("--pages-url", help="临时指定看板地址（本地自测用）")
    ap.add_argument("--image", action="append", default=[],
                    help="推送图片路径，可重复指定多张分块图（PNG/JPG）")
    args = ap.parse_args()

    path, txt = latest_report()
    if not txt:
        sys.exit("未找到 outputs/regime_*.md，请先运行 hs300_regime.py")
    m = parse_report(txt)
    cur = read_last(STATES_CSV)
    if cur:
        m["state"] = cur.get("state") or m.get("state")
        m["date"] = cur.get("date") or m.get("date")
        m["pos"] = cur.get("pos") or m.get("pos")

    prev = read_last(args.prev)
    switched = bool(prev and cur and prev.get("date") != cur.get("date")
                    and prev.get("state") != cur.get("state"))
    from_state = prev.get("state") if prev else None
    # 仅在没有上一份状态时（首次运行）用切换日志兜底；有 prev 时完全以两日对比为准，
    # 避免同一天重复触发时误报切换
    if prev is None and m.get("last_switch") and m["last_switch"][0] == m.get("date"):
        switched, from_state = True, m["last_switch"][1]
    # 默认关键词「沪深300」（与钉钉机器人安全设置一致）；Secrets 可覆盖
    keyword = os.environ.get("DINGTALK_KEYWORD", "沪深300").strip()
    if not keyword:
        keyword = "沪深300"
    title = "%s沪深300 %s %s" % (kw_lead(keyword),
                                STATE_CN.get(m["state"], m["state"]),
                                "状态切换" if switched else "日报")
    msg = build_message(m, switched, from_state, keyword)
    pages_url = (args.pages_url or derive_pages_url()).strip()

    if args.dry_run:
        if args.image:
            print("消息类型： image 图片（%d 张）" % len(args.image))
            for p in args.image:
                if os.path.exists(p):
                    blen = len(base64.b64encode(open(p, "rb").read()))
                    print("  %s  %dB  base64=%dB %s" % (
                        p, os.path.getsize(p), blen, "OK" if blen <= 20000 else "超限!"))
                else:
                    print("  %s（不存在，正式推送会失败）" % p)
        else:
            print("消息类型：", "交互卡片 actionCard" if pages_url else "markdown 文本（未推导出看板地址）")
            print("标题：", title)
            if pages_url:
                print("按钮： 查看看板 ->", pages_url)
        print("-" * 60)
        print(msg)
        return
    webhook = (args.webhook or os.environ.get("DINGTALK_WEBHOOK", "")).strip()
    secret = os.environ.get("DINGTALK_SECRET", "").strip()
    if not webhook:
        sys.exit("[失败] 未设置 DINGTALK_WEBHOOK，无法推送；请在 GitHub Secrets 配置该变量")
    for p in args.image:
        if not os.path.exists(p):
            sys.exit("[失败] 图片不存在：%s" % p)
    try:
        print(dingtalk_send(webhook, secret, title, msg, pages_url, args.image, keyword))
    except Exception as e:
        print("[warn] 钉钉推送失败：%s" % e)


if __name__ == "__main__":
    main()
