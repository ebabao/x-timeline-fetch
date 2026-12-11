#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 SQLite 历史库生成「重大事件」聚合页 docs/events.html。

筛选口径：分层信源 × 中国信号 × 重大事件词，按权重 + 时间新鲜度排序。
- 信源分层：权威外媒（路透中文/BBC中文/NYT中文）+ 财经KOL（包叔/cnfinancewatch/dmjk001/fxtrader/bboczeng）
- 中国信号：含 中国/北京/人民币/央行/中美/A股/港股 等
- 重大词：政策/关税/芯片/降息/危机/首次/IPO 等，必须命中至少 1 个
- 汇总/盘前/复盘/评论类长文直接排除（不是单一事件）
- 权威外媒额外加权 +2，再按时间新鲜度加分
URL、互动、媒体都来自历史库，与主页同源。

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

# 分层信源：权威外媒涉华即纳入；财经KOL需命中重大词（在 main() 中判断）
AUTH_SOURCES = {"reuterschina", "bbcchinese", "nytchinese"}
KOL_SOURCES = {"baoshu88", "cnfinancewatch", "dmjk001", "fxtrader", "bboczeng"}
BLOOM = ["彭博", "bloomberg"]  # 保留：正文提及彭博的仍然加分
CHINA = ["中国", "中共", "北京", "上海", "人民币", "中美", "中国经济", "中国央行",
         "习近平", "china", "beijing", "yuan", "pboc", "sino", "中国股市", "a股",
         "港股", "恒生", "国务院", "发改委", "财政部", "商务部"]
WEIGHT = {
    "重大": 5, "突发": 5, "紧急": 5, "危机": 4, "暴跌": 4, "暴涨": 4, "首次": 4,
    "历史": 3, "降息": 3, "加息": 3, "央行": 3, "关税": 3, "制裁": 3, "政策": 3,
    "批准": 3, "ipo": 3, "上市": 3, "禁令": 3, "谈判": 2, "协议": 2, "限制": 2,
    "芯片": 2, "宣布": 2, "发布": 2, "暂停": 2, "恢复": 2, "出台": 2, "反制": 2,
    "介入": 2, "出手": 2, "计划": 1, "预计": 1,
}
NOISE = re.compile(r"盘前|盘后|午间|早间|复盘|热点财经新闻综述|二十条|散户热议|信息汇总|市场评论|一周|个人观点|仅供参考")
BLOCKLIST_FILE = "blocked.json"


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
    ap.add_argument("--limit", type=int, default=120)
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    template = args.template or os.path.join(root, "site", "events_template.html")
    out = args.out or os.path.join(root, "docs", "events.html")

    blocked_accs, blocked_kws = load_blocklist(root)
    conn = sqlite3.connect(args.db)
    now = time.time()
    rows = []
    for rid, ts, user, name, text, url, media, like, rt in conn.execute(
            "SELECT id,ts,user,name,text,url,media,like,rt FROM tweets ORDER BY ts DESC"):
        if not text:
            continue
        if user and user.lower() in blocked_accs:
            continue
        if blocked_text(text, blocked_kws):
            continue
        # 分层信源筛选
        u = (user or "").lower()
        if u not in AUTH_SOURCES and u not in KOL_SOURCES:
            continue
        if not hits(text, CHINA):
            continue
        if NOISE.search(text):
            continue
        mh = hits(text, WEIGHT)
        if not mh:
            continue
        sc = sum(WEIGHT.get(k, 1) for k in set(mh))
        if u in AUTH_SOURCES:
            sc += 2  # 权威外媒加权
        if hits(text, BLOOM):
            sc += 1  # 提及彭博额外加权
        age = (now - ts) / 86400 if ts else 9999
        fresh = 3 if age <= 7 else (1 if age <= 30 else 0)
        try:
            med = json.loads(media) if isinstance(media, str) else (media or [])
        except Exception:
            med = []
        if isinstance(med, dict):
            med = med.get("all", [])
        rows.append({
            "id": str(rid), "ts": ts or 0, "user": user or "", "name": name or user or "",
            "text": text, "url": url or "", "m": [m.get("url") for m in med
                if isinstance(m, dict) and m.get("url")][:3],
            "lk": like or 0, "rt": rt or 0, "score": sc + fresh,
        })
    conn.close()
    rows.sort(key=lambda r: (-r["score"], -r["ts"]))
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
    print("重大事件页生成 %s（%.0f KB · %d 条）" %
          (out, os.path.getsize(out) / 1024, len(rows)))


if __name__ == "__main__":
    main()
