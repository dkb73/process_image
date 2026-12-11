"""A client's start command. One fastpipe at a time: the running session ends first, whoever started it."""
import json

from bridge_parts.cameras.files import unclaim
from bridge_parts.cameras.source import camera_source
from bridge_parts.core.config import MAX_CAMS, SELFCHECK, SELFCHECK_TIMEOUT_S
from bridge_parts.health.selfcheck import selfcheck_done
from bridge_parts.sessions.control import stop_session
from bridge_parts.sessions.session import Session


def start(client, mine, msg):
    """A client's start command; `mine` is the session it has. Returns the session it owns afterwards: the new one;
    `mine` when the command is refused (the client has been told why, and nothing has changed); or None when
    fastpipe could not be started."""
    claims = []                     # uploads this command resolved: kept until the new session holds them
    try:
        return _start(client, mine, msg, claims)
    finally:
        unclaim(claims)


def _start(client, mine, msg, claims):
    try:
        sources = msg.get("sources")
        if sources is not None:
            if not isinstance(sources, list):
                raise ValueError('"sources" is a list with one entry per camera')
            sources = [camera_source(s, claims) for s in sources]
        cams = len(sources) if sources is not None else int(msg.get("cams", 1))
        if not 1 <= cams <= MAX_CAMS:
            raise ValueError(f"one session takes 1 to {MAX_CAMS} cameras, not {cams}")
        zoom = max(0.2, min(1.0, float(msg.get("zoom", 1.0))))
    except (ValueError, TypeError, OverflowError) as e:
        client.send(json.dumps({"event": "error", "message": str(e)}))
        return mine
    return launch(client, cams, zoom, sources, msg.get("record") is not False)


def launch(client, cams, zoom=1.0, sources=None, record=True):
    """Start a session of `cams` cameras that belongs to `client`. Returns it, or None when fastpipe could not be
    started (the client has been told why)."""
    taken = "Another page started the pipeline, so this one was stopped."
    stop_session(taken, by=client)  # one fastpipe at a time: the running session ends, whoever started it
    if SELFCHECK:                   # and the start-up self-check finishes first
        selfcheck_done.wait(SELFCHECK_TIMEOUT_S + 30)
    try:
        new = Session(cams, client, zoom, sources, record=record, photos=True)
        new.launch()
    except (OSError, ValueError, TypeError, OverflowError) as e:
        client.send(json.dumps({"event": "error", "message": str(e)}))
        return None
    stop_session(taken, new, by=client)     # stops a session that another page started in the meantime
    return new
