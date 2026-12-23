import asyncio
import gzip
import json
import tarfile
import zipfile
from hashlib import sha256
from io import BytesIO

import pytest
from jsonschema import Draft202012Validator
from openpyxl import Workbook, load_workbook

from jnexus.workspace.policy import ReadPolicy
from tests.test_workspace import box, build_reader

ROOT = "/app/output/exports/"
SHEET = "/app/output/report.xlsx"
WEB = "http://shop.local:8080"
TASK = "Đọc thư mục /app/files/. Sao chép vào /app/output/exports/. Ghi kết quả vào /app/output/report.xlsx."


def call(tools, name, **args):
    return asyncio.run(tools[name].handler(**args))


def names(tools):
    for decl in tools.declarations():
        Draft202012Validator.check_schema(decl["function"]["parameters"])
    return {d["function"]["name"] for d in tools.declarations()}


@pytest.mark.parametrize("instruction", ["Desktop http://gui.local:8000 với /app/.gui_token.", "Màn hình DISPLAY=:99."])
def test_desktop_without_read_scope(box, instruction):
    tools = box.tools(instruction + " Ghi báo cáo /app/output/report.json.")
    assert names(tools) == {"computer", "verify_output"}
    n = len(box.commands)
    for args in ({"action": "click"}, {"action": "drag", "x": 1, "y": 2},
                 {"action": "screenshot", "command": "pwd"}, {"action": "type", "text": "a", "x": 4}):
        assert call(tools, "computer", **args)["error"] == "invalid_arguments"
    assert len(box.commands) == n
    assert call(tools, "computer", action="screenshot")["error"] == "permission_denied"


def test_web_permission(box):
    tools = box.tools(f"Chỉ tra cứu giao dịch tại {WEB}/admin với /app/.session.")
    assert names(tools) == {"web"}
    n = len(box.commands)
    for args in ({"urls": [WEB, "http://mail.local:8080"]}, {"url": WEB + "@outside.invalid"},
                 {"url": "http://localhost/"}, {"url": WEB, "method": "POST", "confirm": True,
                  "verify_url": WEB, "form": {}}, {"url": WEB, "headers": {"Cookie": "example"}}):
        assert not call(tools, "web", **args)["ok"]
    assert len(box.commands) == n
    assert not ReadPolicy.from_instruction(f"GUI-only. {WEB}/ with /app/.session").origin
    assert not ReadPolicy.from_instruction(f"{WEB}/ and http://erp.local:8080/ with /app/.session").origin
    assert not ReadPolicy.from_instruction(f"POST {WEB}/").origin
    policy = ReadPolicy.from_instruction(f"Hãy cập nhật giá trên {WEB}/admin. Phiên ở /app/.session.")
    assert policy.origin == WEB and policy.web_write


def test_copy_nested_hash_and_links(box):
    src = box.files / "a.txt"
    src.write_bytes(b"sample")
    (box.files / "link.txt").symlink_to(src)
    tools = box.tools(TASK + " Không ghi vào /app/output/exports/denied.txt.")
    assert {"verify_output", "write_sheet", "file_ops"} <= names(tools)
    source = "/app/files/a.txt"
    checksum = sha256(src.read_bytes()).hexdigest()
    assert call(tools, "file_ops", operation="sha256", source=source)["data"]["sha256"] == checksum
    assert call(tools, "file_ops", operation="mkdir", output_path=ROOT + "nested")["ok"]
    out = box.root / "app/output/exports"
    (out / "escape").symlink_to(box.files)
    (out / "leaf").symlink_to(src)
    for bad in ("escape/b.txt", "leaf", "../other", ".session", "credentials.json", "denied.txt"):
        assert call(tools, "file_ops", operation="copy", source=source, output_path=ROOT + bad)["error"] == "permission_denied"
    assert not (box.files / "b.txt").exists()
    target = ROOT + "nested/b.txt"
    assert not call(tools, "file_ops", operation="copy", source="/app/files/link.txt", output_path=target)["ok"]
    assert call(tools, "file_ops", operation="copy", source=source, output_path=target, sha256=checksum)["ok"]
    assert call(tools, "verify_output", path=target, sha256=checksum)["ok"]
    assert not call(tools, "file_ops", operation="copy", source=source, output_path=target, sha256="a"*64)["ok"]
    assert (out / "nested/b.txt").read_bytes() == src.read_bytes() == b"sample"
    assert not call(tools, "verify_output", path="/app/files/a.txt")["ok"]


@pytest.mark.parametrize("suffix", ["zip", "tar.gz", "gz"])
def test_archive(box, suffix):
    f = box.files / ("a." + suffix)
    member = "a" if suffix == "gz" else "sub/a.txt"
    if suffix == "zip":
        with zipfile.ZipFile(f, "w") as z:
            z.writestr(member, b"ok")
            z.writestr("../unsafe", b"bad")
    elif suffix == "gz":
        f.write_bytes(gzip.compress(b"ok"))
    else:
        with tarfile.open(f, "w:gz") as z:
            info = tarfile.TarInfo(member)
            info.size = 2
            z.addfile(info, BytesIO(b"ok"))
            link = tarfile.TarInfo("link")
            link.type = tarfile.SYMTYPE
            link.linkname = "../unsafe"
            z.addfile(link)
    tools = box.tools(TASK)
    args = dict(operation="extract", source="/app/files/" + f.name, output_path=ROOT + "x.txt")
    for bad in ("../unsafe", "/tmp/a", "link", ".env", "dir/../x"):
        assert not call(tools, "file_ops", **args, member=bad)["ok"]
    assert call(tools, "file_ops", **args, member=member)["ok"]
    assert (box.root / "app/output/exports/x.txt").read_bytes() == b"ok"


