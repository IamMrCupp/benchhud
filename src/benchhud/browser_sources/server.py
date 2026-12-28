"""The loopback HTTP server behind the OBS Browser sources.

Stdlib only (``http.server``), on its own threads, so it adds no dependency and
never touches the GUI thread. Routes:

* ``/`` — an index of the panel URLs, to copy into OBS.
* ``/panel/<name>`` — one page per panel (:data:`PANELS`), transparent so it
  layers over anything in a scene.
* ``/events/<name>`` — that panel's live feed as Server-Sent Events. SSE is
  one-directional, which is all a display needs, and ``EventSource``
  reconnects on its own when benchhud restarts.
* ``/panel/nowplaying/art`` — the current track's artwork (#251): only the file
  the media player reported, and only if it's an image.
* ``/static/<file>`` — the shared script, stylesheet, the DSEG font and the
  vendored xterm.js. Nothing loads from a CDN, so a page works with the bench
  offline.
* ``/terminal?token=…`` and ``/terminal/events?token=…`` — the terminal page and
  its feed (#194), when a :class:`~benchhud.terminal.TerminalHost` is attached.
  The in-app token may also ``POST /terminal/input`` and ``/terminal/resize``;
  the share token only watches. Posts must come from this origin.
* ``/control/jobs`` — job control for ``benchhud job …`` (#433), when a
  :class:`~benchhud.browser_sources.control.JobControl` is attached. ``GET``
  lists the jobs, ``POST`` creates and selects one, ``POST /control/jobs/select``
  selects one, ``POST /control/jobs/set`` changes a job's fields (#436). Every
  request needs the run's token in an ``Authorization``
  header, and one that carries an ``Origin`` must carry this server's. Replies
  hold the job card's whitelisted fields only.
* ``/control/cameras`` — camera shots for ``benchhud camera …`` (#330), behind
  the same token. ``GET`` lists the cameras and their shot names, ``POST
  /control/cameras/shot`` moves a camera to a saved shot.

The data panels (:data:`PANELS`) and the terminal are switched separately: the
server can run for the terminal alone, and then the panels 404. ``EventSource``
takes an HTTP error as final, so a panel page left open opens a new feed itself
every few seconds until the panels are back (#512, ``panel.js``).

**A page left open reloads itself after an upgrade (#501).** OBS keeps a
Browser source's page loaded across a benchhud restart; the page only reconnects
to its feed. So every page is stamped with :func:`page_build`, a hash of the
files the pages are made of, and every feed opens with a ``build`` event that
carries the running server's. A page that hears a build other than its own
gives up its feed, checks its address is being served, and reloads
(``panel.js``).

**Loopback only, and the Host header must say so.** Binding to ``127.0.0.1``
keeps other machines out; checking ``Host`` keeps out a web page in a local
browser that uses DNS rebinding to reach the port under its own name.
"""

from __future__ import annotations

import hashlib
import json
import logging
import threading
from collections.abc import Callable
from functools import cache
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib.resources import files
from typing import TYPE_CHECKING
from urllib.parse import parse_qs, urlsplit

from benchhud.browser_sources.control import CommandFailed, JobControl, clean_fields
from benchhud.browser_sources.hub import TopicHub

if TYPE_CHECKING:
    from benchhud.terminal.host import TerminalHost

log = logging.getLogger(__name__)

#: Panel name → page title. Each is a page, an SSE topic and a hub topic.
PANELS: dict[str, str] = {
    "meter": "Meter",
    "graph": "Power graph",
    "instrument": "Meter and graph, as one instrument",
    "job": "Job card",
    "nowplaying": "Now playing",
}

HOST = "127.0.0.1"

#: How often an idle SSE stream sends a comment, so a dead client is noticed
#: (the write fails) and its thread exits.
HEARTBEAT_SECONDS = 15.0

