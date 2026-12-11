"""A face from a photo (the enroll_photo command). The photo arrives as a short video of that one picture, an upload.

fastpipe stores a face only from a camera's video. So every session a client starts has one camera slot more than
its cameras: the photo slot, which is the number after the last camera. The upload is played there, the face found in
it is stored the way a face from a camera is, and the slot is emptied again. Nothing of that slot reaches a client or
GET /presence: not its results, not its camera events, not fastpipe's answer to the enroll. The client that asked gets
one "photo" event with the outcome, so it never names a camera."""
import json
import threading
import time

from bridge_parts.cameras.files import drop_uploads, unclaim
from bridge_parts.core.config import (LABELS, PHOTO_ANSWER_S, PHOTO_LOOK_S, PHOTO_NO_FACE_S, PHOTO_TRIES,
                                      PHOTO_WAIT_S, START_GRACE_S)
from bridge_parts.core.state import hub


def pick(boxes, largest):
    """The face to store out of one result line's boxes ([x1, y1, x2, y2, track, recognised, label, zone, score]).
    ValueError when there is none, or when there are several and `largest` is not set."""
    if not boxes:
        raise ValueError("no face found")
    if len(boxes) > 1 and not largest:
        raise ValueError(f"{len(boxes)} faces found: use a photo of one person, or ask for the largest face")
    return max(boxes, key=lambda b: (b[2] - b[0]) * (b[3] - b[1]))


def label_for(name, names):
    """The label `name` is stored under already, else the lowest one that is free. `names` is label -> name."""
    for label, n in sorted(names.items()):
        if n == name:
            return label
    for label in range(LABELS):
        if label not in names:
            return label
    raise ValueError(f"all {LABELS} labels are in use")


class PhotoPart:
    """The part of Session that stores a face from a photo. One photo at a time. Every method wants hub held, and
    takes it itself where it is called from a thread that does not hold it."""

    def photo_begin(self, client, path, upload, name, largest):
        """Begin storing the face in the upload at `path` under `name`. The outcome goes to `client` as a "photo"
        event (_photo_end). The upload is claimed by the caller and belongs to the photo from here on. ValueError
        when it cannot be begun. The caller holds hub."""
        if self.photo_slot is None:
            raise ValueError("this session has no room for a photo")
        if self.photo:
            raise ValueError("another photo is being stored: wait for its photo event")
        self.photo = {"client": client, "path": path, "upload": upload, "name": name, "largest": largest,
                      "label": None, "online": False, "first": None, "seen": None, "boxes": [], "track": None,
                      "tries": 0, "timer": None}
        if self.ready:
            self._photo_play()
        else:                       # the ready handler plays it (_apply)
            self._photo_timer(START_GRACE_S + PHOTO_WAIT_S, self._photo_late)

    def _photo_play(self):
        """Give the upload to fastpipe as the camera of the photo slot. The caller holds hub."""
        self.control(f"C {self.photo_slot} {self.photo['path']}")
        self._photo_timer(PHOTO_WAIT_S, self._photo_late)

    def _photo_timer(self, seconds, then):
        """Call `then` with hub held in `seconds`, unless the photo is done by then or has set another timer."""
        job = self.photo
        if job["timer"]:
            job["timer"].cancel()

        def fire():
            with hub:
                if self.photo is job and job["timer"] is timer:
                    then()
        timer = job["timer"] = threading.Timer(seconds, fire)
        timer.daemon = True
        timer.start()

    def _photo_late(self):
        """No face was chosen in time."""
        self._photo_end("refused", "no face found" if self.photo["first"] else "the pipeline did not play the photo")

    def _photo_camera(self, line):
        """True when `line` is a camera event of the photo slot, which goes to nobody. Results count only while the
        slot is online: what fastpipe still prints about the photo before this one is not this photo. The caller
        holds hub."""
        try:
            m = json.loads(line)
        except ValueError:
            return False
        if self.photo_slot is None or m.get("cam") != self.photo_slot:
            return False
        job = self.photo
        if job and job["track"] is None:
            job["online"] = m.get("state") == "online"
            job["first"] = job["seen"] = None
            job["boxes"] = []
        return True

    def _photo_result(self, line):
        """One result line of the photo slot. Recognition answers within a second of the first face, and its answer
        says whether the face is known already: so the face is chosen PHOTO_LOOK_S after it was first seen."""
        with hub:
            job = self.photo
            if not job or not job["online"]:
                return
            try:
                boxes = json.loads(line)["b"]
            except (ValueError, KeyError, TypeError):
                return
            now = time.monotonic()
            if job["first"] is None:
                job["first"] = now
            if boxes:
                job["boxes"] = boxes
                if job["seen"] is None:
                    job["seen"] = now
            if job["track"] is not None:
                return              # the face is chosen: fastpipe is storing it
            if job["seen"] is None:
                if now > job["first"] + PHOTO_NO_FACE_S:
                    self._photo_end("refused", "no face found")
            elif now >= job["seen"] + PHOTO_LOOK_S:
                self._photo_store()

    def _photo_store(self):
        """Choose the face and ask fastpipe to store it. The caller holds hub."""
        job = self.photo
        try:
            face = pick(job["boxes"], job["largest"])
            track, known = int(face[4]), int(face[6])
            if known >= 0 and self.names.get(known, job["name"]) != job["name"]:
                raise ValueError(f"this face is already stored under another name (label {known})")
            if job["label"] is None:
                job["label"] = label_for(job["name"], self.names)
        except ValueError as e:
            return self._photo_end("refused", str(e))
        except (IndexError, TypeError):
            return self._photo_end("refused", "the pipeline's result could not be read")
        job["track"] = track
        self.enroll(self.photo_slot, track, job["label"], job["name"])
        self._photo_timer(PHOTO_ANSWER_S, lambda: self._photo_end("refused", "the pipeline did not answer"))

    def _photo_again(self):
        """fastpipe did not store the face: choose it again from the newest result and ask once more."""
        self.photo["track"] = None
        self._photo_store()

    def _photo_answer(self, line):
        """True when `line` is fastpipe's answer to an enroll for the photo slot, which goes to nobody as it is: the
        client that sent the photo gets a "photo" event. `line` has been through _enrolled, which keeps the name and
        the face of one that was stored. The caller holds hub."""
        try:
            m = json.loads(line)
        except ValueError:
            return False
        if self.photo_slot is None or m.get("cam") != self.photo_slot:
            return False
        job = self.photo
        if job and job["track"] is not None and (m.get("track"), m.get("label")) == (job["track"], job["label"]):
            if m.get("event") == "enrolled":
                self._photo_end("stored")
            else:                   # fastpipe stores a face only in a tick that recognised the track
                job["tries"] += 1
                if job["tries"] >= PHOTO_TRIES:
                    self._photo_end("refused", "the pipeline could not store the face (too small, or turned away)")
                else:
                    self._photo_timer(1.0, self._photo_again)
        return True

    def _photo_end(self, state, detail=""):
        """The photo is done: the slot is emptied, the upload deleted, and the client that sent it told. The caller
        holds hub."""
        job, self.photo = self.photo, None
        if not job:
            return
        if job["timer"]:
            job["timer"].cancel()
        if self.alive and self.ready:
            self.control(f"C {self.photo_slot} -")
        m = {"event": "photo", "state": state, "upload": job["upload"], "name": job["name"]}
        if state == "stored":
            m["label"] = job["label"]
        else:
            m["detail"] = detail
        job["client"].send(json.dumps(m))
        unclaim([job["upload"]])
        drop_uploads([job["upload"]])
