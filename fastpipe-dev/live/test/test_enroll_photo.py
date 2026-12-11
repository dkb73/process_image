#!/usr/bin/env python3
"""Tests for a face from a photo, with fake_fastpipe.py in place of the pipeline: no GPU, no camera.

    python3 test_enroll_photo.py

Covered: the service's enroll_photo command (bridge_parts/sessions/photo.py, bridge_parts/web/photo.py) and
fastpipe/service/enroll_photo.py, which sends it. The tests that make a photo into a video need an ffmpeg that encodes
H.264 and are skipped without it. The stand-in pipeline does not open the video and always reports two faces, so what
is covered is the conversation with the service. Not covered: that the real pipeline finds the face of a real photo.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
sys.path.insert(0, os.path.join(HERE, "..", "..", "..", "fastpipe", "service"))
import enroll_photo as ep  # noqa: E402
from bridge_parts.core.config import LABELS  # noqa: E402
from bridge_parts.sessions import photo  # noqa: E402
from test_bridge import GATE, Bridge, event, result, until  # noqa: E402


class Rules(unittest.TestCase):
    def test_pick(self):
        small, big = [0, 0, 10, 10, 1, 0, -1, 0], [0, 0, 30, 30, 2, 0, -1, 0]
        self.assertEqual(photo.pick([small], False), small)
        self.assertEqual(photo.pick([small, big], True), big)
        with self.assertRaises(ValueError):
            photo.pick([], True)
        with self.assertRaises(ValueError):
            photo.pick([small, big], False)

    def test_label_for(self):
        self.assertEqual(photo.label_for("E1", {}), 0)
        self.assertEqual(photo.label_for("E3", {0: "E1", 2: "E2"}), 1)
        self.assertEqual(photo.label_for("E2", {0: "E1", 2: "E2"}), 2)
        with self.assertRaises(ValueError):
            photo.label_for("E1", {k: "x" for k in range(LABELS)})

    def test_photos(self):
        with tempfile.TemporaryDirectory() as d:
            for f in ("E2.PNG", "E1.jpg", "notes.txt"):
                open(os.path.join(d, f), "w").close()
            self.assertEqual(ep.photos([d]), [("E1", os.path.join(d, "E1.jpg")), ("E2", os.path.join(d, "E2.PNG"))])
            with self.assertRaises(SystemExit):
                ep.photos([os.path.join(d, "notes.txt")])


class Command(unittest.TestCase):
    """The enroll_photo command as a client sends it. The upload is any bytes: the stand-in opens no file."""

    def setUp(self):
        self.b = Bridge()

    def tearDown(self):
        text = self.b.close()
        self.assertNotIn("Traceback", text)

    def send(self, v, name, largest=True, **more):
        """Post an upload and send the command for it. Returns the upload's id."""
        up = self.b.upload(b"a video of one photo")[1]["upload"]
        v.raw(json.dumps(dict({"op": "enroll_photo", "upload": up, "name": name, "largest": largest}, **more)))
        return up

    def slot_lines(self, slot):
        """The control lines about one camera slot, without the path of a file."""
        return [" ".join(c.split()[:2] + (["-"] if c.endswith(" -") else [])) if c.startswith("C ") else c
                for c in self.b.controls() if c.split()[:2] in (["C", str(slot)], ["E", str(slot)])]

    def test_no_session_running(self):
        v = self.b.viewer()
        up = self.send(v, "E1")
        m = v.wait(event("photo"), 20)
        self.assertEqual(m, {"event": "photo", "state": "stored", "upload": up, "name": "E1", "label": 0})
        # the service started a session with no cameras for it, which is this client's
        self.assertEqual(v.got(event("ready"))[0]["cams"], 0)
        self.assertEqual((self.b.session()["state"], self.b.session()["cams"]), ("running", 0))
        # the photo was played in slot 0 of the pipeline, stored from there, and the slot emptied
        self.assertEqual(self.slot_lines(0), ["C 0", "E 0 1 0", "C 0 -"])
        self.assertTrue(any(c.startswith("N 0 ") for c in self.b.controls()))   # the name reached the pipeline
        # the client learns the name, and nothing of the slot: no results, no camera events, no enroll answer
        self.assertEqual(len(v.got(event("name", label=0, name="E1"))), 1)
        self.assertEqual(v.got(result()), [])
        self.assertEqual(v.got(event("camera")) + v.got(event("enrolled")), [])
        until(lambda: self.b.uploads() == [])                                  # the upload went with the photo
        # the same person again: the same label. The same face under another name: refused
        self.send(v, "E1")
        self.assertEqual(v.wait(event("photo"), 20)["label"], 0)
        self.send(v, "E2")
        m = v.wait(event("photo"), 20)
        self.assertEqual(m["state"], "refused")
        self.assertIn("another name", m["detail"])
        self.assertEqual(self.b.get("/presence?since=0")[1], [])                # a photo is not a visit
        v.close()                                                               # its owner leaving ends the session
        until(lambda: self.b.session()["state"] == "idle")

    def test_into_a_running_session(self):
        owner = self.b.viewer()
        owner.raw(json.dumps({"op": "start", "sources": [GATE, None]}))
        self.assertEqual(owner.wait(event("ready"))["cams"], 2)                 # not 3: the photo slot is not a camera
        owner.wait(result(0))
        other = self.b.viewer()
        up = self.send(other, "E7")
        m = other.wait(event("photo"), 20)
        self.assertEqual(m, {"event": "photo", "state": "stored", "upload": up, "name": "E7", "label": 0})
        self.assertEqual(self.slot_lines(2), ["C 2", "E 2 1 0", "C 2 -"])       # the slot after the two cameras
        self.assertEqual(other.got(lambda m: m.get("event") != "photo"), [])    # the session is not this client's
        # its owner learns the name, and sees no third camera
        owner.wait(event("name", label=0, name="E7"))
        self.assertEqual(owner.got(result(2)) + owner.got(event("camera", cam=2)) + owner.got(event("enrolled")), [])
        mark = owner.mark()
        owner.wait(result(0))                                                   # and its cameras go on
        self.assertEqual((self.b.session()["state"], self.b.session()["cams"]), ("running", 2))
        self.assertEqual(owner.got(event("stopped"), mark), [])
        # the owner's own photo goes the same way
        self.send(owner, "E7")
        self.assertEqual(owner.wait(event("photo"), 20)["state"], "stored")
        # the owner leaves while another client's photo is looked at: that client is told
        self.send(other, "E7")
        time.sleep(0.5)
        owner.close()
        m = other.wait(event("photo"), 20)
        self.assertEqual((m["state"], m["detail"]), ("refused", "the session ended"))

    def test_refused(self):
        v = self.b.viewer()
        for bad, why in (({"name": " "}, '"name"'), ({"name": 7}, '"name"'), ({"largest": "yes"}, '"largest"'),
                         ({"upload": "0" * 32 + ".mp4"}, "no such upload"), ({"upload": None}, '"upload"')):
            v.raw(json.dumps(dict({"op": "enroll_photo", "upload": "x", "name": "E1"}, **bad)))
            m = v.wait(event("photo"))
            self.assertEqual(m["state"], "refused")
            self.assertIn(why, m["detail"])
        self.assertEqual(self.b.session()["state"], "idle")                     # nothing was started for those
        up = self.send(v, "E1", largest=False)                                  # the stand-in shows two faces
        busy = self.send(v, "E2")                                               # one photo at a time
        m = v.wait(event("photo"))
        self.assertEqual((m["upload"], m["state"]), (busy, "refused"))
        self.assertIn("another photo", m["detail"])
        m = v.wait(event("photo"), 20)
        self.assertEqual((m["upload"], m["state"]), (up, "refused"))
        self.assertIn("2 faces", m["detail"])
        self.assertEqual(self.slot_lines(0), ["C 0", "C 0 -"])                  # played, nothing stored, emptied
        until(lambda: self.b.uploads() == [busy])                               # a refused photo's upload goes too


