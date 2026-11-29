#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""重处理 low_conf/blur 复核行里的照片/视频（0.3.0）。

0.3.0 起媒体不再需要内容置信度：low_conf/blur 行里的照片/视频按新规则
重跑——SHA256 查重 → 解码验证（损坏留队列）→ 按生成日期归位
（媒体库/照片/<年>/ 或 媒体库/视频/<年>/，新名 YYYY-MM-DD_HHMMSS[_序号].ext）。
能归位的自动归位并判 approved；缺日期不再是问题（日期链末端是当前时间）；
损坏的、查出真重复的、源文件不在的，一律留队列、只计数，不删不搬。

判定（2026-11-30 王震硬规则）：是否重复只看 SHA256 指纹，同名同大小
≠ 重复；文件名与大小只能做前置筛选。库内查重用 files 表
（DB.get_file_by_sha）+ 本批 seen_sha；dHash 不参与判定（近似不是判定）。
保留份须在库内（工作/家庭/媒体库）且真实存在，两个副本都在收件箱时
不算已归位、本文件照常归位。

流程：取 pending 的 low_conf/blur 行（只取照片/视频扩展名，文档行跳过）
→ 逐行核对（源存在 → SHA256 → files 表查重 → 解码 → 日期目标）
→ dry-run 报数；--apply 时先写逐名清单 JSONL → 再备份 DB → 再批量移动
（curator_core.engine.apply_plan，按源所在顶层分组，operations 记
batch_id，可按批回滚）→ 判 approved（decided_by=system:reprocess-date-0.3.0，
payload 写 moved_to）→ 登记 files 行（0.3.0 起 media 不再登记 scene 标签）。

用法（容器内）：python3 /app/scripts/media_reprocess_review.py --db /data/nas-curator.db --config /data/config/libraries.json [--dry-run] [--apply] [--limit N] [--kinds low_conf,blur]
默认 dry-run，只报数不写盘、不动文件、不动 DB。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import sqlite3
import sys

sys.path.insert(0, "/app")

from common import db as DB  # noqa: E402
from common import register as REG  # noqa: E402
from common import routing as RT  # noqa: E402
from common.hashing import sha256_file  # noqa: E402
from curator_core import engine as CE  # noqa: E402
from media_core import media_exts  # noqa: E402
from media_core.curate import get_image_exts  # noqa: E402
from media_core.damage import check_media  # noqa: E402
from media_core.dateplace import date_target  # noqa: E402

DECIDED_BY = "system:reprocess-date-0.3.0"


def _load_roots(config_path):
    try:
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        return RT.roots_from_config(cfg)
    except (OSError, ValueError):
        return {}


