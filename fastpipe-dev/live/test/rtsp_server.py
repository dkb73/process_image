#!/usr/bin/env python3
"""A stand-in for IP cameras: serves H.264 and H.265 files over RTSP, in a loop, at real-time pace (standard library
only).

usage: rtsp_server.py [--host 127.0.0.1] [--port 8554] [--fps 30] [--clock-fps N] [--drop-after S]
                      [--switch-after S] [--no-inband-sets] [--tls CERT KEY]
                      name=file.h264 [name=file.h264 ...]

Every file is one camera: rtsp://<host>:<port>/<name>. Any other path gets the first file, so cam0, cam1, ... all
work with one file. Each client gets its own copy of the stream, starting at the file's first key frame.

  --fps N          frame rate to play every file at (the files carry none)
  --clock-fps N    stamp the frames as if the rate were N, like a camera that states the wrong frame rate
  --drop-after S   close each connection after S seconds of video, like a camera that drops out
  --switch-after S after S seconds every connection carries on with the next file of the list, like a camera whose
                   stream settings were changed (another frame size) while it was being watched
  --no-inband-sets leave the parameter sets (SPS, PPS, VPS) out of the video, like a camera that states them only
                   when the connection opens
  --tls CERT KEY   serve rtsps:// (RTSP inside TLS) with this certificate

The files are raw video (Annex B), as written by
  ffmpeg -i clip.mp4 -an -c:v copy -bsf:v h264_mp4toannexb -f h264 clip.h264
  ffmpeg -i clip.mp4 -an -c:v copy -bsf:v hevc_mp4toannexb -f hevc clip.h265     (.h265, .hevc or .265 means H.265)
Video travels inside the RTSP connection (RTP over TCP) or, when the client asks for it, as RTP over UDP.
This is a test tool: one thread per client, no login.
"""
import base64
import socket
import socketserver
import ssl
import struct
import sys
import threading
import time

MTU = 1400          # largest RTP payload; bigger NAL units are split into fragments
PT = 96             # RTP payload type of the video stream


def nal_units(buf):
    """The NAL units of an Annex B stream, without their start codes."""
    out, i, n, start = [], 0, len(buf), -1
    while True:
        j = buf.find(b"\x00\x00\x01", i)
        if j < 0:
            break
        if start >= 0:
            end = j - 1 if j > 0 and buf[j - 1] == 0 else j      # a four-byte start code
            out.append(buf[start:end])
        start = j + 3
        i = start
    if 0 <= start < n:
        out.append(buf[start:])
    return [u for u in out if u]


def nal_type(u, hevc):
    return (u[0] >> 1) & 0x3F if hevc else u[0] & 0x1F


def access_units(units, hevc=False):
    """Group NAL units into frames. A frame starts at an access unit delimiter, at the first parameter set or SEI
    after picture data, or at a slice that starts a new picture."""
    frames, cur, vcl = [], [], False
    for u in units:
        t = nal_type(u, hevc)
        if hevc:
            pic, aud = t < 32, t == 35
            starts = t in (32, 33, 34, 39) or (pic and len(u) > 2 and u[2] & 0x80)
        else:
            pic, aud = t in (1, 5), t == 9
            starts = t in (6, 7, 8) or (pic and len(u) > 1 and u[1] & 0x80)
        if (aud or (vcl and starts)) and cur:
            frames.append((cur, vcl))
            cur, vcl = [], False
        if aud:
            continue                # delimiters are not sent; most cameras send none
        cur.append(u)
        vcl = vcl or pic
    if cur:
        frames.append((cur, vcl))
    return [f for f, has_picture in frames if has_picture]


