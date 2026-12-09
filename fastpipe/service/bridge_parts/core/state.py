"""What exists while the bridge runs, shared by all its parts: the presence records, the face store, the clients
and the session. `faces` and `session` are set again while the bridge runs, so other files read them as
state.faces and state.session (or through current()), never as a name imported from here."""
import threading

from presence import Presence

presence = Presence()       # per-second summary of the current session's results, for GET /presence
faces = None                                                        # faces.Faces when FP_DB is set (main)
# Guards what clients are told and what they set: the list of clients, and each session's cameras, zones, names and
# video subscriptions together with the control lines that follow from them (so those reach fastpipe in the order of
# the changes). Held for bookkeeping only, never while something is written to a client or to fastpipe.
hub = threading.RLock()
clients = set()             # every connected WebSocket client

session = None
session_lock = threading.Lock()


def current():
    with session_lock:
        return session
