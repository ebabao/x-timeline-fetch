#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 SQLite 历史库生成「重大事件」聚合页 docs/events.html。

筛选口径（2026-12-13 起）：正文含「彭博 / Bloomberg」即收录，按时间倒序排列（最新在前）。
- 唯一硬门槛：彭博 / Bloomberg
- 仍尊重用户的拉黑账号与屏蔽关键词（blocked.json）
- 不再限制是否涉华、是否命中重大词、是否为盘前/复盘长文
URL、互动、媒体都来自历史库，与主页同源。

中文译文（2026-12-13 起）：
- 英文推文从 site/translations.json 按推文 id 取回首页已生成好的中文译文，
  以 zh 字段注入；前端优先显示译文，可切换查看英文原文。
- 不调用任何翻译接口，纯复用缓存，零额外成本。

用法：
    python3 build_events.py --db data/history.db --template site/events_template.html \
        --out docs/events.html
"""
import os
import re
import json
import time
import sqlite3
import argparse
import datetime

BLOOM = ["彭博", "bloomberg"]  # 唯一硬性关键词
BLOCKLIST_FILE = "blocked.json"
CJK = re.compile(r"[\u4e00-\u9fff]")


def load_blocklist(root):
    accs, kws = set(), []
    try:
        d = json.load(open(os.path.join(root, BLOCKLIST_FILE), encoding="utf-8"))
        accs = {str(x).strip().lstrip("@").lower() for x in d.get("accounts", []) if str(x).strip()}
        kws = [str(x).strip().lower() for x in d.get("keywords", []) if str(x).strip()]
    except Exception:
        pass
    return accs, kws


def blocked_text(text, keywords):
    if not keywords or not text:
        return False
    low = str(text).lower()
    return any(k in low for k in keywords)


def hits(text, kws):
    low = (text or "").lower()
    return [k for k in kws if k in low]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/history.db")
    ap.add_argument("--template", default=None)
    ap.add_argument("--out", default=None)
    ap.add_argument("--limit", type=int, default=300)
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    template = args.template or os.path.join(root, "site", "events_template.html")
    out = args.out or os.path.join(root, "docs", "events.html")
    trans_path = os.path.join(root, "site", "translations.json")

    # 复用首页译文缓存：{推文id: 中文}，不额外调用翻译接口
    trans = {}
    if os.path.exists(trans_path):
        try:
            trans = json.load(open(trans_path, encoding="utf-8"))
        except Exception:
            trans = {}

    blocked_accs, blocked_kws = load_blocklist(root)
    conn = sqlite3.connect(args.db)
    rows = []
    zh_count = 0
    for rid, ts, user, name, text, url, media, like, rt in conn.execute(
            "SELECT id,ts,user,name,text,url,media,like,rt FROM tweets ORDER BY ts DESC"):
        if not text:
            continue
        if user and user.lower() in blocked_accs:
            continue
        if blocked_text(text, blocked_kws):
            continue
        # 唯一硬门槛：正文含彭博 / Bloomberg
        if not hits(text, BLOOM):
            continue
        try:
            med = json.loads(media) if isinstance(media, str) else (media or [])
        except Exception:
            med = []
        if isinstance(med, dict):
            med = med.get("all", [])
        # media 可能是纯 URL 字符串数组，也可能是 [{"url": ...}, ...]，两种都兼容
        pics = []
        for m in (med or []):
            if isinstance(m, str) and m.strip():
                pics.append(m.strip())
            elif isinstance(m, dict) and (m.get("url") or m.get("media_url")):
                pics.append(m.get("url") or m.get("media_url"))
        # 英文推文挂中文译文（仅当原文无中文且缓存里有）
        zh = ""
        if not CJK.search(text) and str(rid) in trans:
            zh = trans[str(rid)] or ""
        if zh:
            zh_count += 1
        rows.append({
            "id": str(rid), "ts": ts or 0, "user": user or "", "name": name or user or "",
            "text": text, "zh": zh, "url": url or "", "m": pics[:3],
            "lk": like or 0, "rt": rt or 0,
        })
    conn.close()
    rows.sort(key=lambda r: -r["ts"])  # 纯时间倒序，最新在前
    rows = rows[:args.limit]

    tz = datetime.timezone(datetime.timedelta(hours=8))
    gen = datetime.datetime.now(tz).strftime("%m-%d %H:%M")
    tpl = open(template, encoding="utf-8").read()
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    html = (tpl.replace("__DATA__", payload)
               .replace("__COUNT__", str(len(rows)))
               .replace("__GEN__", gen))
    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(html)
    print("重大事件页生成 %s（%.0f KB · %d 条 · %d 条附中文译文 · 缓存%d条）" %
          (out, os.path.getsize(out) / 1024, len(rows), zh_count, len(trans)))


if __name__ == "__main__":
    main()