def payloads(frame, hevc=False):
    """RTP payloads of one frame: [(payload, last packet of the frame)]. A NAL unit that does not fit one packet is
    cut into fragments (H.264: FU-A, RFC 6184; H.265: FU, RFC 7798)."""
    out = []
    for u in frame:
        if len(u) <= MTU:
            out.append(u)
            continue
        if hevc:
            head, typ, body, step = bytes([(u[0] & 0x81) | (49 << 1), u[1]]), (u[0] >> 1) & 0x3F, u[2:], MTU - 3
        else:
            head, typ, body, step = bytes([(u[0] & 0xE0) | 28]), u[0] & 0x1F, u[1:], MTU - 2
        for k in range(0, len(body), step):
            flag = (0x80 if k == 0 else 0) | (0x40 if k + step >= len(body) else 0)
            out.append(head + bytes([flag | typ]) + body[k:k + step])
    return [(p, i == len(out) - 1) for i, p in enumerate(out)]


class Clip:
    def __init__(self, path, inband_sets=True):
        self.hevc = path.lower().endswith((".h265", ".hevc", ".265"))
        units = nal_units(open(path, "rb").read())
        want = (32, 33, 34) if self.hevc else (7, 8)        # H.265: VPS, SPS, PPS; H.264: SPS, PPS
        self.sets = [next((u for u in units if nal_type(u, self.hevc) == t), None) for t in want]
        if not all(self.sets):
            raise SystemExit(f"{path}: no parameter sets found, is it raw {'H.265' if self.hevc else 'H.264'} (Annex B)?")
        frames = access_units(units, self.hevc)
        if not inband_sets:
            frames = [[u for u in f if nal_type(u, self.hevc) not in want] for f in frames]
        self.frames = [payloads(f, self.hevc) for f in frames]
        if not self.frames:
            raise SystemExit(f"{path}: no frames found")

    def sdp(self, host):
        b64 = [base64.b64encode(s).decode() for s in self.sets]
        if self.hevc:
            media = "a=rtpmap:%d H265/90000\r\na=fmtp:%d sprop-vps=%s;sprop-sps=%s;sprop-pps=%s\r\n" % (PT, PT, *b64)
        else:
            media = ("a=rtpmap:%d H264/90000\r\na=fmtp:%d packetization-mode=1;profile-level-id=%s;"
                     "sprop-parameter-sets=%s,%s\r\n") % (PT, PT, self.sets[0][1:4].hex(), *b64)
        return ("v=0\r\no=- 0 0 IN IP4 %s\r\ns=fastpipe test camera\r\nc=IN IP4 0.0.0.0\r\nt=0 0\r\n"
                "m=video 0 RTP/AVP %d\r\n%sa=control:track0\r\n") % (host, PT, media)


