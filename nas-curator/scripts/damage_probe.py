#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""探针（一次性测量，不参与生产流程）：部分损坏检测的误报率实测。

用途：0.3.0 上生产前，先在真实样本上测 media_core.damage 的
误报率（FP）与检出率（TP），再定阈值。只读库内文件；截断副本写在
--out-dir 下的 tmp/，不碰库内文件、不写 DB。

样本：
  FP 集：媒体库 照片/ 下随机 N 张完好照片（能解码、无警告），
         视频/ 下随机 M 个完好视频；
  TP 集：取 FP 集中前 K 张照片 / L 个视频，各截断到 50% 与 80%，
         看 damaged/suspect 检出率。
输出：JSON 摘要（--out-dir/probe-<ts>.json）+ 控制台简报。

用法（容器内）：python3 /app/scripts/damage_probe.py \
    --config /data/config/libraries.json [--photos 200] [--videos 30] \
    [--tp-photos 30] [--tp-videos 10] [--seed 7]
"""
from __future__ import annotations

import argparse
import datetime
import json
import os
import random
import sys

sys.path.insert(0, "/app")

from media_core.curate import get_image_exts, media_exts  # noqa: E402
from media_core.damage import check_media  # noqa: E402

SKIP_DIRS = {".DS_Store", "Thumbs.db", "@eaDir", "#recycle",
             "99-待确认", "_Review"}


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


def _collect(root, exts, skip_dirs=SKIP_DIRS):
    out = []
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in skip_dirs]
        for name in filenames:
            if os.path.splitext(name)[1].lower() in exts:
                out.append(os.path.join(dirpath, name))
    return out


def _tally(results):
    t = {"ok": 0, "damaged": 0, "suspect": 0, "unreadable": 0}
    for v, _d in results:
        t[v] = t.get(v, 0) + 1
    return t


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--config", default="/data/config/libraries.json")
    ap.add_argument("--photos", type=int, default=200)
    ap.add_argument("--videos", type=int, default=30)
    ap.add_argument("--tp-photos", type=int, default=30)
    ap.add_argument("--tp-videos", type=int, default=10)
    ap.add_argument("--seed", type=int, default=7)
    ap.add_argument("--out-dir", default="/data/damage_probe")
    args = ap.parse_args()

    media_root = _load_media_root(args.config)
    photo_root = os.path.join(media_root, "照片")
    video_root = os.path.join(media_root, "视频")
    rng = random.Random(args.seed)
    ts = datetime.datetime.now().strftime("%Y%m%d-%H%M%S")
    tmpd = os.path.join(args.out_dir, "tmp-%s" % ts)
    os.makedirs(tmpd, exist_ok=True)

    summary = {"media_root": media_root, "seed": args.seed, "ts": ts}
    img_exts = set(get_image_exts())
    vid_exts = set(media_exts()) - img_exts

    # --- FP 集：完好照片 ---
    photos = _collect(photo_root, img_exts)
    rng.shuffle(photos)
    fp_photos = photos[:args.photos]
    print("照片库 %d 个，抽样 %d" % (len(photos), len(fp_photos)), flush=True)
    res = []
    non_ok = []
    for i, p in enumerate(fp_photos):
        try:
            v, d = check_media(p, "照片")
        except Exception as e:  # noqa: BLE001 - 探针不中断
            v, d = "error", "%s:%s" % (type(e).__name__, e)
        res.append((v, d))
        if v != "ok" and len(non_ok) < 20:
            non_ok.append({"src": p, "verdict": v, "detail": d})
        if (i + 1) % 50 == 0:
            print("  照片 FP %d/%d ok=%d" % (i + 1, len(fp_photos),
                  sum(1 for v, _ in res if v == "ok")), flush=True)
    summary["fp_photos"] = {"n": len(fp_photos), "tally": _tally(res),
                            "non_ok": non_ok}
    print("照片 FP：%s" % json.dumps(_tally(res), ensure_ascii=False), flush=True)

    # --- FP 集：完好视频 ---
    videos = _collect(video_root, vid_exts)
    rng.shuffle(videos)
    fp_videos = videos[:args.videos]
    print("视频库 %d 个，抽样 %d" % (len(videos), len(fp_videos)), flush=True)
    res = []
    non_ok = []
    for i, p in enumerate(fp_videos):
        try:
            v, d = check_media(p, "视频")
        except Exception as e:  # noqa: BLE001
            v, d = "error", "%s:%s" % (type(e).__name__, e)
        res.append((v, d))
        if v != "ok" and len(non_ok) < 20:
            non_ok.append({"src": p, "verdict": v, "detail": d})
        if (i + 1) % 10 == 0:
            print("  视频 FP %d/%d ok=%d" % (i + 1, len(fp_videos),
                  sum(1 for v, _ in res if v == "ok")), flush=True)
    summary["fp_videos"] = {"n": len(fp_videos), "tally": _tally(res),
                            "non_ok": non_ok}
    print("视频 FP：%s" % json.dumps(_tally(res), ensure_ascii=False), flush=True)

    # --- TP 集：截断照片 ---
    tp = []
    for p in fp_photos[:args.tp_photos]:
        data = open(p, "rb").read()
        for frac in (0.5, 0.8):
            q = os.path.join(tmpd, "tp-photo-%d-%s" % (
                len(tp), os.path.basename(p)))
            with open(q, "wb") as f:
                f.write(data[:int(len(data) * frac)])
            try:
                v, d = check_media(q, "照片")
            except Exception as e:  # noqa: BLE001
                v, d = "error", "%s:%s" % (type(e).__name__, e)
            tp.append((frac, v, d))
    tally = {}
    for frac, v, _d in tp:
        tally.setdefault(str(frac), {}).setdefault(v, 0)
        tally[str(frac)][v] += 1
    summary["tp_photos"] = {"n": len(tp), "tally_by_frac": tally}
    print("截断照片 TP：%s" % json.dumps(tally, ensure_ascii=False), flush=True)

    # --- TP 集：截断视频 ---
    tp = []
    for p in fp_videos[:args.tp_videos]:
        data = open(p, "rb").read()
        for frac in (0.5, 0.8):
            q = os.path.join(tmpd, "tp-video-%d-%s" % (
                len(tp), os.path.basename(p)))
            with open(q, "wb") as f:
                f.write(data[:int(len(data) * frac)])
            try:
                v, d = check_media(q, "视频")
            except Exception as e:  # noqa: BLE001
                v, d = "error", "%s:%s" % (type(e).__name__, e)
            tp.append((frac, v, d))
    tally = {}
    for frac, v, _d in tp:
        tally.setdefault(str(frac), {}).setdefault(v, 0)
        tally[str(frac)][v] += 1
    summary["tp_videos"] = {"n": len(tp), "tally_by_frac": tally}
    print("截断视频 TP：%s" % json.dumps(tally, ensure_ascii=False), flush=True)

    out = os.path.join(args.out_dir, "probe-%s.json" % ts)
    with open(out, "w", encoding="utf-8") as f:
        json.dump(summary, f, ensure_ascii=False, indent=1)
    print("摘要已写：%s（截断副本在 %s，可删）" % (out, tmpd))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
