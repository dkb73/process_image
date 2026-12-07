#!/usr/bin/env python3
"""Tests for fastpipe/service/enroll_photo.py, with fake_fastpipe.py in place of the pipeline: no GPU, no camera.

    python3 test_enroll_photo.py

The tests that make a photo into a video need an ffmpeg that encodes H.264 and are skipped without it. The stand-in
pipeline does not open the video and always reports two faces, so what is covered is the conversation with the
service. Not covered: that the real pipeline finds the face of a real photo.
"""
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
from test_bridge import GATE, Bridge  # noqa: E402


class Rules(unittest.TestCase):
    def test_pick(self):
        small, big = [0, 0, 10, 10, 1, 0, -1, 0], [0, 0, 30, 30, 2, 0, -1, 0]
        self.assertEqual(ep.pick([small], False), small)
        self.assertEqual(ep.pick([small, big], True), big)
        with self.assertRaises(ep.Refused):
            ep.pick([], True)
        with self.assertRaises(ep.Refused):
            ep.pick([small, big], False)

    def test_label_for(self):
        self.assertEqual(ep.label_for("E1", {}), 0)
        self.assertEqual(ep.label_for("E3", {0: "E1", 2: "E2"}), 1)
        self.assertEqual(ep.label_for("E2", {0: "E1", 2: "E2"}), 2)
        with self.assertRaises(ep.Refused):
            ep.label_for("E1", {k: "x" for k in range(ep.LABELS)})

    def test_photos(self):
        with tempfile.TemporaryDirectory() as d:
            for f in ("E2.PNG", "E1.jpg", "notes.txt"):
                open(os.path.join(d, f), "w").close()
            self.assertEqual(ep.photos([d]), [("E1", os.path.join(d, "E1.jpg")), ("E2", os.path.join(d, "E2.PNG"))])
            with self.assertRaises(SystemExit):
                ep.photos([os.path.join(d, "notes.txt")])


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

    def test_stored_with_the_page_s_command(self):
        b = Bridge()
        t0 = int(time.time()) - 1
        try:
            with self.assertRaises(ep.Refused) as e:        # the stand-in shows two faces
                ep.enroll("127.0.0.1", b.port, self.photo, "E1001", False)
            self.assertIn("2 faces", str(e.exception))
            self.assertEqual(ep.enroll("127.0.0.1", b.port, self.photo, "E1001", True), 0)
            with open(b.ctl) as f:
                control = f.read().splitlines()
            self.assertEqual(len([c for c in control if c.startswith("E 0 ") and c.endswith(" 0")]), 1)
            self.assertTrue(any(c.startswith("N 0 ") for c in control))      # the name reached the pipeline
            self.assertEqual(ep.main(["--bridge", f"http://127.0.0.1:{b.port}", "--largest", self.photo]), 0)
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


if __name__ == "__main__":
    unittest.main()
