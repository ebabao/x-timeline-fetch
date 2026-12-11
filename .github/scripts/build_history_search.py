#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""从 SQLite 历史库生成独立的历史全文检索页 docs/history.html。

为什么独立成页
--------------
全量数据约 6 MB，若内联进 HTML 会导致页面加载超时（尤其慢网）。
改为数据外置：HTML 只保留框架（约 20KB 秒开），数据写独立 JSON 文件由页面异步 fetch。
JSON 走 gzip 压缩传输，且可显示加载进度。

用法：
    python3 build_history_search.py --db data/history.db \
        --template site/history_template.html --out docs/history.html
"""
import os
import re
import json
import time
import sqlite3
import argparse
import datetime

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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="data/history.db")
    ap.add_argument("--template", default=None)
    ap.add_argument("--out", default=None)
    args = ap.parse_args()

    here = os.path.dirname(os.path.abspath(__file__))
    root = os.path.dirname(os.path.dirname(here))
    template = args.template or os.path.join(root, "site", "history_template.html")
    out = args.out or os.path.join(root, "docs", "history.html")

    conn = sqlite3.connect(args.db)
    blocked_accs, blocked_kws = load_blocklist(root)
    rows = [[str(r[0]), int(r[1] or 0), r[2] or "", r[3] or "",
             r[4] or "", r[5] or "", r[6] or "[]"]
            for r in conn.execute(
                "SELECT id, ts, user, name, text, url, media FROM tweets ORDER BY ts DESC")]
    # 展示层再过滤一遍黑名单（即使历史库有残留也不展示）
    if blocked_accs or blocked_kws:
        before = len(rows)
        rows = [r for r in rows if r[2].lower() not in blocked_accs
                and not blocked_text(r[4], blocked_kws)]
        print("检索页黑名单过滤: {} -> {} 条".format(before, len(rows)))
    total = len(rows)
    accounts = len(set(r[2] for r in rows))
    cn = conn.execute("SELECT COUNT(*) FROM tweets WHERE text LIKE '%[一-龥]%'").fetchone()[0]
    # 用 Python 精确统计中文
    cjk = re.compile(r"[\u4e00-\u9fff]")
    cn = sum(1 for r in rows if cjk.search(r[4]))
    oldest = min((r[1] for r in rows if r[1]), default=0)
    newest = max((r[1] for r in rows if r[1]), default=0)
    conn.close()

    tz = datetime.timezone(datetime.timedelta(hours=8))
    def ym(ts):
        return datetime.datetime.fromtimestamp(ts, tz).strftime("%Y-%m") if ts else "-"
    span = ym(oldest) + " ~ " + ym(newest)
    gen = datetime.datetime.now(tz).strftime("%m-%d %H:%M")

    tpl = open(template, encoding="utf-8").read()
    payload = json.dumps(rows, ensure_ascii=False, separators=(",", ":"))
    html = (tpl.replace("__TOTAL__", str(total))
               .replace("__ACCOUNTS__", str(accounts))
               .replace("__CN__", str(cn))
               .replace("__SPAN__", span)
               .replace("__GEN__", gen))

    os.makedirs(os.path.dirname(out), exist_ok=True)
    open(out, "w", encoding="utf-8").write(html)
    # 数据分片外置：每片 CHUNK 条，页面先加载第一片秒开，其余后台增量加载
    CHUNK = 1200
    chunks = [rows[i:i + CHUNK] for i in range(0, len(rows), CHUNK)]
    chunk_dir = os.path.join(os.path.dirname(out), "history_data")
    os.makedirs(chunk_dir, exist_ok=True)
    # 清理旧分片
    import glob
    for f in glob.glob(os.path.join(chunk_dir, "part*.json")):
        os.remove(f)
    manifest = []
    for idx, ch in enumerate(chunks):
        fn = "part{:02d}.json".format(idx)
        fp = os.path.join(chunk_dir, fn)
        open(fp, "w", encoding="utf-8").write(
            json.dumps(ch, ensure_ascii=False, separators=(",", ":")))
        manifest.append({"file": "history_data/" + fn, "n": len(ch),
                         "bytes": os.path.getsize(fp)})
    # manifest：首片+统计，页面先读它
    mf = {"parts": manifest, "total": total, "accounts": accounts, "cn": cn}
    open(os.path.join(os.path.dirname(out), "history_manifest.json"), "w",
         encoding="utf-8").write(json.dumps(mf, ensure_ascii=False))
    size_kb = sum(m["bytes"] for m in manifest) / 1024
    print("检索页生成 %s（%.0f KB 框架 + %d 分片共 %.0f KB · %d 条 · %d 账号 · 中文 %d）"
          % (out, os.path.getsize(out) / 1024, len(manifest), size_kb, total, accounts, cn))


if __name__ == "__main__":
    main()
