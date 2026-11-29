#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""0.3.0 回归：照片/视频改按生成日期组织（2026-11-30 王震定）。

- 日期链：EXIF DateTimeOriginal → 视频 creation_time → mtime →
  当前日期时间（取不到不再进复核，2026-11-30 07:05 王震补定）。
- 重命名 YYYY-MM-DD_HHMMSS[_序号].ext；文件夹 媒体库/照片/<年>/ 与
  媒体库/视频/<年>/；同名冲突加顺序号。
- 媒体不再内容分类：plan 不调分类器、模糊不再拦截、tags 为空；
  登记不再产 scene 标签；date_placed 项自动执行门槛 0.0。
只用临时目录与临时 DB，不碰项目 data/nas-curator.db 与 NAS。
运行：python -m pytest tests/test_030_date_scheme.py
"""
import datetime
import os
import re
import struct
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from common import routing as RT

THRESHOLDS = {"auto": 0.85, "auto_doc_llm": 0.75, "auto_media": 0.65,
              "auto_media_margin": 0.15, "review_suggest": 0.6}


def _make_jpeg_with_exif(path, date_str):
    from PIL import Image
    import numpy as np
    arr = np.random.default_rng(1).integers(0, 256, (200, 200, 3), dtype="uint8")
    im = Image.fromarray(arr)
    exif = Image.Exif()
    exif[36867] = date_str
    im.save(path, exif=exif)


def _make_mp4_with_mvhd(path, year, month, day=2, hour=12):
    base = datetime.datetime(1904, 1, 1, tzinfo=datetime.timezone.utc)
    target = datetime.datetime(year, month, day, hour, 0, 0,
                               tzinfo=datetime.timezone.utc)
    ts = int((target - base).total_seconds())
    mvhd_body = struct.pack(">I", 0) + struct.pack(">I", ts) + struct.pack(">I", ts) \
        + struct.pack(">I", 1000) + struct.pack(">I", 0) + b"\x00" * 40
    mvhd = struct.pack(">I", 8 + len(mvhd_body)) + b"mvhd" + mvhd_body
    ftyp = struct.pack(">I", 24) + b"ftyp" + b"isom" + struct.pack(">I", 0) + b"isomiso2"
    with open(path, "wb") as f:
        f.write(ftyp + mvhd + b"\x00" * 100)


def _media_cfg(tmp):
    return {
        "library_root": os.path.join(tmp, "lib"),
        "inbox": os.path.join(tmp, "inbox"),
        "review_root": os.path.join(tmp, "lib", "_Review"),
        "work_dir": os.path.join(tmp, "work"),
        "model_dir": os.path.join(tmp, "models"),
        "settle_minutes": 0,
        "max_files_per_run": 300,
        "thresholds": {"margin_min": 0.12, "score_min": 0.35, "blur_min": 20,
                       "phash_max_distance": 5, "near_dup_enabled": True},
        "photo_dirs": {"儿童成长": "照片/家庭与人物/儿童成长"},
        "video_dirs": {"儿童成长": "视频/儿童成长"},
        "review_dirs": {"待确认": "_Review/待确认", "模糊": "_Review/模糊",
                        "疑似重复": "_Review/疑似重复"},
    }


def _noise_png(path, seed=0):
    import numpy as np
    from PIL import Image
    arr = np.random.default_rng(seed).integers(0, 256, (200, 200, 3), dtype="uint8")
    Image.fromarray(arr).save(path)


# ---------------------------------------------------------------- 日期读取

def test_creation_datetime_exif():
    """EXIF DateTimeOriginal -> 全量 datetime；坏年份/无 EXIF -> None。"""
    pytest.importorskip("PIL")
    from common.tags import creation_datetime, exif_datetime
    with tempfile.TemporaryDirectory() as tmp:
        jpg = os.path.join(tmp, "a.jpg")
        _make_jpeg_with_exif(jpg, "2024:03:15 10:20:30")
        assert creation_datetime(jpg) == datetime.datetime(2024, 3, 15, 10, 20, 30)
        assert exif_datetime(jpg) == (2024, 3)  # 旧接口仍为 (年, 月)
        bad = os.path.join(tmp, "c.jpg")
        from PIL import Image
        exif = Image.Exif()
        exif[36867] = "1999:01:01 00:00:00"
        import numpy as np
        arr = np.random.default_rng(2).integers(0, 256, (50, 50, 3), dtype="uint8")
        Image.fromarray(arr).save(bad, exif=exif)
        assert creation_datetime(bad) is None
        plain = os.path.join(tmp, "b.jpg")
        Image.fromarray(arr).save(plain)
        assert creation_datetime(plain) is None
    print("creation_datetime exif: PASS")


def test_creation_datetime_mvhd():
    """mp4 mvhd creation_time -> 全量 datetime；垃圾文件 -> None。"""
    from common.tags import creation_datetime
    with tempfile.TemporaryDirectory() as tmp:
        mp4 = os.path.join(tmp, "v.mp4")
        _make_mp4_with_mvhd(mp4, 2023, 11, day=2, hour=12)
        assert creation_datetime(mp4) == datetime.datetime(2023, 11, 2, 12, 0, 0)
        mp4b = os.path.join(tmp, "v2.mp4")
        with open(mp4b, "wb") as f:
            f.write(b"\x00" * 100)
        assert creation_datetime(mp4b) is None
    print("creation_datetime mvhd: PASS")


def test_resolve_creation_datetime_chain():
    """日期链：EXIF -> mtime -> now；无效 mtime 也落到 now。"""
    pytest.importorskip("PIL")
    from media_core.dateplace import resolve_creation_datetime
    with tempfile.TemporaryDirectory() as tmp:
        # 无 EXIF、mtime 有效 -> mtime。
        p = os.path.join(tmp, "n.png")
        _noise_png(p)
        mtime = datetime.datetime(2022, 6, 7, 8, 9, 10).timestamp()
        os.utime(p, (mtime, mtime))
        dt, src = resolve_creation_datetime(p)
        assert src == "mtime" and dt == datetime.datetime(2022, 6, 7, 8, 9, 10), (dt, src)
        # mtime 年份无效（1970）-> now（当天，误差 2 分钟内）。
        p2 = os.path.join(tmp, "n2.png")
        _noise_png(p2, seed=5)
        os.utime(p2, (0, 0))
        dt2, src2 = resolve_creation_datetime(p2)
        assert src2 == "now", (dt2, src2)
        assert abs((datetime.datetime.now() - dt2).total_seconds()) < 120
        # EXIF 优先于 mtime。
        p3 = os.path.join(tmp, "e.jpg")
        _make_jpeg_with_exif(p3, "2024:03:15 10:20:30")
        os.utime(p3, (mtime, mtime))
        dt3, src3 = resolve_creation_datetime(p3)
        assert src3 == "exif" and dt3 == datetime.datetime(2024, 3, 15, 10, 20, 30)
    print("resolve chain: PASS")


# ---------------------------------------------------------------- 命名与目标

def test_date_target_naming_and_sequence():
    """重命名 YYYY-MM-DD_HHMMSS.ext；同秒同目录第二份加 _1。"""
    pytest.importorskip("PIL")
    from media_core.dateplace import date_target
    with tempfile.TemporaryDirectory() as tmp:
        lib = os.path.join(tmp, "lib")
        p1 = os.path.join(tmp, "a.jpg")
        p2 = os.path.join(tmp, "b.jpg")
        _make_jpeg_with_exif(p1, "2024:05:01 14:30:22")
        _make_jpeg_with_exif(p2, "2024:05:01 14:30:22")
        seen = set()
        t1 = date_target(p1, lib, seen=seen)
        t2 = date_target(p2, lib, seen=seen)
        assert t1["new_name"] == "2024-05-01_143022.jpg", t1
        assert t1["dst"] == os.path.join(lib, "照片", "2024", "2024-05-01_143022.jpg")
        assert t1["source"] == "exif" and t1["kind_cn"] == "照片"
        assert t2["new_name"] == "2024-05-01_143022_1.jpg", t2
        assert t2["dst"] != t1["dst"]
        # 磁盘上已存在同名目标时也加顺序号。
        os.makedirs(os.path.join(lib, "照片", "2024"), exist_ok=True)
        with open(t1["dst"], "wb") as f:
            f.write(b"x")
        t3 = date_target(p1, lib, seen=set())
        assert t3["new_name"] == "2024-05-01_143022_1.jpg", t3
    print("date_target naming: PASS")


# ---------------------------------------------------------------- plan 流程

def test_plan_media_files_date_placement():
    """EXIF 照片：直接按日期归位，不调分类器（传 stub 也不应被调用）。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files

    class _BombClassifier:
        def scores(self, *a, **k):
            raise AssertionError("0.3.0 plan 不应调用分类器")

    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "kid.jpg")
        _make_jpeg_with_exif(p, "2024:03:15 10:20:30")
        items, stats = plan_media_files([p], _media_cfg(tmp),
                                        classifier=_BombClassifier(), index=None)
        assert len(items) == 1, items
        it = items[0]
        assert it["action"] == "move", it
        assert it["date_placed"] is True
        assert it["reason"] == "date:exif:2024-03-15 10:20:30", it["reason"]
        assert it["dst"].endswith(os.path.join(
            "照片", "2024", "2024-03-15_102030.jpg")), it["dst"]
        assert it["new_name"] == "2024-03-15_102030.jpg"
        assert it["category"] == "照片"
        assert it["tags"] == []
        assert it["confidence"] == 1.0 and it["confidence_original"] == 1.0
        assert stats["date_placed"] == 1
    print("plan date placement: PASS")


