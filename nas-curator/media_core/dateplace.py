#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""media_core.dateplace —— 照片/视频按生成日期组织（0.3.0）。

2026-11-30 王震定：照片/视频不再按内容分类，只核对是否重复和是否损坏，
按生成日期重命名、按年份分文件夹（媒体库存量与收件箱一并改）。

日期取用顺序（2026-11-30 07:05 王震补定）：
  EXIF DateTimeOriginal → 视频 creation_time → 文件 mtime → 当前日期时间。
取不到日期的文件不再进复核（用当前日期时间兜底）；只有重复、损坏、
重名冲突才按各自口径处理。

重命名：``YYYY-MM-DD_HHMMSS[_序号].ext``
  同名冲突（目标已存在或本批已占）加 ``_1``、``_2``…顺序号（2026-11-20
  王震定的同名不同内容加顺序号口径；apply 层的 ``__n`` 兜底仍在，
  正常不应触发）。
  注意（2026-11-30 王震硬规则）：顺序号只是命名冲突的解法，绝不是
  重复判定——同名同大小 ≠ 重复，是否重复只看 SHA256 指纹。本模块
  不做任何重复判定；重复判定只在 media_core.engine（SHA256 索引比对）
  与 common.dup_delete（三重验证）里，文件名与大小在那里也只能做
  前置筛选，不能做判定依据。
文件夹：``媒体库/照片/<YYYY>/`` 与 ``媒体库/视频/<YYYY>/``（年为第二层，
  不再按内容分子文件夹，不再按月分子文件夹）。

本模块是纯函数（除读文件日期/判目标存在外不碰磁盘写），供三处共用：
收件箱媒体 plan（media_core.engine）、存量迁移脚本
（scripts/media_migrate_stock.py）、low_conf 重处理脚本
（scripts/media_reprocess_review.py）。
"""
from __future__ import annotations

import datetime
import os

try:
    from common.tags import creation_datetime as _creation_datetime
except Exception:  # noqa: BLE001 - common 层不可用时日期读取关闭
    _creation_datetime = None

try:
    from .curate import VID_EXT, get_image_exts
except Exception:  # noqa: BLE001 - 平铺导入时退化
    from media_core.curate import VID_EXT, get_image_exts

# 年份 sanity 窗口（与 common.tags.exif_datetime 同口径）：
# EXIF/mtime 超出该窗口视为无效（相机时钟错），顺延到下一级日期来源。
YEAR_MIN = 2000
YEAR_MAX = 2030

DATE_SOURCES = ("exif", "mvhd", "mtime", "now")


def _valid(dt):
    """datetime 是否落在有效年份窗口内。"""
    if dt is None:
        return False
    try:
        return YEAR_MIN <= dt.year <= YEAR_MAX
    except Exception:
        return False


def resolve_creation_datetime(path, now=None):
    """按取用顺序解析生成日期。返回 (datetime, source)。

    source：'exif'（照片 EXIF DateTimeOriginal/DateTime）/
    'mvhd'（视频 mvhd creation_time）/'mtime'（文件 mtime）/
    'now'（当前日期时间，处理当下；2026-11-30 王震补定）。
    三级都取不到或无效时一律落到 'now'，永不返回 None（调用方不再
    因缺日期进复核）。naive datetime，按本地时间理解。"""
    dt = None
    if _creation_datetime is not None:
        try:
            dt = _creation_datetime(path)
        except Exception:
            dt = None
    if _valid(dt):
        ext = os.path.splitext(path or "")[1].lower()
        source = "exif" if ext in get_image_exts() else "mvhd"
        return dt, source
    try:
        mtime = os.path.getmtime(path)
        dt = datetime.datetime.fromtimestamp(mtime)
    except (OSError, OverflowError, ValueError):
        dt = None
    if _valid(dt):
        return dt, "mtime"
    return (now if isinstance(now, datetime.datetime)
            else datetime.datetime.now()), "now"


def dated_name(dt, ext):
    """生成日期 -> 文件名（不含目录）：YYYY-MM-DD_HHMMSS.ext。"""
    return dt.strftime("%Y-%m-%d_%H%M%S") + (ext or "").lower()


def date_reason(dt, source):
    """plan-item reason：date:<来源>:YYYY-MM-DD HH:MM:SS。"""
    return "date:%s:%s" % (source, dt.strftime("%Y-%m-%d %H:%M:%S"))


def date_target(path, media_root, seen=None, now=None):
    """给定媒体文件，算出按日期组织的目标路径。

    返回 dict：{dst, new_name, dt, source, reason, kind_cn}。
    dst = <media_root>/照片/<YYYY>/<新名> 或 <media_root>/视频/<YYYY>/<新名>。
    seen：本批已占用的目标路径集合（调用方维护，防同批同秒重名）；
    目标已存在（磁盘）或已在 seen 里时加 _1、_2…顺序号。
    kind_cn：'照片' / '视频'（按扩展名判定）。
    注意（2026-11-30 王震硬规则）：这里的顺序号只是命名冲突的解法，
    两个文件同名 ≠ 重复；是否重复只看 SHA256，本函数不做重复判定。"""
    dt, source = resolve_creation_datetime(path, now=now)
    ext = os.path.splitext(path)[1].lower()
    kind_cn = "照片" if ext in get_image_exts() else "视频"
    sub = os.path.join(kind_cn, "%d" % dt.year)
    base = dated_name(dt, ext)
    dst_dir = os.path.join(media_root or "", sub)
    name = base
    stem, ext2 = os.path.splitext(base)
    i = 1
    dst = os.path.join(dst_dir, name)
    while os.path.exists(dst) or (seen is not None and dst in seen):
        name = "%s_%d%s" % (stem, i, ext2)
        dst = os.path.join(dst_dir, name)
        i += 1
    if seen is not None:
        seen.add(dst)
    return {
        "dst": dst,
        "new_name": name,
        "dt": dt,
        "source": source,
        "reason": date_reason(dt, source),
        "kind_cn": kind_cn,
    }
