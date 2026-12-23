import re
from dataclasses import dataclass
from enum import StrEnum
from fnmatch import fnmatchcase
from urllib.parse import urlsplit


ROOTS = {"files", "logs", "config", "chia_se", "backup", "ho_so", "du_lieu_cu"}
BLOCKED = (
    r"(?i)(?:^|/)(?:[.]|(?:api[-_]?keys?|credentials?|secrets?|tokens?)(?:[./]|$)|"
    r"id_(?:rsa|ed25519)|[^/]*[.](?:pem|key|p12|pfx)(?:/|$))"
)
PATH = re.compile(r"\x60(/app/[^\x60\n]+)\x60|(?<![\w/])(/app/[\w.*?/-]+)(?=$|[\s,;:!?)\]])")
FORBIDDEN = re.compile(
    r"(?:không (?:được )?(?:phép )?|cấm )(?:đọc|truy cập|mở|xem)"
    r"|(?:do not|never|don't) (?:read|access|open)"
)
OUTPUT = re.compile(
    r"(?:không (?:được )?(?:phép )?|cấm )(?:chỉnh sửa|sửa|xóa|ghi|thay đổi|thêm|cập nhật)|"
    r"(?:do not|never|don't) (?:change|modify|edit|write|delete|alter)|"
    r"(?:ghi|lưu|xuất) .{0,60}(?:vào|tại|ra)|(?:write|save|export) .{0,60}(?:to|as)"
)
WRITE_TARGET = re.compile(
    r"\b(?:(?:ghi|lưu|xuất|hợp nhất)(?: [^/\n]{0,80}?\b(?:vào|tại|ra))?(?: (?:tệp|file|báo cáo))?"
    r"|(?:write|save|export)(?: [^/\n]{0,80}?\b(?:to|as))?)\s*$"
)
NEGATIVE = re.compile(r"\b(không|cấm|đừng|never|not|don't|without|avoid)\b")
DESTINATION = re.compile(r"/(?:work|app/output)/[\w-][\w. -]{0,127}")
GUI_ONLY = re.compile(
    r"chỉ (?:được )?(?:đọc|xem|truy cập|thao tác|sử dụng) (?:qua |trên )?(?:gui|giao diện|màn hình)"
    r"|gui[- ]only|only (?:use |via |through )(?:the )?gui", re.I
)


SERVICE = re.compile(r"(?<![\w/])http://(?:shop|mail|erp)\.local:8080(?=[/\s`,.)]|$)")
MUTATION = re.compile(
    r"\b(?:cập nhật|điều chỉnh|tạo phiếu|tạo đơn|lập phiếu|lập đơn|nhập kho|phê duyệt|duyệt|"
    r"từ chối|trả lời|gửi thư|hủy đơn|xử lý|áp dụng mã|submit|create|update)\b", re.I
)
READ_ONLY = re.compile(
    r"chỉ (?:được )?(?:xem|tra cứu|đọc)|read.only|không tạo, sửa|"
    r"không (?:được )?(?:ghi|thay đổi|chỉnh sửa) (?:dữ liệu|gì) (?:trên|trong) (?:trang|phần mềm|hệ thống)|"
    r"(?:do not|never|don't) (?:edit|change|modify|post|update|create|submit)|"
    r"(?:không|cấm|đừng) (?:được )?(?:cập nhật|gửi yêu cầu POST|thực hiện giao dịch)", re.I
)
TREE = re.compile(r"/app/output/([\w-]+)/(?:<[^<>]+>(?:/\.\.\.)?)?")
TREE_WRITE = re.compile(
    r"\b(?:sao chép|khôi phục|xuất|lưu|copy|restore|export|ghi|save)\b.*\b(?:vào|sang|to|under)\s*$", re.I
)
TREE_DENY = re.compile(
    r"(?:không|cấm|đừng|never|not|don't) (?:được )?"
    r"(?:sao chép|khôi phục|xuất|lưu|copy|restore|export|ghi|save|write) (?:vào|sang|to|under)\s*$", re.I
)


def interfaces(instruction: str) -> tuple[str, bool, str]:
    gui = re.search(r"http://gui\.local:8000(?=[/\s`,.)]|$)", instruction) and "/app/.gui_token" in instruction
    x11 = re.search(r"\bDISPLAY=:99\b", instruction)
    if gui or x11 or GUI_ONLY.search(instruction):
        return "", False, "gui" if gui else "x11" if x11 else ""
    origins = set(SERVICE.findall(instruction))
    if len(origins) != 1 or "/app/.session" not in instruction:
        return "", False, ""
    return origins.pop(), bool(MUTATION.search(instruction) and not READ_ONLY.search(instruction)), ""


class Decision(StrEnum):
    ALLOW = "allow"
    DENY = "deny"
    ASK = "ask"


def valid_path(path: str) -> bool:
    parts = path.split("/")
    return (
        len(parts) >= 3 and parts[:2] == ["", "app"] and parts[2] in ROOTS
        and all(parts[2:]) and not re.search(BLOCKED, path)
        and not re.search(r"[\x00-\x1f\\]", path)
    )


def matches(pattern: str, path: str) -> bool:
    parent, _, name = pattern.rpartition("/")
    folder, _, leaf = path.rpartition("/")
    return parent == folder and ("*" in name or "?" in name) and fnmatchcase(leaf, name)