def test_plan_media_files_blur_no_longer_blocks():
    """纯色图（blur≈0）：0.3.0 起模糊不再拦截，照样按日期归位。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "red.png")
        Image.new("RGB", (200, 200), (255, 0, 0)).save(p)
        items, stats = plan_media_files([p], _media_cfg(tmp), classifier=None,
                                        index=None)
        assert len(items) == 1, items
        it = items[0]
        assert it["action"] == "move" and it["date_placed"] is True, it
        assert it["review_kind"] is None
    print("plan blur no longer blocks: PASS")


def test_plan_media_files_no_exif_uses_mtime_then_now():
    """无 EXIF：用 mtime；mtime 无效则用当前时间，不再进复核。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "n.png")
        _noise_png(p)
        mtime = datetime.datetime(2021, 9, 8, 7, 6, 5).timestamp()
        os.utime(p, (mtime, mtime))
        items, _ = plan_media_files([p], _media_cfg(tmp), classifier=None,
                                    index=None)
        it = items[0]
        assert it["action"] == "move", it
        assert it["reason"] == "date:mtime:2021-09-08 07:06:05", it["reason"]
        assert it["dst"].endswith(os.path.join(
            "照片", "2021", "2021-09-08_070605.png")), it["dst"]
        # mtime 无效（1970）-> now，不进复核。
        p2 = os.path.join(tmp, "n2.png")
        _noise_png(p2, seed=7)
        os.utime(p2, (0, 0))
        items2, _ = plan_media_files([p2], _media_cfg(tmp), classifier=None,
                                     index=None)
        it2 = items2[0]
        assert it2["action"] == "move" and it2["reason"].startswith("date:now:"), it2
        assert str(datetime.datetime.now().year) in it2["dst"], it2["dst"]
    print("plan mtime/now fallback: PASS")


