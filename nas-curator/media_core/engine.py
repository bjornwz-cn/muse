#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media_core.engine —— 媒体 plan 层：把文件列表变成统一 plan-item。

只做规划（plan），不移动、不落盘。移动由统一 CLI 的 apply 流程执行
（走文档引擎的 apply_plan；本包不提供 apply_plan）。

判定顺序（0.3.0，2026-11-30 王震定：照片/视频不再按内容分类）：
  解码失败 → 待确认；SHA256 命中索引 → 疑似重复；
  dHash 近重复（汉明距离 ≤ phash_max_distance）→ 疑似重复；
  其余一律按生成日期归位（EXIF DateTimeOriginal → 视频 creation_time →
  文件 mtime → 当前日期时间；取不到不再进复核）。
  模糊不再拦截（只要能解码就归位）；SigLIP/ChineseCLIP 内容分类、
  decide()、margin/score 阈值、自学习 media 规则加分全部停用。
  classifier 参数保留（向后兼容）但不再使用；旧的分类函数
  _classify_video_frames / _apply_media_boost 与 build_classifier 仅
  为 scripts/year_siglip*.py 等历史批处理保留，不再参与 plan。

视频 v1：抽帧 = 首帧 + 每 10 秒一帧，上限 6 帧（见 curate.video_frames），
仅用于解码验证（能抽到帧即完好）；抽帧失败进 review（decode_failed）。
不再做多帧内容分类投票。

import 顺序（cv2 先于 torch）：本模块本身绝不 import torch；唯一可能触发
torch 加载的路径是 :class:`~media_core.curate.Classifier` 的实例化，
该路径在 curate.py 内已由 ``ensure_cv2_first()`` 显式守住（先 import cv2
加载 opencv .libs，再 import torch，见 curate 模块 docstring）。
本模块提供 :func:`build_classifier` 作为唯一推荐的构造入口（内部先调
ensure_cv2_first 再实例化）；``plan_media_files`` 只接受已实例化的
classifier，不在内部构造、不触发任何模型加载。

统一 plan-item dict 格式（curator_core 与 CLI 按此对接）：
  {"src": str, "dst": str, "new_name": str, "category": str,
   "confidence": float, "reason": str, "evidence": str,
   "action": "move"|"rename"|"tag"|"skip"|"review",
   "kind": "media", "size": int, "ext": str, "sha256": str,
   "tags": list[str], "review_kind": str|None, "file_id": int|None}
  * kind 恒为 "media"；action="review" 时 dst 保留作建议目标（0.2.5 §3.2，
    不再清空），review_kind 取值 low_conf|dup|blur|ambiguous|suspect_damage（shell 预留给
    iCloud 占位符，本层不产生）。
  * confidence：日期归位项为 1.0（确定性结论）；重复用 0.9（SHA256 精确）
    或 0.8（dHash 近重复）；解码失败用 0.0。
    confidence_original 与 confidence 相同（日期归位不压置信度）。
  * 日期归档（0.3.0）：生成日期定位置放（媒体库/照片/<年>/ 或
    媒体库/视频/<年>/）与新文件名（YYYY-MM-DD_HHMMSS[_序号].ext），
    见 media_core.dateplace；date_placed=True 的项归位目标是确定性结论，
    自动执行门槛按 0.0 计（common.routing.auto_threshold_for）。
  * tags 一律为空（0.3.0：内容分类停用，不再生成 scene/biztype 标签；
    已登记的旧标签保留在库内、可检索）。
