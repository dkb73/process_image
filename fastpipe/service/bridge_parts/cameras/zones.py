"""Zones: the areas a client, or the camera list, draws on a camera. Checked here, and turned into the control line
for fastpipe."""
import math


def valid_zones(msg):
    """The zones of a zones command that have at least 3 corners (the others are ignored)."""
    return [z for z in msg.get("zones", []) if len(z.get("pts", [])) >= 3][:255]


def zone_defs(zones):
    """The zones of a zones command, or of a camera in the FP_CAMERAS file, checked and tidied: a list of
    {"id": 1 to 255, "pts": [[x, y], ...]} with x and y from 0 to 1, each with its "name" if it has one. This is what
    is kept, shown to clients and turned into the control line. Zones with fewer than 3 corners are left out, as in
    valid_zones. ValueError when `zones` is not such a list."""
    bad = ValueError('"zones" is a list of {"id": 1 to 255, "pts": [[x, y], ...], "name": "Door"}: x and y are '
                     'numbers from 0 to 1, the name is optional')
    if not isinstance(zones, list):
        raise bad
    out = []
    try:
        for z in valid_zones({"zones": zones}):
            if type(z["id"]) is not int or not 1 <= z["id"] <= 255:
                raise bad
            d = {"id": z["id"], "pts": []}
            for x, y in z["pts"][:256]:
                if type(x) not in (int, float) or type(y) not in (int, float) or not math.isfinite(x + y):
                    raise bad
                d["pts"].append([round(min(max(float(x), 0.0), 1.0), 5), round(min(max(float(y), 0.0), 1.0), 5)])
            name = z.get("name")
            if name is not None and not isinstance(name, str):
                raise bad
            if name and name.strip():
                d["name"] = name.strip()[:60]
            out.append(d)
    except (AttributeError, KeyError, TypeError, ValueError, OverflowError):
        raise bad from None
    return out


def zones_line(msg):
    cam = int(msg["cam"])
    zs = valid_zones(msg)
    out = ["Z", str(cam), str(len(zs))]
    for z in zs:
        pts = z["pts"][:256]
        out += [str(int(z["id"])), str(len(pts))]
        for x, y in pts:
            out += [f"{min(max(float(x), 0.0), 1.0):.5f}", f"{min(max(float(y), 0.0), 1.0):.5f}"]
    return " ".join(out)
