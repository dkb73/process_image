"""How enroll_photo.py talks to the service: a small WebSocket client, and POST /upload."""
import base64
import http.client
import json
import os
import socket
import struct
import time


class Refused(Exception):
    """This photo is not stored; the text says why."""


class Gone(Refused):
    """The connection did not answer, or closed: it is of no more use."""


class WS:
    """Just enough of a WebSocket client: masked text frames out, text frames in as dicts."""

    def __init__(self, host, port):
        self.s = socket.create_connection((host, port), timeout=10)
        key = base64.b64encode(os.urandom(16)).decode()
        self.s.sendall((f"GET /ws HTTP/1.1\r\nHost: {host}:{port}\r\nUpgrade: websocket\r\nConnection: Upgrade\r\n"
                        f"Sec-WebSocket-Key: {key}\r\nSec-WebSocket-Version: 13\r\n\r\n").encode())
        self.f = self.s.makefile("rb")
        if b"101" not in self.f.readline():
            raise SystemExit("the service refused the WebSocket")
        while self.f.readline().strip():
            pass

    def send(self, obj):
        data = json.dumps(obj).encode()
        n, mask = len(data), os.urandom(4)
        head = bytes([0x81]) + (bytes([0x80 | n]) if n < 126 else bytes([0x80 | 126]) + struct.pack(">H", n))
        self.s.sendall(head + mask + bytes(b ^ mask[i & 3] for i, b in enumerate(data)))

    def recv(self, until):
        """The next text message as a dict. Refused when none came by the time `until` (time.monotonic())."""
        while True:
            left = until - time.monotonic()
            if left <= 0:
                raise Gone("the service did not answer in time")
            self.s.settimeout(left)
            try:
                h = self.f.read(2)
                if len(h) < 2:
                    raise Gone("the service closed the connection")
                op, n = h[0] & 0x0F, h[1] & 0x7F
                if n == 126:
                    n = struct.unpack(">H", self.f.read(2))[0]
                elif n == 127:
                    n = struct.unpack(">Q", self.f.read(8))[0]
                data = self.f.read(n)
            except socket.timeout:
                raise Gone("the service did not answer in time") from None
            if op == 8:
                raise Gone("the service closed the connection")
            if op == 1:
                try:
                    m = json.loads(data)
                except ValueError:
                    continue
                if isinstance(m, dict):
                    return m

    def close(self):
        try:
            self.s.close()
        except OSError:
            pass


def post(host, port, path):
    """POST /upload; the id the service gave the file."""
    with open(path, "rb") as f:
        data = f.read()
    c = http.client.HTTPConnection(host, port, timeout=60)
    try:
        c.request("POST", "/upload", body=data, headers={"X-FP-Upload": "1", "X-FP-Name": "photo.mp4"})
        r = c.getresponse()
        body = r.read()
        if r.status != 200:
            raise Refused(f"the service refused the upload ({r.status}): {body.decode(errors='replace')[:200]}")
        return json.loads(body)["upload"]
    finally:
        c.close()
