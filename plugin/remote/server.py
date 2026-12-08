"""HTTP transport for the remote-control API.

Requests are handled on the Qt event loop, so every handler runs on the GUI thread and
may touch QGIS objects directly. POST /rpc takes JSON-RPC 2.0 (a single request or a
batch); plain GET routes serve things that are awkward as JSON, such as PNG
screenshots; GET /events keeps the connection open and streams what happens as
Server-Sent Events. Every request must carry the bearer token, either as an
``Authorization`` header or as ``?access_token=`` for clients that cannot set headers.
"""

from __future__ import annotations

import hmac
import json
import traceback
from collections import deque
from typing import Any, Callable, Dict, Tuple
from urllib.parse import parse_qs, urlsplit

from qgis.PyQt.QtCore import QObject, QTimer
from qgis.PyQt.QtNetwork import QHostAddress, QTcpServer

from plugin.utils.debug_logger import log_info, log_warning

# A scenario with embedded images can run to tens of megabytes.
MAX_BODY_BYTES = 64 * 1024 * 1024
MAX_HEADER_BYTES = 64 * 1024
# Events kept for clients that reconnect or poll.
EVENT_BACKLOG = 1000
# A comment line on idle streams, so clients and proxies see the connection alive.
KEEPALIVE_MS = 15000

REASONS = {
    200: "OK",
    400: "Bad Request",
    401: "Unauthorized",
    404: "Not Found",
    413: "Payload Too Large",
    421: "Misdirected Request",
    431: "Request Header Fields Too Large",
    500: "Internal Server Error",
}


class RpcError(Exception):
    """An error a handler reports to the caller as a JSON-RPC error object."""

    def __init__(self, message: str, code: int = -32000, data: Any = None):
        super().__init__(message)
        self.code = code
        self.data = data


RpcHandler = Callable[[Dict[str, Any]], Any]
# A GET handler takes the query parameters and returns (content type, body).
RouteHandler = Callable[[Dict[str, str]], Tuple[str, bytes]]


class _Subscription:
    """What ``_handle`` answers to GET /events: keep the connection and stream to it,
    first replaying the events after ``since`` when the client gave one."""

    def __init__(self, since: int | None) -> None:
        self.since = since


