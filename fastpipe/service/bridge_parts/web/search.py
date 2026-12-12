"""GET /search/people/<employee ID or part of a name>: the dashboard's way to the person search.

The person search (fastpipe/recorder/person_search.py) is a program of its own that reads the recorder's database. It
listens on this machine only and answers no page that came from another address, so a page the bridge served cannot
ask it. The bridge passes the request on as it came, ?day= included, and the answer back, status and all.

Off unless FP_SEARCH is set: then every request is answered 503 {"error": "search_unavailable"}. The bridge has no
login, so with FP_SEARCH set whoever can reach its port can ask where a person was.
"""
import json
import re
import urllib.error
import urllib.request

from bridge_parts.core.config import SEARCH, SEARCH_TIMEOUT_S
from bridge_parts.core.log import log

# what is passed on: one path piece, still percent-encoded, and a plain query. Nothing that could name another place
ASKED = re.compile(r"/search(/people/[A-Za-z0-9%._~!$'()*+,;=:@-]+(?:\?[A-Za-z0-9=&_.-]*)?)")
ANSWER_MAX = 4 << 20        # bytes of an answer read at most (2000 stays are about 400 kB). A cut one does not parse


class SearchRoute:
    """The part of Handler that answers GET /search/..."""

    def _search(self):
        if not SEARCH:
            return self._json(503, {"error": "search_unavailable"})
        m = ASKED.fullmatch(self.path)
        if not m:
            return self._json(400, {"error": "invalid_search"})
        try:
            try:
                r = urllib.request.urlopen(SEARCH + m.group(1), timeout=SEARCH_TIMEOUT_S)
            except urllib.error.HTTPError as e:     # 400, 404, 409, 503: answers of the search, passed on as they are
                r = e
            with r:
                status, answer = r.status, json.loads(r.read(ANSWER_MAX))
        except (OSError, ValueError) as e:          # not running, too slow, or not the person search at all
            log("the person search did not answer:", type(e).__name__)      # no path: it holds a name
            return self._json(503, {"error": "search_unavailable"})
        return self._json(status, answer)
