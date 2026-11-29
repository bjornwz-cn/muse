#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""tests.test_031_partial_damage —— 0.3.0 部分损坏检测（media_core.damage）。

方法与阈值见 media_core/damage.py 模块 docstring；样本量与误报数见
~/workspace/goals/nas-curator-app/hidden_files/media-date-scheme-20261130.md
（NAS 实测：完好照片 200 张 / 完好视频 30 个 + 合成截断样本）。

口径：
  damaged（严格解码失败）→ review/ambiguous decode_failed 桶；
  suspect（Corrupt 警告 / 启发式灰带 / 视频中途失败）→
    review/suspect_damage，不自动删；
  unreadable（认不出格式 / 黑名单编码 / 超小图）→ review/ambiguous 桶。
三档一律只进复核，计划期不自动删。
"""
import os
import tempfile
import warnings

import pytest

from media_core import damage


def _noise_jpg(tmp, name="orig.jpg", size=(480, 640), quality=88,
               progressive=False, seed=7):
    import numpy as np
    from PIL import Image
    rng = np.random.default_rng(seed)
    arr = rng.integers(0, 256, (size[0], size[1], 3), dtype="uint8")
    p = os.path.join(tmp, name)
    Image.fromarray(arr).save(p, quality=quality, progressive=progressive)
    return p


def _truncate(src, frac, dst):
    data = open(src, "rb").read()
    with open(dst, "wb") as f:
        f.write(data[:int(len(data) * frac)])
    return dst


def test_truncated_jpeg_is_damaged():
    """截断的 JPEG（基线，30%~99%）严格解码必抛错 → damaged。"""
    with tempfile.TemporaryDirectory() as tmp:
        orig = _noise_jpg(tmp)
        for frac in (0.3, 0.5, 0.8, 0.95, 0.99):
            p = _truncate(orig, frac, os.path.join(tmp, "t%d.jpg" % int(frac * 100)))
            verdict, detail = damage.check_photo(p)
            assert verdict == "damaged", (frac, verdict, detail)
            assert detail.startswith("strict-decode:"), detail


def test_truncated_progressive_jpeg_and_png_are_damaged():
    """渐进式 JPEG 与 PNG 截断同样抛错 → damaged（不是 suspect）。"""
    with tempfile.TemporaryDirectory() as tmp:
        prog = _noise_jpg(tmp, "prog.jpg", progressive=True)
        for frac in (0.5, 0.85):
            p = _truncate(prog, frac, os.path.join(tmp, "p%d.jpg" % int(frac * 100)))
            assert damage.check_photo(p)[0] == "damaged"
        from PIL import Image
        import numpy as np
        arr = np.random.default_rng(3).integers(0, 256, (200, 200, 3), dtype="uint8")
        png = os.path.join(tmp, "orig.png")
        Image.fromarray(arr).save(png)
        for frac in (0.5, 0.9):
            p = _truncate(png, frac, os.path.join(tmp, "png%d.png" % int(frac * 100)))
            assert damage.check_photo(p)[0] == "damaged"


def test_intact_photos_are_ok():
    """完好照片（噪声 / 纯色 / 天空渐变）一律 ok。"""
    import numpy as np
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        assert damage.check_photo(_noise_jpg(tmp))[0] == "ok"
        solid = os.path.join(tmp, "solid200.jpg")
        Image.new("RGB", (640, 480), (200, 200, 200)).save(solid)
        assert damage.check_photo(solid)[0] == "ok"
        # 整图 128 灰：纯色照片合法，灰填充守卫（上方无内容行）不得误报。
        solid128 = os.path.join(tmp, "solid128.jpg")
        Image.new("RGB", (640, 480), (128, 128, 128)).save(solid128)
        assert damage.check_photo(solid128)[0] == "ok"
        # 天空式渐变（自然纯色区，行 std 小但无 sharp 跃变）→ ok。
        grad = np.zeros((480, 640, 3), dtype=np.uint8)
        grad[:, :, 0] = np.linspace(180, 220, 480)[:, None].astype(np.uint8)
        grad[:, :, 1] = np.linspace(200, 230, 480)[:, None].astype(np.uint8)
        grad[:, :, 2] = 240
        sky = os.path.join(tmp, "sky.jpg")
        Image.fromarray(grad).save(sky, quality=90)
        assert damage.check_photo(sky)[0] == "ok"


def test_gray_band_heuristic_is_suspect():
    """上 70% 噪声 + 下 30% 128 灰带 → suspect（灰填充，截断 JPEG 的典型残影）。"""
    import numpy as np
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        rng = np.random.default_rng(9)
        arr = rng.integers(0, 256, (480, 640, 3), dtype="uint8")
        arr[336:, :] = 128
        p = os.path.join(tmp, "grayband.jpg")
        Image.fromarray(arr).save(p, quality=90)
        verdict, detail = damage.check_photo(p)
        assert verdict == "suspect", (verdict, detail)
        assert detail.startswith("gray-fill:"), detail


def test_corrupt_warning_filter():
    """警告白名单：只认 Corrupt JPEG/PNG、truncated、premature、bad Huffman 等；
    EXIF 损坏、ICC 警告与图像数据无关，不算损坏信号。"""
    def rec(msg):
        return warnings.WarningMessage(msg, UserWarning, "test", 1)
    flagged = damage._corrupt_warning_msgs([
        rec("Corrupt JPEG data: premature end of data segment"),
        rec("Corrupt JPEG data: bad Huffman code"),
    ])
    assert len(flagged) == 2
    assert damage._corrupt_warning_msgs([
        rec("Corrupt EXIF data: invalid TIFF header"),
        rec("iCCP: known incorrect sRGB profile"),
        rec("Some other warning"),
    ]) == []


def test_unreadable_photos():
    """认不出格式（文本文件当照片）、超小图（<8px）→ unreadable，不当损坏。"""
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        txt = os.path.join(tmp, "note.jpg")
        with open(txt, "wb") as f:
            f.write(b"this is not an image at all")
        verdict, detail = damage.check_photo(txt)
        assert verdict == "unreadable", (verdict, detail)
        tiny = os.path.join(tmp, "tiny.jpg")
        Image.new("RGB", (4, 4), (10, 20, 30)).save(tiny)
        assert damage.check_photo(tiny)[0] == "unreadable"


def _make_mp4(tmp, name, frames=100, black_tail=0, seed=5):
    import cv2
    import numpy as np
    rng = np.random.default_rng(seed)
    fourcc = cv2.VideoWriter_fourcc(*"mp4v")
    p = os.path.join(tmp, name)
    w = cv2.VideoWriter(p, fourcc, 10.0, (320, 240))
    for _ in range(frames - black_tail):
        w.write(rng.integers(0, 256, (240, 320, 3), dtype="uint8"))
    for _ in range(black_tail):
        w.write(np.zeros((240, 320, 3), dtype="uint8"))
    w.release()
    return p


def test_video_intact_truncated_blacktail():
    """视频：完好 → ok；截断（moov 缺失打不开）→ damaged；后半全黑 → suspect。"""
    pytest.importorskip("cv2")
    with tempfile.TemporaryDirectory() as tmp:
        assert damage.check_video(_make_mp4(tmp, "orig.mp4"))[0] == "ok"
        orig = _make_mp4(tmp, "orig2.mp4")
        for frac in (0.5, 0.9):
            p = _truncate(orig, frac, os.path.join(tmp, "v%d.mp4" % int(frac * 100)))
            verdict, detail = damage.check_video(p)
            assert verdict == "damaged", (frac, verdict, detail)
        black = _make_mp4(tmp, "blacktail.mp4", black_tail=50)
        verdict, detail = damage.check_video(black)
        assert verdict == "suspect", (verdict, detail)
        assert "flat-tail" in detail, detail


def test_video_undecodable_ext_is_unreadable():
    """RealVideo 黑名单（.rm）不尝试解码 → unreadable，不当损坏。"""
    with tempfile.TemporaryDirectory() as tmp:
        p = os.path.join(tmp, "clip.rm")
        with open(p, "wb") as f:
            f.write(os.urandom(1024))
        assert damage.check_video(p) == ("unreadable", "unsupported_codec:.rm")


def test_isobmff_box_truncation():
    """盒结构检查（合成 ISOBMFF）：mdat 声明尺寸超出文件 → 截断；
    尺寸吻合 → 未截断；size==0（延至 EOF）→ 无法校验、不报；
    非容器内容（首 box 类型不在白名单）→ 不报、交给解码器。"""
    import struct
    with tempfile.TemporaryDirectory() as tmp:
        def box(typ, payload_len, declared=None):
            size = 8 + payload_len if declared is None else declared
            return struct.pack(">I4s", size, typ) + b"\x00" * payload_len
        good = os.path.join(tmp, "good.heic")
        with open(good, "wb") as f:
            f.write(box(b"ftyp", 16) + box(b"mdat", 100))
        assert damage._isobmff_truncated(good) is False
        trunc = os.path.join(tmp, "trunc.heic")
        with open(trunc, "wb") as f:
            f.write(box(b"ftyp", 16) + box(b"mdat", 100, declared=8 + 1000))
        assert damage._isobmff_truncated(trunc) is True
        zero = os.path.join(tmp, "zero.heic")
        with open(zero, "wb") as f:
            f.write(box(b"ftyp", 16) + struct.pack(">I4s", 0, b"mdat") + b"\x00" * 50)
        assert damage._isobmff_truncated(zero) is False
        garbage = os.path.join(tmp, "garbage.heic")
        with open(garbage, "wb") as f:
            f.write(b"\x89PNG\r\n\x1a\n" + os.urandom(64))
        assert damage._isobmff_truncated(garbage) is False
        tiny = os.path.join(tmp, "tiny.heic")
        with open(tiny, "wb") as f:
            f.write(b"\x00\x00\x00")
        assert damage._isobmff_truncated(tiny) is True
        # 64 位 largesize（size==1）：声明吻合 → 未截断；声明超长 → 截断。
        large_ok = os.path.join(tmp, "large_ok.heic")
        with open(large_ok, "wb") as f:
            f.write(box(b"ftyp", 16) + struct.pack(">I4sQ", 1, b"mdat", 8 + 8 + 100)
                    + b"\x00" * 100)
        assert damage._isobmff_truncated(large_ok) is False
        large_trunc = os.path.join(tmp, "large_trunc.heic")
        with open(large_trunc, "wb") as f:
            f.write(box(b"ftyp", 16) + struct.pack(">I4sQ", 1, b"mdat", 8 + 8 + 10000)
                    + b"\x00" * 100)
        assert damage._isobmff_truncated(large_trunc) is True


def test_check_media_dispatch():
    """check_media 按 kind 分发；非照片/视频 kind 返回 ok。"""
    with tempfile.TemporaryDirectory() as tmp:
        orig = _noise_jpg(tmp)
        assert damage.check_media(orig, "照片")[0] == "ok"
        assert damage.check_media(orig, "文档") == ("ok", "")


def test_truncated_mp4_box_check():
    """真实 mp4 截断：盒检查应报截断（与 cv2 打不开互为备份）；完好 mp4 不报。"""
    pytest.importorskip("cv2")
    with tempfile.TemporaryDirectory() as tmp:
        orig = _make_mp4(tmp, "orig.mp4")
        assert damage._isobmff_truncated(orig) is False
        assert damage.check_video(orig)[0] == "ok"
        trunc = _truncate(orig, 0.8, os.path.join(tmp, "trunc80.mp4"))
        assert damage._isobmff_truncated(trunc) is True
        verdict, detail = damage.check_video(trunc)
        assert verdict == "damaged", (verdict, detail)
        assert detail == "isobmff-truncated", detail
    """check_media 按 kind 分发；非照片/视频 kind 返回 ok。"""
    with tempfile.TemporaryDirectory() as tmp:
        orig = _noise_jpg(tmp)
        assert damage.check_media(orig, "照片")[0] == "ok"
        assert damage.check_media(orig, "文档") == ("ok", "")


def test_plan_routes_damage_verdicts():
    """引擎接入：灰带照片 → review/suspect_damage；截断照片 → review/ambiguous
    decode_failed；完好照片 → move/date_placed。"""
    from media_core.engine import plan_media_files
    from tests.test_media_core_smoke import _cfg
    import numpy as np
    from PIL import Image
    with tempfile.TemporaryDirectory() as tmp:
        rng = np.random.default_rng(9)
        arr = rng.integers(0, 256, (480, 640, 3), dtype="uint8")
        arr[336:, :] = 128
        gray = os.path.join(tmp, "grayband.jpg")
        Image.fromarray(arr).save(gray, quality=90)
        orig = _noise_jpg(tmp, "orig.jpg")
        trunc = _truncate(orig, 0.5, os.path.join(tmp, "trunc.jpg"))
        items, stats = plan_media_files([gray, trunc, orig], _cfg(tmp),
                                        classifier=None, index=None)
        by_src = {it["src"]: it for it in items}
        assert stats["suspect_damage"] == 1, stats
        assert stats["decode_failed"] == 1, stats
        assert stats["date_placed"] == 1, stats
        g = by_src[gray]
        assert g["action"] == "review" and g["review_kind"] == "suspect_damage", g
        assert g["reason"].startswith("suspect_damage:"), g["reason"]
        t = by_src[trunc]
        assert t["action"] == "review" and t["review_kind"] == "ambiguous", t
        assert t["reason"].startswith("decode_failed:"), t["reason"]
        o = by_src[orig]
        assert o["action"] == "move" and o["date_placed"] is True, o
