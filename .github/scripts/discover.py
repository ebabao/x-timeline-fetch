#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""进化学习：自动发现并加入「中文彭博搬运号」到 accounts.txt。

跑在 GitHub Runner（沙箱 IP 被 FxTwitter 限流，这里不行）。

流程
----
1. 读候选池 candidates.json（宽进）+ 已验证记录 discovered.json（避免重复）
2. 跳过：已在 accounts.txt、在 blocked.json 黑名单、已验证过、本轮名额已满
3. 对每个候选：用 FxTwitter v2 抓最近 N 条推文
4. 计算：中文率（含 CJK 的条数占比）+ 彭博命中数（含 彭博/bloomberg）
5. 达标判定：
   - 必须中文率 >= 40%（保证是中文号，符合工作台定位）
   - 且 彭博命中 >= 1（保证搬运彭博）
   - 或 中文率 >= 75% 且抓取成功（纯中文财经号，即使暂无彭博也纳入，扩大池子）
6. 达标者追加到 accounts.txt 末尾（带备注），并记录到 discovered.json
7. 每轮最多加 MAX_ADD 个，避免一次性污染

用法：
    python3 discover.py --root . --limit 30 --max-add 8
"""
import os
import re
import json
import time
import argparse
import datetime

import requests

UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36")
CJK = re.compile(r"[\u4e00-\u9fff]")
BLOOM = re.compile(r"彭博|bloomberg", re.I)
# 币圈/交易噪声号：即使中文率高也不纳入
NOISE = re.compile(r"binance|okx|bitget|bybit|coinbase|crypto|bitcoin|eth|usdt|合约|喊单", re.I)
# 永久剔除的号（与 fetch_timelines.py 的 REMOVED_ACCOUNTS 保持一致）：discover 不得加回
REMOVED = {"rfi_cn", "scmpnews", "business", "scmpchinese"}


def log(msg):
    print("[discover] " + str(msg), flush=True)


def load_json(path, default):
    try:
        return json.load(open(path, encoding="utf-8"))
    except Exception:
        return default


def read_monitored(path):
    """读当前 accounts.txt 里已启用的 handle（去掉行尾 # 注释）"""
    accs = set()
    try:
        for line in open(path, encoding="utf-8"):
            line = line.split("#", 1)[0].strip()
            if re.fullmatch(r"[A-Za-z0-9_]{2,20}", line):
                accs.add(line.lower())
    except Exception:
        pass
    return accs


def load_blocklist(path):
    d = load_json(path, {})
    return {str(x).strip().lstrip("@").lower() for x in d.get("accounts", []) if str(x).strip()}


def fetch_statuses(handle, limit=30):
    """FxTwitter v2 抓最近推文，返回 [(text, lang), ...] 或 None（失败）"""
    url = "https://api.fxtwitter.com/2/profile/{}/statuses".format(handle)
    for attempt in range(3):
        try:
            r = requests.get(url, headers={"User-Agent": UA}, timeout=30)
            j = r.json()
            if r.status_code == 200 and j.get("code") == 200 and j.get("results"):
                out = []
                for t in j["results"]:
                    if t.get("type") not in (None, "status"):
                        continue
                    out.append((t.get("text") or "", t.get("lang") or ""))
                return out[:limit]
            last = "HTTP {} / code {}".format(r.status_code, j.get("code"))
        except Exception as e:
            last = "{}: {}".format(type(e).__name__, str(e)[:60])
        time.sleep(2 + attempt * 2)
    log("  抓取失败 {}: {}".format(handle, last))
    return None


def evaluate(handle, limit=30):
    """返回 (verdict, stats)；verdict in add/skip/invalid"""
    items = fetch_statuses(handle, limit)
    if items is None:
        return "invalid", {"error": "fetch_failed"}
    if not items:
        return "invalid", {"error": "empty"}
    texts = [t for t, _ in items]
    n = len(texts)
    cn = sum(1 for t in texts if CJK.search(t))
    bloom = sum(1 for t in texts if BLOOM.search(t))
    cn_rate = cn / n
    # 噪声号：简介里常有币圈词，且推文高频命中噪声词
    noise = sum(1 for t in texts if NOISE.search(t))
    noise_rate = noise / n
    stats = {"n": n, "cn": cn, "cn_rate": round(cn_rate, 3),
             "bloom": bloom, "noise_rate": round(noise_rate, 3)}
    if noise_rate >= 0.5:
        return "skip", stats
    if cn_rate >= 0.4 and bloom >= 1:
        return "add", stats
    if cn_rate >= 0.75:
        return "add", stats
    return "skip", stats


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--root", default=".")
    ap.add_argument("--limit", type=int, default=30)
    ap.add_argument("--max-add", type=int, default=8)
    args = ap.parse_args()

    root = args.root
    cand_path = os.path.join(root, "candidates.json")
    disc_path = os.path.join(root, "discovered.json")
    acc_path = os.path.join(root, "accounts.txt")
    blk_path = os.path.join(root, "blocked.json")

    cand = load_json(cand_path, {})
    handles = [str(x).strip().lstrip("@") for x in cand.get("handles", []) if str(x).strip()]
    discovered = load_json(disc_path, {})
    monitored = read_monitored(acc_path)
    blocked = load_blocklist(blk_path)

    log("候选 {} · 已监控 {} · 已验证 {} · 黑名单 {}".format(
        len(handles), len(monitored), len(discovered), len(blocked)))

    added = []
    now = datetime.datetime.now(datetime.timezone(datetime.timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    for h in handles:
        low = h.lower()
        if len(added) >= args.max_add:
            log("本轮已达上限 {}，停止".format(args.max_add))
            break
        if low in monitored:
            continue
        if low in blocked:
            continue
        if low in REMOVED:
            log("  ⛔ @{} 在永久剔除名单，跳过".format(h))
            discovered[low] = {"verdict": "skip", "stats": {"reason": "removed"}, "checked_at": now}
            continue
        if low in discovered:
            continue
        log("验证 @{} ...".format(h))
        verdict, stats = evaluate(h, args.limit)
        discovered[low] = {"verdict": verdict, "stats": stats, "checked_at": now}
        if verdict == "add":
            added.append((h, stats))
            log("  ✅ 加入 @{} {}".format(h, stats))
            time.sleep(0.5)
        elif verdict == "invalid":
            log("  ⏭ 无效 @{} {}".format(h, stats))
        else:
            log("  ⏭ 跳过 @{} {}".format(h, stats))

    # 追加到达标的账号
    if added:
        with open(acc_path, "a", encoding="utf-8") as f:
            f.write("\n# ─────────────────────────────────────────────────────────\n")
            f.write("# 自动发现加入（discover.py · {}）\n".format(now))
            for h, stats in added:
                note = "中文率{}% · 彭博{}条 · 自动验证加入".format(
                    int(stats["cn_rate"] * 100), stats.get("bloom", 0))
                f.write("{}             # {}\n".format(h, note))

    # 写回已验证记录
    json.dump(discovered, open(disc_path, "w", encoding="utf-8"), ensure_ascii=False, indent=1)
    log("完成：本轮加入 {} 个 · 累计验证 {} 个".format(len(added), len(discovered)))


if __name__ == "__main__":
    main()