class RemoteControlServer(QObject):
    def __init__(self, port: int, token: str, parent: QObject | None = None):
        super().__init__(parent)
        self.port = port
        self._token = token.encode()
        self._methods: dict[str, RpcHandler] = {}
        self._routes: dict[str, RouteHandler] = {}
        self._buffers: dict[Any, bytearray] = {}
        self._subscribers: set = set()
        self._sequence = 0
        self._backlog: deque[tuple[int, str, Any, bytes]] = deque(maxlen=EVENT_BACKLOG)
        self._keepalive = QTimer(self)
        self._keepalive.setInterval(KEEPALIVE_MS)
        self._keepalive.timeout.connect(self._ping)
        self._server = QTcpServer(self)
        self._server.newConnection.connect(self._accept)
        self.register("events.poll", self._poll)

    def register(self, name: str, handler: RpcHandler) -> None:
        self._methods[name] = handler

    def unregister(self, name: str) -> None:
        self._methods.pop(name, None)

    def route(self, path: str, handler: RouteHandler) -> None:
        self._routes[path] = handler

    def method_names(self) -> list[str]:
        return sorted(self._methods)

    def start(self) -> bool:
        if not self._server.listen(QHostAddress(QHostAddress.SpecialAddress.LocalHost), self.port):
            #: Why listening failed, for the Settings tab (a port in use, say).
            self.error = self._server.errorString()
            log_warning(f"Remote control: cannot listen on 127.0.0.1:{self.port}: {self.error}")
            return False
        log_info(f"Remote control listening on 127.0.0.1:{self.port}", methods=len(self._methods))
        return True

    def stop(self) -> None:
        self._server.close()
        self._keepalive.stop()
        for socket in [*self._buffers, *self._subscribers]:
            socket.abort()
        self._buffers.clear()
        self._subscribers.clear()

    # -- events -----------------------------------------------------------------------

    def publish(self, event: str, data: Any) -> int:
        """Send an event to every GET /events subscriber and keep it for ``events.poll``
        and for clients that reconnect. Returns its id, which only ever grows."""
        self._sequence += 1
        payload = json.dumps(data, ensure_ascii=False, default=str)
        frame = f"id: {self._sequence}\nevent: {event}\ndata: {payload}\n\n".encode()
        self._backlog.append((self._sequence, event, data, frame))
        for socket in list(self._subscribers):
            socket.write(frame)
        return self._sequence

    def _missed(self, since: int) -> bool:
        """Whether events after ``since`` have already dropped out of the backlog."""
        return bool(self._backlog) and since < self._backlog[0][0] - 1

    def _poll(self, params: dict) -> dict:
        """``events.poll``: the events after ``since``. Without ``since`` it returns none,
        only the latest id to poll from. ``missed`` means some were dropped, so the
        client should read the scenario again."""
        if params.get("since") is None:
            return {"events": [], "last": self._sequence, "missed": False}
        since = int(params["since"])
        events = [
            {"id": seq, "event": event, "data": data} for seq, event, data, _frame in self._backlog if seq > since
        ]
        return {"events": events, "last": self._sequence, "missed": self._missed(since)}

    def _subscribe(self, socket, since: int | None) -> None:
        self._buffers.pop(socket, None)
        self._subscribers.add(socket)
        socket.write(
            b"HTTP/1.1 200 OK\r\n"
            b"Content-Type: text/event-stream; charset=utf-8\r\n"
            b"Cache-Control: no-cache\r\n"
            b"Connection: keep-alive\r\n\r\n"
            b"retry: 2000\n\n"
        )
        if since is not None:
            if self._missed(since):
                oldest = self._backlog[0][0]
                socket.write(f'event: missed\ndata: {{"since": {since}, "oldest": {oldest}}}\n\n'.encode())
            for seq, _event, _data, frame in self._backlog:
                if seq > since:
                    socket.write(frame)
        if not self._keepalive.isActive():
            self._keepalive.start()

    def _ping(self) -> None:
        for socket in list(self._subscribers):
            socket.write(b": keepalive\n\n")
        if not self._subscribers:
            self._keepalive.stop()

    # -- requests ---------------------------------------------------------------------

    def _accept(self) -> None:
        while self._server.hasPendingConnections():
            socket = self._server.nextPendingConnection()
            self._buffers[socket] = bytearray()
            socket.readyRead.connect(lambda s=socket: self._read(s))
            socket.disconnected.connect(lambda s=socket: self._forget(s))

    def _forget(self, socket) -> None:
        self._buffers.pop(socket, None)
        self._subscribers.discard(socket)
        socket.deleteLater()

    def _read(self, socket) -> None:
        buffer = self._buffers.get(socket)
        if buffer is None:
            return
        buffer += bytes(socket.readAll())
        head_end = buffer.find(b"\r\n\r\n")
        if head_end < 0:
            if len(buffer) > MAX_HEADER_BYTES:
                self._finish(socket, 431, *_json_body({"error": "request headers too large"}))
            return

        request_line, *header_lines = bytes(buffer[:head_end]).decode("latin-1").split("\r\n")
        parts = request_line.split(" ")
        if len(parts) != 3:
            self._finish(socket, 400, *_json_body({"error": "malformed request line"}))
            return
        verb, target, _version = parts
        headers = {}
        for line in header_lines:
            name, _, value = line.partition(":")
            headers[name.strip().lower()] = value.strip()

        try:
            length = int(headers.get("content-length") or 0)
        except ValueError:
            self._finish(socket, 400, *_json_body({"error": "bad Content-Length"}))
            return
        if length > MAX_BODY_BYTES:
            self._finish(socket, 413, *_json_body({"error": f"body over {MAX_BODY_BYTES} bytes"}))
            return
        body_start = head_end + 4
        if len(buffer) - body_start < length:
            return  # the rest of the body is still on its way
        body = bytes(buffer[body_start : body_start + length])
        response = self._handle(verb, target, headers, body)
        if isinstance(response, _Subscription):
            self._subscribe(socket, response.since)
        else:
            self._finish(socket, *response)

    def _handle(self, verb: str, target: str, headers: dict, body: bytes) -> tuple[int, str, bytes] | _Subscription:
        url = urlsplit(target)
        query = {key: values[-1] for key, values in parse_qs(url.query).items()}

        # A DNS-rebinding page reaches 127.0.0.1 under its own host name; refuse it.
        host = headers.get("host", "").rsplit(":", 1)[0].strip("[]")
        if host not in ("127.0.0.1", "localhost", "::1"):
            return (421, *_json_body({"error": f"unexpected Host header {host!r}"}))
        if not self._authorized(headers, query):
            return (401, *_json_body({"error": "missing or wrong bearer token"}))

        if verb == "POST" and url.path == "/rpc":
            try:
                request = json.loads(body)
            except ValueError as exc:
                return (200, *_json_body(_rpc_error(None, -32700, f"parse error: {exc}")))
            if isinstance(request, list):
                return (200, *_json_body([self._call(item) for item in request]))
            return (200, *_json_body(self._call(request)))

        if verb == "GET" and url.path == "/events":
            since = query.get("since") or headers.get("last-event-id") or ""
            return _Subscription(int(since) if since.isdigit() else None)

        route = self._routes.get(url.path)
        if verb == "GET" and route is not None:
            try:
                content_type, payload = route(query)
            except RpcError as exc:
                return (400, *_json_body({"error": str(exc)}))
            except Exception as exc:
                log_warning(f"Remote control GET {url.path} failed: {exc!r}")
                return (500, *_json_body({"error": str(exc), "traceback": traceback.format_exc()}))
            return 200, content_type, payload

        return (404, *_json_body({"error": f"no route for {verb} {url.path}"}))

    def _authorized(self, headers: dict, query: dict) -> bool:
        scheme, _, supplied = headers.get("authorization", "").partition(" ")
        if scheme.lower() != "bearer":
            supplied = query.get("access_token", "")
        return bool(self._token) and hmac.compare_digest(supplied.encode(), self._token)

    def _call(self, request: Any) -> dict:
        if not isinstance(request, dict) or not isinstance(request.get("method"), str):
            return _rpc_error(None, -32600, "a request is an object with a string 'method'")
        request_id = request.get("id")
        handler = self._methods.get(request["method"])
        if handler is None:
            return _rpc_error(request_id, -32601, f"unknown method {request['method']!r}")
        params = request.get("params") or {}
        if not isinstance(params, dict):
            return _rpc_error(request_id, -32602, "params must be an object")
        try:
            result = handler(params)
        except RpcError as exc:
            return _rpc_error(request_id, exc.code, str(exc), exc.data)
        except KeyError as exc:
            return _rpc_error(request_id, -32602, f"missing parameter {exc}")
        except Exception as exc:
            log_warning(f"Remote control {request['method']} failed: {exc!r}")
            return _rpc_error(request_id, -32000, str(exc) or repr(exc), traceback.format_exc())
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    def _finish(self, socket, status: int, content_type: str, payload: bytes) -> None:
        self._buffers.pop(socket, None)
        head = (
            f"HTTP/1.1 {status} {REASONS.get(status, '')}\r\n"
            f"Content-Type: {content_type}\r\n"
            f"Content-Length: {len(payload)}\r\n"
            "Connection: close\r\n\r\n"
        )
        socket.write(head.encode("latin-1") + payload)
        socket.disconnectFromHost()


def _json_body(value: Any) -> tuple[str, bytes]:
    return "application/json", json.dumps(value, ensure_ascii=False, default=str).encode("utf-8")


def _rpc_error(request_id: Any, code: int, message: str, data: Any = None) -> dict:
    error: dict[str, Any] = {"code": code, "message": message}
    if data is not None:
        error["data"] = data
    return {"jsonrpc": "2.0", "id": request_id, "error": error}
