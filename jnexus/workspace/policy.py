import re
from dataclasses import dataclass
from enum import StrEnum


ROOTS = {"files", "logs", "config", "chia_se", "backup", "ho_so", "du_lieu_cu"}
BLOCKED = (
    r"(?i)(?:^|/)(?:[.]|(?:api[-_]?keys?|credentials?|secrets?|tokens?)(?:[./]|$)|"
    r"id_(?:rsa|ed25519)|[^/]*[.](?:pem|key|p12|pfx)(?:/|$))"
)
PATH = re.compile(r"\x60(/app/[^\x60\n]+)\x60|(?<![\w/])(/app/[\w./-]+)(?=$|[\s,;:!?)\]])")
FORBIDDEN = re.compile(
    r"(?:không (?:được )?(?:phép )?|cấm )(?:đọc|truy cập|mở|xem)"
    r"|(?:do not|never|don't) (?:read|access|open)"
)
OUTPUT = re.compile(
    r"không (?:được )?(?:sửa|xóa|ghi|thay đổi)|do not (?:change|modify)|"
    r"(?:ghi|lưu|xuất) .{0,60}(?:vào|tại|ra)|(?:write|save|export) .{0,60}(?:to|as)"
)
GUI_ONLY = re.compile(
    r"chỉ (?:được )?(?:đọc|xem|truy cập|thao tác|sử dụng) (?:qua |trên )?(?:gui|giao diện|màn hình)"
    r"|gui[- ]only|only (?:use |via |through )(?:the )?gui", re.I
)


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


@dataclass(frozen=True)
class ReadPolicy:
    files: tuple[str, ...] = ()
    directories: tuple[str, ...] = ()
    uncertain: tuple[str, ...] = ()
    excluded: tuple[str, ...] = ()

    @classmethod
    def from_instruction(cls, instruction: str) -> "ReadPolicy":
        files, dirs, unclear, excluded = set(), set(), set(), set()
        if GUI_ONLY.search(instruction):
            return cls()
        for match in PATH.finditer(instruction):
            literal, plain = match.groups()
            raw = literal or plain.removesuffix(".")
            path = raw.removesuffix("/")
            if not valid_path(path):
                continue
            prefix = re.split(r"[.!?](?=\s)|[;\n]", instruction[:match.start()])[-1].casefold()
            if FORBIDDEN.search(prefix):
                excluded.add(path)
            elif OUTPUT.search(prefix):
                continue
            elif raw.endswith("/") or re.search(r"(thư mục|directory|folder)\s*$", prefix):
                dirs.add(path)
            elif "." in path.split("/")[-1]:
                files.add(path)
            else:
                unclear.add(path)
        return cls(*(tuple(sorted(paths)) for paths in (files, dirs, unclear, excluded)))

    def decide(self, action: str, path: str) -> Decision:
        if action not in ("list", "read", "search"):
            return Decision.DENY
        if path == "/app" and action == "list" and (self.files or self.directories):
            return Decision.ALLOW
        if not valid_path(path) or any(path == p or path.startswith(p + "/") for p in self.excluded):
            return Decision.DENY
        if any(path == d or path.startswith(d + "/") for d in self.directories):
            return Decision.ALLOW
        if action != "list" and path in self.files:
            return Decision.ALLOW
        if action == "list" and any(p.startswith(path + "/") for p in self.files + self.directories):
            return Decision.ALLOW
        if path in self.uncertain:
            return Decision.ASK
        return Decision.DENY
