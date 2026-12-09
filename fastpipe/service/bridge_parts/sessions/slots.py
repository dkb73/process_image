"""What a client sets on a camera slot: its camera and its zones."""
import base64
import json

from bridge_parts.cameras.zones import zones_line
from bridge_parts.core.state import hub, presence
from bridge_parts.sessions.video import video_event


class SlotsPart:
    """The part of Session that attaches cameras to slots and sets their zones."""

    def zone_controls(self, cam, zones):
        """The control lines for the zones of one camera: its Z line, then a ZN line for each zone that has a name
        (fastpipe forgets the names when it gets a Z line). The caller holds hub."""
        self.control(zones_line({"cam": cam, "zones": zones}))
        for z in zones:
            if z.get("name"):
                self.control(f"ZN {cam} {z['id']} {base64.b64encode(z['name'].encode()).decode()}")

    def camera(self, i, url, cam_id=None, file=None):
        """Attach a network camera (or a file: `url` is its path, `file` what clients may see of it) to slot i, or
        detach it (url None): the slot takes pushed frames again. Either way the slot's video subscriptions end,
        because the camera they were for is gone. Returns the file the slot played before."""
        if not 0 <= i < self.cams:
            raise ValueError(f"this session has camera slots 0 to {self.cams - 1}")
        with hub:
            before = self.files[i]
            self.urls[i], self.files[i] = url, file
            self.video_failed.pop(i, None)
            if cam_id:
                self.ids[i] = cam_id
                presence.set_camera(i, cam_id)
            if url is None:
                self.net[i] = None
                self._net_clock()
            gone = self.video.pop(i, ())
            if self.ready:          # before that, the ready handler sends every address
                if gone:
                    self.control(f"V {i} 0")
                self.control(f"C {i} {url or '-'}")
            for c in gone:
                c.send(video_event(i, "off", "the camera in this slot was changed"))
        return before

    def set_zones(self, cam, zones):
        """Replace the zones of camera slot `cam` with these (from zone_defs). The viewers of the standing session
        are sent the definition, so every page can draw the same zones. The caller holds hub."""
        self.zones[cam] = zones
        presence.set_zones(cam, zones)
        if self.ready:              # before that, the ready handler sends them
            self.zone_controls(cam, zones)
        if not self.owner:
            self.send(json.dumps({"event": "zones_set", "cam": cam, "zones": zones}))
