"""The camera list of the standing session, the file FP_CAMERAS names: checked, read and written."""
import json
import os
import stat

from bridge_parts.cameras.source import camera_source
from bridge_parts.cameras.zones import zone_defs
from bridge_parts.core.config import CAMERAS_EDIT, MAX_CAMS


def check_cameras(cams):
    """The entries of a camera list, checked: [{"url": ..., "id": ... or None, "zones": [...]}, ...]. ValueError
    names the entry and says why, and never shows an address."""
    out, ids = [], set()
    for i, c in enumerate(cams):
        try:
            if isinstance(c, dict) and (c.get("clip") is not None or c.get("upload") is not None):
                raise ValueError("a camera list takes rtsp:// cameras only; a clip or an upload is for a client's own session")
            if not isinstance(c, dict) or not isinstance(c.get("url"), str):
                raise ValueError('an entry looks like {"url": "rtsp://...", "id": "gate", "zones": [...]}')
            src = camera_source({"url": c["url"], "id": c.get("id")})
            src["zones"] = zone_defs(c["zones"]) if c.get("zones") is not None else []
            if (src["id"] or str(i)) in ids:
                raise ValueError(f"the id {src['id'] or str(i)!r} is used by another camera (a camera with no id "
                                 "has its place in the list as id)")
        except ValueError as e:
            raise ValueError(f"camera {i}: {e}") from None
        ids.add(src["id"] or str(i))
        out.append(src)
    return out


def load_cameras(path):
    """The camera list of FP_CAMERAS, checked (check_cameras). A list that cannot be used ends the bridge with a
    message that says which entry and why, and never shows an address. With FP_CAMERAS_EDIT the list may be empty
    and the file may be missing: cameras are then added by a client, and the bridge writes the file."""
    least = 0 if CAMERAS_EDIT else 1
    try:
        with open(path, "rb") as f:
            cams = json.loads(f.read().decode("utf-8"))
    except FileNotFoundError as e:
        if CAMERAS_EDIT:
            return []
        raise SystemExit(f"FP_CAMERAS: cannot read {path}: {e.strerror}")
    except OSError as e:
        raise SystemExit(f"FP_CAMERAS: cannot read {path}: {e.strerror}")
    except json.JSONDecodeError as e:
        raise SystemExit(f"FP_CAMERAS: {path} is not JSON (line {e.lineno}, column {e.colno}: {e.msg})")
    except (ValueError, RecursionError):
        raise SystemExit(f"FP_CAMERAS: {path} is not JSON in UTF-8")
    if not isinstance(cams, list) or not least <= len(cams) <= MAX_CAMS:
        raise SystemExit(f"FP_CAMERAS: {path} must hold a list of {least} to {MAX_CAMS} cameras "
                         "(FP_MAX_CAMS sets the limit)")
    try:
        return check_cameras(cams)
    except ValueError as e:
        raise SystemExit(f"FP_CAMERAS: {e}")


def save_cameras(path, cameras):
    """Write a camera list (as check_cameras returns it) to the file FP_CAMERAS names: one camera per line, in the
    form load_cameras reads. The new file takes the place of the old one in one step, so a reader never sees half of
    it; where the folder cannot take a second file (a single file mounted into a container), the file is rewritten
    in place. A new file is readable by its owner only, because addresses can carry passwords; an existing file keeps
    its permissions. OSError when it cannot be written."""
    rows = []
    for c in cameras:
        row = {"url": c["url"]}
        if c["id"]:
            row["id"] = c["id"]
        if c["zones"]:
            row["zones"] = c["zones"]
        rows.append(" " + json.dumps(row))
    data = ("[\n" + ",\n".join(rows) + "\n]\n" if rows else "[]\n").encode()
    try:
        mode = stat.S_IMODE(os.stat(path).st_mode)
    except OSError:
        mode = 0o600
    flags = os.O_WRONLY | os.O_CREAT | os.O_TRUNC

    def write(to):
        fd = os.open(to, flags, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())

    tmp = path + ".tmp"
    try:
        write(tmp)
        os.replace(tmp, path)
    except OSError:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        write(path)


def camera_list(s):
    """The camera list as the standing session `s` holds it now, zones as last set. The caller holds hub."""
    return [{"url": s.urls[i], "id": s.sources[i]["id"], "zones": s.zones.get(i, [])} for i in range(s.cams)]