class Camera(socketserver.BaseRequestHandler):
    clips = {}          # name -> Clip
    first = None
    fps = 30.0
    clock_fps = 0.0     # 0 = the same as fps
    drop_after = 0.0
    switch_after = 0.0
    order = []          # the clips in the order they were given
    tls = False

    def setup(self):
        self.request.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.rf = self.request.makefile("rb")
        self.lock = threading.Lock()
        self.playing = False
        self.open = True
        self.clip = self.first
        self.udp = None         # (RTP socket, RTCP socket, client address) when the client asked for UDP
        self.inbuf = b""        # TLS: what the client sent since PLAY and has not been answered yet

    def send(self, data):
        with self.lock:
            self.request.sendall(data)

    def reply(self, code, cseq, headers=(), body=b""):
        text = {200: "OK", 404: "Not Found", 461: "Unsupported Transport"}[code]
        lines = [f"RTSP/1.0 {code} {text}", f"CSeq: {cseq}", "Server: fastpipe-test"] + list(headers)
        if body:
            lines.append(f"Content-Length: {len(body)}")
        self.send(("\r\n".join(lines) + "\r\n\r\n").encode() + body)

    def handle(self):
        try:
            while self.open:
                b = self.rf.read(1)
                if not b:
                    break
                if b == b"$":                           # the client's RTCP reports ride on the same connection
                    _ch, n = struct.unpack(">BH", self.rf.read(3))
                    self.rf.read(n)
                    continue
                req = (b + self.rf.readline()).decode("latin1").split()
                head = {}
                while True:
                    line = self.rf.readline().decode("latin1").strip()
                    if not line:
                        break
                    k, _, v = line.partition(":")
                    head[k.strip().lower()] = v.strip()
                if len(req) < 2:
                    continue
                method, url, cseq = req[0], req[1], head.get("cseq", "0")
                if int(head.get("content-length", "0") or 0):
                    self.rf.read(int(head["content-length"]))
                if method == "OPTIONS":
                    self.reply(200, cseq, ["Public: OPTIONS, DESCRIBE, SETUP, PLAY, TEARDOWN, GET_PARAMETER"])
                elif method == "DESCRIBE":
                    name = url.split("://", 1)[-1].partition("/")[2].split("?")[0].strip("/").split("/")[0]
                    self.clip = self.clips.get(name, self.first)
                    body = self.clip.sdp(self.request.getsockname()[0]).encode()
                    self.reply(200, cseq, [f"Content-Base: {url.rstrip('/')}/", "Content-Type: application/sdp"], body)
                elif method == "SETUP":
                    tr = head.get("transport", "")
                    if "TCP" in tr and "interleaved" in tr:
                        self.reply(200, cseq, ["Transport: RTP/AVP/TCP;unicast;interleaved=0-1", "Session: 12345678;timeout=60"])
                    elif "client_port=" in tr and not self.tls:
                        ports = tr.split("client_port=")[1].split(";")[0].split("-")
                        me = self.request.getsockname()[0]
                        while True:                         # two neighbouring ports: RTP, and RTCP (read by nobody)
                            a = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                            b = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
                            a.bind((me, 0))
                            try:
                                b.bind((me, a.getsockname()[1] + 1))
                                break
                            except OSError:
                                a.close()
                                b.close()
                        self.udp = (a, b, (self.client_address[0], int(ports[0])))
                        p = a.getsockname()[1]
                        self.reply(200, cseq, [f"Transport: RTP/AVP;unicast;client_port={ports[0]}-{ports[-1]};server_port={p}-{p + 1}",
                                               "Session: 12345678;timeout=60"])
                    else:
                        self.reply(461, cseq)
                elif method == "PLAY":
                    self.reply(200, cseq, ["Session: 12345678", "Range: npt=0.000-"])
                    if self.tls:        # a TLS connection is used by one thread only: this one sends and answers
                        self.play(poll=True)
                        break
                    if not self.playing:
                        self.playing = True
                        threading.Thread(target=self.play, daemon=True).start()
                elif method == "TEARDOWN":
                    self.reply(200, cseq, ["Session: 12345678"])
                    break
                else:                                   # GET_PARAMETER, SET_PARAMETER: keep-alives
                    self.reply(200, cseq, ["Session: 12345678"])
        except (OSError, ValueError, struct.error):
            pass
        finally:
            self.open = False

    def poll(self):
        """TLS, between two frames: answer what the client has sent (keep-alives, TEARDOWN). False when it is done."""
        self.request.setblocking(False)
        try:
            while True:
                d = self.request.recv(65536)
                if not d:
                    return False
                self.inbuf += d
        except (ssl.SSLWantReadError, BlockingIOError):
            pass
        finally:
            self.request.setblocking(True)
        while self.inbuf:
            if self.inbuf[:1] == b"$":                      # an RTCP report
                if len(self.inbuf) < 4 or len(self.inbuf) < 4 + struct.unpack(">H", self.inbuf[2:4])[0]:
                    break
                self.inbuf = self.inbuf[4 + struct.unpack(">H", self.inbuf[2:4])[0]:]
                continue
            end = self.inbuf.find(b"\r\n\r\n")
            if end < 0:
                break
            lines, self.inbuf = self.inbuf[:end].decode("latin1").split("\r\n"), self.inbuf[end + 4:]
            cseq = next((ln.partition(":")[2].strip() for ln in lines[1:] if ln.lower().startswith("cseq")), "0")
            self.reply(200, cseq, ["Session: 12345678"])
            if lines[0].startswith("TEARDOWN"):
                return False
        return True

    def play(self, poll=False):
        frames, seq, k, k0, t0 = self.clip.frames, 0, 0, 0, time.monotonic()
        ssrc = id(self) & 0xFFFFFFFF
        try:
            while self.open:
                if poll and not self.poll():
                    break
                if self.switch_after and not k0 and k / self.fps >= self.switch_after and len(self.order) > 1:
                    frames, k0 = self.order[(self.order.index(self.clip) + 1) % len(self.order)].frames, k
                ts = int(k * 90000 / (self.clock_fps or self.fps)) & 0xFFFFFFFF
                out = bytearray()
                for p, last in frames[(k - k0) % len(frames)]:
                    rtp = struct.pack(">BBHII", 0x80, PT | (0x80 if last else 0), seq & 0xFFFF, ts, ssrc) + p
                    seq += 1
                    if self.udp:
                        self.udp[0].sendto(rtp, self.udp[2])
                    else:
                        out += b"$\x00" + struct.pack(">H", len(rtp)) + rtp
                if out:
                    self.send(bytes(out))
                k += 1
                if self.drop_after and k / self.fps >= self.drop_after:
                    break
                wait = t0 + k / self.fps - time.monotonic()
                if wait > 0:
                    time.sleep(wait)
        except OSError:
            pass
        finally:
            self.open = False
            for s in (self.udp or ())[:2]:
                s.close()
            try:
                if poll:                                    # end the TLS session properly, but do not wait long for it
                    self.request.settimeout(1)
                    self.request.unwrap().close()
                else:
                    self.request.shutdown(socket.SHUT_RDWR)
            except (OSError, ValueError):
                pass


