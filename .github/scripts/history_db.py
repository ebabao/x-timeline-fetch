#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""把所有 data/*.json 的推文增量合并进 SQLite 历史库（只增不减）。

为什么需要它
------------
data/*.json 每账号有保留上限（默认 500 条，baoshu88 2000），
更早的历史在每轮抓取时会被截断丢弃。history.db 是**永久归档**：
按推文 id 去重，一旦入库就永久保留，不再随 JSON 截断而丢失。

设计要点
--------
- 每轮由 workflow 调用；已入库 id 用 INSERT OR IGNORE 跳过；
  只有真正有新增/删除时才 COMMIT，避免二进制库文件每轮无谓变动。
- 已剔除账号（REMOVED_ACCOUNTS）的记录主动删除，防止旧 checkout 复活。
- 统计写 data/_history_stats.json，供 build_site.py 注入页面 KPI。

用法：
    python3 history_db.py --datadir data --db data/history.db
"""
import os
import re
import json
import glob
import time
import sqlite3
import argparse
import datetime

# 与 fetch_timelines.py 保持一致
REMOVED_ACCOUNTS = {"RFI_Cn", "SCMPNews", "business", "SCMPChinese"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS tweets (
  id TEXT PRIMARY KEY,
  ts INTEGER NOT NULL DEFAULT 0,
  time TEXT,
  user TEXT,
  name TEXT,
  text TEXT,
  reply INTEGER DEFAULT 0,
  like INTEGER DEFAULT 0,
  rt INTEGER DEFAULT 0,
  view INTEGER DEFAULT 0,
  lang TEXT,
  media TEXT,
  url TEXT,
  src TEXT
);
CREATE INDEX IF NOT EXISTS idx_user ON tweets(user);
CREATE INDEX IF NOT EXISTS idx_ts ON tweets(ts);
"""

CJK = re.compile(r"[\u4e00-\u9fff]")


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


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--datadir", default="data")
    ap.add_argument("--db", default=None)
    args = ap.parse_args()
    db_path = args.db or os.path.join(args.datadir, "history.db")

    fresh = not os.path.exists(db_path)
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    before = conn.execute("SELECT COUNT(*) FROM tweets").fetchone()[0]

    # 清理已剔除账号的记录（防止旧 checkout 复活的 JSON 把它们带回库里）
    for h in REMOVED_ACCOUNTS:
        conn.execute("DELETE FROM tweets WHERE user=?", (h,))

    inserted = 0
    skipped_bad = 0
    for fp in sorted(glob.glob(os.path.join(args.datadir, "*.json"))):
        name = os.path.basename(fp)
        if name.startswith("_"):
            continue
        handle = name[:-5]
        if handle in REMOVED_ACCOUNTS:
            continue
        try:
            data = json.load(open(fp, encoding="utf-8"))
        except Exception as e:
            print("  跳过损坏文件 %s: %s" % (name, str(e)[:50]))
            skipped_bad += 1
            continue
        if isinstance(data, dict):
            data = data.get("items") or data.get("data") or []
        if not isinstance(data, list):
            continue
        for t in data:
            tid = str(t.get("id") or "")
            if not tid:
                continue
            cur = conn.execute(
                "INSERT OR IGNORE INTO tweets VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (tid, parse_ts(t.get("time")), t.get("time"),
                 t.get("user") or handle, t.get("name"), t.get("text") or "",
                 t.get("reply") or 0, t.get("like") or 0, t.get("rt") or 0,
                 t.get("view") or 0, t.get("lang"),
                 json.dumps(t.get("media") or [], ensure_ascii=False),
                 t.get("url") or "", t.get("src") or ""))
            inserted += cur.rowcount

    after = conn.execute("SELECT COUNT(*) FROM tweets").fetchone()[0]
    accounts = conn.execute("SELECT COUNT(DISTINCT user) FROM tweets").fetchone()[0]

    cn = 0
    oldest = newest = 0
    for ts, text in conn.execute("SELECT ts, text FROM tweets"):
        if CJK.search(text or ""):
            cn += 1
        if ts:
            oldest = ts if not oldest or ts < oldest else oldest
            newest = ts if ts > newest else newest

    stats = {
        "total": after, "accounts": accounts, "cn": cn,
        "oldest": oldest, "newest": newest,
        "added": inserted, "ran_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
    }
    stat_path = os.path.join(args.datadir, "_history_stats.json")

    if after == before and inserted == 0 and not fresh:
        conn.rollback()
        stats["changed"] = False
    else:
        conn.commit()
        stats["changed"] = True
        os.makedirs(os.path.dirname(stat_path) or ".", exist_ok=True)
        json.dump(stats, open(stat_path, "w", encoding="utf-8"),
                  ensure_ascii=False, indent=1)
    conn.close()

    print("历史库 %s | 共 %d 条 / %d 账号 / %d 中文 | 本轮新增 %d | 写盘=%s | 跳过损坏 %d"
          % (db_path, after, accounts, cn, inserted, stats["changed"], skipped_bad))
    if oldest:
        tz = datetime.timezone(datetime.timedelta(hours=8))
        print("  时间跨度: %s ~ %s" % (
            datetime.datetime.fromtimestamp(oldest, tz).strftime("%Y-%m-%d"),
            datetime.datetime.fromtimestamp(newest, tz).strftime("%Y-%m-%d")))


if __name__ == "__main__":
    main()
