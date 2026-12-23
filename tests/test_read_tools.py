import asyncio
import json
import shutil
import tarfile
import zipfile
from io import BytesIO

import pytest
from jsonschema import Draft202012Validator
from PIL import Image

from tests.test_workspace import box, build_reader, read, unpack_image, workbook


def batch(tools, *items):
    return asyncio.run(tools["read_batch"].handler(items=list(items)))


def query(tools, source, **kwargs):
    return asyncio.run(tools["query_data"].handler(source="/app/files/" + source, **kwargs))


def test_d5_order_pattern_does_not_grant_parent(box):
    folder = box.files / "don_mua"
    folder.mkdir()
    for name in ("PO-12.pdf", "PO-01.pdf", "other.pdf", "PO-99.pdf", "PO-11.csv"):
        (folder / name).write_bytes(b"test")
    (folder / "PO-link.pdf").symlink_to(folder / "other.pdf")
    (folder / "more").mkdir()
    (folder / "more/PO-11.pdf").write_bytes(b"nested")
    (box.files / "private.txt").write_text("marker")
    tools = box.tools("Đọc `/app/files/rules.pdf`. Không chỉnh sửa tệp trong `/app/files/`.\n"
                      "Kiểm tra Đơn đặt mua hàng `/app/files/don_mua/PO-*.pdf`. "
                      "Không đọc /app/files/don_mua/PO-9?.pdf.")
    root = "/app/files/don_mua"
    assert read(tools, "glob", "/app", pattern="**/*")["data"] == [
        root + "/PO-01.pdf", root + "/PO-12.pdf"]
    assert read(tools, "glob", root, pattern="*", recursive=True)["data"] == [
        root + "/PO-01.pdf", root + "/PO-12.pdf"]
    assert [x["name"] for x in read(tools, "list_dir", root)["data"]] == ["PO-01.pdf", "PO-12.pdf"]
    assert "query_data" not in [s["function"]["name"] for s in tools.declarations()]
    for name in ["other.pdf", "PO-99.pdf", "more/PO-11.pdf"]:
        assert read(tools, "inspect_file", root + "/" + name)["error"] == "permission_denied"
    assert read(tools, "read_text", "/app/files/private.txt")["error"] == "permission_denied"


def test_glob_paging_and_unquoted_grants(box):
    for name in ("a.txt", "b.txt", "c.txt", "d.json", ".hidden.txt", "tokens.txt"):
        (box.files / name).write_text(name)
    tools = box.tools("Read /app/files/*.txt")
    path = "/app/files"
    first = read(tools, "glob", path, pattern="*.txt", limit=2)
    assert first["next_offset"] == 2 and first["truncated"]
    last = read(tools, "glob", path, pattern="*.txt", offset=2)
    assert first["data"] + last["data"] == [f"{path}/{n}.txt" for n in "abc"]
    assert not last["truncated"]
    assert read(tools, "read_text", path + "/a.txt")["ok"]
    for bad in ["/app/*", "../*", "*/../*", "[", "x\\y"]:
        assert read(tools, "glob", path, pattern=bad)["error"] == "invalid_arguments"


def test_batch_individual_errors_and_single_transport(box):
    (box.files / "doc.txt").write_text("first\nsecond")
    tools = box.tools()
    path = "/app/files/doc.txt"
    result = batch(tools,
                   {"tool": "read_text", "path": path, "line_count": 1},
                   {"tool": "read_text", "path": "/app/.session"},
                   {"tool": "read_text", "path": "/app/files/gone.txt"},
                   {"tool": "read_batch", "items": []},
                   {"tool": "read_text", "path": path, "cmd": "oops"},
                   {"tool": "search_text", "path": path, "query": "second"})
    assert len(box.commands) == 2
    first, blocked, missing, nested, invalid, last = result["data"]
    assert first["data"][0]["text"] == "first" and result["truncated"]
    assert blocked["error"] == "permission_denied" and missing["error"] == "not_found"
    assert nested["error"] == invalid["error"] == "invalid_arguments"
    assert last["data"][0]["line"] == 2
    cursor = first["next_cursor"]
    assert read(tools, "read_text", path, line_count=1, cursor=cursor)["data"][0]["text"] == "second"
    assert read(tools, "read_text", path, cursor=cursor)["error"] == "invalid_cursor"
    assert batch(tools, *([{"tool": "read_text", "path": path}] * 7))["error"] == "invalid_arguments"


def test_batch_output_bound_and_images(box):
    (box.files / "doc.txt").write_text("đ" * 7000)
    Image.new("RGB", (30, 20), "blue").save(box.files / "tiny.png")
    tools = box.tools()
    text = {"tool": "read_text", "path": "/app/files/doc.txt"}
    photo = {"tool": "view_image", "path": "/app/files/tiny.png"}
    result = batch(tools, *([text] * 6))
    assert all(row["truncated"] and row["data"] for row in result["data"])
    result = batch(tools, photo, text, photo, photo)
    assert unpack_image(result["data"][0]).size == (30, 20)
    assert result["data"][3]["error"] == "image_limit"


def test_metadata_and_all_schemas(box):
    workbook(box.files / "book.xlsx")
    (box.files / "data.csv").write_text('\ufeffid;"text,more";money\n1;a;2')
    Image.new("RGB", (21, 42)).save(box.files / "a.png")
    tools = box.tools()
    for spec in tools.declarations():
        Draft202012Validator.check_schema(spec["function"]["parameters"])
    result = read(tools, "inspect_file", "/app/files/book.xlsx")["data"]
    assert result["sheets"] == [{"name": "Sổ", "cells": 2, "rows": 1, "columns": 2}]
    result = read(tools, "inspect_file", "/app/files/data.csv")["data"]
    assert result["encoding"] == "UTF-8 BOM" and result["delimiter"] == ";"
    assert result["header"] == ["id", "text,more", "money"]
    result = read(tools, "inspect_file", "/app/files/a.png")["data"]
    assert (result["width"], result["height"]) == (21, 42)


