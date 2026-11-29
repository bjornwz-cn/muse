#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""0.2.8 回归：归位后登记 files + file_tags（P0）+ file_text（P4）。

母本提案（2026-11-28，王震 2026-11-29 批准“做 0.2.8，补标签登记”）：
内容标签从未落库——attach_tags / upsert_file 生产代码零调用，
线上 file_tags / file_text 均为 0 行。本轮在四处归位出口统一登记：
curator.cmd_apply、curator._apply_items、api.jobs._run_auto_apply、
api.review._execute_move。

口径（已定，不另造词表）：
- 标签种类只做 scene + biztype；year 不单列（路径已有年份）；
  entity 暂缓（无 NER 来源）。
- media 项 tags 全是 scene（0.7）；document 项只留 BUSINESS_TYPES
  词表命中的 biztype（0.9），年份与机构名丢弃。
- 正文只对 document 项重抽（与 plan 同口径，max_chars=2000，含 OCR
  兜底），非空才写 file_text。

只用临时目录与临时 DB，不碰项目 data/nas-curator.db 与 NAS。
运行：python -m pytest tests/test_028_register.py
"""
import hashlib
import json
import os
import shutil
import sys
import tempfile
import zipfile

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

import pytest

from common import db as DB
from common import register as REG

THRESHOLDS = {"auto": 0.85, "auto_doc_llm": 0.75, "auto_media": 0.65,
              "auto_media_margin": 0.15, "review_suggest": 0.6}


def _sha(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def _tmp_db(tmp_path):
    db = str(tmp_path / "t.db")
    DB.init_db(db)
    return db


def _file_tags(conn, file_id):
    return [dict(r) for r in conn.execute(
        "SELECT t.name, t.kind, ft.source, ft.confidence FROM file_tags ft"
        " JOIN tags t ON t.id=ft.tag_id WHERE ft.file_id=? ORDER BY t.name",
        (file_id,))]


def _file_text(conn, file_id):
    row = conn.execute("SELECT text, source FROM file_text WHERE file_id=?",
                       (file_id,)).fetchone()
    return dict(row) if row else None


# ---------------------------------------------------------------- tag_tuples 口径

def test_tag_tuples_media_all_scene():
    out = REG.tag_tuples({"kind": "media", "tags": ["儿童成长", "照片"]})
    assert out == [("儿童成长", "scene", 0.7, "auto"),
                   ("照片", "scene", 0.7, "auto")], out
    # 待确认/模糊不是场景标签。
    out = REG.tag_tuples({"kind": "media", "tags": ["待确认", "模糊", "照片"]})
    assert out == [("照片", "scene", 0.7, "auto")], out
    print("tag_tuples media: PASS")


def test_tag_tuples_document_only_biztype():
    out = REG.tag_tuples({"kind": "document",
                          "tags": ["合同", "2024", "某公司", "家庭", "发票"]})
    # 只留 biztype 词表命中的；年份、机构名、"家庭"分流标记都丢弃。
    assert out == [("合同", "biztype", 0.9, "auto"),
                   ("发票", "biztype", 0.9, "auto")], out
    print("tag_tuples document: PASS")


def test_tag_tuples_kind_inferred_from_ext():
    # kind 缺失（CSV 导入）时按扩展名推断。
    out = REG.tag_tuples({"tags": ["合同", "2024"]}, dst_path="/x/a.pdf")
    assert out == [("合同", "biztype", 0.9, "auto")], out
    out = REG.tag_tuples({"tags": ["儿童成长", "照片"]}, dst_path="/x/a.jpg")
    assert out == [("儿童成长", "scene", 0.7, "auto"),
                   ("照片", "scene", 0.7, "auto")], out
    print("tag_tuples kind inferred: PASS")


# ---------------------------------------------------------------- register_moved_file

def test_register_media_file(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    jpg = str(tmp_path / "kid.jpg")
    with open(jpg, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\x00" * 100)
    fid = REG.register_moved_file(
        conn, jpg, {"kind": "media", "tags": ["儿童成长", "照片"],
                    "sha256": _sha(jpg), "size": os.path.getsize(jpg)})
    assert fid is not None
    row = DB.get_file_by_path(conn, jpg)
    assert row is not None and row["kind"] == "media", row
    assert row["sha256"] == _sha(jpg)
    tags = _file_tags(conn, fid)
    assert [t["name"] for t in tags] == ["儿童成长", "照片"], tags
    assert all(t["kind"] == "scene" and t["source"] == "auto" for t in tags)
    # 媒体不写正文。
    assert _file_text(conn, fid) is None
    conn.close()
    print("register media: PASS")


def test_register_doc_file_text_txt_and_docx(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    txt = str(tmp_path / "合同.txt")
    with open(txt, "w", encoding="utf-8") as f:
        f.write("这是合同正文\n第二行内容")
    fid = REG.register_moved_file(
        conn, txt, {"kind": "document", "tags": ["合同", "2024"],
                    "sha256": _sha(txt), "size": os.path.getsize(txt)})
    assert fid is not None
    row = DB.get_file_by_path(conn, txt)
    assert row is not None and row["kind"] == "document", row
    tags = _file_tags(conn, fid)
    assert [t["name"] for t in tags] == ["合同"], tags
    assert tags[0]["kind"] == "biztype" and tags[0]["source"] == "auto"
    ft = _file_text(conn, fid)
    assert ft is not None and "这是合同正文" in ft["text"], ft
    assert ft["source"] == "text", ft

    # docx（ooxml，纯 zip 解析，不依赖外部工具）。
    docx = str(tmp_path / "报告.docx")
    with zipfile.ZipFile(docx, "w") as z:
        z.writestr("word/document.xml",
                   '<?xml version="1.0"?><w:document xmlns:w='
                   '"http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                   '<w:body><w:p><w:r><w:t>季度经营分析报告正文</w:t></w:r>'
                   '</w:p></w:body></w:document>')
    fid2 = REG.register_moved_file(
        conn, docx, {"kind": "document", "tags": ["报告"],
                     "sha256": _sha(docx), "size": os.path.getsize(docx)})
    ft2 = _file_text(conn, fid2)
    assert ft2 is not None and "季度经营分析报告正文" in ft2["text"], ft2
    assert ft2["source"] == "ooxml", ft2
    conn.close()
    print("register doc file_text: PASS")


def test_register_empty_doc_no_text_row(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    txt = str(tmp_path / "empty.txt")
    open(txt, "w").close()
    fid = REG.register_moved_file(
        conn, txt, {"kind": "document", "tags": [], "sha256": "", "size": 0})
    assert fid is not None
    # 空文件只登记 files，不写空正文行。
    assert _file_text(conn, fid) is None
    assert conn.execute("SELECT COUNT(*) FROM file_text").fetchone()[0] == 0
    conn.close()
    print("register empty doc: PASS")


def test_register_removes_old_row_on_remove(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    p1 = str(tmp_path / "a.jpg")
    with open(p1, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\x11" * 50)
    sha = _sha(p1)
    item = {"kind": "media", "tags": ["儿童成长", "照片"],
            "sha256": sha, "size": os.path.getsize(p1)}
    fid1 = REG.register_moved_file(conn, p1, item)
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    # 同一文件再次移动：旧行路径跟到新位置，不另起行。
    p2 = str(tmp_path / "b.jpg")
    shutil.move(p1, p2)
    fid2 = REG.register_moved_file(conn, p2, item, src_path=p1)
    assert fid2 == fid1, (fid1, fid2)
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 1
    row = DB.get_file_by_path(conn, p2)
    assert row is not None and row["id"] == fid1
    assert DB.get_file_by_path(conn, p1) is None
    assert len(_file_tags(conn, fid1)) == 2
    conn.close()
    print("register re-move reuses row: PASS")


def test_register_skips_directory_and_missing(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    d = str(tmp_path / "somedir")
    os.makedirs(d)
    assert REG.register_moved_file(conn, d, {"kind": "unit", "tags": []}) is None
    assert REG.register_moved_file(
        conn, str(tmp_path / "gone.pdf"),
        {"kind": "document", "tags": []}) is None
    # 垃圾输入不抛错。
    assert REG.register_moved_file(conn, "", {}) is None
    assert conn.execute("SELECT COUNT(*) FROM files").fetchone()[0] == 0
    conn.close()
    print("register skips non-files: PASS")


# ---------------------------------------------------------------- CLI apply 接线

def test_cmd_apply_registers(tmp_path):
    import curator as CUR
    root = str(tmp_path / "lib")
    os.makedirs(root)
    src_txt = os.path.join(root, "合同.txt")
    with open(src_txt, "w", encoding="utf-8") as f:
        f.write("合同正文内容")
    src_jpg = os.path.join(root, "kid.jpg")
    with open(src_jpg, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\x22" * 50)
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    plan_id = DB.create_plan(conn, "work", None, {"n": 2, "move": 2, "review": 0})
    dst_txt = os.path.join(root, "03-合同与协议", "合同.txt")
    dst_jpg = os.path.join(root, "照片", "kid.jpg")
    DB.add_plan_item(conn, plan_id, {
        "src": src_txt, "dst": dst_txt, "action": "move", "kind": "document",
        "category": "03-合同与协议", "confidence": 0.9, "reason": "llm:0.90",
        "tags": ["合同", "2024"], "sha256": _sha(src_txt),
        "size": os.path.getsize(src_txt), "ext": ".txt"})
    DB.add_plan_item(conn, plan_id, {
        "src": src_jpg, "dst": dst_jpg, "action": "move", "kind": "media",
        "category": "儿童成长", "confidence": 0.8, "reason": "siglip:0.80",
        "evidence": "A 0.80 / B 0.01",
        "tags": ["儿童成长", "照片"], "sha256": _sha(src_jpg),
        "size": os.path.getsize(src_jpg), "ext": ".jpg"})
    conn.close()
    ns = CUR.build_parser().parse_args(
        ["--db", db, "apply", "--plan-id", str(plan_id)])
    assert CUR.cmd_apply(ns) == 0
    conn = DB.connect(db)
    assert os.path.exists(dst_txt) and os.path.exists(dst_jpg)
    row_txt = DB.get_file_by_path(conn, dst_txt)
    row_jpg = DB.get_file_by_path(conn, dst_jpg)
    assert row_txt is not None and row_txt["kind"] == "document", row_txt
    assert row_jpg is not None and row_jpg["kind"] == "media", row_jpg
    assert [t["name"] for t in _file_tags(conn, row_txt["id"])] == ["合同"]
    assert [t["name"] for t in _file_tags(conn, row_jpg["id"])] == ["儿童成长", "照片"]
    ft = _file_text(conn, row_txt["id"])
    assert ft is not None and "合同正文内容" in ft["text"], ft
    assert _file_text(conn, row_jpg["id"]) is None
    conn.close()
    print("cmd_apply registers: PASS")


# ---------------------------------------------------------------- Web 复核批准 + browse 接线

@pytest.fixture()
def client(tmp_path, monkeypatch):
    import api.deps as deps
    work = tmp_path / "工作文件"
    family = tmp_path / "家庭文件"
    media = tmp_path / "媒体库"
    inbox = tmp_path / "收件箱"
    mac = tmp_path / "下载" / "Wangzhen-Mac"
    for d in (work, family, media, inbox, mac):
        d.mkdir(parents=True)
    libs = {"libraries": [
        {"id": "work", "name": "工作", "root": str(work)},
        {"id": "family", "name": "家庭", "root": str(family)},
        {"id": "media", "name": "媒体", "root": str(media)},
    ], "inbox": {"path": str(inbox)},
        "input_sources": [{"id": "mac-backup", "root": str(mac)}],
        "thresholds": dict(THRESHOLDS)}
    libs_path = tmp_path / "libraries.json"
    libs_path.write_text(json.dumps(libs, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(deps, "LIBRARIES_JSON", str(libs_path))
    db = str(tmp_path / "t.db")
    monkeypatch.setenv("CURATOR_DB", db)
    DB.init_db(db)
    conn = DB.connect(db)
    pid = DB.create_plan(conn, "work", None, {"n": 1, "move": 0, "review": 1})
    conn.close()
    from fastapi.testclient import TestClient
    from api.main import app
    with TestClient(app) as c:
        c._tmp = tmp_path
        c._db = db
        c._plan = pid
        yield c


def test_review_approve_registers_and_browse_finds(client):
    """复核批准移动后：files + file_tags 落库，/api/browse?tag= 能搜到。
    （本轮核心验收：标签真实落库，不是只看版本号。）"""
    src = str(client._tmp / "收件箱" / "kid.jpg")
    with open(src, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\x33" * 50)
    dst = str(client._tmp / "媒体库" / "照片" / "儿童成长" / "kid.jpg")
    conn = DB.connect(client._db)
    rid = DB.add_review(conn, plan_id=client._plan, kind="low_conf", payload={
        "src": src, "category": "儿童成长", "confidence": 0.70,
        "confidence_original": 0.70, "reason": "siglip:0.70", "evidence": "",
        "suggested_dst": dst, "tags": ["儿童成长", "照片"]})
    conn.close()
    r = client.post("/api/review/bulk", json={"ids": [rid], "decision": "approved"})
    assert r.status_code == 200, r.text
    res = r.json()["results"][0]
    assert res["ok"] and res["moved"] is True, res
    assert os.path.exists(dst) and not os.path.exists(src)
    conn = DB.connect(client._db)
    row = DB.get_file_by_path(conn, dst)
    assert row is not None and row["kind"] == "media", row
    assert [t["name"] for t in _file_tags(conn, row["id"])] == ["儿童成长", "照片"]
    conn.close()
    # browse 按标签能搜到（验收口径与母本提案 §9 一致）。
    r = client.get("/api/browse", params={"tag": "儿童成长"})
    assert r.status_code == 200, r.text
    d = r.json()
    assert d["source"] == "db", d
    assert any(e["path"] == dst for e in d["entries"]), d
    # 文件详情页带标签。
    r = client.get("/api/browse/file", params={"path": dst})
    assert r.status_code == 200, r.text
    assert "儿童成长" in r.json()["tags"], r.json()
    print("review approve registers + browse tag: PASS")


def test_auto_apply_registers(client):
    """Web 自动执行子集（_run_auto_apply）同样登记。"""
    from api.jobs import _run_auto_apply
    src = str(client._tmp / "收件箱" / "kid2.jpg")
    with open(src, "wb") as f:
        f.write(b"\xff\xd8\xff\xe0" + b"\x44" * 50)
    dst = str(client._tmp / "媒体库" / "照片" / "儿童成长" / "kid2.jpg")
    conn = DB.connect(client._db)
    pid = DB.create_plan(conn, "inbox", None, {"n": 1, "move": 1, "review": 0})
    DB.add_plan_item(conn, pid, {
        "src": src, "dst": dst, "action": "move", "kind": "media",
        "category": "儿童成长", "confidence": 0.80, "reason": "siglip:0.80",
        "evidence": "A 0.80 / B 0.01",
        "tags": ["儿童成长", "照片"], "sha256": _sha(src),
        "size": os.path.getsize(src), "ext": ".jpg"})
    job_id = DB.create_job(conn, "apply")
    conn.close()
    _run_auto_apply(job_id, client._db, pid, dict(THRESHOLDS))
    assert os.path.exists(dst) and not os.path.exists(src)
    conn = DB.connect(client._db)
    row = DB.get_file_by_path(conn, dst)
    assert row is not None and row["kind"] == "media", row
    assert [t["name"] for t in _file_tags(conn, row["id"])] == ["儿童成长", "照片"]
    conn.close()
    print("auto_apply registers: PASS")


# ---------------------------------------------------------------- 回滚一致性

def test_rollback_syncs_files_row(tmp_path):
    db = _tmp_db(tmp_path)
    conn = DB.connect(db)
    src = str(tmp_path / "src" / "a.txt")
    dst = str(tmp_path / "dst" / "a.txt")
    os.makedirs(os.path.dirname(src))
    os.makedirs(os.path.dirname(dst))
    with open(dst, "w", encoding="utf-8") as f:
        f.write("回滚测试正文")
    plan_id = DB.create_plan(conn, "work", None, {"n": 1, "move": 1})
    DB.add_operation(conn, plan_id, src, dst, _sha(dst))
    fid = REG.register_moved_file(
        conn, dst, {"kind": "document", "tags": ["合同"],
                    "sha256": _sha(dst), "size": os.path.getsize(dst)})
    assert DB.get_file_by_path(conn, dst) is not None
    conn.close()
    from common import rollback as RB
    conn = DB.connect(db)
    res = RB.rollback_from_operations(conn, plan_id)
    assert res["moved"] == 1, res
    assert os.path.exists(src) and not os.path.exists(dst)
    # files 行路径跟回原位，不留脏行。
    assert DB.get_file_by_path(conn, src) is not None
    assert DB.get_file_by_path(conn, dst) is None
    assert DB.get_file_by_path(conn, src)["id"] == fid
    conn.close()
    print("rollback syncs files row: PASS")
