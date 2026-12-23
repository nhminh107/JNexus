"""Offline VNPT image integration. Both HTTP endpoints use synthetic loopback data."""
import asyncio
from types import SimpleNamespace

from jnexus.tools import workspace_tools
from tests.smoke_runtime import IMAGE, docker


SERVER = r"""
import http.server, json, threading, time
import struct, zlib
def chunk(k,data):
    return struct.pack(">I",len(data))+k+data+struct.pack(">I",zlib.crc32(k+data))
screen = (b"\x89PNG\r\n\x1a\n"+chunk(b"IHDR", struct.pack(">IIBBBBB",100,80,8,0,0,0,0))
          +chunk(b"IDAT", zlib.compress(bytes(101*80))) + chunk(b"IEND", b""))
class Stub(http.server.BaseHTTPRequestHandler):
    def log_message(self, *args):
        pass
    def do_GET(self):
        if self.server.server_port == 8000:
            assert self.headers['Authorization'] == 'Bearer fixture'
            assert self.path == '/v1/screenshot'
            self.send_response(200)
            self.end_headers()
            self.wfile.write(screen)
        else:
            assert self.headers['Cookie'] == 'session=fixture'
            self.send_response(200)
            self.end_headers()
            self.wfile.write(b"<a href='/orders'>Orders</a> fixture")
    def do_POST(self):
        if self.server.server_port == 8000:
            assert self.path == '/v1/action'
            assert self.headers['Authorization'] == 'Bearer fixture'
            assert json.loads(self.rfile.read(int(self.headers['Content-Length'])))['type']=='click'
        else:
            assert self.headers['Cookie'] == 'session=fixture'
            assert self.path == '/update'
        self.send_response(200)
        self.end_headers()
        self.wfile.write(b'{"ok":true}')
for port in (8000, 8080):
    httpd = http.server.HTTPServer(('127.0.0.1', port), Stub)
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
open('/tmp/ready', 'w').close()
time.sleep(120)
"""


async def smoke(container):
    async def execute(command, cwd, timeout_sec):
        raw = docker("exec", "-w", cwd, container, "sh", "-c", command)
        return SimpleNamespace(stdout=raw, return_code=0)

    def registry(instruction):
        return workspace_tools(instruction, execute, "/tmp/reader")

    docker("cp", "build/jnexus-reader", container + ":/tmp/reader")
    docker("exec", container, "sh", "-ec",
           "mkdir -p /app/files; echo example >/app/files/a.txt; "
           "echo session=fixture >/app/.session; echo fixture >/app/.gui_token")
    docker("exec", "-d", container, "sh", "-c", 'exec python3 -c "$1" >/tmp/stub.log 2>&1', "stub", SERVER)
    docker("exec", "-d", container, "sh", "-c", "exec Xvfb :99 -screen 0 640x480x24 -nolisten tcp >/tmp/x.log 2>&1")
    docker("exec", container, "sh", "-ec",
           "for i in $(seq 1 50); do [ -f /tmp/ready ] && [ -S /tmp/.X11-unix/X99 ] && exit 0; sleep .1; done; cat /tmp/stub.log /tmp/x.log >&2; exit 1")
    tools = await registry("Cập nhật đơn tại http://shop.local:8080/admin. Phiên /app/.session. Đọc /app/files/a.txt.")
    web = tools["web"].handler
    result = await web(urls=["http://shop.local:8080/", "http://shop.local:8080/orders"])
    assert result["ok"] and len(result["data"]) == 2 and "fixture" not in str(result), result
    result = await web(url="http://shop.local:8080/update", method="POST", form={"id": "1"},
                       confirm=True, verify_url="http://shop.local:8080/orders")
    assert result["ok"] and "Orders" in result["data"][1]["text"], result
    assert not (await tools["bash"].handler(command="cat /app/.session"))["ok"]
    print("OK web GET batch, POST read-back, session isolation")
    gui = await registry("Desktop http://gui.local:8000 với /app/.gui_token. Ghi kết quả vào /app/output/a.json.")
    assert "bash" not in [t["function"]["name"] for t in gui.declarations()]
    result = await gui["computer"].handler(action="click", x=5, y=10)
    assert result["ok"] and result["data"]["width"] == 100 and result["image_url"], result.get("error")
    result = await gui["apply_patch"].handler(patch="*** Begin Patch\n*** Add File: /app/output/a.json\n+{}\n*** End Patch")
    assert result["ok"], result
    assert (await gui["verify_output"].handler(path="/app/output/a.json"))["ok"]
    print("OK GUI API action + screenshot, output without file grants")
    x11 = await registry("Màn hình ảo DISPLAY=:99. Dùng chuột và bàn phím.")
    for action in ({"action": "screenshot"}, {"action": "click", "x": 50, "y": 90},
                   {"action": "key", "key": "Tab"}, {"action": "type", "text": "test"}):
        result = await x11["computer"].handler(**action)
        assert result["ok"] and result["data"]["width"] == 640, result.get("error")
    print("OK Xvfb capture, click, key, type")
    files = await registry("Đọc /app/files/a.txt. Lưu vào /app/output/data.xlsx. Sao chép vào /app/output/docs/.")
    result = await files["file_ops"].handler(operation="copy", source="/app/files/a.txt",
                                             output_path="/app/output/docs/nested/a.txt")
    assert result["ok"], result
    updates = [{"cell": "A1", "value": "Mã"}, {"cell": "B1", "value": 12000}]
    result = await files["write_sheet"].handler(sheet="Dữ liệu", output_path="/app/output/data.xlsx", updates=updates)
    assert result["ok"], result
    result = await files["verify_output"].handler(path="/app/output/data.xlsx", sheet="Dữ liệu", updates=updates)
    assert result["ok"], result
    print("OK scoped copy, XLSX and verification")


if __name__ == "__main__":
    container = docker("run", "--network", "none", "--pull", "never", "--rm", "--tmpfs", "/app:rw,size=16m",
                       "--add-host", "gui.local:127.0.0.1", "--add-host", "shop.local:127.0.0.1",
                       "-d", IMAGE, "sleep", "180")
    try:
        asyncio.run(smoke(container))
    finally:
        docker("stop", "-t", "0", container)
