#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""common.register —— 0.2.8 P0+P4：归位后登记。

问题（母本 2026-11-28 提案，muse 已核实）：内容标签从未落库——
`common.tags.attach_tags` 除定义外零调用，`common.db.upsert_file`
生产代码零调用，线上 file_tags / file_text 均为 0 行；自动归位的文件
内容识别结果批完就扔，`/api/browse?tag=X` 搜不到。

本模块是归位成功后的唯一登记入口，四处共用：
- curator.cmd_apply（CLI apply，plan_id/CSV 两路）
- curator._apply_items（收件箱监听 --apply / process）
- api.jobs._run_auto_apply（Web 自动执行子集）
- api.review._execute_move（复核批准移动）

登记内容（只做这两项）：
- P0 标签：upsert_file 登记文件 → attach_tags 写标签。标签种类只做
  scene + biztype（王震 2026-11-29 批准口径）：
  - media 项：plan-item 的 tags 全是 scene（media 引擎 gen_media_tags
    只产 scene：类目叶 + 照片/视频），置信度 0.7（提案口径）。
  - document 项：tags 里 BUSINESS_TYPES 词表命中的写 biztype（0.9）；
    年份不单列标签（年份本就是路径的一部分，目录 + scene 标签组合查）；
    机构名不登记（entity 暂缓，无 NER 来源）。
- P4 正文：document 项从归位后的目标文件重抽正文（与 plan 同口径，
  max_chars=2000，含 OCR 兜底），非空才写 file_text。plan 阶段抽过的
  正文未持久化，故此处重抽；扫描件会再次调 OCR（已知重复成本，量小可接受）。

安全：
- 登记失败绝不抛错、不阻塞归位本身（try/except 包住每一步，返回 None）。
- 只登记真实文件：dst 不是普通文件（目录/不存在）时跳过。
- 回滚一致性见 common.rollback：移回原位成功的项，files 行路径跟回原位。
"""
from __future__ import annotations

import json
import os
import re

from common import db as DB
from common.routing import MEDIA_EXTS
from common.tags import BUSINESS_TYPES, attach_tags

# plan 阶段抽正文的上限（cmd_plan --max_chars 默认值），登记重抽时同口径。
MAX_TEXT_CHARS = 2000

_YEAR_RE = re.compile(r"^20\d{2}$")


def _normalize_kind(item, dst_path):
    """plan-item kind 归一化为 media/document/unit；缺失时按扩展名推断
    （CSV 导入的项无 kind）。"""
    kind = (item.get("kind") or "").strip().lower()
    if kind in ("media", "document", "unit"):
        return kind
    ext = os.path.splitext(dst_path or "")[1].lower()
    return "media" if ext in MEDIA_EXTS else "document"


def tag_tuples(item, dst_path=""):
    """plan-item tags（名字串列表）→ attach_tags 用的 (name, kind, conf, source)。

    只产 scene + biztype；年份与机构名丢弃（见模块 docstring）。
    供测试直接调用；register_moved_file 内部共用同一口径。
    plan-item 里 tags 丢失了 kind（只剩名字串），此处按来源还原：
    media 引擎的 tags 全是 scene；文档引擎的 tags = biztype 词 + 机构名 + 年份。"""
    kind = _normalize_kind(
        item, dst_path or item.get("dst") or item.get("dst_path") or "")
    tags = item.get("tags") or []
    if isinstance(tags, str):
        try:
            tags = json.loads(tags)
        except ValueError:
            tags = [tags]
    out = []
    if kind == "media":
        for name in tags:
            name = str(name).strip()
            if not name or name in ("待确认", "模糊"):
                continue
            out.append((name, "scene", 0.7, "auto"))
        return out
    # document：只留 biztype 词表命中的；年份、机构名、"家庭"分流标记都不要。
    for name in tags:
        name = str(name).strip()
        if not name:
            continue
        if name in BUSINESS_TYPES:
            out.append((name, "biztype", 0.9, "auto"))
    return out


def _register_text(conn, file_id, dst_path, item, ocr_url, max_chars):
    """P4：document 项重抽正文写 file_text。非文档、抽不到正文、失败时
    静默跳过（不写空行）。返回 True=写了。"""
    if _normalize_kind(item, dst_path) != "document":
        return False
    try:
        from curator_core.textkit import extract_text
    except Exception:
        return False
    try:
        text, source = extract_text(
            dst_path, os.path.splitext(dst_path)[1].lower(),
            max_chars, ocr_url, allow_ocr=True)
    except Exception:
        return False
    if not (text or "").strip():
        return False
    try:
        DB.save_file_text(conn, file_id, text, source)
        return True
    except Exception:
        return False


def register_moved_file(conn, dst_path, item, ocr_url=None,
                        max_chars=MAX_TEXT_CHARS, src_path=None):
    """归位成功后登记一个文件：files + file_tags + file_text。

    conn：DB 连接；dst_path：归位后的目标路径（须为真实文件）；
    item：plan-item dict（须含 kind/tags/sha256/size，无则按缺省推断）；
    src_path：移动前的原路径（有则做旧行清理，见下）。
    返回 file_id；跳过或任一步失败返回 None（绝不抛错）。

    旧行清理：同一文件再次移动时，dst_path 的 upsert 会另起一行，
    原 src_path 的旧行就脏了（browse 会搜到不存在的路径、dup 检测
    get_file_by_sha 会拿到错误的保留份地址）。src_path 有旧行且
    sha256 与本次一致时，把旧行路径直接改到 dst_path（不另起行）；
    sha 对不上或为空时不动旧行（可能是另一个文件，宁可多一行脏数据
    也不误删改别人的登记）。
    """
    if not dst_path or not os.path.isfile(dst_path):
        return None
    kind = _normalize_kind(item, dst_path)
    if kind == "unit":
        return None
    try:
        st = os.stat(dst_path)
    except OSError:
        return None
    sha256 = (item.get("sha256") or "") or None
    size = item.get("size") or st.st_size
    ext = os.path.splitext(dst_path)[1].lower()
    file_id = None
    if src_path and src_path != dst_path and sha256:
        try:
            old = DB.get_file_by_path(conn, src_path)
            if old is not None and old.get("sha256") == sha256:
                conn.execute(
                    "UPDATE files SET path=?, size=?, mtime=?, kind=?, ext=?,"
                    " status='active',"
                    " updated_at=strftime('%Y-%m-%dT%H:%M:%S', 'now')"
                    " WHERE id=?",
                    (dst_path, size, st.st_mtime, kind, ext, old["id"]))
                conn.commit()
                file_id = old["id"]
        except Exception:
            file_id = None
    if file_id is None:
        try:
            file_id = DB.upsert_file(
                conn, dst_path, sha256=sha256, size=size,
                mtime=st.st_mtime, kind=kind, ext=ext)
        except Exception:
            return None
    try:
        tags = tag_tuples(item, dst_path)
        if tags:
            attach_tags(conn, file_id, tags)
    except Exception:
        pass
    _register_text(conn, file_id, dst_path, item, ocr_url, max_chars)
    return file_id
