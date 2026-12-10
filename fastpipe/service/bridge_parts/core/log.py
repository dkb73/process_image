"""The bridge's log (standard error). No camera address may reach it, or a client: no_address blanks them."""
import re
import sys
import time


def log(*a):
    print(time.strftime("%H:%M:%S"), *a, file=sys.stderr, flush=True)


def no_address(text):
    """`text` with every camera address in it blanked. fastpipe and the libraries under it may name one in an error."""
    return re.sub(r"rtsps?://[^\s\"'<>]+", "rtsp://(address hidden)", text)