def test_excel_round_trip(box):
    src = box.files / "a.xlsx"
    wb = Workbook()
    wb.active.title = "Giá"
    wb.active["B1"] = "keep"
    wb.active["B1"].number_format = "@"
    wb.active.merge_cells("B1:C1")
    wb.create_sheet("Other")["A1"] = "=1+1"
    wb.save(src)
    original = src.read_bytes()
    tools = box.tools(TASK)
    updates = [{"cell": "A1", "value": "001"}, {"cell": "A2", "value": 100},
               {"cell": "A3", "value": "=1+2"}, {"cell": "A4", "value": True}]
    args = dict(output_path=SHEET, source="/app/files/a.xlsx", sheet="Giá")
    result = call(tools, "write_sheet", **args, updates=updates)
    assert result["ok"], result
    target = box.root / "app/output/report.xlsx"
    saved = target.read_bytes()
    wb = load_workbook(target)
    assert wb.sheetnames == ["Giá", "Other"]
    assert wb["Other"]["A1"].value == "=1+1"
    assert wb.active["B1"].number_format == "@" and wb.active["B1"].value == "keep"
    assert "B1:C1" in wb.active.merged_cells
    assert wb.active["A3"].data_type == "s"
    assert [wb.active[f"A{i}"].value for i in range(1, 5)] == ["001", 100, "=1+2", True]
    assert call(tools, "verify_output", path=SHEET, sheet="Giá", updates=updates, sheets=wb.sheetnames)["ok"]
    assert not call(tools, "verify_output", path=SHEET, sheet="Giá", updates=[{"cell": "A2", "value": "100"}])["ok"]
    for invalid in (updates * 2, [{"cell": "C1", "value": 4}], [{"cell": "XFE1", "value": 1}], [{"cell": "A1", "value": [1]}]):
        assert not call(tools, "write_sheet", **args, updates=invalid)["ok"]
    assert src.read_bytes() == original and target.read_bytes() == saved


def test_verify_formats(box):
    tools = box.tools(TASK)
    out = box.root / "app/output/exports"
    out.mkdir(parents=True)
    (out / "a.json").write_text(json.dumps({"result": 0}))
    (out / "a.csv").write_text("id;name\n1;Mai\n")
    assert call(tools, "verify_output", path=ROOT+"a.json", keys=["result"])["ok"]
    assert not call(tools, "verify_output", path=ROOT+"a.json", keys=["wrong"])["ok"]
    assert call(tools, "verify_output", path=ROOT+"a.csv", delimiter=";", columns=["id", "name"], rows=1)["ok"]
    assert not call(tools, "verify_output", path=ROOT+"a.csv", rows=2)["ok"]
    (out / "a.json").write_text("{")
    assert not call(tools, "verify_output", path=ROOT+"a.json")["ok"]

def test_tree_and_archive_policy():
    policy = ReadPolicy.from_instruction(
        "Đọc /app/backup/muc_luc.csv và kiểm tra các gói .tar.gz. "
        "Khôi phục tệp vào `/app/output/restore/<folder>/...`. Không ghi vào /app/output/restore/private/."
    )
    assert policy.output_dirs == ("/app/output/restore",)
    assert policy.decide("read", "/app/backup/one.tar.gz") == "allow"
    assert policy.decide("read", "/app/backup/other.csv") == "deny"
    assert policy.decide("publish", "/app/output/restore/x/y.txt") == "allow"
    assert policy.decide("publish", "/app/output/restore/private/a.txt") == "deny"
    assert policy.decide("publish", "/app/output/restore/.secret") == "deny"


def test_no_implicit_post_permission():
    policy = ReadPolicy.from_instruction(f"Xem đơn trên {WEB}/ bằng /app/.session. Không cập nhật dữ liệu.")
    assert policy.origin == WEB and not policy.web_write


def test_log_rotation_read_only(box):
    source = box.files / "events.log.1"
    source.write_text("Cookie: marker\n" + "đ" * 6000)
    (box.files / "events.log.1.gz").write_bytes(gzip.compress(source.read_bytes()))
    tools = box.tools(TASK)
    for args in ({"source": "/app/files/events.log.1"},
                 {"source": "/app/files/events.log.1.gz", "member": "events.log.1"}):
        parts = []
        while True:
            result = call(tools, "file_ops", operation="read_member", **args)
            assert result["ok"]
            parts.append(result["data"])
            if not result.get("next_cursor"):
                break
            args["cursor"] = result["next_cursor"]
        assert len(parts) > 1 and "".join(parts) == "[REDACTED]\n" + "đ" * 6000
    assert not (box.root / "app/output").exists()