@dataclass(frozen=True)
class TaskPolicy:
    files: tuple[str, ...] = ()
    directories: tuple[str, ...] = ()
    uncertain: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()
    patterns: tuple[str, ...] = ()
    outputs: tuple[str, ...] = ()
    output_dirs: tuple[str, ...] = ()
    denied_outputs: tuple[str, ...] = ()
    origin: str = ""
    web_write: bool = False
    desktop: str = ""

    @property
    def has_files(self) -> bool:
        return bool(self.files or self.directories or self.patterns)

    def allows_url(self, url: str) -> bool:
        if not self.origin or any(ord(c) < 32 or c == "\\" for c in url):
            return False
        try:
            parsed = urlsplit(url)
        except ValueError:
            return False
        return (f"{parsed.scheme}://{parsed.netloc}" == self.origin and not parsed.fragment
                and (url == self.origin or url.startswith(self.origin + "/")))

    @classmethod
    def from_instruction(cls, instruction: str) -> "TaskPolicy":
        files, dirs, unclear, excluded, patterns = set(), set(), set(), set(), set()
        outputs, denied_outputs = set(), set()
        origin, web_write, desktop = interfaces(instruction)
        trees = set()
        gui_only = GUI_ONLY.search(instruction)
        if gui_only and not desktop:
            return cls()
        for match in PATH.finditer(instruction):
            literal, plain = match.groups()
            raw = literal or plain.removesuffix(".").removesuffix("?")
            path = raw.removesuffix("/")
            prefix = re.split(r"[.!?](?=\s)|[;\n]", instruction[:match.start()])[-1].casefold()
            if path == "/app/output" or path.startswith("/app/output/"):
                tree = TREE.fullmatch(raw)
                if tree and TREE_WRITE.search(prefix) and not NEGATIVE.search(re.sub(r"\([^()]*\)", "", prefix)):
                    trees.add("/app/output/" + tree[1])
                elif TREE_DENY.search(prefix) or (not tree and NEGATIVE.search(prefix)):
                    denied_outputs.add(path)
                elif (raw == path and WRITE_TARGET.search(prefix)
                      and DESTINATION.fullmatch(path) and not re.search(BLOCKED, path)):
                    outputs.add(path)
                continue
            if gui_only or not valid_path(path):
                continue
            parent, _, leaf = path.rpartition("/")
            wildcard = "*" in path or "?" in path
            if wildcard and (raw.endswith("/") or re.search(r"[*?]", parent) or "**" in leaf
                             or "[" in leaf or "]" in leaf):
                if FORBIDDEN.search(prefix):
                    return cls()
                continue
            if FORBIDDEN.search(prefix):
                excluded.add(path)
            elif OUTPUT.search(prefix):
                continue
            elif wildcard:
                patterns.add(path)
            elif raw.endswith("/") or re.search(r"(thư mục|directory|folder)\s*$", prefix):
                dirs.add(path)
            elif "." in path.split("/")[-1]:
                files.add(path)
            else:
                unclear.add(path)
        outputs = {p for p in outputs if not any(
            p == denied or p.startswith(denied + "/") or matches(denied, p) for denied in denied_outputs
        )}
        trees = {d for d in trees if not any(d == x or d.startswith(x + "/") for x in denied_outputs)}
        if (any(f.startswith("/app/backup/") for f in files) and trees
                and re.search(r"(?:kiểm tra|đọc|inspect|read) [^/.\n]{0,48}`?\.tar\.gz", instruction, re.I)):
            patterns.add("/app/backup/*.tar.gz")
        grants = (files, dirs, unclear, excluded, patterns, outputs, trees, denied_outputs)
        return cls(*(tuple(sorted(paths)) for paths in grants), origin, web_write, desktop)

    def decide(self, action: str, path: str) -> Decision:
        grants = self.files + self.directories + self.patterns
        if action in ("publish", "verify"):
            if (len(path) > 1024 or re.search(BLOCKED, path) or re.search(r"[\x00-\x1f\\]", path)
                    or any(path == d or path.startswith(d + "/") or matches(d, path) for d in self.denied_outputs)):
                return Decision.DENY
            if path in self.outputs or any(path.startswith(d + "/") and all(path.split("/")[4:])
                                           for d in self.output_dirs):
                return Decision.ALLOW
            return Decision.DENY
        if action == "write":
            if not (grants or self.desktop or self.origin) or not DESTINATION.fullmatch(path) or re.search(BLOCKED, path):
                return Decision.DENY
            if path.startswith("/work/") or path in self.outputs:
                return Decision.ALLOW
            return Decision.DENY
        if action not in ("list", "read", "search"):
            return Decision.DENY
        if path == "/app" and action == "list" and grants:
            return Decision.ALLOW
        if not valid_path(path) or any(path == p or path.startswith(p + "/") or matches(p, path)
                                       for p in self.excluded):
            return Decision.DENY
        if any(path == d or path.startswith(d + "/") for d in self.directories):
            return Decision.ALLOW
        if action != "list" and (path in self.files or any(matches(p, path) for p in self.patterns)):
            return Decision.ALLOW
        if action == "list" and any(p.startswith(path + "/") for p in grants):
            return Decision.ALLOW
        if path in self.uncertain:
            return Decision.ASK
        return Decision.DENY


# Existing reader clients import this name.
ReadPolicy = TaskPolicy