_STATIC = {
    "panel.css": ("web/panel.css", "text/css; charset=utf-8"),
    "panel.js": ("web/panel.js", "text/javascript; charset=utf-8"),
    "instrument.js": ("web/instrument.js", "text/javascript; charset=utf-8"),
    "dseg7.ttf": ("fonts/DSEG7Classic-Bold.ttf", "font/ttf"),
    "xterm.js": ("web/vendor/xterm.js", "text/javascript; charset=utf-8"),
    "xterm.css": ("web/vendor/xterm.css", "text/css; charset=utf-8"),
    "addon-fit.js": ("web/vendor/addon-fit.js", "text/javascript; charset=utf-8"),
}

#: Largest keystroke batch or resize body accepted, in bytes. A paste is fine.
MAX_POST_BYTES = 256 * 1024

#: Where a served page carries its build. Every page has this tag; the stamp
#: goes in right after it.
_CHARSET = b'<meta charset="utf-8">'


def _resource(path: str) -> bytes:
    return files("benchhud.resources").joinpath(*path.split("/")).read_bytes()


def _page_files() -> list[str]:
    """Every file a page is made of: the pages, then what they load."""
    pages = [f"web/{name}.html" for name in PANELS] + ["web/terminal.html"]
    return sorted({*pages, *(resource for resource, _ in _STATIC.values())})


@cache
def page_build() -> str:
    """A short hash of the pages and everything they load (#501).

    It changes when a release changes what a page looks like or does, and only
    then: an upgrade that leaves the pages alone doesn't blink them on stream.
    Read once per run. If the files are replaced while benchhud is running (an
    upgrade in place), a page loaded before the restart gets the new files under
    the old stamp, and reloads once more after the restart. Harmless.
    """
    digest = hashlib.sha256()
    for path in _page_files():
        body = _resource(path)
        digest.update(f"{path}\0{len(body)}\0".encode())
        digest.update(body)
    return digest.hexdigest()[:16]


def stamp(page: bytes, build: str) -> bytes:
    """``page`` with the build it was served from written into its head."""
    if _CHARSET not in page:
        raise ValueError("the page has no charset tag to put the build after")
    tag = f'\n<meta name="benchhud-build" content="{build}">'.encode()
    return page.replace(_CHARSET, _CHARSET + tag, 1)


class BrowserSourceServer:
    """Serve :data:`PANELS` from ``hub`` on ``127.0.0.1:port``.

    ``port=0`` picks a free port (tests); :attr:`port` reports the real one.
    :meth:`start` raises ``OSError`` when the port is taken, so the caller can
    say so instead of streaming nothing.
    """

    def __init__(
        self,
        hub: TopicHub,
        port: int,
        *,
        panels: bool = True,
        terminal: TerminalHost | None = None,
        now_playing_art: Callable[[], tuple[bytes, str] | None] | None = None,
        jobs: JobControl | None = None,
    ) -> None:
        self._hub = hub
        #: Job control for ``benchhud job …`` (#433), or None when it's off.
        self.jobs = jobs
        self.panels_enabled = panels
        self.terminal = terminal
        #: The now-playing artwork as (bytes, content type), or None (#251).
        self.now_playing_art = now_playing_art
        #: What the pages are stamped with and the feeds announce (#501).
        self.build = page_build()
        self._requested_port = port
        self._httpd: ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self._stopping = threading.Event()

    @property
    def stopping(self) -> bool:
        return self._stopping.is_set()

    @property
    def port(self) -> int:
        if self._httpd is None:
            return self._requested_port
        return self._httpd.server_address[1]

    @property
    def running(self) -> bool:
        return self._httpd is not None

    @property
    def origin(self) -> str:
        return f"http://{HOST}:{self.port}"

    def url(self, panel: str = "") -> str:
        return f"{self.origin}/panel/{panel}" if panel else f"{self.origin}/"

    def terminal_url(self, token: str) -> str:
        return f"{self.origin}/terminal?token={token}"

    def start(self) -> None:
        if self._httpd is not None:
            return
        httpd = ThreadingHTTPServer((HOST, self._requested_port), _handler_for(self._hub, self))
        httpd.daemon_threads = True
        self._stopping.clear()
        self._httpd = httpd
        self._thread = threading.Thread(
            target=httpd.serve_forever, name="browser-sources", daemon=True
        )
        self._thread.start()
        log.info("browser sources on %s", self.url())

    def stop(self) -> None:
        """Stop serving and release every open event stream (idempotent)."""
        if self._httpd is None:
            return
        self._stopping.set()
        self._hub.wake_all()  # so the SSE threads see it and return
        if self.terminal is not None:
            self.terminal.wake_all()
        self._httpd.shutdown()
        self._httpd.server_close()
        if self._thread is not None:
            self._thread.join(timeout=2.0)
        self._httpd = None
        self._thread = None