@unittest.skipUnless(shutil.which("ffmpeg"), "needs ffmpeg")
class WithService(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.dir = tempfile.mkdtemp(prefix="fpphototest")
        cls.photo = os.path.join(cls.dir, "E1001.png")
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "testsrc=size=320x240", "-frames:v", "1",
                        cls.photo], check=True)
        probe = subprocess.run(["ffmpeg", "-v", "error", "-y", "-loop", "1", "-i", cls.photo] + ep.TO_VIDEO
                               + [os.path.join(cls.dir, "probe.mp4")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        if probe.returncode:
            shutil.rmtree(cls.dir)
            raise unittest.SkipTest("this ffmpeg cannot encode H.264")

    @classmethod
    def tearDownClass(cls):
        shutil.rmtree(cls.dir, ignore_errors=True)

    def test_stored_with_one_command(self):
        b = Bridge()
        t0 = int(time.time()) - 1
        try:
            with self.assertRaises(ep.Refused) as e:        # the stand-in shows two faces
                ep.enroll("127.0.0.1", b.port, self.photo, "E1001", False)
            self.assertIn("2 faces", str(e.exception))
            self.assertEqual(ep.enroll("127.0.0.1", b.port, self.photo, "E1001", True), 0)
            control = b.controls()
            self.assertEqual(len([c for c in control if c.startswith("E 0 ") and c.endswith(" 0")]), 1)
            self.assertTrue(any(c.startswith("N 0 ") for c in control))      # the name reached the pipeline
            until(lambda: b.session()["state"] == "idle")       # the session the service started ended with it
            # two photos in one run: the pipeline is started once for both
            two = os.path.join(self.dir, "two")
            os.mkdir(two)
            for name in ("E1001.png", "E1002.png"):
                shutil.copy(self.photo, os.path.join(two, name))
            runs = len([c for c in b.log().splitlines() if " starting " in c])
            self.assertEqual(ep.main(["--bridge", f"http://127.0.0.1:{b.port}", "--largest", two]), 1)
            self.assertEqual(len([c for c in b.log().splitlines() if " starting " in c]), runs + 1)
            time.sleep(3)       # longer than presence.py waits before it finishes a second
            self.assertEqual(b.get(f"/presence?since={t0}")[1], [])     # a photo is not a visit: nothing to record
        finally:
            b.close()

    def test_fixed_camera_list(self):
        b = Bridge(cameras=[{"url": GATE}], video=None)
        try:
            with self.assertRaises(SystemExit) as e:
                ep.main(["--bridge", f"http://127.0.0.1:{b.port}", self.photo])
            self.assertIn("FP_CAMERAS", str(e.exception))
        finally:
            b.close()


class Standing(unittest.TestCase):
    def test_fixed_camera_list(self):
        b = Bridge(cameras=[{"url": GATE}], video=None)
        try:
            v = b.viewer()
            v.wait(event("session"))
            v.raw(json.dumps({"op": "enroll_photo", "upload": "0" * 32 + ".mp4", "name": "E1"}))
            m = v.wait(event("photo"))
            self.assertEqual(m["state"], "refused")
            self.assertIn("FP_CAMERAS", m["detail"])
            self.assertIn(" --counts 1 ", b.log())      # and its pipeline has no slot for photos
        finally:
            b.close()


if __name__ == "__main__":
    unittest.main()
