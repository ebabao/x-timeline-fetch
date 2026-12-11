#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""跑在 GitHub Runner 上：把 data/*.json 直接渲染成工作台页面。

为什么要在云端生成
------------------
最初页面是在本地沙箱 build 的，但沙箱里的定时任务跑在**独立实例**上，
它写进自己磁盘的产物不会回流到用户看到的那份文件 —— 表现就是"库更新了、
页面没变"。把生成搬到 Runner，页面和数据就永远同源，本地只需要一次 pull。

译文缓存
--------
site/translations.json 存 {推文id: 中文}，随每次提交累积。
这样只有新推文才会调 Bing，不会每轮把 600 条全部重译。

用法：
    python3 build_site.py --datadir data --out docs/index.html --limit 300
"""
import os
import re
import sys
import json
import time
import glob
import argparse
import datetime

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SITE = os.path.join(ROOT, "site")
sys.path.insert(0, SITE)

import site_build                      # noqa: E402
from translator import BingTranslator  # noqa: E402

TRANSLATIONS = os.path.join(SITE, "translations.json")


def parse_ts(t):
    if not t:
        return 0
    if isinstance(t, (int, float)):
        return int(t)
    raw = str(t).strip()
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%dT%H:%M:%S%z", "%Y-%m-%d %H:%M:%S"):
        try:
            dt = datetime.datetime.strptime(raw, fmt)
            if dt.tzinfo:
                return int(dt.timestamp())
            return int(dt.replace(tzinfo=datetime.timezone.utc).timestamp())
        except ValueError:
            continue
    return 0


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


def load_raw(datadir, blocked_accs=None, blocked_kws=None):
    blocked_accs = blocked_accs or set()
    blocked_kws = blocked_kws or []
    rows = []
    for fp in sorted(glob.glob(os.path.join(datadir, "*.json"))):
        name = os.path.basename(fp)
        if name.startswith("_"):
            continue
        handle = name[:-5]
        if handle.lower() in blocked_accs:
            continue
        try:
            data = json.load(open(fp, encoding="utf-8"))
        except Exception as e:
            print("  读取失败 {}: {}".format(name, str(e)[:60]))
            continue
        if isinstance(data, dict):
            data = data.get("items") or data.get("data") or []
        for t in data:
            if not t.get("id"):
                continue
            if blocked_text(t.get("text"), blocked_kws):
                continue
            rows.append({
                "id": str(t["id"]),
                "handle": t.get("user") or handle,
                "ts": parse_ts(t.get("time")),
                "text": t.get("text") or "",
                "zh": None,
                "media": t.get("media") or [],
                "url": t.get("url") or "https://x.com/{}/status/{}".format(handle, t["id"]),
                "like": t.get("like") or 0,
                "reply": t.get("reply") or 0,
                "rt": t.get("rt") or 0,
                "view": t.get("view") or 0,
                "lang": t.get("lang") or "",
            })
    # 同一推文可能被多个账号文件收录，按 id 去重
    seen, uniq = set(), []
    for r in rows:
        if r["id"] in seen:
            continue
        if blocked_accs and str(r["handle"]).lower() in blocked_accs:
            continue
        seen.add(r["id"])
        uniq.append(r)
    return uniq


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datadir", default=os.path.join(ROOT, "data"))
    ap.add_argument("--out", default=os.path.join(ROOT, "docs", "index.html"))
    ap.add_argument("--limit", type=int, default=300, help="单轮最多新译多少条")
    ap.add_argument("--days", type=int, default=0)
    ap.add_argument("--max-items", type=int, default=1000)
    args = ap.parse_args()

    blocked_accs, blocked_kws = load_blocklist(ROOT)
    rows = load_raw(args.datadir, blocked_accs, blocked_kws)
    print("读到 {} 条推文（去重后）".format(len(rows)))
    # 注入页面的黑名单（供管理面板读取云端真实状态）
    block_payload = {"accounts": sorted(blocked_accs), "keywords": sorted(blocked_kws)}

    trans = {}
    if os.path.exists(TRANSLATIONS):
        try:
            trans = json.load(open(TRANSLATIONS, encoding="utf-8"))
        except Exception:
            trans = {}
    print("译文缓存已有 {} 条".format(len(trans)))

    todo = [r for r in rows if r["text"] and not site_build.has_cjk(r["text"])
            and r["id"] not in trans]
    print("需要新译 {} 条（本轮上限 {}）".format(len(todo), args.limit))
    if todo:
        tr = BingTranslator()
        ok = fail = 0
        t0 = time.time()
        for i, r in enumerate(todo[:args.limit], 1):
            try:
                zh = tr.translate(r["text"])
                if zh:
                    trans[r["id"]] = zh
                    ok += 1
                else:
                    fail += 1
            except Exception as e:
                fail += 1
                print("  !! {} {}".format(r["id"], str(e)[:60]))
                if fail % 4 == 0:
                    tr = BingTranslator()
                time.sleep(1.2)
            if i % 25 == 0:
                print("  {}/{} · 成功 {} · {:.0f}s".format(i, min(len(todo), args.limit),
                                                           ok, time.time() - t0))
        print("翻译完成：成功 {} · 失败 {}".format(ok, fail))
        os.makedirs(os.path.dirname(TRANSLATIONS), exist_ok=True)
        json.dump(trans, open(TRANSLATIONS, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=0)

    for r in rows:
        if not site_build.has_cjk(r["text"]):
            r["zh"] = trans.get(r["id"])

    items = site_build.build_items(rows, days=args.days, max_items=args.max_items)
    # 历史总库：从 SQLite 归档库统计读取（fetch 阶段由 history_db.py 写入）
    hist_total = len(rows)
    hp = os.path.join(args.datadir, "_history_stats.json")
    if os.path.exists(hp):
        try:
            hist_total = json.load(open(hp, encoding="utf-8")).get("total", hist_total)
        except Exception:
            pass
    payload = site_build.build_payload(items, last_sync=int(time.time()),
                                       total_all=len(rows), history_total=hist_total,
                                       blocklist=block_payload)
    html = site_build.render(payload)
    os.makedirs(os.path.dirname(args.out), exist_ok=True)
    open(args.out, "w", encoding="utf-8").write(html)
    print("页面已生成 {}（{:.0f} KB · {} 条 · {} 信源 · 中文可读 {}）".format(
        args.out, os.path.getsize(args.out) / 1024, len(items),
        len(payload["accounts"]), payload["view"]["cn"]))

    # ── 重大事件页（彭博涉华）：复用同一份历史库，构建失败不影响主页 ──
    try:
        import subprocess
        ev_script = os.path.join(HERE, "build_events.py")
        ev_tpl = os.path.join(SITE, "events_template.html")
        ev_out = os.path.join(ROOT, "docs", "events.html")
        db = os.path.join(args.datadir, "history.db")
        if os.path.exists(ev_script) and os.path.exists(ev_tpl) and os.path.exists(db):
            r = subprocess.run([sys.executable, ev_script, "--db", db,
                                "--template", ev_tpl, "--out", ev_out],
                               capture_output=True, text=True, timeout=120)
            print(r.stdout.strip() or r.stderr.strip()[:200])
    except Exception as e:
        print("重大事件页构建跳过: {}".format(str(e)[:100]))


if __name__ == "__main__":
    main()