def _kept_in_library(conn, sha, src, roots):
    """files 表里 SHA256 相同的已登记文件，且真实存在、在库内（非收件箱）。

    命中返回保留份路径；否则返回 None（不算重复，本文件照常归位）。
    注意：保留份在收件箱里不算已归位（两个副本都在收件箱，按 dup 口径
    不能删、但本文件可以先归位，另一份轮到时再查重）。"""
    try:
        rows = DB.get_file_by_sha(conn, sha)
    except Exception:
        return None
    for r in rows or []:
        kept = (r or {}).get("path") or ""
        if not kept or os.path.abspath(kept) == os.path.abspath(src):
            continue
        if not os.path.isfile(kept):
            continue
        if RT.library_top(kept, roots) in ("work", "family", "media"):
            return kept
    return None


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="/data/nas-curator.db")
    ap.add_argument("--config", default="/data/config/libraries.json")
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    ap.add_argument("--kinds", default="low_conf,blur")
    args = ap.parse_args()
    do_apply = bool(args.apply)
    kinds = [k.strip() for k in args.kinds.split(",") if k.strip()]
    roots = _load_roots(args.config)
    media_root = (roots or {}).get("media") or "/vol1/1000/媒体库"
    inbox_root = (roots or {}).get("inbox") or "/vol1/1000/收件箱"
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    batch_id = "reprocess-%s" % ts
    print("重处理 kinds=%s（%s）" % (",".join(kinds), "apply" if do_apply else "dry-run"))

    conn = DB.connect(args.db)
    rows = []
    for kind in kinds:
        rows.extend(DB.list_review(conn, status="pending", kind=kind))
    rows.sort(key=lambda r: r.get("id") or 0)
    print("pending 行：%d 条（%s）" % (len(rows), ",".join(kinds)))

    stats = {"rows": len(rows), "non_media": 0, "src_gone": 0, "dup": 0,
             "damaged": 0, "suspect_damage": 0, "unreadable": 0,
             "placeable": 0, "date_source": {}}
    seen_sha = {}      # 本批 SHA256 -> 首个 src（防同批重复）
    seen_targets = set()
    candidates = []    # (review_id, plan-item)
    left = []          # (review_id, src, why) 留队列明细
    n = 0
    for r in rows:
        if args.limit and n >= args.limit:
            break
        n += 1
        rid = r.get("id")
        payload = r.get("payload") or {}
        src = payload.get("src") or ""
        ext = os.path.splitext(src)[1].lower()
        if ext not in media_exts():
            stats["non_media"] += 1
            continue
        if not src or not os.path.isfile(src):
            stats["src_gone"] += 1
            left.append((rid, src, "src-gone"))
            continue
        kind_cn = "照片" if ext in get_image_exts() else "视频"
        try:
            size = os.path.getsize(src)
            mtime = os.path.getmtime(src)
        except OSError:
            stats["src_gone"] += 1
            left.append((rid, src, "stat-failed"))
            continue
        sha = sha256_file(src)
        if not sha:
            stats["damaged"] += 1
            left.append((rid, src, "sha-failed"))
            continue
        # SHA256 定重复：库内已有相同指纹的保留份 → 留队列（dup 另行处置）。
        kept = _kept_in_library(conn, sha, src, roots)
        if kept is not None:
            stats["dup"] += 1
            left.append((rid, src, "dup:kept=%s" % kept))
            continue
        if sha in seen_sha:
            stats["dup"] += 1
            left.append((rid, src, "dup:in-batch-first=%s" % seen_sha[sha]))
            continue
        seen_sha[sha] = src
        # 损坏检查（0.3.0 media_core.damage）：damaged / suspect / unreadable
        #    三档一律留队列（本脚本不删不搬），只计数；suspect 行不在本轮
        #    归位——须人看过再决定，避免把疑似损坏的文件搬进日期归档。
        verdict, dmg_detail = check_media(src, kind_cn)
        if verdict == "damaged":
            stats["damaged"] += 1
            left.append((rid, src, "damaged:%s" % dmg_detail))
            continue
        if verdict == "suspect":
            stats["suspect_damage"] += 1
            left.append((rid, src, "suspect_damage:%s" % dmg_detail))
            continue
        if verdict == "unreadable":
            stats["unreadable"] += 1
            left.append((rid, src, "unreadable:%s" % dmg_detail))
            continue
        tgt = date_target(src, media_root, seen=seen_targets)
        stats["date_source"][tgt["source"]] = stats["date_source"].get(tgt["source"], 0) + 1
        stats["placeable"] += 1
        candidates.append((rid, {
            "src": src, "dst": tgt["dst"], "new_name": tgt["new_name"],
            "category": kind_cn, "confidence": 1.0, "confidence_original": 1.0,
            "reason": tgt["reason"], "evidence": "date:%s" % tgt["source"],
            "action": "move", "kind": "media", "size": size, "ext": ext,
            "sha256": sha, "tags": [], "review_kind": None,
            "date_placed": True, "exif_placed": False,
        }))

    print("dry-run 结果：行 %d，非媒体 %d，源不在 %d，真重复 %d，损坏 %d，"
          "疑似损坏 %d，不可读 %d，可归位 %d"
          % (stats["rows"], stats["non_media"], stats["src_gone"], stats["dup"],
             stats["damaged"], stats["suspect_damage"], stats["unreadable"],
             stats["placeable"]))
    print("日期来源：%s" % json.dumps(stats["date_source"], ensure_ascii=False))
    if not do_apply:
        out_dir = "/data/media_reprocess"
        os.makedirs(out_dir, exist_ok=True)
        summary_path = os.path.join(out_dir, "dry-run-%s.json" % ts)
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "batch_id": batch_id,
                       "left": [{"review_id": rid, "src": s, "why": w}
                                for rid, s, w in left[:300]],
                       "truncated_left": max(0, len(left) - 300)},
                      f, ensure_ascii=False, indent=1)
        print("dry-run 摘要已写：%s（留队列明细截前 300 条）" % summary_path)
        return 0
    if not candidates:
        print("无可归位文件，结束。")
        return 0

    # apply：先写逐名清单，再备份 DB，再按源所在顶层分组移动。
    out_dir = "/data/media_reprocess"
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = os.path.join(out_dir, "reprocess-%s.jsonl" % ts)
    with open(manifest_path, "w", encoding="utf-8") as f:
        for rid, c in candidates:
            f.write(json.dumps({"review_id": rid, "src": c["src"], "dst": c["dst"],
                                "sha256": c["sha256"], "reason": c["reason"]},
                               ensure_ascii=False) + "\n")
    print("清单已写：%s（%d 条）" % (manifest_path, len(candidates)))
    db_dir = os.path.dirname(os.path.abspath(args.db))
    backup_dir = os.path.join(db_dir, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    backup_path = os.path.join(backup_dir,
                               "nas-curator.db.bak-%s-prereprocess" % ts)
    bkp = sqlite3.connect(backup_path)
    try:
        conn.backup(bkp)
    finally:
        bkp.close()
    print("DB 已备份：%s" % backup_path)
    plan_id = DB.create_plan(conn, "media", None,
                             {"n": len(candidates), "move": len(candidates),
                              "review": 0, "batch_id": batch_id,
                              "summary": stats})
    groups = {}
    for rid, item in candidates:
        top = RT.library_top(item["src"], roots) or "inbox"
        root = (roots or {}).get(top) or inbox_root
        groups.setdefault(root, []).append((rid, item))
    moved_total, failed_total = 0, []
    for root, group in groups.items():
        items = [it for _rid, it in group]
        operations, report = CE.apply_plan(items, root, dry_run=False)
        moved_total += report.get("moved", 0)
        failed_total.extend(report.get("failed", []))
        by_src = {it["src"]: (rid, it) for rid, it in group}
        for op in operations:
            DB.add_operation(conn, plan_id, op["src_path"], op["dst_path"],
                             op.get("sha256"), decided_by=DECIDED_BY,
                             batch_id=batch_id)
            rid, item = by_src.get(op["src_path"], (None, {}))
            REG.register_moved_file(conn, op["dst_path"], item,
                                    src_path=op["src_path"])
            if rid is not None:
                DB.decide_review(conn, rid, "approved", decided_by=DECIDED_BY)
                DB.record_review_moved_to(conn, rid, op["dst_path"])
    DB.set_plan_status(conn, plan_id, "done",
                       {"moved": moved_total, "failed": failed_total})
    print("已归位 %d 项，失败 %d 项（计划 #%d，批次 %s）"
          % (moved_total, len(failed_total), plan_id, batch_id))
    for f in failed_total[:10]:
        print("  失败：%s（%s）" % (f.get("src"), f.get("reason")))
    print("回滚：python3 /app/curator.py --db %s rollback --batch-id %s"
          % (args.db, batch_id))
    print("注意：回滚只搬回文件，复核行需另行置回 pending（见试点手册）。")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
