"""What a client may name as a camera: an rtsp:// address, a clip, an upload, or a slot of the session."""
import re
from urllib.parse import quote, unquote

from bridge_parts.cameras.files import clip_path, upload_path, uploads_claimed, uploads_lock


def camera_url(u):
    """A network camera address fit to hand to the pipeline, or ValueError. Only rtsp:// and rtsps://, and no blanks
    or control characters: the address travels to fastpipe on one control line.

    A password may contain @. The userinfo is split on the last @ and percent-encoded (so @ becomes %40) before
    FFmpeg sees it. Encoding twice is the same as once. Without this, FFmpeg treats the host as part of the password
    and the camera never connects.
    """
    if not isinstance(u, str):
        raise ValueError("a camera address must look like rtsp://user:password@host:554/path, with no blanks")
    u = _encode_rtsp_userinfo(u)
    if not re.fullmatch(r"rtsps?://[\x21-\x7e]{1,480}", u):
        raise ValueError("a camera address must look like rtsp://user:password@host:554/path, with no blanks")
    return u


def _encode_rtsp_userinfo(url):
    scheme, sep, rest = url.partition("://")
    if sep == "" or scheme.lower() not in ("rtsp", "rtsps") or "@" not in rest:
        return url
    userinfo, hostpath = rest.rsplit("@", 1)
    user, sep, password = userinfo.partition(":")
    user = quote(unquote(user), safe="")
    password = quote(unquote(password), safe="") if sep else ""
    auth = f"{user}:{password}" if sep else user
    return f"{scheme}://{auth}@{hostpath}"


def camera_source(s, claims=None):
    """One entry of start's "sources": None (frames are pushed), an address, or an object with "id" and one of "url",
    "clip", "upload". Returns None, or {"url": what fastpipe is given after "C <cam> " (an address or a real path),
    "id": ..., "file": None | {"clip": name} | {"upload": id}}. An upload that is resolved is added to `claims` (and
    protected from deletion until unclaim)."""
    if s is None:
        return None
    if isinstance(s, dict):
        cid = s.get("id")
        if cid is not None and not (isinstance(cid, str) and re.fullmatch(r"[\x20-\x7e]{1,64}", cid)):
            raise ValueError("a camera id is 1 to 64 plain characters")
        kinds = [k for k in ("url", "clip", "upload") if s.get(k) is not None]
        if len(kinds) > 1:
            raise ValueError('a camera takes one of "url", "clip" and "upload"')
        if not kinds:
            return None if cid is None else {"url": None, "id": cid, "file": None}
        if kinds[0] == "clip":
            return {"url": clip_path(s["clip"]), "id": cid, "file": {"clip": s["clip"]}}
        if kinds[0] == "upload":
            with uploads_lock:      # resolved and claimed in one step, so that nothing deletes it in between
                path = upload_path(s["upload"])
                if claims is not None:
                    uploads_claimed[s["upload"]] = uploads_claimed.get(s["upload"], 0) + 1
                    claims.append(s["upload"])
            return {"url": path, "id": cid, "file": {"upload": s["upload"]}}
        return {"url": camera_url(s["url"]), "id": cid, "file": None}
    return {"url": camera_url(s), "id": None, "file": None}


def slot(msg, s):
    """The camera slot a command names, or ValueError."""
    cam = msg.get("cam")
    if not s.cams:
        raise ValueError("this session has no cameras yet")
    if type(cam) is not int or not 0 <= cam < s.cams:
        raise ValueError(f'"cam" is a camera slot of this session, a number from 0 to {s.cams - 1}')
    return cam