class Server(socketserver.ThreadingTCPServer):
    allow_reuse_address = True
    daemon_threads = True
    request_queue_size = 128
    tls = None          # an ssl.SSLContext for rtsps://

    def get_request(self):
        sock, addr = super().get_request()
        if self.tls:
            sock.settimeout(10)
            sock = self.tls.wrap_socket(sock, server_side=True)
            sock.settimeout(None)
        return sock, addr

    def handle_error(self, request, client_address):       # a failed TLS handshake is the client's business
        pass


def main(argv):
    host, port, files, inband, tls = "127.0.0.1", 8554, [], True, None
    it = iter(argv)
    for a in it:
        if a == "--host":
            host = next(it)
        elif a == "--port":
            port = int(next(it))
        elif a == "--fps":
            Camera.fps = float(next(it))
        elif a == "--clock-fps":
            Camera.clock_fps = float(next(it))
        elif a == "--drop-after":
            Camera.drop_after = float(next(it))
        elif a == "--switch-after":
            Camera.switch_after = float(next(it))
        elif a == "--no-inband-sets":
            inband = False
        elif a == "--tls":
            tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
            tls.load_cert_chain(next(it), next(it))
        elif "=" in a:
            files.append(a.split("=", 1))
        else:
            raise SystemExit(__doc__)
    if not files:
        raise SystemExit(__doc__)
    for name, path in files:
        Camera.clips[name] = Clip(path, inband)
        Camera.order.append(Camera.clips[name])
        print(f"{'rtsps' if tls else 'rtsp'}://{host}:{port}/{name}  {path}: {len(Camera.clips[name].frames)} frames at "
              f"{Camera.fps:g} per second", flush=True)
    Camera.first = Camera.clips[files[0][0]]
    Camera.tls = bool(tls)
    Server.tls = tls
    with Server((host, port), Camera) as srv:
        try:
            srv.serve_forever()
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main(sys.argv[1:])
