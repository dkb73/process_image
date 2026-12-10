"""Files played as cameras: the clips in FP_CLIPS and the uploads clients post (POST /upload)."""
import os
import re
import shutil
import stat
import threading

from bridge_parts.core.config import CLIP_NAME, CLIPS, UPLOAD_ID, UPLOADS
from bridge_parts.core.state import current

# Files as cameras. A client names a clip or an upload; the path stays here (fastpipe gets it, nobody else).
uploads_lock = threading.Lock()     # guards the four below; taken before session_lock, never after it
uploads = {}                        # id -> size of each stored upload, oldest first
uploads_busy = 0                    # bodies being received now (they count towards UPLOAD_KEEP)
uploads_claimed = {}                # id -> how many commands have resolved it and not yet handed it to a session
CTRL = re.compile(r"[\x00-\x1f\x7f]")


def file_in(root, name, what):
    """The real path of the plain file `name` in the folder `root`, or ValueError (which never shows a path)."""
    real, base = os.path.realpath(os.path.join(root, name)), os.path.realpath(root)
    try:
        ok = real != base and os.path.commonpath([real, base]) == base and stat.S_ISREG(os.stat(real).st_mode)
    except (OSError, ValueError):
        ok = False
    if not ok:
        raise ValueError(f"no such {what}")
    if CTRL.search(real) or "://" in real:
        raise ValueError(f"this {what} cannot be handed to the pipeline (its path has control characters or ://)")
    return real


def clip_path(name):
    if not isinstance(name, str) or not CLIP_NAME.fullmatch(name):
        raise ValueError('a clip is the name of a file in the clips folder, like {"clip":"door.mp4"}')
    return file_in(CLIPS, name, "clip")


def upload_path(uid):
    if not isinstance(uid, str) or not UPLOAD_ID.fullmatch(uid):
        raise ValueError('an upload is the id POST /upload gave, like {"upload":"<32 hex>.mp4"}')
    return file_in(UPLOADS, uid, "upload")


def uploads_in_use():
    """Ids of the uploads the running session plays, or that a command has resolved for one. The caller holds
    uploads_lock."""
    s = current()
    used = {f["upload"] for f in s.files if f and "upload" in f} if s else set()
    return used | set(uploads_claimed)


def unclaim(ids):
    with uploads_lock:
        for u in ids:
            uploads_claimed[u] = uploads_claimed.get(u, 1) - 1
            if uploads_claimed[u] <= 0:
                del uploads_claimed[u]


def drop_uploads(ids):
    """Delete these uploads, unless a session plays them or a command is about to hand them to one."""
    with uploads_lock:
        used = uploads_in_use()
        for u in ids:
            if u in used:
                continue
            uploads.pop(u, None)
            try:
                os.unlink(os.path.join(UPLOADS, u))
            except OSError:
                pass


def reset_uploads():
    """An empty folder for uploads, readable by this user only: whatever an earlier run left there goes."""
    os.makedirs(UPLOADS, mode=0o700, exist_ok=True)
    os.chmod(UPLOADS, 0o700)
    for name in os.listdir(UPLOADS):
        p = os.path.join(UPLOADS, name)
        try:
            shutil.rmtree(p) if os.path.isdir(p) and not os.path.islink(p) else os.unlink(p)
        except OSError:
            pass
