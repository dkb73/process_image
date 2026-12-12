"""The HTTP handler. Each kind of request is in a file of its own beside this one."""
from http.server import BaseHTTPRequestHandler

from bridge_parts.web.pages import GetRoutes
from bridge_parts.web.people import PeopleRoute
from bridge_parts.web.posts import PostRoutes
from bridge_parts.web.replies import Replies
from bridge_parts.web.search import SearchRoute
from bridge_parts.web.ws_route import SocketRoute


class Handler(Replies, GetRoutes, PostRoutes, PeopleRoute, SearchRoute, SocketRoute, BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
