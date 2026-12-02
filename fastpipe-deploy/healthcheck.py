#!/usr/bin/env python3
"""Container health check: exit 0 when the bridge's GET /readyz answers 200, else 1.

It prints why, so `docker inspect --format '{{json .State.Health}}' <container>` shows the failed checks.
Standard library only. FP_PORT and FP_HOST are the bridge's own variables.
"""
import json
import os
import sys
import urllib.error
import urllib.request

host = os.environ.get("FP_HOST", "127.0.0.1")
if host in ("", "0.0.0.0"):
    host = "127.0.0.1"
url = f"http://{host}:{os.environ.get('FP_PORT', '8765')}/readyz"
# never through a proxy, whatever http_proxy says
opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
try:
    with opener.open(url, timeout=8) as r:
        r.read()
    print("ready")
    sys.exit(0)
except urllib.error.HTTPError as e:
    try:
        checks = json.loads(e.read())["checks"]
        print("not ready:", "; ".join(f"{name}: {c.get('detail')}" for name, c in checks.items() if not c.get("ok")))
    except (ValueError, KeyError, AttributeError):
        print(f"not ready: HTTP {e.code}")
except Exception as e:      # refused, timed out, reset, not HTTP
    print(f"no answer from {url}: {e}")
sys.exit(1)
