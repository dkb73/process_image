"""The WebSocket protocol on an accepted connection."""
import struct
import threading


class WS:
    """Minimal RFC 6455 server side on an accepted connection."""

    def __init__(self, rfile, conn):
        self.rfile = rfile
        self.conn = conn
        self.lock = threading.Lock()
        self.open = True

    def _read(self, n):
        b = self.rfile.read(n)
        if b is None or len(b) < n:
            raise ConnectionError("closed")
        return b

    def recv(self):
        """Returns (opcode, payload) of the next complete message: 1 = text, 2 = binary. None when closed."""
        op0, parts = None, []
        while True:
            h = self._read(2)
            fin, op = h[0] & 0x80, h[0] & 0x0F
            masked, n = h[1] & 0x80, h[1] & 0x7F
            if n == 126:
                n = struct.unpack(">H", self._read(2))[0]
            elif n == 127:
                n = struct.unpack(">Q", self._read(8))[0]
            if n > (64 << 20):
                raise ConnectionError("frame too large")
            key = self._read(4) if masked else None
            data = self._read(n) if n else b""
            if key and n:
                k = (key * (n // 4 + 1))[:n]
                data = (int.from_bytes(data, "little") ^ int.from_bytes(k, "little")).to_bytes(n, "little")
            if op == 8:
                return None
            if op == 9:
                self._send(10, data)
                continue
            if op == 10:
                continue
            if op:
                op0 = op
            parts.append(data)
            if fin:
                return op0, b"".join(parts) if len(parts) > 1 else parts[0]

    def _send(self, op, data):
        n = len(data)
        if n < 126:
            h = bytes([0x80 | op, n])
        elif n < 65536:
            h = bytes([0x80 | op, 126]) + struct.pack(">H", n)
        else:
            h = bytes([0x80 | op, 127]) + struct.pack(">Q", n)
        with self.lock:
            if self.open:
                try:
                    self.conn.sendall(h + data)
                except OSError:
                    self.open = False

    def send_text(self, s):
        self._send(1, s.encode())

    def send_binary(self, data):
        self._send(2, data)
