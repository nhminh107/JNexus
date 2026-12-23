import asyncio
import base64
import json
import shlex
from types import SimpleNamespace

import pytest
from jsonschema import Draft202012Validator

from jnexus.tools import workspace_tools
from jnexus.workspace.policy import Decision, ReadPolicy

TASK = "Đọc /app/files/a.csv. Ghi kết quả vào `/app/output/answer.json`."
OUTPUT = "/app/output/answer.json"


@pytest.mark.parametrize("phrase", [
    "Ghi báo cáo", "Ghi kết quả vào tệp", "Ghi", "Lưu vào", "Save the result as", "Write to", "Hợp nhất các dòng hợp lệ vào",
])
def test_write_grant(phrase):
    policy = ReadPolicy.from_instruction(f"Đọc /app/files/a.csv. {phrase} `{OUTPUT}`.")
    assert policy.outputs == (OUTPUT,)
    assert policy.decide("write", OUTPUT) == Decision.ALLOW
    assert policy.decide("write", "/work/kiểm tra.py") == Decision.ALLOW
    assert policy.decide("read", OUTPUT) == Decision.DENY
    assert policy.decide("write", "/app/files/a.csv") == Decision.DENY


@pytest.mark.parametrize("phrase", [
    "Không ghi vào", "Cấm ghi vào", "Do not write to", "Never save as", "Đọc", "Tham khảo",
])
def test_no_implicit_grant(phrase):
    policy = ReadPolicy.from_instruction(f"Đọc /app/files/a.csv. {phrase} {OUTPUT}.")
    assert policy.decide("write", OUTPUT) == Decision.DENY
    assert ReadPolicy.from_instruction("GUI-only. " + TASK).outputs == ()


@pytest.mark.parametrize("denied", [OUTPUT, "/app/output/", "/app/output/*.json"])
def test_explicit_deny_wins(denied):
    ban = f"Không ghi vào {denied}."
    for instruction in (TASK + " " + ban, ban + " " + TASK):
        assert ReadPolicy.from_instruction(instruction).outputs == ()


@pytest.fixture
def registry():
    requests = []

    async def execute(command, cwd, timeout_sec):
        executable, payload = shlex.split(command)
        assert executable == "/tmp/reader" and cwd == "/"
        request = json.loads(base64.b64decode(payload))
        requests.append(request)
        names = ["bash", "execute_code", "apply_patch", "read_text", "read_batch"]
        return SimpleNamespace(return_code=0, stdout=json.dumps({"ok": True, "data": names}))

    tools = asyncio.run(workspace_tools(TASK, execute, "/tmp/reader"))
    return tools, requests


@pytest.mark.parametrize("name,args,error", [
    ("bash", {"command": "ls", "working_directory": "/etc"}, "permission_denied"),
    ("bash", {"command": "true", "inputs": ["/app/files/b.csv"]}, "permission_denied"),
    ("bash", {"command": "pwd", "runtime_id": "fake"}, "invalid_arguments"),
    ("bash", {"command": "pwd", "outputs": [OUTPUT]}, "invalid_arguments"),
    ("bash", {"command": "pwd", "timeout_ms": 12001}, "invalid_arguments"),
    ("bash", {"command": "pwd", "env": {"X": "test"}}, "invalid_arguments"),
    ("execute_code", {"language": "go", "code": "x"}, "invalid_arguments"),
    ("execute_code", {"language": "python", "code": "pass", "output_path": "/work/../a"}, "permission_denied"),
    ("bash", {"command": "echo ok", "output_path": "/work/.env"}, "permission_denied"),
    ("bash", {"command": "echo ok", "output_path": "/app/output/other.json"}, "permission_denied"),
    ("apply_patch", {"patch": "*** Begin Patch\n*** Delete File: " + OUTPUT + "\n*** End Patch"}, "permission_denied"),
    ("apply_patch", {"patch": "*** Begin Patch\n*** Update File: /app/files/a.csv\n*** End Patch"}, "permission_denied"),
    ("apply_patch", {"patch": "wrong"}, "invalid_patch"),
])
def test_denied_before_transport(registry, name, args, error):
    tools, requests = registry
    assert asyncio.run(tools[name].handler(**args))["error"] == error
    assert len(requests) == 1


def test_shared_session_and_closed_schema(registry):
    tools, requests = registry
    for decl in tools.declarations():
        params = decl["function"]["parameters"]
        Draft202012Validator.check_schema(params)
        assert not params["additionalProperties"]
    for name, args in [
        ("bash", {"command": "printf '%s' 'a; echo $HOME'", "inputs": []}),
        ("execute_code", {"language": "python", "code": "print(1)", "output_path": OUTPUT}),
        ("apply_patch", {"patch": "*** Begin Patch\n*** Add File: /work/a.py\n+print(1)\n*** End Patch"}),
    ]:
        assert asyncio.run(tools[name].handler(**args))["ok"]
        assert requests[-1]["args"] == args
        assert requests[-1]["runtime_id"] == requests[0]["runtime_id"]
        assert requests[-1]["outputs"] == [OUTPUT]
    result = asyncio.run(tools["read_batch"].handler(items=[{"tool": "bash", "command": "pwd"}]))
    assert result["data"][0]["error"] == "invalid_arguments"
    assert len(requests) == 4
