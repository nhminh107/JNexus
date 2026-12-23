"""Offline integration test on the pinned VNPT image. Run after make reader."""
import asyncio
import json
import subprocess
from types import SimpleNamespace

from jnexus.tools import workspace_tools

IMAGE = "vnptaihackathon/track2-env-base@sha256:3737df3e0e3b27601753ce36c12c8a294d7f513aca2f153b4983cfc2410f2c41"
OUTPUT = "/app/output/answer.json"
INSTRUCTION = "Đọc thư mục /app/files/. Không đọc /app/files/private.txt. Ghi kết quả vào `/app/output/answer.json`."


def docker(*args):
    return subprocess.check_output(["docker", *args], timeout=30, text=True).strip()


async def smoke(container):
    async def execute(command, cwd, timeout_sec):
        raw = docker("exec", "-w", cwd, container, "bash", "-c", command)
        return SimpleNamespace(stdout=raw, return_code=0)

    def shell(command):
        return docker("exec", container, "sh", "-ec", command)

    docker("cp", "build/jnexus-reader", container + ":/tmp/reader")
    shell("mkdir -p /app/files; printf 'id,n\\na,4\\nb,5\\n' >/app/files/a.csv; "
          "echo forbidden >/app/files/private.txt; ln -s private.txt /app/files/link.txt; "
          "echo 'Cookie: hidden' >/app/files/b.txt; echo hidden >/app/files/.env")
    before = shell("sha256sum /app/files/*")
    tools = await workspace_tools(INSTRUCTION, execute, "/tmp/reader")
    bash = tools["bash"].handler
    python = tools["execute_code"].handler
    patch = tools["apply_patch"].handler

    result = await bash(command="tail -n +2 a.csv | cut -d, -f2 | sort -nr", working_directory="/app/files")
    assert result["ok"] and result["data"]["stdout"] == "5\n4\n" and not result["data"]["stderr"], result
    result = await bash(command="cat /app/files/b.txt; ls -A /app/files")
    assert result["ok"] and result["data"]["stdout"] == "[REDACTED]\na.csv\nb.txt\n", result
    for command in ("cat /app/files/private.txt", "cat /proc/self/environ", "cat /etc/passwd",
                    "echo changed >/app/files/a.csv", "echo bad >/work/other",
                    "echo failed >/app/output/answer.json", "false | cat"):
        result = await bash(command=command)
        assert result["error"] == "process_failed", result

    result = await python(language="python", code="""
import os, socket, resource
assert os.getuid() == os.getgid() == 62001 and not os.getgroups()
assert 'FAKE_CONTROL' not in os.environ
assert resource.getrlimit(resource.RLIMIT_AS)[1] == 128 * 1024**2
for call in (socket.socket, os.setsid, lambda: os.open('/work/new', os.O_CREAT)):
    try:
        call()
    except PermissionError:
        continue
    raise AssertionError("operation allowed")
print('đã chặn')
""")
    assert result["ok"] and result["data"]["stdout"] == "đã chặn\n", result
    print("OK: pipelines, input scope, read-only copies, UID, environment, memory limit, network denied")

    add = "*** Begin Patch\n*** Add File: /work/task.py\n+print('first')\n*** End Patch"
    assert (await patch(patch=add, dry_run=True))["ok"]
    result = await patch(patch=add)
    assert result["ok"], result
    update = ("*** Begin Patch\n*** Update File: /work/task.py\n@@\n-print('first')\n"
              "+import csv, json\n+rows = csv.DictReader(open('/app/files/a.csv'))\n"
              "+json.dump(sum(int(r['n']) for r in rows), open('/app/output/answer.json','w'))\n*** End Patch")
    result = await patch(patch=update)
    assert result["ok"], result
    assert (await patch(patch=update))["error"] == "file_conflict"
    result = await python(language="python3", code="exec(open('/work/task.py').read())", output_path=OUTPUT)
    assert result["ok"] and json.loads(shell("cat " + OUTPUT)) == 9, result
    result = await bash(command="cat " + OUTPUT, output_path=OUTPUT)
    assert result["error"] == "empty_output", result
    result = await bash(command="echo 88 >" + OUTPUT + "; exit 2", output_path=OUTPUT)
    assert result["error"] == "process_failed" and result["data"]["exit_code"] == 2, result
    result = await bash(command="echo 77 >" + OUTPUT + "; sleep 5 | cat", timeout_ms=300, output_path=OUTPUT)
    assert result["error"] == "tool_timeout" and result["data"]["elapsed_ms"] < 3000, result
    assert shell("cat " + OUTPUT) == "9"
    result = await bash(command="yes abc | head -c 50000 || true")
    assert result["ok"] and result["truncated"] and len(result["data"]["stdout"]) <= 3200, result
    other = await workspace_tools(INSTRUCTION, execute, "/tmp/reader")
    assert (await other["bash"].handler(command="test ! -e /work/task.py"))["ok"]
    result = await patch(patch="*** Begin Patch\n*** Delete File: /work/task.py\n*** End Patch")
    assert result["ok"], result
    shell("ln -s /app/files/a.csv /app/output/link.txt")
    linked = await workspace_tools(INSTRUCTION.replace("answer.json", "link.txt"), execute, "/tmp/reader")
    result = await linked["bash"].handler(command="echo 1 >/app/output/link.txt", output_path="/app/output/link.txt")
    assert result["error"] == "permission_denied", result
    assert before == shell("sha256sum /app/files/*")
    assert not shell("find /tmp -maxdepth 1 -name 'jnexus-jail-*'")
    print("OK: patch, session isolation, Python CSV, atomic output, timeout, truncation, cleanup")


if __name__ == "__main__":
    container = docker("run", "--network", "none", "--pull", "never", "--rm", "--tmpfs", "/app:rw,size=16m",
                       "-e", "FAKE_CONTROL=synthetic", "-d", IMAGE, "sleep", "180")
    try:
        asyncio.run(smoke(container))
    finally:
        docker("stop", "-t", "0", container)
