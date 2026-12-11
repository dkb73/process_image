"""Session: one run of fastpipe. Here is what a session knows; what it does is in the files beside this one."""
import queue
import threading
import time

from bridge_parts.core.config import PIPE_SLOTS
from bridge_parts.core.state import presence
from bridge_parts.sessions.enroll import EnrollPart
from bridge_parts.sessions.output import OutputPart
from bridge_parts.sessions.photo import PhotoPart
from bridge_parts.sessions.process import ProcessPart
from bridge_parts.sessions.slots import SlotsPart
from bridge_parts.sessions.video import VideoPart


class Session(ProcessPart, OutputPart, VideoPart, EnrollPart, PhotoPart, SlotsPart):
    """One run of fastpipe and its camera pipes. Only one exists at a time (one GPU). It belongs to the client that
    started it, or to nobody: that is the standing session (FP_CAMERAS), which every client watches and which gets a
    new Session each time fastpipe is started again."""

    def __init__(self, cams, owner, zoom=1.0, sources=None, prev=None, fresh=True, record=True, photos=False):
        self.cams = cams
        # `photos` (the sessions clients start): fastpipe gets one slot more, which no client sees, to play a photo
        # in (photo.py). `slots` is how many fastpipe has
        self.photo_slot = cams if photos and cams < PIPE_SLOTS else None
        self.slots = cams + (self.photo_slot is not None)
        self.photo_tag = None if self.photo_slot is None else '{"cam":%d,' % self.photo_slot
        self.photo = None           # the photo being stored (photo_begin)
        self.record = record        # False (start's "record": false): nothing of it reaches GET /presence, and
                                    # /readyz does not list its cameras. A photo that is stored is not a visit
        self.owner = owner          # the Client that started it and gets its output; None: every client gets it
        self.zoom = zoom
        self.sources = sources
        # per camera slot: its network address (None = frames are pushed over the WebSocket), the id to report it
        # under, and the last state fastpipe reported for a network camera
        self.urls = [None] * cams       # an rtsp:// address or, for a clip or an upload, its real path (never shown)
        self.files = [None] * cams      # for those: {"clip": name} or {"upload": id}, which is what clients may see
        self.video_failed = {}          # camera slot -> why fastpipe cannot draw its video
        self.ids = [str(i) for i in range(cams)]
        self.net = [None] * cams
        self.t_net = None           # since when at least one network camera has been online
        for i, s in enumerate(sources or []):
            if s:
                self.urls[i] = s["url"]
                self.files[i] = s.get("file")
                self.ids[i] = s["id"] or str(i)
        # what clients set. A run of the standing session takes the zones and the video subscriptions over from the
        # run before it (`prev`); the names go, because fastpipe has forgotten the faces they were given to.
        self.zones = prev.zones if prev else {}     # camera slot -> its zones as last set (zone_defs)
        self.video = prev.video if prev else {}     # camera slot -> the clients that take its video
        self.names = {}                             # label -> the name given with an enroll that succeeded
        self.enrolling = {}                         # (cam, track, label) -> name: fastpipe has not answered yet
        self.combining = set()                      # those of them whose face joins the person's other faces
        self.combined = {}                          # name -> {"label", "rows", "pic"}: the faces behind one gallery row
        self.restarts = prev.restarts + 1 if prev else 0
        self.t_next = None          # standing session: fastpipe is down until then (monotonic), because of `why`
        self.why = ""
        if prev is None and fresh and record:
            presence.reset()        # a new session: its seconds start empty
            for i, cid in enumerate(self.ids):
                presence.set_camera(i, cid)
        self.alive = False          # fastpipe runs and was not told to stop
        self.gone = False           # another session took this one's place (the camera list was changed): whatever
                                    # this fastpipe still prints is about cameras the slots no longer mean
        self.quit = False           # stop() was called
        self.ready = False
        self.proc = None
        self.done = threading.Event()       # fastpipe has exited and its last line has been dealt with
        self.ctl = queue.Queue()            # control lines on their way to fastpipe
        self.bad_pieces = 0
        # for GET /readyz (monotonic seconds)
        self.t_start = time.monotonic()
        self.t_in = 0.0             # last frame handed to fastpipe
        self.t_wait = None          # first frame of the current run of input that no result has followed yet
        self.t_first = None         # first result line from fastpipe
        self.t_out = None           # last result line from fastpipe
        self.frames_in = 0
        self.results_out = 0
        self.queues = [queue.Queue() for _ in range(self.slots)]
        self.paths = []