#: The longest camera or shot name ``camera shot`` takes. A name, not a paste.
MAX_NAME_CHARS = 200


def _name(body: dict, key: str) -> str:
    """``body[key]`` as a stripped name; ``ValueError`` when it isn't one."""
    value = body.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"{key} must be a name")
    value = value.strip()
    if len(value) > MAX_NAME_CHARS:
        raise ValueError(f"{key} is over {MAX_NAME_CHARS} characters")
    return value


def _shot_request(body: dict) -> tuple[str, str | None]:
    """``(shot, camera or None)`` from a ``/control/cameras/shot`` body (#330).

    Raises ``ValueError`` naming what's wrong: a field it doesn't take, a shot
    that's missing, empty or not text, a camera that's given but isn't a name.
    """
    unknown = sorted(set(body) - {"shot", "camera"})
    if unknown:
        raise ValueError(f"can't take {', '.join(unknown)}; a shot takes shot and camera")
    camera = None if body.get("camera") is None else _name(body, "camera")
    return _name(body, "shot"), camera


def _handler_for(hub: TopicHub, server: BrowserSourceServer) -> type[BaseHTTPRequestHandler]:
    class Handler(_Handler):
        pass

    Handler.hub = hub
    Handler.owner = server
    return Handler


class _Handler(BaseHTTPRequestHandler):
    hub: TopicHub
    owner: BrowserSourceServer
    server_version = "benchhud"

    def log_message(self, format: str, *args) -> None:
        log.debug("browser source: " + format, *args)

    def do_GET(self) -> None:
        if not self._host_ok():
            self.send_error(HTTPStatus.FORBIDDEN, "loopback only")
            return
        path = urlsplit(self.path).path
        panels = self.owner.panels_enabled
        if path.startswith("/control/"):
            self._control("GET", path)
        elif path == "/" and panels:
            self._send(HTTPStatus.OK, "text/html; charset=utf-8", self._index().encode())
        elif path == "/panel/nowplaying/art" and panels:
            art = self.owner.now_playing_art() if self.owner.now_playing_art else None
            if art is None:
                self.send_error(HTTPStatus.NOT_FOUND)
            else:
                self._send(HTTPStatus.OK, art[1], art[0])
        elif path.startswith("/panel/") and path[7:] in PANELS and panels:
            self._send_page(f"web/{path[7:]}.html")
        elif path.startswith("/events/") and path[8:] in PANELS and panels:
            self._stream(path[8:])
        elif path in ("/terminal", "/terminal/events"):
            mode = self._terminal_mode()
            if mode is None:
                self.send_error(HTTPStatus.FORBIDDEN, "bad or missing token")
            elif path == "/terminal":
                self._send_page("web/terminal.html")
            else:
                self._terminal_stream(mode)
        elif path.startswith("/static/") and path[8:] in _STATIC:
            resource, content_type = _STATIC[path[8:]]
            self._send(HTTPStatus.OK, content_type, _resource(resource))
        else:
            self.send_error(HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        path = urlsplit(self.path).path
        if not self._host_ok() or not self._origin_ok():
            self.send_error(HTTPStatus.FORBIDDEN, "loopback only")
            return
        if path.startswith("/control/"):
            self._control("POST", path)
            return
        if path not in ("/terminal/input", "/terminal/resize"):
            self.send_error(HTTPStatus.NOT_FOUND)
            return
        if self._terminal_mode() != "write":
            self.send_error(HTTPStatus.FORBIDDEN, "read-only")
            return
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_POST_BYTES:
            self.send_error(HTTPStatus.REQUEST_ENTITY_TOO_LARGE)
            return
        body = self.rfile.read(length).decode("utf-8", errors="replace")
        terminal = self.owner.terminal
        assert terminal is not None  # a write token implies a terminal
        if path == "/terminal/input":
            terminal.write(body)
        else:
            try:
                size = json.loads(body)
                terminal.resize(int(size["cols"]), int(size["rows"]))
            except (ValueError, KeyError, TypeError):
                self.send_error(HTTPStatus.BAD_REQUEST)
                return
        self.send_response(HTTPStatus.NO_CONTENT)
        self.end_headers()

    def _control(self, method: str, path: str) -> None:
        """Run one job or camera command (#433, #330). The Host check has already passed.

        The token is checked before the path, so a caller without it learns
        nothing about what's here. It's read from a header: the request line is
        what gets logged, and the token is never in it.
        """
        jobs = self.owner.jobs
        if (
            jobs is None
            or not self._origin_ok()
            or not jobs.authorised(self.headers.get("Authorization"))
        ):
            self.send_error(HTTPStatus.FORBIDDEN, "bad or missing token")
            return
        try:
            if (method, path) == ("GET", "/control/jobs"):
                reply = jobs.list_jobs()
            elif (method, path) == ("POST", "/control/jobs"):
                fields = clean_fields(self._json_body())
                if "device" not in fields:
                    raise ValueError("a job needs a device name")
                reply = jobs.create_job(fields)
            elif (method, path) == ("POST", "/control/jobs/select"):
                job_id = self._json_body().get("id")
                if isinstance(job_id, bool) or not isinstance(job_id, int):
                    raise ValueError("select takes a job id, a whole number")
                reply = jobs.select_job(job_id)
                if reply is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"no job #{job_id}"})
                    return
            elif (method, path) == ("POST", "/control/jobs/set"):
                body = self._json_body()
                job_id = body.pop("id", None)
                if isinstance(job_id, bool) or not isinstance(job_id, int):
                    raise ValueError("set takes a job id, a whole number")
                fields = clean_fields(body)
                if not fields:
                    raise ValueError("nothing to set")
                reply = jobs.update_job(job_id, fields)
                if reply is None:
                    self._send_json(HTTPStatus.NOT_FOUND, {"error": f"no job #{job_id}"})
                    return
            elif (method, path) == ("GET", "/control/cameras") and jobs.list_cameras:
                reply = jobs.list_cameras()
            elif (method, path) == ("POST", "/control/cameras/shot") and jobs.go_to_shot:
                shot, camera = _shot_request(self._json_body())
                reply = jobs.go_to_shot(shot, camera)
            else:
                self.send_error(HTTPStatus.NOT_FOUND)
                return
        except ValueError as exc:
            self._send_json(HTTPStatus.BAD_REQUEST, {"error": str(exc)})
        except CommandFailed as exc:
            self._send_json(HTTPStatus(exc.status), {"error": str(exc)})
        except TimeoutError:
            self._send_json(
                HTTPStatus.SERVICE_UNAVAILABLE, {"error": "benchhud didn't answer in time"}
            )
        except Exception:
            # Without this the connection just drops, and the CLI says the app
            # isn't running when it is.
            log.exception("control command %s %s failed", method, path)
            self._send_json(
                HTTPStatus.INTERNAL_SERVER_ERROR, {"error": "benchhud hit an error; see its log"}
            )
        else:
            self._send_json(HTTPStatus.OK, reply)

    def _json_body(self) -> dict:
        """The request body as a JSON object; ``ValueError`` when it isn't one."""
        length = int(self.headers.get("Content-Length") or 0)
        if length > MAX_POST_BYTES:
            raise ValueError("request body is too large")
        body = json.loads(self.rfile.read(length).decode("utf-8", errors="replace") or "{}")
        if not isinstance(body, dict):
            raise ValueError("the body must be a JSON object")
        return body

    def _send_json(self, status: HTTPStatus, payload: dict) -> None:
        self._send(status, "application/json; charset=utf-8", json.dumps(payload).encode())

    def _terminal_mode(self) -> str | None:
        """What this request's token may do with the terminal, if anything."""
        terminal = self.owner.terminal
        if terminal is None:
            return None
        token = parse_qs(urlsplit(self.path).query).get("token", [""])[0]
        return terminal.token_mode(token)

    def _origin_ok(self) -> bool:
        """A browser always sends Origin on a POST; it must be this server."""
        origin = self.headers.get("Origin")
        port = self.owner.port
        return origin is None or origin in {f"http://{HOST}:{port}", f"http://localhost:{port}"}

    def _host_ok(self) -> bool:
        port = self.owner.port
        return self.headers.get("Host", "") in {f"{HOST}:{port}", f"localhost:{port}"}

    def _send(self, status: HTTPStatus, content_type: str, body: bytes) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_page(self, resource: str) -> None:
        """Send a page, stamped with the build it's being served from."""
        page = stamp(_resource(resource), self.owner.build)
        self._send(HTTPStatus.OK, "text/html; charset=utf-8", page)

    def _index(self) -> str:
        rows = "".join(
            f'<li>{title}: <a href="/panel/{name}">{self.owner.url(name)}</a></li>'
            for name, title in PANELS.items()
        )
        return (
            "<!doctype html><meta charset=utf-8><title>benchhud browser sources</title>"
            "<body style='font-family:sans-serif'><h1>benchhud browser sources</h1>"
            f"<p>Add each URL to OBS as a Browser source.</p><ul>{rows}</ul>"
        )

    def _start_stream(self) -> None:
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Cache-Control", "no-store")
        self.send_header("Connection", "keep-alive")
        self.end_headers()
        self.close_connection = True

    def _send_build(self) -> None:
        """Open a feed by saying which build is serving it (#501).

        A named event: a page loaded from a benchhud older than this never
        listens for it, and its ``onmessage`` doesn't see it.
        """
        self.wfile.write(f"event: build\ndata: {self.owner.build}\n\n".encode())
        self.wfile.flush()

    def _terminal_stream(self, mode: str) -> None:
        """Feed a terminal page until it goes away or the server stops."""
        from benchhud.terminal.events import terminal_events

        terminal = self.owner.terminal
        assert terminal is not None
        self._start_stream()
        stopping = lambda: self.owner.stopping  # noqa: E731
        try:
            self._send_build()
            for event in terminal_events(terminal, mode, stopping, HEARTBEAT_SECONDS):
                if self.owner.stopping:
                    break
                if event is None:
                    self.wfile.write(b": ping\n\n")
                else:
                    self.wfile.write(f"data: {json.dumps(event)}\n\n".encode())
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass

    def _stream(self, topic: str) -> None:
        """Send ``topic``'s latest payload now, then each newer one as it lands."""
        self._start_stream()
        version = 0
        try:
            self._send_build()
            while not self.owner.stopping:
                latest, payload = self.hub.wait(topic, version, HEARTBEAT_SECONDS)
                if self.owner.stopping:
                    break
                if latest > version:
                    version = latest
                    self.wfile.write(f"data: {json.dumps(payload)}\n\n".encode())
                else:
                    self.wfile.write(b": ping\n\n")
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError):
            pass  # the source was removed or OBS closed; nothing to clean up
