"""Faces and names: storing a track's face (enroll), dropping it (forget), and the faces kept in the database."""
import base64
import json
import math
import struct

from bridge_parts.core import state
from bridge_parts.core.log import log
from bridge_parts.core.state import presence


def combine(rows):
    """One gallery row for several faces of one person: the mean of their embeddings, at length 1 again, so that
    one dot product with it is the cosine similarity to the person. `rows` are gallery rows (512 half floats)."""
    total = [0.0] * 512
    for row in rows:
        for i, v in enumerate(struct.unpack("<512e", row)):
            if math.isfinite(v):
                total[i] += v
    norm = math.sqrt(sum(v * v for v in total))
    if not norm:
        return rows[0]
    return struct.pack("<512e", *(v / norm for v in total))


def name_line(label, name):
    """The control line that gives fastpipe the name to write beside a face. Never logged."""
    return f"N {label} {base64.b64encode(name.encode()).decode()}"


class EnrollPart:
    """The part of Session that gives faces to fastpipe and keeps the names that go with them."""

    def load_faces(self):
        """Give fastpipe every stored face, and the clients their names. Runs when fastpipe is ready, and once
        more if the database answers only after that. The caller holds hub."""
        if state.faces is None:
            return
        for label, name, row in state.faces.rows():
            self.control(f"G {label} {base64.b64encode(row).decode()}")
            self.control(name_line(label, name))
            self.names[label] = name
            presence.set_name(label, name)
            self.send(json.dumps({"event": "name", "label": label, "name": name}))

    def _enrolled(self, line):
        """fastpipe stored a face, or gave up on it. The name that came with the request counts from now on, or is
        dropped, and a stored face is kept in the database when there is one. Returns the name event for the
        viewers, if there is a name, and the line to pass on: fastpipe's without the face itself ("emb", "img"),
        which goes to the database and to nobody else. The caller holds hub."""
        try:
            m = json.loads(line)
            key = (int(m["cam"]), int(m["track"]), int(m["label"]))
        except (ValueError, KeyError, TypeError):
            return None, None       # not passed on as it is: it may hold a face
        emb, img = m.pop("emb", None), m.pop("img", None)
        w, h = m.pop("img_w", 0), m.pop("img_h", 0)
        line = json.dumps(m, separators=(",", ":"))
        name = self.enrolling.pop(key, None)
        join = key in self.combining
        self.combining.discard(key)
        if m.get("event") != "enrolled":
            return None, line
        presence.drop(key[2], False)        # a row that was forgotten holds somebody again
        if not name:
            return None, line
        if join:
            try:
                row = base64.b64decode(emb, validate=True)
                rgb = base64.b64decode(img, validate=True) if img and type(w) is int and type(h) is int else None
            except (ValueError, TypeError):
                row = rgb = None
            c = self.combined.get(name)
            if row and len(row) == 1024 and c and c["label"] != key[2]:
                # One more face of a person who has a row: the row becomes the mean of all of them, and the row
                # fastpipe just wrote was only the way to get this face's embedding out of it.
                c["rows"] = (c["rows"] + [row])[-32:]
                mean = combine(c["rows"])
                self.control(f"G {c['label']} {base64.b64encode(mean).decode()}")
                self.control(f"G {key[2]} -")
                presence.drop(key[2])       # the track carries the emptied row until its next check: no name
                if state.faces is not None:
                    state.faces.save(c["label"], name, mean, *c["pic"])
                m["into"], m["combined"] = c["label"], len(c["rows"])
                return None, json.dumps(m, separators=(",", ":"))
            if row and len(row) == 1024:
                self.combined[name] = {"label": key[2], "rows": [row], "pic": (rgb, w, h)}
        self.names[key[2]] = name
        self.control(name_line(key[2], name))
        presence.set_name(key[2], name)     # the name GET /presence reports for this person
        if state.faces is not None:
            try:
                row = base64.b64decode(emb, validate=True)
                rgb = base64.b64decode(img, validate=True) if img and type(w) is int and type(h) is int else None
            except (ValueError, TypeError):
                row = rgb = None
            if not row:
                log("this fastpipe does not report the face it stored: the face is not kept. Build fastpipe again")
            elif not state.faces.save(key[2], name, row, rgb, w, h):
                log(f"the face for label {key[2]} is not kept: {state.faces.status()['detail'] or 'not a gallery row'}")
        return json.dumps({"event": "name", "label": key[2], "name": name}), line

    def enroll(self, cam, track, label, name, join=False):
        """Ask fastpipe to store the face of a track under `label`. The name is kept until fastpipe answers: it
        counts only if the face was stored (_enrolled). The caller holds hub."""
        if name:
            self.enrolling[(cam, track, label)] = name
            if join:
                self.combining.add((cam, track, label))
            while len(self.enrolling) > 256:        # requests fastpipe never answered
                del self.enrolling[next(iter(self.enrolling))]
        self.control(f"E {cam} {track} {label}")

    def forget(self, label):
        """Drop the face stored under `label`: from fastpipe (a track that carries the name loses it at its next
        check, within a few seconds), from the names, and from the database. The caller holds hub."""
        if self.alive and self.ready:
            self.control(f"G {label} -")
            self.control(f"N {label} -")
        self.names.pop(label, None)
        self.combined = {n: c for n, c in self.combined.items() if c["label"] != label}
        presence.drop(label)                # a track may carry the label a little longer: a face with no name
        if state.faces is not None:
            state.faces.forget(label)
        self.send(json.dumps({"event": "name", "label": label, "name": None}))