def test_plan_media_files_damage_still_review():
    """损坏的照片（解不开）：仍进复核 decode_failed，不归位。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "bad.jpg")
        with open(p, "wb") as f:
            f.write(b"not a jpeg at all" * 10)
        items, stats = plan_media_files([p], _media_cfg(tmp), classifier=None,
                                        index=None)
        assert len(items) == 1, items
        it = items[0]
        assert it["action"] == "review" and it["review_kind"] == "ambiguous", it
        assert it["reason"].startswith("decode_failed:"), it["reason"]
        assert stats["decode_failed"] == 1
    print("plan damage still review: PASS")


def test_plan_media_files_dup_still_review():
    """同内容第二份：仍进复核 dup，不自动删（删重复另走 dup:sha256 口径）。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files
    with tempfile.TemporaryDirectory() as tmp:
        p1 = os.path.join(tmp, "a.png")
        p2 = os.path.join(tmp, "b.png")
        _noise_png(p1)
        with open(p1, "rb") as f:
            data = f.read()
        with open(p2, "wb") as f:
            f.write(data)
        items, stats = plan_media_files([p1, p2], _media_cfg(tmp), classifier=None,
                                        index=None)
        by_src = {it["src"]: it for it in items}
        assert by_src[p1]["action"] == "move", by_src[p1]
        dup = by_src[p2]
        assert dup["action"] == "review" and dup["review_kind"] == "dup", dup
        assert dup["reason"].startswith("dup:sha256"), dup["reason"]
        assert stats["dup"] == 1
    print("plan dup still review: PASS")


