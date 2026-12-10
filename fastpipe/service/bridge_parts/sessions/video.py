"""A camera's video on its way to the clients that take it (FP_VIDEO)."""
import json
import os
import stat

from bridge_parts.core.config import PIPES, VIDEO, VIDEO_MAX, VIDEO_MODE
from bridge_parts.core.log import log, no_address
from bridge_parts.core.state import hub


def video_event(cam, state, detail=None):
    m = {"event": "video", "cam": cam, "state": state, "drawn": VIDEO == "drawn"}
    if detail is not None:
        m["detail"] = detail
    return json.dumps(m)


class VideoPart:
    """The part of Session that hands video pieces to subscribers and turns fastpipe's video relays on and off."""

    def _video_failed(self, line):
        """fastpipe cannot make the drawn video of a camera and will not try again: end that camera's subscriptions."""
        try:
            m = json.loads(line)
            cam = m["cam"]
            if type(cam) is not int or not 0 <= cam < self.cams:
                raise ValueError
        except (ValueError, KeyError, TypeError):
            return
        detail = (self.scrub(no_address(str(m.get("detail") or "")))[:200]
                  or "the video of this camera could not be made")
        with hub:
            self.video_failed[cam] = detail
            gone = self.video.pop(cam, ())
            for c in gone:
                c.send(video_event(cam, "off", detail))
        log(f"video of camera {cam} failed: {detail}")

    def _video_piece(self, line):
        """fastpipe wrote about a second of a camera's video to a file. Its bytes go to the clients that take that
        camera's video, unchanged, as one binary message each, and the file is deleted. Only a plain file whose real
        path is inside PIPES is read or deleted."""
        try:
            m = json.loads(line)
            cam, path = m["cam"], m["file"]
            if type(cam) is not int or not isinstance(path, str):
                raise ValueError("not a video line")
            real, root = os.path.realpath(path), os.path.realpath(PIPES)
            if real == root or os.path.commonpath([real, root]) != root:
                raise ValueError("the file is outside the pipes folder")
            with hub:
                wanted = bool(self.video.get(cam))
            data = None
            # opened without waiting, so that a name which turns out to be a pipe cannot hold the reader up
            with os.fdopen(os.open(real, os.O_RDONLY | os.O_NONBLOCK), "rb") as f:
                st = os.fstat(f.fileno())
                if not stat.S_ISREG(st.st_mode):
                    raise ValueError("not a plain file")
                if wanted and st.st_size < VIDEO_MAX:
                    data = f.read(VIDEO_MAX)
            os.unlink(real)
            if st.st_size >= VIDEO_MAX:
                raise ValueError(f"{st.st_size} bytes is too large to send")
        except FileNotFoundError:
            return                  # fastpipe removes a piece that nobody took for a few seconds
        except (ValueError, KeyError, TypeError, OSError) as e:
            self.bad_pieces += 1
            if self.bad_pieces <= 5:
                log("video piece ignored:", e)
            return
        if data is not None and len(data) < VIDEO_MAX:
            with hub:       # so that no piece is queued for a client after the answer that ended its subscription
                for c in self.video.get(cam, ()):
                    c.send_binary(data)

    def set_video(self, client, cam, on):
        """Add a client to those that take the video of camera slot `cam`, or take it out. fastpipe relays a camera's
        video while somebody takes it. The caller holds hub."""
        subs = self.video.setdefault(cam, set())
        had = bool(subs)
        if on:
            subs.add(client)
        else:
            subs.discard(client)
        if bool(subs) != had and self.ready:        # before that, the ready handler turns the relays on
            self.control(f"V {cam} {VIDEO_MODE if subs else 0}")
