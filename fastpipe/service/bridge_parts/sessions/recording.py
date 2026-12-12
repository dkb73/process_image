"""FP_RECORD_DB: the bridge writes who was where into PostgreSQL itself, for as long as it runs.

The writing is done by the recorder (fastpipe/recorder/recorder.py), the same code that can run as a program of its
own. As a program it asks the bridge for the presence records and the cameras' states over HTTP; here it is handed
the two functions that hold them, in a thread of its own. So nothing has to be started beside the bridge, and a
database that is slow or away holds up that thread only: the recorder says so in the log and tries again.
"""
import importlib.util
import os
import sys
import threading
import time

from bridge_parts.core.config import HERE, RECORD_DB
from bridge_parts.core.log import log
from bridge_parts.core.state import presence
from bridge_parts.health.readiness import check_session

RECORDER = os.path.join(os.path.dirname(HERE), "recorder", "recorder.py")


def start_recording():
    """Start the recorder's thread when FP_RECORD_DB is set. Ends the bridge when the recorder cannot be loaded: a
    bridge that was told to record and silently does not is worse than one that does not start."""
    if not RECORD_DB:
        return
    try:
        spec = importlib.util.spec_from_file_location("recorder", RECORDER)
        recorder = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(recorder)       # needs psycopg
    except (ImportError, OSError) as e:
        sys.exit(f"FP_RECORD_DB is set, and the recorder cannot be loaded: {type(e).__name__}: {e}. It is "
                 f"{RECORDER} and needs the Python package psycopg (version 3)")

    def record():
        recorder.run(RECORD_DB, presence.records, lambda: check_session(time.monotonic()).get("cameras"),
                     *recorder.settings(), log=log)
    threading.Thread(target=record, daemon=True, name="recorder").start()
    log("who was where is written to PostgreSQL by the bridge itself (FP_RECORD_DB)")
