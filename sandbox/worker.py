"""One interpreter per container. Only JSON crosses the worker boundary."""
import base64
from contextlib import contextmanager
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import threading
import traceback

LIMIT = 8192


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


def execute(request, namespace):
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
    }


def main():
    idle = int(sys.argv[1])
    namespace = {"__name__": "__main__"}
    channel = os.fdopen(os.dup(0), "rb")
    with open(os.devnull, "rb") as null:
        os.dup2(null.fileno(), 0)
    workspace = Path.cwd()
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
        result = execute(request, namespace)
        print(json.dumps(result), flush=True)


if __name__ == "__main__":
    main()