"""
from __future__ import annotations

import os
import sys

_PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _PROJECT_ROOT not in sys.path:
    sys.path.insert(0, _PROJECT_ROOT)

from .curate import (  # noqa: E402
    IMG_EXT,
    MEDIA_EXTS,
    Classifier,
    decide,
    dhash_int,
    ensure_cv2_first,
    ensure_readable,
    get_image_exts,
    hamming,
    media_exts,
    scan_inbox,
    sha256_of,
    stable_filter,
    target_dir,
    _image_features,
)

# 0.3.0：日期组织（见 media_core.dateplace）与部分损坏检测（见 media_core.damage）。
try:
    from .dateplace import date_target as _date_target
    from .damage import check_media
except Exception:  # noqa: BLE001 - 平铺导入时退化为绝对导入
    from media_core.dateplace import date_target as _date_target
    from media_core.damage import check_media

# 0.2.6 P0-C：holding 区顶层目录名（common.routing.DUP_HOLDING_TOP 的同值；
# 用 try 兜底，common 层不可用时仍按字面值跳过 holding 区）。
try:
    from common.routing import DUP_HOLDING_TOP
except Exception:  # noqa: BLE001
    DUP_HOLDING_TOP = "99-待确认"

__all__ = [
    "plan_media_files",
    "plan_inbox",
    "build_classifier",
    "MEDIA_EXTS",
    "REVIEW_KINDS",
]

REVIEW_KINDS = ("low_conf", "dup", "blur", "ambiguous", "shell",
                "suspect_damage")

# 默认阈值（与只读源 config.json 一致；cfg 里缺失时兜底，不改判定口径）。
# 0.2.6 P1：blur_min 由 50 下调到 20（抽检 30 张 blur<5 全是 UI 素材误判）。
_DEFAULT_THRESHOLDS = {
    "margin_min": 0.12,
    "score_min": 0.35,
    "blur_min": 20,
    "phash_max_distance": 5,
    "near_dup_enabled": True,
}
_DEFAULT_REVIEW_DIRS = {
    "待确认": "_Review/待确认",
    "模糊": "_Review/模糊",
    "疑似重复": "_Review/疑似重复",
}


def build_classifier(cfg):
    """构造 Classifier 的推荐入口：先 ensure_cv2_first() 再实例化。

    显式守住 cv2-before-torch 顺序（原因见 curate.ensure_cv2_first）。
    plan_media_files 本身不构造 classifier；调用方用本函数建好再传入。

    0.3.0：plan 路径不再建分类器（内容分类停用），本函数仅为
    scripts/year_siglip*.py 等历史批处理保留。"""

    ensure_cv2_first()
    return Classifier(cfg)


def _effective_cfg(cfg):
    """补齐 thresholds/review_dirs/photo_dirs/video_dirs 缺省值（不改阈值）。"""
    eff = dict(cfg or {})
    th = dict(_DEFAULT_THRESHOLDS)
    th.update((cfg or {}).get("thresholds") or {})
    eff["thresholds"] = th
    eff.setdefault("review_dirs", dict(_DEFAULT_REVIEW_DIRS))
    eff.setdefault("photo_dirs", {})
    eff.setdefault("video_dirs", {})
    return eff


def _base_item(src, name, kind_cn, size, ext, sha256=""):
    """plan-item 骨架（kind 恒为 media，file_id 在 v1 为 None）。"""
    return {
        "src": src,
        "dst": "",
        "new_name": name,
        "category": "",
        "confidence": 0.0,
        "confidence_original": 0.0,
        "reason": "",
        "evidence": "",
        "action": "review",
        "kind": "media",
        "size": int(size),
        "ext": ext,
        "sha256": sha256,
        "tags": [],
        "review_kind": None,
        "file_id": None,
        # P2(P1.1)：与文档 plan-item 同形；媒体无规则分，score 恒 0；无 unit，恒不豁免。
        "score": 0,
        "auto_exempt": False,
        # 0.2.5 §3.7：EXIF 年/月定位置放（归位目标由拍摄日期决定）。
        "exif_placed": False,
        # 0.3.0：按生成日期归位（媒体库/照片/<年>/ 或 媒体库/视频/<年>/），
        # 归位目标是确定性结论，自动执行门槛按 0.0 计。
        "date_placed": False,
    }


def _review_item(base, category, confidence, reason, evidence, review_kind, kind_cn,
                 suggested_dst="", confidence_original=None):
    """0.2.5 §3.2：review 项保留 dst 作建议目标（不再清空）；保留原始置信度
    （confidence_original；未给时等于 confidence）。
    0.3.0：tags 一律为空（内容分类停用，不再生成 scene/biztype 标签）。"""
    base.update({
        "dst": suggested_dst or "",
        "category": category,
        "confidence": float(confidence),
        "confidence_original": (float(confidence_original)
                                if confidence_original is not None
                                else float(confidence)),
        "reason": reason,
        "evidence": evidence,
        "action": "review",
        "tags": [],
        "review_kind": review_kind,
    })
    return base


def _apply_media_boost(sc, learn_ctx, name):
    """v0.2.2 自学习：学到的 media_filename 规则给匹配类目加分。

    只加在 SigLIP/ChineseCLIP 分数上（decide 本体不动）；加分后重算
    sig_top/sig_2。返回 (sc, fired_rule_ids)。
    0.3.0：已停用（内容分类停用），仅为 _classify_video_frames 保留。"""
    if learn_ctx is None or not sc:
        return sc, []
    boosts = learn_ctx.media_boosts(name)
    if not boosts:
        return sc, []
    fired = []
    for rule_id, target, boost in boosts:
        for key in ("sig", "zh"):
            d = sc.get(key) or {}
            if target in d:
                try:
                    d[target] = min(1.0, float(d[target]) + boost)
                except (TypeError, ValueError):
                    pass
        fired.append(rule_id)
    try:
        ts = sorted(sc["sig"].items(), key=lambda kv: -kv[1])
        sc["sig_top"] = ts[0]
        sc["sig_2"] = ts[1]
    except Exception:
        pass
    return sc, fired


def _classify_video_frames(classifier, frames, row, cfg, learn_ctx=None, name="",
                           fired_out=None):
    """视频多帧分类：每帧走同一套图片分类（scores + decide），取众数投票。

    0.3.0：已停用（内容分类停用，plan 不再调用），仅为
    scripts/year_siglip*.py 等历史批处理保留导入兼容。
    """
    results = []
    for img in frames:
        try:
            blur, white, colors, ar = _image_features(img)
        except Exception as e:
            results.append(("待确认", "待确认", 0.0, 0.0, "decode_failed"))
            continue
        try:
            sc = classifier.scores(img, "视频")
        except Exception:
            results.append(("待确认", "待确认", 0.0, 0.0, "decode_failed"))
            continue
        # v0.2.2 自学习：每帧打分后给匹配类目加分（decide 本体不动）。
        sc, _fired = _apply_media_boost(sc, learn_ctx, name)
        if _fired and fired_out is not None:
            for _rid in _fired:
                if _rid not in fired_out:
                    fired_out.append(_rid)
        results.append(decide(row, sc, blur, white, colors, ar, "", cfg))
    if not results:
        return "待确认", "待确认", 0.0, 0.0, "decode_failed"
    accepted = [(i, r) for i, r in enumerate(results) if r[4] == "accepted"]
    if not accepted:
        return results[0]
    votes = {}
    for i, r in accepted:
        votes.setdefault(r[0], []).append((i, r))
    # 票数最多者胜；票数相同取首帧（最早出现帧）的结果。
    winner = max(votes.items(), key=lambda kv: (len(kv[1]), -kv[1][0][0]))
    first_idx, first_res = winner[1][0]
    return first_res


def plan_media_files(paths, cfg, *, classifier=None, index=None, library_root=None,
                     learn_conn=None):
    """规划一批媒体文件：返回 (items, stats)。

    paths：待处理文件绝对路径列表；cfg：config.json 同结构 dict；
    classifier：0.3.0 起不再使用（内容分类停用；参数保留只为向后兼容，
    传入任何值都会被忽略，不触发模型加载）；
    index：已加载的 Index 或 None；library_root：媒体库根目录，
    缺省取 cfg['library_root']。

    媒体绝不碰图书/音乐：入口处先断言扩展名——不在照片/视频集合里的
    一律 action="skip"、reason="not-media"（含 .pdf/.mp3/.lrv 等）。

    本轮内去重：除索引比对外，同一批里先出现的相同 SHA256 / 相近 dHash
    也会让后一份进 review(dup)——与库内去重同一口径，证据为先出现的文件。
    同批同秒重名：date_target 用 seen 集合加顺序号（_1、_2…）。
    """
    eff = _effective_cfg(cfg)
    th = eff["thresholds"]
    lib_root = library_root or eff.get("library_root") or ""

    items = []
    stats = {"scanned": 0, "skipped": 0, "media": 0, "dup": 0, "blurry": 0,
             "low_conf": 0, "decode_failed": 0, "suspect_damage": 0,
             "no_classifier": 0, "review": 0, "accepted": 0, "date_placed": 0}
    seen_sha = {}    # sha256 -> 先出现的文件路径（本轮内去重）
    seen_dhash = []  # [(dhash, path)]（本轮内近重复）
    seen_targets = set()  # 本批已占用的日期目标路径（防同秒重名）

    for path in paths:
        stats["scanned"] += 1
        name = os.path.basename(path)
        ext = os.path.splitext(name)[1].lower()
        try:
            size = os.path.getsize(path)
        except OSError:
            size = 0

        # P2(P1.1)：.mts 碰撞——node_modules 下的 .d.mts 是 TypeScript 声明文件，
        # 不是 AVCHD 视频；路径含 node_modules 或文件名为 .d.mts 一律按 not-media 跳过。
        if ext == ".mts" and (name.lower().endswith(".d.mts")
                             or (os.sep + "node_modules" + os.sep) in path):
            item = _base_item(path, name, "", size, ext, sha256="")
            item.update({"action": "skip", "reason": "not-media",
                         "evidence": "typescript-decl", "tags": [], "review_kind": None})
            items.append(item)
            stats["skipped"] += 1
            continue

        # 入口断言：非媒体扩展名一律 skip（图书/音乐绝不碰）。
        # 0.1.5：用函数 media_exts()，随图片扩展名配置动态变化。
        if ext not in media_exts():
            item = _base_item(path, name, "", size, ext, sha256="")
            item.update({"action": "skip", "reason": "not-media",
                         "evidence": "", "tags": [], "review_kind": None})
            items.append(item)
            stats["skipped"] += 1
            continue
        stats["media"] += 1
        kind_cn = "照片" if ext in get_image_exts() else "视频"
        # 0.2.6 P0-C 兜底：holding 区（99-待确认）下的文件一律不分类——
        # 已裁决的 dup 搬进 holding 后，任何直接调本函数的路径都不得再把它
        # 判成重复（与 _collect_media_paths 的 P0-A 互为备份）。
        if DUP_HOLDING_TOP in path.split(os.sep):
            item = _base_item(path, name, kind_cn, size, ext, sha256="")
            item.update({"action": "skip", "reason": "holding",
                         "evidence": "99-待确认", "tags": [], "review_kind": None})
            items.append(item)
            stats["skipped"] += 1
            continue
        row = {"path": path, "name": name, "kind": kind_cn,
               "size": size, "mtime": 0, "ext": ext}
        try:
            row["mtime"] = os.path.getmtime(path)
        except OSError:
            pass

        # 1) SHA256 精确去重（先查库内索引，再查本轮已见）。
        #    硬规则（2026-11-30 王震定）：是否重复只看 SHA256 指纹，
        #    同名同大小 ≠ 重复；文件名与大小只能做前置筛选，不能做判定依据。
        sha = sha256_of(path)
        if sha.startswith("ERR"):
            sha = ""
        dup_path = None
        if sha and index is not None:
            dup_path = index.dup_of(sha)
        if dup_path is None and sha:
            dup_path = seen_sha.get(sha)
        if dup_path:
            item = _review_item(_base_item(path, name, kind_cn, size, ext, sha),
                                "疑似重复", 0.9, "dup:sha256", dup_path, "dup", kind_cn)
            items.append(item)
            stats["dup"] += 1
            stats["review"] += 1
            continue
        if sha:
            seen_sha[sha] = path

        # 2) dHash 近重复（仅照片；thresholds.near_dup_enabled 开关与原一致）。
        #    注意（2026-11-30 王震硬规则）：dHash 只是“疑似重复”的复核提示，
        #    不是重复判定——dHash 行一律进复核、永不自动删除；唯一能定重复
        #    的是 SHA256（上一步）。文件名与大小同样不做判定依据。
        dh = None
        if kind_cn == "照片" and th.get("near_dup_enabled"):
            try:
                from PIL import Image
                src, tmpc = ensure_readable(path)
                if src:
                    try:
                        dh = dhash_int(Image.open(src).convert("RGB"))
                    finally:
                        if tmpc and os.path.exists(tmpc):
                            os.unlink(tmpc)
            except Exception:
                dh = None
        if dh is not None:
            near = None
            if index is not None and index.dhash_list:
                near = index.near_dup_of(dh, int(th["phash_max_distance"]))
            if near is None:
                for v, p in seen_dhash:
                    d = hamming(dh, v)
                    if d <= int(th["phash_max_distance"]) and (near is None or d < near[0]):
                        near = (d, p)
            if near:
                item = _review_item(_base_item(path, name, kind_cn, size, ext, sha),
                                    "疑似重复", 0.8, "dup:dhash:%d" % near[0],
                                    near[1], "dup", kind_cn)
                items.append(item)
                stats["dup"] += 1
                stats["review"] += 1
                continue
            seen_dhash.append((dh, path))

        # 3) 损坏检查（0.3.0 部分损坏检测，media_core.damage；解码只做一次）。
        #    damaged（严格解码失败）→ review/ambiguous decode_failed 桶
        #    （与旧口径一致）；suspect（Corrupt 警告 / 启发式灰带 / 视频
        #    中途失败）→ review/suspect_damage；unreadable（认不出格式 /
        #    黑名单编码 / 超小图）→ review/ambiguous decode_failed 桶。
        #    三档一律只进复核，计划期不自动删。
        verdict, dmg_detail = check_media(path, kind_cn)
        if verdict in ("damaged", "unreadable"):
            item = _review_item(_base_item(path, name, kind_cn, size, ext, sha),
                                "待确认", 0.0, "decode_failed:%s" % dmg_detail,
                                "", "ambiguous", kind_cn,
                                suggested_dst=os.path.join(
                                    lib_root, target_dir(eff, kind_cn, "待确认"), name))
            items.append(item)
            stats["decode_failed"] += 1
            stats["review"] += 1
            continue
        if verdict == "suspect":
            item = _review_item(_base_item(path, name, kind_cn, size, ext, sha),
                                "待确认", 0.0, "suspect_damage:%s" % dmg_detail,
                                "", "suspect_damage", kind_cn,
                                suggested_dst=os.path.join(
                                    lib_root, target_dir(eff, kind_cn, "待确认"), name))
            items.append(item)
            stats["suspect_damage"] += 1
            stats["review"] += 1
            continue

        # 4) 按生成日期归位（0.3.0：照片/视频不再按内容分类；模糊不再拦截，
        #    只要能解码就归位；分类器不再使用）。
        #    日期链：EXIF DateTimeOriginal → 视频 creation_time → mtime →
        #    当前日期时间（取不到不再进复核，2026-11-30 王震补定）。
        #    目标：媒体库/照片/<年>/ 或 媒体库/视频/<年>/，新名
        #    YYYY-MM-DD_HHMMSS[_序号].ext；同名冲突加顺序号。
        tgt = _date_target(path, lib_root, seen=seen_targets)
        item = _base_item(path, name, kind_cn, size, ext, sha)
        item.update({
            "dst": tgt["dst"],
            "new_name": tgt["new_name"],
            "category": kind_cn,
            "confidence": 1.0,
            "confidence_original": 1.0,
            "reason": tgt["reason"],
            "evidence": "date:%s" % tgt["source"],
            "action": "move",
            "tags": [],
            "review_kind": None,
            "date_placed": True,
        })
        items.append(item)
        stats["accepted"] += 1
        stats["date_placed"] += 1

    return items, stats


def plan_inbox(cfg, *, classifier=None, index=None):
    """扫 cfg['inbox']，stable_filter（settle_minutes）后调 plan_media_files。

    单轮上限取 cfg['max_files_per_run']（默认 300，与原 main 一致）。
    state 不做跨轮持久化（原 main 的 state.json 读写由调用方/编排器负责）。
    返回 (items, stats)；stats 在 plan_media_files 的 stats 基础上加
    waiting（本轮等待稳定的文件数）与 scan_skipped（扫描跳过统计）。
    """
    rows, skipped = scan_inbox(cfg)
    ready, waiting = stable_filter(rows, cfg, {})
    limit = cfg.get("max_files_per_run", 300) or 300
    batch = ready[:limit]
    items, stats = plan_media_files(
        [r["path"] for r in batch], cfg,
        classifier=classifier, index=index,
        library_root=cfg.get("library_root"))
    stats["waiting"] = len(waiting)
    stats["scan_skipped"] = skipped
    return items, stats
