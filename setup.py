#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
HS300 云端部署一键配置脚本（纯标准库）

【使用方法】
  1. 在下方"配置区"填好三个值（或运行时用命令行参数传入）
  2. 执行：python setup.py
  3. 脚本会自动设置 git remote 并 push；随后打开 GitHub Secrets 页面，
     把屏幕上打印的两个值复制进去即可

【命令行覆盖】
  python setup.py --repo https://github.com/你/hs300.git \
                  --webhook https://oapi.dingtalk.com/robot/send?access_token=xxx \
                  --secret SECxxxxxxxx

【私有仓库省事模式】
  python setup.py --inline
  把凭证明文写进 workflow（真正一键，但凭证会进仓库历史，仅私有仓库可用）

注意：GitHub Secrets 的写入需要 gh CLI 或 libsodium 加密，本脚本不依赖它们，
     因此默认采用"自动 push + 半自动填 Secrets"的方式。
"""
import argparse
import os
import re
import shutil
import subprocess
import sys
import webbrowser

# ============================== 配置区 ==============================
REPO_URL = ""          # 例：https://github.com/yourname/hs300.git
DINGTALK_WEBHOOK = ""  # 例：https://oapi.dingtalk.com/robot/send?access_token=xxxx
DINGTALK_SECRET = ""   # 例：SECxxxx（机器人开了"加签"才填，没开留空）
DINGTALK_KEYWORD = "沪深300"  # 机器人自定义关键词（已设为「沪深300」，与钉钉后台保持一致）
# ===================================================================

BASE = os.path.dirname(os.path.abspath(__file__))
WORKFLOW = os.path.join(BASE, ".github", "workflows", "hs300_daily.yml")


def run(cmd, check=True):
    print("  $", " ".join(cmd))
    r = subprocess.run(cmd, cwd=BASE, capture_output=True, text=True)
    if r.stdout.strip():
        print(r.stdout.rstrip())
    if r.returncode != 0:
        if r.stderr.strip():
            print(r.stderr.rstrip())
        if check:
            sys.exit("[失败] 命令返回 %d" % r.returncode)
    return r.returncode == 0


def parse_repo(url):
    s = url.strip().rstrip("/")
    if s.endswith(".git"):
        s = s[:-4]
    m = re.search(r"(?:github\.com[/:])?([^/:]+)/([^/]+)$", s)
    return (m.group(1), m.group(2)) if m else (None, None)


def git_setup(repo):
    print("\n[1/3] 配置 git remote 并推送")
    remotes = subprocess.run(["git", "remote"], cwd=BASE,
                             capture_output=True, text=True).stdout.split()
    if "origin" in remotes:
        run(["git", "remote", "set-url", "origin", repo])
    else:
        run(["git", "remote", "add", "origin", repo])
    run(["git", "push", "-u", "origin", "HEAD"])
    print("  仓库推送完成")


def secrets_via_gh(webhook, secret, keyword):
    if shutil.which("gh") is None:
        return False
    print("\n[2/3] 检测到 gh CLI，自动写入 Secrets")
    run(["gh", "secret", "set", "DINGTALK_WEBHOOK", "--body", webhook])
    if secret:
        run(["gh", "secret", "set", "DINGTALK_SECRET", "--body", secret])
    if keyword:
        run(["gh", "secret", "set", "DINGTALK_KEYWORD", "--body", keyword])
    return True


def secrets_manual(repo, webhook, secret, keyword):
    owner, name = parse_repo(repo)
    url = ("https://github.com/%s/%s/settings/secrets/actions/new"
           % (owner, name)) if owner and name else "https://github.com/settings/secrets"
    print("\n[2/3] 手动填 Secrets（gh CLI 不可用）")
    print("  已自动打开设置页：", url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    print("\n  请依次添加以下 Repository secrets：")
    print("  ┌" + "─" * 66 + "┐")
    print("  │ Name:  DINGTALK_WEBHOOK")
    print("  │ Value: %s" % webhook)
    print("  ├" + "─" * 66 + "┤")
    if secret:
        print("  │ Name:  DINGTALK_SECRET")
        print("  │ Value: %s" % secret)
    else:
        print("  │ （机器人未开加签，DINGTALK_SECRET 可跳过）")
    if keyword:
        print("  ├" + "─" * 66 + "┤")
        print("  │ Name:  DINGTALK_KEYWORD")
        print("  │ Value: %s" % keyword)
    else:
        print("  ├" + "─" * 66 + "┤")
        print("  │ （机器人未开自定义关键词，DINGTALK_KEYWORD 可跳过；")
        print("  │   若开了，填其中一个关键词，消息会自动包含它）")
    print("  ├" + "─" * 66 + "┤")
    print("  │ PAGES_URL = 看板地址（可选，通常自动推导 https://<账号>.github.io/<仓库>/）")
    print("  └" + "─" * 66 + "┘\n")


def inline_credentials(webhook, secret, keyword):
    print("\n[warning] --inline：凭证将明文写入 workflow 并提交进仓库历史")
    ans = input("  确认仓库是私有的且接受凭证入库？输入 yes 继续：").strip().lower()
    if ans != "yes":
        sys.exit("已取消")
    with open(WORKFLOW, "r", encoding="utf-8") as f:
        txt = f.read()
    txt = txt.replace("${{ secrets.DINGTALK_WEBHOOK }}", webhook)
    txt = txt.replace("${{ secrets.DINGTALK_SECRET }}", secret or "")
    txt = txt.replace("${{ secrets.DINGTALK_KEYWORD }}", keyword or "")
    with open(WORKFLOW, "w", encoding="utf-8") as f:
        f.write(txt)
    run(["git", "add", ".github/workflows/hs300_daily.yml"])
    run(["git", "commit", "-m", "config: inline DingTalk credentials"])
    run(["git", "push"])
    print("  已写入并推送")


def open_pages(repo):
    owner, name = parse_repo(repo)
    url = ("https://github.com/%s/%s/settings/pages" % (owner, name)
           if owner and name else "https://github.com/settings/pages")
    print("\n[3/3] 开启 GitHub Pages")
    print("  已自动打开：", url)
    try:
        webbrowser.open(url)
    except Exception:
        pass
    print("  设置 Source = main（或 master）/ root，保存即可")


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--repo", default=REPO_URL)
    ap.add_argument("--webhook", default=DINGTALK_WEBHOOK)
    ap.add_argument("--secret", default=DINGTALK_SECRET)
    ap.add_argument("--keyword", default=DINGTALK_KEYWORD)
    ap.add_argument("--inline", action="store_true", help="凭证明文写入 workflow（仅私有仓库）")
    args = ap.parse_args()

    repo, hook = args.repo.strip(), args.webhook.strip()
    if not repo:
        repo = input("GitHub 仓库地址：").strip()
    if not hook:
        hook = input("钉钉机器人 Webhook：").strip()
    if not repo.startswith("http") or "github.com" not in repo:
        sys.exit("[失败] 仓库地址不合法：%s" % repo)
    if "oapi.dingtalk.com" not in hook:
        sys.exit("[失败] Webhook 不像钉钉地址：%s" % hook)

    secret, keyword = args.secret.strip(), args.keyword.strip()
    git_setup(repo)
    if args.inline:
        inline_credentials(hook, secret, keyword)
    elif not secrets_via_gh(hook, secret, keyword):
        secrets_manual(repo, hook, secret, keyword)
    open_pages(repo)
    print("\n完成。之后每个交易日 16:30（北京）会自动运行并推送钉钉。")


if __name__ == "__main__":
    main()