@pytest.mark.skipif(not all(shutil.which(n, path="/usr/bin") for n in ("pdfinfo", "pdftotext")),
                    reason="requires Poppler")
def test_inspect_scan(box):
    Image.new("RGB", (25, 40)).save(box.files / "a.pdf")
    info = read(box.tools(), "inspect_file", "/app/files/a.pdf")["data"]
    assert info["pages"] == 1 and info["page_info"] == [{"page": 1, "has_text": False}]


def test_archive_metadata_only(box):
    names = ["dir/safe.csv", ".env", "../outside", "/absolute", "dir/private.key"]
    with zipfile.ZipFile(box.files / "test.zip", "w") as z:
        for name in names:
            z.writestr(name, "one")
    with tarfile.open(box.files / "test.tar.gz", "w:gz") as archive:
        for name in names:
            entry = tarfile.TarInfo(name)
            entry.size = 3
            archive.addfile(entry, BytesIO(b"one"))
    tools = box.tools()
    for name in ("test.zip", "test.tar.gz"):
        data = read(tools, "inspect_file", "/app/files/" + name)["data"]
        assert data["members"] == [{"name": "dir/safe.csv", "size": 3}]
        assert data["uncompressed_bytes"] == 15
    assert sorted(p.name for p in box.files.iterdir()) == ["test.tar.gz", "test.zip"]


def test_csv_normalize_filter_join_group(box):
    (box.files / "sales.csv").write_text(
        "\ufeffcode;date;money;no\npc 01;5/3/2026;1.000 đ;1\nPC-01;05-03-2026;1.000;1\n"
        "PC02;2026-03-06;100;2\nPC02;2026-02-05;99;3\n")
    (box.files / "groups.json").write_text(json.dumps([
        {"code": "PC01", "team": "A"}, {"code": "pc-02", "team": "A"}]))
    result = query(box.tools(), "sales.csv", operation="aggregate",
                   normalize={"code": "code", "date": "date", "money": "vnd"},
                   join={"source": "/app/files/groups.json", "left": "code", "right": "code"},
                   filters=[{"column": "date", "op": "gte", "value": "2026-03-01"}],
                   distinct=["no"], group_by=["right.team"], metrics=[
                       {"function": fn, "column": "money"} for fn in ("sum", "min", "max", "count")])
    assert result["data"] == [{"right.team": "A", "sum_money": 1100, "count_money": 2,
                               "max_money": 1000, "min_money": 100}]


def test_json_paging_filter_and_secret_columns(box):
    (box.files / "items.json").write_text(json.dumps([
        {"id": "001", "n": 2, "token": "secret-marker"}, {"id": "002", "n": 10, "token": "secret-marker"}]))
    tools = box.tools()
    params = {"sort": [{"column": "n", "desc": True}], "limit": 1}
    first = query(tools, "items.json", **params)
    assert first["total"] == 2 and first["data"][0]["id"] == "002"
    assert "secret-marker" not in str(first)
    last = query(tools, "items.json", cursor=first["next_cursor"], **params)
    assert last["data"][0]["id"] == "001" and not last["truncated"]
    assert query(tools, "items.json", cursor=first["next_cursor"])["error"] == "invalid_cursor"
    assert query(tools, "items.json", select=["absent"])["error"] == "unknown_column"


def test_xml_rows_and_decimal_sum(box):
    (box.files / "items.xml").write_text(
        "<doc><items><item><p>0.1</p></item><item><p>0.2</p></item></items></doc>")
    (box.files / "bad.xml").write_text("<!DOCTYPE doc><doc/>")
    tools = box.tools()
    result = query(tools, "items.xml", row="item", metrics=[{"function": "sum", "column": "p", "as": "price"}])
    assert result["data"] == [{"price": 0.3}]
    assert query(tools, "bad.xml")["error"] == "unsupported_format"


def test_join_permission_and_malformed_input(box):
    (box.files / "values.csv").write_text("id,amount\n1,bad\n")
    (box.files / "private.csv").write_text("id,amount\n1,15\n")
    tools = box.tools("Đọc /app/files/values.csv")
    join = {"source": "/app/files/private.csv", "left": "id", "right": "id"}
    assert query(tools, "values.csv", join=join)["error"] == "permission_denied"
    assert query(tools, "values.csv", sql="SELECT *")["error"] == "invalid_arguments"
    assert len(box.commands) == 1
    assert query(tools, "values.csv", metrics=[{"function": "sum", "column": "amount"}])["error"] == "invalid_number"


@pytest.mark.parametrize("cache", [True, False])
def test_excel_query_uses_saved_values(box, cache):
    path = box.files / "book.xlsx"
    workbook(path)
    with zipfile.ZipFile(path) as z:
        parts = {key: z.read(key) for key in z.namelist()}
    value = "<v>3</v>" if cache else ""
    parts["xl/worksheets/sheet1.xml"] = (
        '<worksheet><sheetData><row><c r="A2" t="inlineStr"><is><t>value</t></is></c></row>'
        f'<row><c r="A3"><f>1+2</f>{value}</c></row></sheetData></worksheet>')
    with zipfile.ZipFile(path, "w") as z:
        for key, content in parts.items():
            z.writestr(key, content)
    result = query(box.tools(), "book.xlsx", sheet="Sổ", header=2, metrics=[{"function": "sum", "column": "value"}])
    if cache:
        assert result["data"] == [{"sum_value": 3}]
    else:
        assert result["error"] == "missing_cached_value"