def test_plan_media_files_video_date_placement():
    """真实视频（cv2 写出）：按 mvhd/mtime 日期归位到 视频/<年>/。"""
    pytest.importorskip("PIL")
    pytest.importorskip("cv2")
    from media_core.engine import plan_media_files
    import cv2
    import numpy as np
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "clip.mp4")
        vw = cv2.VideoWriter(p, cv2.VideoWriter_fourcc(*"mp4v"), 10, (64, 48))
        assert vw.isOpened(), "cv2 写不出 mp4"
        for _ in range(5):
            vw.write(np.zeros((48, 64, 3), dtype="uint8"))
        vw.release()
        items, stats = plan_media_files([p], _media_cfg(tmp), classifier=None,
                                        index=None)
        assert len(items) == 1, items
        it = items[0]
        assert it["action"] == "move" and it["date_placed"] is True, it
        assert it["reason"].startswith("date:"), it["reason"]
        assert re.search(r"视频[/\\]\d{4}[/\\]\d{4}-\d{2}-\d{2}_\d{6}\.mp4$",
                         it["dst"]), it["dst"]
    print("plan video date placement: PASS")


# ---------------------------------------------------------------- 守卫与登记

def test_routing_date_placed_threshold():
    """date_placed 项门槛 0.0、跳过 margin 约束；旧媒体行仍走 0.65。"""
    assert RT.auto_threshold_for(
        {"reason": "date:exif:2024-03-15 10:20:30", "kind": "media", "ext": ".jpg"},
        THRESHOLDS) == 0.0
    assert RT.auto_threshold_for(
        {"reason": "date:now:2026-11-30 07:00:00", "kind": "media", "ext": ".jpg",
         "date_placed": True}, THRESHOLDS) == 0.0
    # 旧内容分类行仍走 0.65。
    assert RT.auto_threshold_for(
        {"reason": "siglip:0.80", "kind": "media", "ext": ".jpg"},
        THRESHOLDS) == 0.65
    # date_placed + 低 margin evidence 也可自动（归位不依赖内容判断）。
    assert RT.is_auto_apply_eligible(
        {"action": "move", "kind": "media", "ext": ".jpg", "confidence": 1.0,
         "reason": "date:exif:2024-03-15 10:20:30",
         "evidence": "儿童成长 0.40 / 日常生活 0.35", "date_placed": True},
        thresholds=THRESHOLDS) is True
    print("routing date_placed: PASS")


def test_register_media_tags_stopped():
    """0.3.0：media 项不再产 scene 标签；文档 biztype 不变。"""
    from common import register as REG
    assert REG.tag_tuples({"kind": "media", "tags": ["儿童成长", "照片"]}) == []
    assert REG.tag_tuples({"tags": ["儿童成长", "照片"]},
                          dst_path="/x/a.jpg") == []
    out = REG.tag_tuples({"kind": "document", "tags": ["合同", "2024"]})
    assert out == [("合同", "biztype", 0.9, "auto")], out
    print("register media tags stopped: PASS")
