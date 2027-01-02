"""One interpreter per container. Only JSON crosses the worker boundary."""
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import stat
import subprocess
import sys
import threading
import traceback

LIMIT = 8192
ALLOWED_OUTPUT_SUFFIXES = {
    ".png", ".svg", ".pdf", ".csv", ".tsv", ".json", ".jsonl", ".xlsx", ".parquet", ".txt", ".md",
}
MAX_ARTIFACTS_PER_RUN = 8
MAX_ARTIFACT_BYTES = 8 * 1024 * 1024
MAX_TOTAL_ARTIFACT_BYTES = 16 * 1024 * 1024


def snapshot_outputs(outputs_dir: Path) -> dict[str, tuple[int, int, int]]:
    if outputs_dir.is_symlink() or not outputs_dir.is_dir():
        return {}
    state = {}
    for path in outputs_dir.iterdir():
        if path.name.startswith(".") or path.suffix.lower() not in ALLOWED_OUTPUT_SUFFIXES:
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if stat.S_ISREG(info.st_mode):
            state[path.name] = (info.st_ino, info.st_mtime_ns, info.st_size)
    return state


def collect_outputs(outputs_dir: Path, before: dict[str, tuple[int, int, int]]) -> list[dict[str, str]]:
    if outputs_dir.is_symlink() or not outputs_dir.is_dir():
        return []
    files = []
    total = 0
    for path in sorted(outputs_dir.iterdir()):
        if len(files) >= MAX_ARTIFACTS_PER_RUN:
            break
        if path.name.startswith(".") or path.suffix.lower() not in ALLOWED_OUTPUT_SUFFIXES:
            continue
        try:
            info = path.lstat()
        except OSError:
            continue
        if not stat.S_ISREG(info.st_mode):
            continue
        sig = (info.st_ino, info.st_mtime_ns, info.st_size)
        if before.get(path.name) == sig:
            continue
        if info.st_size > MAX_ARTIFACT_BYTES or total + info.st_size > MAX_TOTAL_ARTIFACT_BYTES:
            continue
        try:
            with os.fdopen(os.open(path, os.O_RDONLY | os.O_NOFOLLOW), "rb") as stream:
                data = stream.read(MAX_ARTIFACT_BYTES + 1)
        except OSError:
            continue
        if len(data) > MAX_ARTIFACT_BYTES or total + len(data) > MAX_TOTAL_ARTIFACT_BYTES:
            continue
        total += len(data)
        files.append({"name": path.name, "data": base64.b64encode(data).decode()})
    return files


def drain(fd, output):
    with os.fdopen(fd, "rb", buffering=0) as pipe:
        while chunk := pipe.read(65536):
            output.extend(chunk[:LIMIT + 1 - len(output)])


@contextmanager
def capture(fd, output):
    # Capture native writes and subprocesses too, including Bash pipelines.
    saved = os.dup(fd)
    reader, writer = os.pipe()
    thread = threading.Thread(target=drain, args=(reader, output), daemon=True)
    thread.start()
    os.dup2(writer, fd)
    os.close(writer)
    try:
        yield
    finally:
        os.dup2(saved, fd)
        os.close(saved)
        thread.join(timeout=0.5)


def execute(request, namespace, outputs_dir):
    before = snapshot_outputs(outputs_dir)
    out, err = bytearray(), bytearray()
    status = 0
    with capture(1, out), capture(2, err):
        try:
            if request["kind"] == "python":
                exec(compile(request["code"], "<cell>", "exec"), namespace)
            else:
                status = subprocess.run(
                    ["/bin/bash", "--noprofile", "--norc", "-c", request["code"]],
                    stdin=subprocess.DEVNULL,
                ).returncode
        except SystemExit as exc:
            status = exc.code if isinstance(exc.code, int) else int(exc.code is not None)
            if exc.code is not None and not isinstance(exc.code, int):
                print(exc.code, file=sys.stderr)
        except BaseException:
            traceback.print_exc()
            status = 1
    return {
        "exit_code": status,
        "stdout": out[:LIMIT].decode(errors="replace"),
        "stderr": err[:LIMIT].decode(errors="replace"),
        "truncated": max(len(out), len(err)) > LIMIT,
        "files": collect_outputs(outputs_dir, before),
    }


def main():
    idle = int(sys.argv[1])
    namespace = {"__name__": "__main__"}
    channel = os.fdopen(os.dup(0), "rb")
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
    workspace = Path.cwd()
    outputs_dir = workspace / "outputs"
    outputs_dir.mkdir(exist_ok=True)
    while True:
        signal.alarm(idle)
        line = channel.readline()
        signal.alarm(0)
        if not line:
            return
        request = json.loads(line)
        if request["kind"] == "input":
            with (workspace / Path(request["name"]).name).open("ab") as stream:
                stream.write(base64.b64decode(request["data"]))
            continue
        result = execute(request, namespace, outputs_dir)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
