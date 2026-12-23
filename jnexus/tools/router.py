import re

from ..workspace.policy import Decision
from ..workspace.reader import WorkspaceReader
from .schemas.workspace import WORKSPACE


def _permission(reader: WorkspaceReader, action: str, path: str) -> str | None:
    decision = reader.policy.decide(action, path)
    if decision == Decision.ASK:
        return "approval_unavailable"
    if decision == Decision.DENY:
        return "permission_denied"
    return None


def _validate(reader, action, validator, args):
    if not validator.is_valid(args):
        return "invalid_arguments"
    if action != "read":
        args["path"] = args["path"].removesuffix("/")
    if "join" in args:
        error = _permission(reader, "read", args["join"]["source"])
        if error:
            return error
    return _permission(reader, action, args.get("source") or args["path"])


async def read(reader, name, action, validator, /, **args):
    if name == "query_data" and "path" in args and "source" not in args:
        args["source"] = args.pop("path")
    error = _validate(reader, action, validator, args)
    if error:
        return {"ok": False, "error": error}
    return await reader.read(name, args)


async def read_batch(reader, validators, /, **args):
    items = args.get("items")
    if len(args) != 1 or not isinstance(items, list) or not 1 <= len(items) <= 6:
        return {"ok": False, "error": "invalid_arguments"}
    # Reject each invalid entry locally without forwarding its path or losing other reads.
    pending = []
    indexes = []
    results = [None] * len(items)
    for index, item in enumerate(items):
        params = item.copy() if isinstance(item, dict) else {}
        name = params.pop("tool", None)
        error = "invalid_arguments"
        if isinstance(name, str) and name in validators and "cursor" not in params:
            error = _validate(reader, WORKSPACE[name][0], validators[name], params)
        if error:
            results[index] = {"ok": False, "error": error}
        else:
            pending.append({"tool": name, **params})
            indexes.append(index)
    if pending:
        page = await reader.read("read_batch", {"items": pending})
        if not page["ok"]:
            return page
        for index, result in zip(indexes, page["data"], strict=True):
            results[index] = result
    return {"ok": True, "data": results, "truncated": any(r.get("truncated") for r in results)}


async def run_tool(reader, name, validator, /, **args):
    if not validator.is_valid(args):
        return {"ok": False, "error": "invalid_arguments"}
    target = args.get("output_path")
    if name == "apply_patch":
        lines = args["patch"].replace("\r\n", "\n").removesuffix("\n").split("\n")
        if len(lines) < 3 or lines[0] != "*** Begin Patch" or lines[-1] != "*** End Patch":
            return {"ok": False, "error": "invalid_patch"}
        match = re.fullmatch(r"\*\*\* (Add|Update|Delete) File: (.+)", lines[1])
        if not match or any(line.startswith("***") for line in lines[2:-1]):
            return {"ok": False, "error": "invalid_patch"}
        operation, target = match.groups()
        if operation == "Delete" and not target.startswith("/work/"):
            return {"ok": False, "error": "permission_denied"}
    checks = [("read", path) for path in args.get("inputs", [])]
    cwd = args.get("working_directory", "/app")
    if name != "apply_patch" and cwd != "/work":
        checks.append(("list", cwd))
    if target:
        checks.append(("write", target))
    for action, path in checks:
        error = _permission(reader, action, path)
        if error:
            return {"ok": False, "error": error}
    return await reader.read(name, args)


def _hybrid_check(reader, name, args):
    policy = reader.policy
    if name == "computer":
        if not policy.desktop:
            return "permission_denied"
        fields = {
            "click": {"x", "y"}, "double_click": {"x", "y"}, "drag": {"x", "y", "x2", "y2"},
            "type": {"text"}, "key": {"key"}, "scroll": {"x", "y", "dy"}, "screenshot": set(),
        }
        if args.keys() - {"action", "wait_ms"} != fields[args["action"]]:
            return "invalid_arguments"
        return None
    if name == "web":
        if ("url" in args) == ("urls" in args):
            return "invalid_arguments"
        urls = args.get("urls") or [args["url"]]
        if "cursor" in args and ("urls" in args or args.get("method") == "POST"):
            return "invalid_arguments"
        if args.get("method") == "POST":
            if not policy.web_write or not args.get("confirm"):
                return "permission_denied"
            if ("json" in args) == ("form" in args) or "url" not in args or "verify_url" not in args:
                return "invalid_arguments"
            urls = [*urls, args["verify_url"]]
        elif {"form", "json", "confirm", "verify_url"} & args.keys():
            return "invalid_arguments"
        if policy.desktop or not all(policy.allows_url(url) for url in urls):
            return "permission_denied"
        return None
    if name == "verify_output":
        return _permission(reader, "verify", args["path"])
    if name == "file_ops":
        operation = args["operation"]
        if operation == "read_member":
            if "source" not in args or "output_path" in args or "sha256" in args:
                return "invalid_arguments"
            return _permission(reader, "read", args["source"])
        if "cursor" in args or (operation != "mkdir") != ("source" in args) or (operation == "extract") != ("member" in args):
            return "invalid_arguments"
        if (operation != "sha256") != ("output_path" in args):
            return "invalid_arguments"
        if operation == "mkdir" and args["output_path"] in policy.output_dirs:
            return None
    if "source" in args:
        error = _permission(reader, "read", args["source"])
        if error:
            return error
    if "output_path" in args:
        return _permission(reader, "publish", args["output_path"])
    return None


async def hybrid_tool(reader, name, validator, /, **args):
    if not validator.is_valid(args):
        return {"ok": False, "error": "invalid_arguments"}
    error = _hybrid_check(reader, name, args)
    if error:
        return {"ok": False, "error": error}
    return await reader.read(name, args)
