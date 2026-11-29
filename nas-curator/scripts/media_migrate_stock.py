#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""存量迁移：媒体库已有照片/视频改按生成日期组织（0.3.0）。

范围：媒体库 照片/ 与 视频/ 下的内容文件夹（已归位文件，只改组织方式）。
不碰：99-待确认/（dup holding，已裁决）、_Review/（待复核区，另走
复核重处理；dry-run 里单独计数）、非媒体文件、.lrv 代理文件。
不删任何文件：库内真重复（SHA256 相同）与确认损坏的文件只计数、列清单、
留在原位，另行处置。

判定（2026-11-30 王震硬规则）：是否重复只看 SHA256 指纹，同名同大小
≠ 重复；文件名与大小只能做前置筛选，不能做判定依据。重命名时的顺序号
只是命名冲突的解法，不是重复判定。

流程：扫描 → SHA256 建库内去重表 → 解码验证（损坏留原位）→
按生成日期算目标（媒体库/照片/<年>/ 或 媒体库/视频/<年>/，新名
YYYY-MM-DD_HHMMSS[_序号].ext）→ dry-run 报数；--apply 时先写逐名清单
JSONL → 再备份 DB → 再批量移动（curator_core.engine.apply_plan，
operations 记 batch_id，可按批回滚）→ 登记 files 行（register_moved_file，
0.3.0 起 media 不再登记 scene 标签）。

幂等（断点续跑）：已按日期方案归位的文件（照片/<年>/YYYY-MM-DD_HHMMSS
[_序号].ext）再次扫描时直接认作已归位、不再移动；中途失败重跑时，已搬的
跳过、未搬的继续。'now' 日期来源的文件也一样——认名字格式，不重算日期。

用法（容器内）：python3 /app/scripts/media_migrate_stock.py --db /data/nas-curator.db --config /data/config/libraries.json [--dry-run] [--apply] [--limit N]
默认 dry-run，只报数不写盘、不动文件、不动 DB。
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import re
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

DECIDED_BY = "system:migrate-date-0.3.0"
# 已按日期方案归位的文件名格式：YYYY-MM-DD_HHMMSS[_序号].ext
_DATED_RE = re.compile(r"^\d{4}-\d{2}-\d{2}_\d{6}(_\d+)?\.[^.]+$", re.IGNORECASE)
_YEAR_RE = re.compile(r"^\d{4}$")

SKIP_DIRS = {".DS_Store", "Thumbs.db", "@eaDir", "#recycle"}


def _load_media_root(config_path):
    try:
        with open(config_path, encoding="utf-8") as f:
            cfg = json.load(f)
        for lib in cfg.get("libraries") or []:
            if lib.get("id") == "media" and lib.get("root"):
                return lib["root"]
    except (OSError, ValueError):
        pass
    return "/vol1/1000/媒体库"


def _is_dated_placed(path, media_root):
    """已按日期方案归位：照片/<年>/YYYY-MM-DD_HHMMSS[_序号].ext。"""
    try:
        rel = os.path.relpath(path, media_root)
    except ValueError:
        return False
    parts = rel.split(os.sep)
    if len(parts) != 3:
        return False
    if parts[0] not in ("照片", "视频"):
        return False
    if not _YEAR_RE.match(parts[1]):
        return False
    return bool(_DATED_RE.match(parts[2]))


