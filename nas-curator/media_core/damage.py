#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media_core.damage —— 照片/视频部分损坏检测（0.3.0）。

背景（2026-11-30 王震问）：有些照片/视频能打开、但部分损坏（不影响打开），
旧验证（PIL load / cv2 单帧）只能查“打不开”，部分损坏查不出来。

检测分三档（口径关键）：
  * damaged（确认损坏）：严格解码失败——PIL 在
    ImageFile.LOAD_TRUNCATED_IMAGES=False 下 load() 抛错，或视频
    打不开/零帧可读。进复核（ambiguous/decode_failed 桶，与旧口径一致），
    由批量处置删，不在计划期自动删。
  * suspect（疑似损坏）：解码成功但 PIL 报 Corrupt 类警告，或启发式
    命中（底部均匀灰带 / 视频中途读帧失败 / 尾部黑灰帧）。进复核
    （kind='suspect_damage'），不自动删——避免误伤纯色天空、墙面等正常照片。
  * unreadable（不可读）：PIL 认不出格式（HEIC 无 heif 支持、头损坏）、
    RealVideo 黑名单、.livp 解包无帧、超小图（<8px）。进复核
    （ambiguous 桶），须人看格式，不当损坏删。

启发式（照片，numpy，便宜）：解码后缩放到宽 ≤320，算每行灰度标准差；
  找“内容行（std 明显 >0）→ 尾部平坦带（std 近零）”的 sharp 跃变，
  且平坦带高度 ≥ max(8% 图高, 16px)；或平坦带内近 128 灰像素占比 >0.9。
  截断的 JPEG 解码后常以 128 灰块填充缺失部分；自然纯色区（天空/墙面）
  很少同时满足“sharp 跃变 + 贴底 + 灰填充”三点。阈值由 NAS 实测调定，
  见 tests/test_031_partial_damage.py 与报告（样本量/误报数在案）。

视频（容器内无 ffprobe，只用 cv2）：首帧可读但中途 seek+读帧失败、
  帧数/时长元数据损坏、尾部黑/灰帧 → suspect；打不开/零帧 → damaged。
  另有盒结构检查（见 _isobmff_truncated）：ISOBMFF 容器的 box 声明尺寸
  超出文件实际大小 → 字节截断 → damaged（libheif 对截断 HEIC 宽容解码，
  缺失瓦片用带纹理的内容填充、无平坦带，严格解码与启发式都抓不到，
  必须靠盒结构拦；faststart MP4 同理）。

