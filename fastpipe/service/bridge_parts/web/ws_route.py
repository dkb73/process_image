"""GET /ws: one WebSocket client, from the handshake to the cleaning up after it has gone."""
import base64
import hashlib
import struct

from bridge_parts.core import state
from bridge_parts.core.config import STANDING, WS_GUID
from bridge_parts.core.log import log
from bridge_parts.core.state import clients, current, hub, session_lock
from bridge_parts.sessions.control import session_event, stop_session
from bridge_parts.web.client import Client
from bridge_parts.web.commands import command
from bridge_parts.web.websocket import WS


class SocketRoute:
    """The part of Handler that serves a WebSocket."""

    def _ws(self):
        key = self.headers.get("Sec-WebSocket-Key")
        if not key or "websocket" not in self.headers.get("Upgrade", "").lower():
            self.send_error(400)
            return
        # only pages served by this bridge may drive the pipeline
        origin = self.headers.get("Origin", "")
        host = self.headers.get("Host", "")
        if origin and origin.split("://")[-1] != host:
            self.send_error(403)
            return
        accept = base64.b64encode(hashlib.sha1((key + WS_GUID).encode()).digest()).decode()
        self.send_response(101)
        self.send_header("Upgrade", "websocket")
        self.send_header("Connection", "Upgrade")
        self.send_header("Sec-WebSocket-Accept", accept)
        self.end_headers()
        self.close_connection = True
        ws = WS(self.rfile, self.connection)
        client = Client(ws)
        log("browser connected")
        with hub:       # in one step: a viewer's session event comes first, and nothing after it is missed
            s = current() if STANDING else None
            if s:
                client.send(session_event(s))
            clients.add(client)
        mine = None
        try:
            while True:
                m = ws.recv()
                if m is None:
                    break
                op, data = m
                if op == 2:         # a frame for a slot that does not exist, or with no session, is ignored
                    if mine and mine.alive and len(data) > 8:
                        cam, _key, _r, seq = struct.unpack_from("<BBHI", data)
                        mine.frame(cam, seq, data[8:])
                    continue
                mine = command(client, mine, data)
        except (ConnectionError, OSError, ValueError, KeyError) as e:
            log("browser connection ended:", e)
        finally:
            client.close()
            with hub:
                clients.discard(client)
                s = current()
                if s:               # a camera whose video only this client took stops its relay
                    for cam in [cam for cam, subs in s.video.items() if client in subs]:
                        s.set_video(client, cam, False)
            if mine:
                with session_lock:
                    cur = state.session is mine
                if cur:
                    stop_session()
            log("browser disconnected" + (": it did not keep up with its messages" if client.slow else ""))