def _scan(media_root):
    """扫描照片/视频内容文件夹；_Review 单独计数，不进迁移。"""
    files, review_n = [], 0
    for sub in ("照片", "视频"):
        base = os.path.join(media_root, sub)
        if not os.path.isdir(base):
            continue
        for root, dirs, names in os.walk(base):
            dirs[:] = [d for d in dirs
                       if not d.startswith(".") and d not in SKIP_DIRS
                       and d != RT.DUP_HOLDING_TOP]
            for fn in names:
                if fn.startswith(".") or fn.startswith("._"):
                    continue
                files.append(os.path.join(root, fn))
    review_base = os.path.join(media_root, "_Review")
    if os.path.isdir(review_base):
        for root, dirs, names in os.walk(review_base):
            dirs[:] = [d for d in dirs if not d.startswith(".")]
            for fn in names:
                if fn.startswith(".") or fn.startswith("._"):
                    continue
                if os.path.splitext(fn)[1].lower() in media_exts():
                    review_n += 1
    files.sort()
    return files, review_n


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--db", default="/data/nas-curator.db")
    ap.add_argument("--config", default="/data/config/libraries.json")
    ap.add_argument("--media-root", default="")
    ap.add_argument("--dry-run", action="store_true", default=True)
    ap.add_argument("--apply", action="store_true")
    ap.add_argument("--limit", type=int, default=0)
    args = ap.parse_args()
    do_apply = bool(args.apply)
    media_root = args.media_root or _load_media_root(args.config)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    batch_id = "migrate-%s" % ts
    print("媒体库：%s（%s）" % (media_root, "apply" if do_apply else "dry-run"))

    files, review_n = _scan(media_root)
    print("扫描：照片/视频下 %d 个文件；_Review 待复核区媒体 %d 个（本次不碰）"
          % (len(files), review_n))

    stats = {"scanned": len(files), "non_media": 0, "already": 0,
             "placeable": 0, "dup_in_library": 0, "damaged": 0,
             "suspect_damage": 0, "unreadable": 0,
             "date_source": {}, "year": {}, "sequenced": 0}
    seen_sha = {}      # sha256 -> 首个出现的库内路径（SHA256 定重复）
    seen_targets = set()
    candidates = []    # 待搬项
    dup_list, damaged_list, suspect_list, unreadable_list = [], [], [], []
    n = 0
    for path in files:
        if args.limit and n >= args.limit:
            break
        n += 1
        ext = os.path.splitext(path)[1].lower()
        if ext not in media_exts():
            stats["non_media"] += 1
            continue
        if _is_dated_placed(path, media_root):
            stats["already"] += 1
            continue
        kind_cn = "照片" if ext in get_image_exts() else "视频"
        try:
            size = os.path.getsize(path)
            mtime = os.path.getmtime(path)
        except OSError:
            stats["damaged"] += 1
            damaged_list.append({"src": path, "why": "stat-failed"})
            continue
        # SHA256 定重复（同名同大小不算；大小只作前置筛选，不做判定）。
        sha = sha256_file(path)
        if not sha:
            stats["damaged"] += 1
            damaged_list.append({"src": path, "why": "sha-failed"})
            continue
        kept = seen_sha.get(sha)
        if kept is not None:
            stats["dup_in_library"] += 1
            dup_list.append({"src": path, "kept": kept, "sha256": sha})
            continue
        seen_sha[sha] = path
        # 损坏检查（0.3.0 media_core.damage）：damaged = 严格解码失败，
        #    suspect = 疑似部分损坏（警告/灰带/中途失败），unreadable =
        #    认不出格式；三档一律留原位（本脚本不删不搬），只计数。
        verdict, dmg_detail = check_media(path, kind_cn)
        if verdict == "damaged":
            stats["damaged"] += 1
            damaged_list.append({"src": path, "why": dmg_detail})
            continue
        if verdict == "suspect":
            stats["suspect_damage"] += 1
            suspect_list.append({"src": path, "why": dmg_detail})
            continue
        if verdict == "unreadable":
            stats["unreadable"] += 1
            unreadable_list.append({"src": path, "why": dmg_detail})
            continue
        tgt = date_target(path, media_root, seen=seen_targets)
        if os.path.abspath(tgt["dst"]) == os.path.abspath(path):
            stats["already"] += 1
            continue
        if tgt["new_name"] != tgt["dt"].strftime("%Y-%m-%d_%H%M%S") + ext:
            stats["sequenced"] += 1
        stats["date_source"][tgt["source"]] = stats["date_source"].get(tgt["source"], 0) + 1
        stats["year"][str(tgt["dt"].year)] = stats["year"].get(str(tgt["dt"].year), 0) + 1
        stats["placeable"] += 1
        candidates.append({
            "src": path, "dst": tgt["dst"], "new_name": tgt["new_name"],
            "category": kind_cn, "confidence": 1.0, "confidence_original": 1.0,
            "reason": tgt["reason"], "evidence": "date:%s" % tgt["source"],
            "action": "move", "kind": "media", "size": size, "ext": ext,
            "sha256": sha, "tags": [], "review_kind": None,
            "date_placed": True, "exif_placed": False,
        })
        if n % 500 == 0:
            print("PROG %d/%d placeable=%d dup=%d damaged=%d suspect=%d"
                  % (n, len(files), stats["placeable"],
                     stats["dup_in_library"], stats["damaged"],
                     stats["suspect_damage"]), flush=True)

    print("dry-run 结果：扫描 %d，非媒体 %d，已归位 %d，可搬 %d，"
          "库内真重复 %d，损坏 %d，疑似损坏 %d，不可读 %d，加顺序号 %d"
          % (stats["scanned"], stats["non_media"], stats["already"],
             stats["placeable"], stats["dup_in_library"], stats["damaged"],
             stats["suspect_damage"], stats["unreadable"],
             stats["sequenced"]))
    print("日期来源：%s" % json.dumps(stats["date_source"], ensure_ascii=False))
    print("年份分布：%s" % json.dumps(stats["year"], ensure_ascii=False, sort_keys=True))
    if not do_apply:
        out_dir = "/data/media_migrate"
        os.makedirs(out_dir, exist_ok=True)
        summary_path = os.path.join(out_dir, "dry-run-%s.json" % ts)
        with open(summary_path, "w", encoding="utf-8") as f:
            json.dump({"stats": stats, "batch_id": batch_id,
                       "dup_in_library": dup_list[:200],
                       "damaged": damaged_list[:200],
                       "suspect_damage": suspect_list[:200],
                       "unreadable": unreadable_list[:200],
                       "truncated_dup": max(0, len(dup_list) - 200),
                       "truncated_damaged": max(0, len(damaged_list) - 200),
                       "truncated_suspect": max(0, len(suspect_list) - 200),
                       "truncated_unreadable": max(0, len(unreadable_list) - 200)},
                      f, ensure_ascii=False, indent=1)
        print("dry-run 摘要已写：%s（dup/损坏/疑似/不可读清单各截前 200 条）" % summary_path)
        return 0
    if not candidates:
        print("无可搬文件，结束。")
        return 0

    # apply：先写逐名清单，再备份 DB，再批量移动。
    out_dir = "/data/media_migrate"
    os.makedirs(out_dir, exist_ok=True)
    manifest_path = os.path.join(out_dir, "migrate-%s.jsonl" % ts)
    with open(manifest_path, "w", encoding="utf-8") as f:
        for c in candidates:
            f.write(json.dumps({"src": c["src"], "dst": c["dst"],
                                "sha256": c["sha256"], "reason": c["reason"]},
                               ensure_ascii=False) + "\n")
    print("清单已写：%s（%d 条）" % (manifest_path, len(candidates)))
    db_dir = os.path.dirname(os.path.abspath(args.db))
    backup_dir = os.path.join(db_dir, "backups")
    os.makedirs(backup_dir, exist_ok=True)
    backup_path = os.path.join(backup_dir,
                               "nas-curator.db.bak-%s-premigrate" % ts)
    conn = DB.connect(args.db)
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
    operations, report = CE.apply_plan(candidates, media_root, dry_run=False)
    moved = report.get("moved", 0)
    failed = report.get("failed", [])
    by_src = {c["src"]: c for c in candidates}
    for op in operations:
        DB.add_operation(conn, plan_id, op["src_path"], op["dst_path"],
                         op.get("sha256"), decided_by=DECIDED_BY,
                         batch_id=batch_id)
        REG.register_moved_file(conn, op["dst_path"],
                                by_src.get(op["src_path"]) or {},
                                src_path=op["src_path"])
    DB.set_plan_status(conn, plan_id, "done", report)
    print("已搬 %d 项，失败 %d 项（计划 #%d，批次 %s）"
          % (moved, len(failed), plan_id, batch_id))
    for f in failed[:10]:
        print("  失败：%s（%s）" % (f.get("src"), f.get("reason")))
    print("回滚：python3 /app/curator.py --db %s rollback --batch-id %s"
          % (args.db, batch_id))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