本模块是纯检测（不删不搬），供三处共用：收件箱媒体 plan
（media_core.engine）、存量迁移脚本、low_conf 重处理脚本。
"""
from __future__ import annotations

import os
import warnings

# 启发式阈值（0.3.0 初值，NAS 实测调定——见 tests/test_031_partial_damage.py）：
# 行标准差 < ROW_STD_MAX 视为“平坦行”；平坦带高度 >= max(图高*MIN_BAND_FRAC,
# MIN_BAND_PX) 才报；灰填充判定用像素三通道均在 GRAY_LOW..GRAY_HIGH 内。
ROW_STD_MAX = 1.0
MIN_BAND_FRAC = 0.08
MIN_BAND_PX = 16
GRAY_LOW, GRAY_HIGH = 120, 136
GRAY_FRAC_MIN = 0.9
# 平坦带上方内容行的标准差至少是平坦带的 TRANSITION_RATIO 倍，才算 sharp 跃变。
TRANSITION_RATIO = 5.0
# 视频抽查点（相对帧位置）：首帧必读，其余点读失败而首帧成功 → suspect。
VIDEO_PROBE_FRACS = (0.25, 0.5, 0.75, 0.9)
# 疑似损坏的黑/灰帧判定：均值 < BLACK_MEAN 且 std < FLAT_STD，或三通道均在
# 灰带内且 std < FLAT_STD。
BLACK_MEAN = 5.0
FLAT_STD = 2.0
# ISOBMFF 容器扩展名（HEIC/HEIF/MP4/MOV/M4V/3GP）：盒结构截断检查适用。
ISOBMFF_EXTS = frozenset({".heic", ".heif", ".mp4", ".mov", ".m4v", ".3gp"})
# 合法的顶层 box 类型（白名单）：首 box 不在此列 → 不是 ISOBMFF 内容，
# 不做盒检查、交给解码器决定（避免把非容器文件误判为截断）。
_ISOBMFF_TOP_TYPES = frozenset({
    b"ftyp", b"moov", b"mdat", b"free", b"skip", b"wide", b"meta",
    b"mfra", b"mfro", b"styp", b"sidx", b"moof", b"uuid",
})

# PIL 警告里算“损坏信号”的子串（白名单式，只认这些；EXIF 损坏、ICC 之类
# 与图像数据无关的警告不算）。
_CORRUPT_HINTS = ("corrupt jpeg", "corrupt png", "truncated", "premature",
                  "bad huffman", "invalid jpeg", "bogus")


def _isobmff_truncated(path):
    """ISOBMFF 容器（HEIC/HEIF/MP4/MOV/M4V/3GP）的盒结构截断检查。

    背景：libheif 对截断的 HEIC 宽容解码——缺失瓦片用带纹理的内容填充，
    不报错、无平坦带，严格解码与启发式都抓不到（实测截断 50% 的 HEIC
    解出全尺寸图、5–35% 像素差 >100）。但盒结构不会说谎：逐个顶层 box
    读 size/type，任一 box 声明的结尾超出文件实际大小 → 字节截断。
    只读 box 头（seek + 8 字节），不解码，便宜。size==0（延至 EOF）
    的 box 无法校验，跳过；首 box 类型不在白名单 → 非 ISOBMFF 内容，
    返回 False 交给解码器。"""
    import struct
    try:
        size = os.path.getsize(path)
    except OSError:
        return False
    if size < 8:
        return True
    try:
        with open(path, "rb") as f:
            pos = 0
            first = True
            while pos + 8 <= size:
                f.seek(pos)
                hdr = f.read(8)
                if len(hdr) < 8:
                    return True
                box_size, box_type = struct.unpack(">I4s", hdr)
                if first:
                    if box_type not in _ISOBMFF_TOP_TYPES:
                        return False
                    first = False
                if box_size == 1:
                    ext = f.read(8)
                    if len(ext) < 8:
                        return True
                    box_size = struct.unpack(">Q", ext)[0]
                    header = 16
                elif box_size == 0:
                    break  # 延至 EOF，无法校验，视为未截断
                else:
                    header = 8
                if box_size < header:
                    return False  # 非法 size，交给解码器
                if pos + box_size > size:
                    return True
                pos += box_size
            return False
    except OSError:
        return False


def _corrupt_warning_msgs(recorded):
    """warnings 记录里属于损坏信号的那些（去重后返回消息文本列表）。"""
    out = []
    for w in recorded or []:
        try:
            msg = str(w.message)
        except Exception:
            continue
        low = msg.lower()
        if any(h in low for h in _CORRUPT_HINTS):
            if msg not in out:
                out.append(msg)
    return out


def _load_strict_pil(path):
    """严格解码一张照片：返回 (pil_image|None, corrupt_msgs, err|None)。

    LOAD_TRUNCATED_IMAGES=False（显式设置，缺省即 False、这里钉死）；
    load() 期间的警告全部捕获。err 为 (kind, detail) 二元组：
      * open() 认不出格式（UnidentifiedImageError 等）→
        ("unreadable", ...)——HEIC（无 heif 支持）、头损坏等，进复核、不删；
      * load() 抛错（截断、坏数据流）→ ("damaged", ...)——确认损坏。
    两者都进复核，区别只在报告口径；计划期一律不自动删。"""
    try:
        from PIL import Image, ImageFile
    except ImportError:
        return None, [], "no-pil"
    old = ImageFile.LOAD_TRUNCATED_IMAGES
    ImageFile.LOAD_TRUNCATED_IMAGES = False
    try:
        with warnings.catch_warnings(record=True) as rec:
            warnings.simplefilter("always")
            try:
                im = Image.open(path)
            except Exception as e:  # noqa: BLE001 - 认不出格式：进复核，不当损坏
                return None, _corrupt_warning_msgs(rec), (
                    "unreadable", "unidentified:%s" % type(e).__name__)
            try:
                with im:
                    im.load()
                    img = im.convert("RGB")
            except Exception as e:  # noqa: BLE001 - 解码抛错即确认损坏
                return None, _corrupt_warning_msgs(rec), (
                    "damaged", "strict-decode:%s:%s" % (type(e).__name__, e))
            return img, _corrupt_warning_msgs(rec), None
    finally:
        ImageFile.LOAD_TRUNCATED_IMAGES = old


def _trailing_flat_band(gray):
    """灰度图（numpy 2D）找尾部平坦带。

    返回 (band_height, band_gray_frac, transition_ratio) 或 None：
    band_height：尾部连续平坦行（行 std < ROW_STD_MAX）的行数；
    band_gray_frac：平坦带内近 128 灰像素占比；
    transition_ratio：平坦带上方 5 行的平均 std / 平坦带平均 std
    （平坦带 std 为 0 时记为 inf）。
    不满足“贴底 + 有高度”时返回 None（调用方按 ok 处理）。"""
    import numpy as np
    h = gray.shape[0]
    if h < MIN_BAND_PX:
        return None
    row_std = gray.std(axis=1)
    flat = row_std < ROW_STD_MAX
    if not flat[-1]:
        return None  # 最后一行不平坦 → 没有贴底平坦带
    # 从底部向上数连续平坦行。
    band_h = 0
    for v in flat[::-1]:
        if not v:
            break
        band_h += 1
    if band_h < max(int(h * MIN_BAND_FRAC), MIN_BAND_PX):
        return None
    band = gray[h - band_h:]
    gray_frac = float(((band >= GRAY_LOW) & (band <= GRAY_HIGH)).mean())
    above = row_std[max(0, h - band_h - 5):h - band_h]
    above_mean = float(above.mean()) if above.size else 0.0
    band_mean = float(row_std[h - band_h:].mean())
    ratio = (above_mean / band_mean) if band_mean > 0 else (
        float("inf") if above_mean > 0 else 0.0)
    return band_h, gray_frac, ratio


def _heuristic_photo(img):
    """启发式扫描已解码的 PIL 图。返回 (suspect, detail)。

    命中条件（二者满足其一即 suspect）：
      (a) 尾部平坦带 + sharp 跃变（transition_ratio >= TRANSITION_RATIO）；
      (b) 尾部平坦带内近 128 灰像素占比 >= GRAY_FRAC_MIN。
    全图均匀（无内容行）不报——纯色照片是合法的。"""
    import numpy as np
    try:
        w, h = img.size
        if w < 8 or h < 8:
            return False, ""
        small = img
        if w > 320:
            small = img.resize((320, max(1, int(320 * h / w))))
        arr = np.asarray(small.convert("L"), dtype=np.float64)
        res = _trailing_flat_band(arr)
        if res is None:
            return False, ""
        band_h, gray_frac, ratio = res
        # 平坦带占满整图（上方无内容行）= 纯色照片，合法，不报。
        # 注意：arr 是缩放后的图，这里用 arr 自身的高度比，不能用原图 h。
        if band_h > arr.shape[0] - 5:
            return False, ""
        if gray_frac >= GRAY_FRAC_MIN:
            return True, ("gray-fill:band=%dpx gray_frac=%.2f"
                          % (band_h, gray_frac))
        if ratio >= TRANSITION_RATIO:
            return True, ("flat-band:band=%dpx ratio=%.1f"
                          % (band_h, ratio))
        return False, ""
    except Exception as e:  # noqa: BLE001 - 启发式本身失败不挡路，按 ok 处理
        return False, "heuristic-error:%s" % type(e).__name__


def check_photo(path):
    """检测一张照片。返回 (verdict, detail)：
    verdict in ('ok', 'damaged', 'suspect', 'unreadable')；detail 为原因字符串。
    damaged / suspect / unreadable 三档一律只进复核、计划期不自动删；
    区别在报告口径与后续处置（损坏可批量删、疑似须人看、不可读须人看格式）。
    .livp 走既有解包路径（与 decode_item_frames 同口径，不回归）。"""
    from .curate import _decode_livp_frames, ensure_readable
    src, tmpc = ensure_readable(path)
    try:
        if not src:
            return "unreadable", "copy_failed"
        ext = os.path.splitext(path)[1].lower()
        if ext == ".livp":
            frames = _decode_livp_frames(src)
            if not frames:
                return "unreadable", "noframe"
            suspect, detail = _heuristic_photo(frames[0])
            return ("suspect", detail) if suspect else ("ok", "")
        if ext in (".heic", ".heif") and _isobmff_truncated(src):
            # libheif 宽容解码会漏截断（见 _isobmff_truncated docstring），
            # 盒结构先拦一道：截断即确认损坏。
            return "damaged", "isobmff-truncated"
        img, msgs, err = _load_strict_pil(src)
        if err is not None:
            return err
        if msgs:
            return "suspect", "corrupt-warn:%s" % ";".join(msgs[:2])
        if img.size[0] < 8 or img.size[1] < 8:
            return "unreadable", "tiny"
        suspect, detail = _heuristic_photo(img)
        if suspect:
            return "suspect", detail
        return "ok", ""
    finally:
        if tmpc and os.path.exists(tmpc):
            try:
                os.unlink(tmpc)
            except OSError:
                pass


def _frame_is_flat_gray(frame):
    """单帧（BGR numpy）是否均匀黑/灰帧。返回 (True, 'black'|'gray') 或 (False, '')。"""
    import numpy as np
    try:
        g = frame.astype(np.float64).mean(axis=2)
        mean, std = float(g.mean()), float(g.std())
        if mean < BLACK_MEAN and std < FLAT_STD:
            return True, "black"
        if (GRAY_LOW <= mean <= GRAY_HIGH) and std < FLAT_STD:
            return True, "gray"
        return False, ""
    except Exception:
        return False, ""


def check_video(path):
    """检测一个视频。返回 (verdict, detail)：
    verdict in ('ok', 'damaged', 'suspect', 'unreadable')；detail 为原因字符串。
    不可解码的 RealVideo 黑名单扩展名 → unreadable（与 decode_item_frames
    同口径）；其余 damaged / suspect / unreadable 一律只进复核、计划期不删。"""
    from .curate import UNDECODABLE_VIDEO_EXTS, ensure_readable
    ext = os.path.splitext(path)[1].lower()
    if ext in UNDECODABLE_VIDEO_EXTS:
        return "unreadable", "unsupported_codec:%s" % ext
    try:
        import cv2
    except ImportError:
        return "ok", "no-cv2:skip"
    src, tmpc = ensure_readable(path)
    if not src:
        return "unreadable", "copy_failed"
    cap = None
    try:
        if ext in (".mp4", ".mov", ".m4v", ".3gp") and _isobmff_truncated(src):
            # 与 HEIC 同理：moov 在前（faststart）的截断视频可能仍打得开，
            # 盒结构先拦一道：截断即确认损坏。
            return "damaged", "isobmff-truncated"
        try:
            cap = cv2.VideoCapture(src)
        except Exception as e:  # noqa: BLE001
            return "damaged", "open-failed:%s" % type(e).__name__
        if not cap.isOpened():
            return "damaged", "not-opened"
        total = cap.get(cv2.CAP_PROP_FRAME_COUNT) or 0
        fps = cap.get(cv2.CAP_PROP_FPS) or 0
        ok, first = cap.read()
        if not ok or first is None or first.size == 0:
            return "damaged", "no-frame"
        # 首帧已是黑/灰帧 = 整段视频本来就黑（镜头盖、暗场），是内容属性，
        # 不是截断证据——此时不报尾部黑/灰帧（与照片“整图纯色不报”同一守卫）。
        first_flat, _ = _frame_is_flat_gray(first)
        if total <= 0 or fps <= 0:
            return "suspect", "bad-meta:frames=%s fps=%s" % (total, fps)
        failed_fracs = []
        flat_hits = []
        for frac in VIDEO_PROBE_FRACS:
            target = min(int(total * frac), max(0, int(total) - 1))
            try:
                cap.set(cv2.CAP_PROP_POS_FRAMES, target)
                ok, frame = cap.read()
            except Exception:
                ok, frame = False, None
            if not ok or frame is None or frame.size == 0:
                failed_fracs.append(frac)
                continue
            flat, kind = _frame_is_flat_gray(frame)
            if flat and frac >= 0.75 and not first_flat:
                flat_hits.append((frac, kind))
        if failed_fracs:
            return "suspect", "mid-decode-fail:%s" % (
                ",".join(str(f) for f in failed_fracs))
        if flat_hits:
            return "suspect", "flat-tail:%s" % (
                ",".join("%s=%s" % (f, k) for f, k in flat_hits))
        return "ok", ""
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
        if tmpc and os.path.exists(tmpc):
            try:
                os.unlink(tmpc)
            except OSError:
                pass


def check_media(path, kind_cn):
    """按 kind 分发：'照片' -> check_photo；'视频' -> check_video。
    其他 kind 返回 ('ok', '')。verdict 集合：ok / damaged / suspect /
    unreadable（四档一律只进复核，计划期不自动删）。"""
    if kind_cn == "照片":
        return check_photo(path)
    if kind_cn == "视频":
        return check_video(path)
    return "ok", ""
