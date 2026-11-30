"""Local HTTP fixtures for the two rehearsal desks."""
import argparse
import os
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass
from http.client import HTTPConnection, HTTPException, RemoteDisconnected
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from threading import Event, Lock, Thread
from unittest.mock import patch
from urllib.parse import urlsplit

from score.web.navigation import preview_url
from tests.support import Browser, ScoreFixture


SEATS = ("a", "b")
HOP_HEADERS = {"connection", "keep-alive", "proxy-authenticate", "proxy-authorization",
               "te", "trailer", "transfer-encoding", "upgrade"}


def forward_headers(headers):
    removed = HOP_HEADERS | {"host", "content-length", "server", "date"}
    for value in headers.get_all("Connection", ()):
        removed.update(part.strip().lower() for part in value.split(","))
    return [(key, value) for key, value in headers.items() if key.lower() not in removed]


class RelayHandler(BaseHTTPRequestHandler):
    def forward(self):
        link = self.server
        if not link.reachable.is_set() or link.target is None:
            self.send_error(503, "Fixture link is down")
            return
        count = int(self.headers.get("Content-Length", "0"))
        body = self.rfile.read(count) if count else None
        upstream = HTTPConnection("127.0.0.1", link.target.port, timeout=4)
        try:
            upstream.request(self.command, self.path, body, dict(forward_headers(self.headers)))
            with upstream.getresponse() as result:
                status = result.status
                headers = forward_headers(result.headers)
                payload = result.read()
        except (OSError, HTTPException):
            self.send_error(502, "Fixture upstream did not answer")
            return
        finally:
            upstream.close()
        if self.command == "POST" and link.discard(self.path, status):
            self.close_connection = True
            return
        self.send_response(status)
        for name, value in headers:
            self.send_header(name, value)
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    do_GET = forward
    do_POST = forward

    def log_request(self, code="-", size="-"):
        pass


class Link(ThreadingHTTPServer):
    def __init__(self):
        self.target = None
        self.reachable = Event()
        self.reachable.set()
        self._lock = Lock()
        self._drop = None
        self.last_dropped = None
        super().__init__(("127.0.0.1", 0), RelayHandler)

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.server_port}"

    def drop_next_post(self, path, status=None):
        """Suppress one matching response after reading it from the app."""
        with self._lock:
            self._drop = (urlsplit(path).path, status)
            self.last_dropped = None

    def discard(self, path, status):
        with self._lock:
            if self._drop is None:
                return False
            wanted_path, wanted_status = self._drop
            matches_status = 200 <= status < 300 if wanted_status is None else status == wanted_status
            if urlsplit(path).path != wanted_path or not matches_status:
                return False
            self._drop = None
            self.last_dropped = (path, status)
            return True


@contextmanager
def open_link():
    with Link() as link:
        thread = Thread(target=link.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            yield link
        finally:
            link.shutdown()
            thread.join()


class SeatFixture(ScoreFixture):
    def __init__(self, seat, peer_origin):
        self.environment = {"WANGXI_SEAT": seat, "WANGXI_PEER_URL": peer_origin}

    def start(self):
        with patch.dict(os.environ, self.environment):
            super().start()


@dataclass(frozen=True)
class RehearsalLab:
    issuer: ScoreFixture
    seats: dict
    browsers: dict
    peer_links: dict

    def browser(self, seat):
        return Browser(self.browsers[seat].server_port)

    def set_connected(self, connected):
        for link in self.peer_links.values():
            if connected:
                link.reachable.set()
            else:
                link.reachable.clear()


@contextmanager
def rehearsal_lab():
    with ExitStack() as stack:
        issuer = stack.enter_context(ScoreFixture())
        peers = {seat: stack.enter_context(open_link()) for seat in SEATS}
        browsers = {seat: stack.enter_context(open_link()) for seat in SEATS}
        seats = {}
        for seat, other in (("a", "b"), ("b", "a")):
            desk = stack.enter_context(SeatFixture(seat, peers[other].origin))
            seats[seat] = desk
            peers[seat].target = desk
            browsers[seat].target = desk
        yield RehearsalLab(issuer, seats, browsers, peers)


def require(response, expected):
    status, page = response
    if status != expected:
        raise AssertionError(f"expected HTTP {expected}, got {status}: {page.content}")
    return page


def smoke():
    with rehearsal_lab() as lab:
        issuer = lab.issuer.browser()
        path = preview_url(lab.issuer.work().number, "1", "1")
        preview = require(issuer.get(path), 200)
        form = preview.forms["publish-form"]
        signed = require(issuer.post(form.action, form.hidden), 201)
        original = signed.nodes["edition-link"]["href"]
        a, b = lab.browser("a"), lab.browser("b")
        for browser in (a, b):
            require(browser.get(original), 404)
        for link in lab.peer_links.values():
            require(Browser(link.server_port).get("/"), 200)
        lab.set_connected(False)
        for link in lab.peer_links.values():
            require(Browser(link.server_port).get("/"), 503)
        require(b.get("/"), 200)
        desk_page = require(a.get(path), 200)
        desk_form = desk_page.forms["publish-form"]
        front = lab.browsers["a"]
        front.drop_next_post(desk_form.action, 201)
        try:
            a.post(desk_form.action, desk_form.hidden)
        except RemoteDisconnected:
            pass
        else:
            raise AssertionError("browser received the response selected for suppression")
        if front.last_dropped != (desk_form.action, 201):
            raise AssertionError("the expected downstream status was not observed")
        number = lab.seats["a"].scalar("SELECT number FROM editions")
        lab.seats["a"].restart()
        recovered = require(a.get(f"/edition?number={number}"), 200)
        require(b.get(f"/edition?number={number}"), 404)
        if recovered.cells != preview.cells or recovered.revision != preview.revision:
            raise AssertionError("the recovered score differs from the frozen rehearsal grid")
        lab.set_connected(True)
        for link in lab.peer_links.values():
            require(Browser(link.server_port).get("/"), 200)
        print(f"定稿 {number} 的 {len(recovered.columns)} 拍在甲席重开后仍可读，乙席没有该次签存。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("mode", choices=("smoke", "open"))
    mode = parser.parse_args().mode
    if mode == "smoke":
        smoke()
        return
    with rehearsal_lab() as lab:
        print("定稿台", lab.issuer.browser().origin)
        for seat, link in lab.browsers.items():
            print(f"席 {seat}", link.origin)
        while True:
            try:
                command = input("up / down / restart-a / restart-b / quit > ").strip()
            except EOFError:
                break
            if command in ("up", "down"):
                lab.set_connected(command == "up")
            elif command in ("restart-a", "restart-b"):
                lab.seats[command[-1]].restart()
            elif command == "quit":
                break


if __name__ == "__main__":
    main()
