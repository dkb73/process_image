"""One WebSocket client and the queue of what is sent to it."""
import socket
import threading
from collections import deque

from bridge_parts.core.config import SENDQ_BYTES, SENDQ_MSGS


class Client:
    """One WebSocket client. What is sent to it waits in a queue of its own and goes out on a thread of its own, so a
    client that reads slowly holds up nobody: not the other clients, not the thread that reads fastpipe. A client
    whose queue is full (SENDQ_MSGS messages or SENDQ_BYTES bytes) is closed."""

    def __init__(self, ws):
        self.ws = ws
        self.wants_results = True   # per connection, independent of session and video subscriptions; guarded by hub
        self.cv = threading.Condition()
        self.q = deque()            # (binary, payload)
        self.bytes = 0
        self.closed = False
        self.slow = False           # closed because its queue was full
        threading.Thread(target=self._writer, daemon=True).start()

    def send(self, text):
        self._put(False, text)

    def send_binary(self, data):
        self._put(True, data)

    def _put(self, binary, data):
        """Queue one message. Never waits."""
        with self.cv:
            if self.closed:
                return
            if len(self.q) < SENDQ_MSGS and self.bytes + len(data) <= SENDQ_BYTES:
                self.q.append((binary, data))
                self.bytes += len(data)
                self.cv.notify()
                return
            self.slow = True
        self.close()

    def _writer(self):
        while True:
            with self.cv:
                while not self.q and not self.closed:
                    self.cv.wait()
                if self.closed:
                    return
                binary, data = self.q.popleft()
                self.bytes -= len(data)
            if binary:
                self.ws.send_binary(data)
            else:
                self.ws.send_text(data)
            if not self.ws.open:        # the connection is gone
                return self.close()

    def close(self):
        """Drop what waits and shut the connection, which also ends the handler that reads from it."""
        with self.cv:
            self.closed = True
            self.q.clear()
            self.bytes = 0
            self.cv.notify()
        self.ws.open = False
        try:
            self.ws.conn.shutdown(socket.SHUT_RDWR)
        except OSError:
            pass
