"""HTTPS opener whose current socket can be closed from another thread."""

from __future__ import annotations

import http.client
import socket
import ssl
import threading
import urllib.error
import urllib.request
from typing import Any


class TransferCancelled(Exception):
    """The in-flight socket was closed because the caller cancelled."""


class SocketGate:
    def __init__(self) -> None:
        self.aborted = False
        self._sock: socket.socket | None = None
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self.aborted = False
            self._sock = None

    def adopt(self, sock: socket.socket | None) -> None:
        with self._lock:
            self._sock = sock
            aborted = self.aborted
        if aborted and sock is not None:
            close_socket(sock)

    def abort(self) -> None:
        with self._lock:
            self.aborted = True
            sock = self._sock
        if sock is not None:
            close_socket(sock)


def close_socket(sock: socket.socket) -> None:
    try:
        sock.shutdown(socket.SHUT_RDWR)
    except OSError:
        pass
    try:
        sock.close()
    except OSError:
        pass


class _TrackingHTTPSConnection(http.client.HTTPSConnection):
    def __init__(self, *args: Any, gate: SocketGate, **kwargs: Any) -> None:
        self._gate = gate
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        if self._gate.aborted:
            raise OSError("cancelled")
        http.client.HTTPConnection.connect(self)
        self._gate.adopt(self.sock)
        if self._gate.aborted:
            raise OSError("cancelled")
        hostname = self._tunnel_host or self.host
        self.sock = self._context.wrap_socket(self.sock, server_hostname=hostname)
        self._gate.adopt(self.sock)


class _TrackingHTTPConnection(http.client.HTTPConnection):
    def __init__(self, *args: Any, gate: SocketGate, **kwargs: Any) -> None:
        self._gate = gate
        super().__init__(*args, **kwargs)

    def connect(self) -> None:
        if self._gate.aborted:
            raise OSError("cancelled")
        super().connect()
        self._gate.adopt(self.sock)


class _TrackingHTTPSHandler(urllib.request.HTTPSHandler):
    def __init__(self, gate: SocketGate, context: ssl.SSLContext) -> None:
        super().__init__(context=context)
        self._gate = gate

    def https_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        gate = self._gate
        context = self._context

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):  # type: ignore[no-untyped-def]
            kwargs["context"] = context
            return _TrackingHTTPSConnection(host, timeout=timeout, gate=gate, **kwargs)

        return self.do_open(factory, req)


class _TrackingHTTPHandler(urllib.request.HTTPHandler):
    def __init__(self, gate: SocketGate) -> None:
        super().__init__()
        self._gate = gate

    def http_open(self, req: urllib.request.Request):  # type: ignore[no-untyped-def]
        gate = self._gate

        def factory(host, timeout=socket._GLOBAL_DEFAULT_TIMEOUT, **kwargs):  # type: ignore[no-untyped-def]
            return _TrackingHTTPConnection(host, timeout=timeout, gate=gate, **kwargs)

        return self.do_open(factory, req)


class _GuardedResponse:
    """Turns a closed socket during ``read`` into ``TransferCancelled``."""

    def __init__(self, response: Any, http: AbortableHttp) -> None:
        self._response = response
        self._http = http

    def __enter__(self) -> _GuardedResponse:
        return self

    def __exit__(self, *args: object) -> Any:
        return self._response.__exit__(*args)

    def read(self, *args: Any) -> bytes:
        try:
            return self._response.read(*args)
        except TransferCancelled:
            raise
        except Exception as exc:
            if self._http.cancelled or self._http._gate.aborted:
                raise TransferCancelled() from exc
            raise

    def __getattr__(self, name: str) -> Any:
        return getattr(self._response, name)


class AbortableHttp:
    """One shared opener. ``abort`` closes whatever request is inside ``open``."""

    def __init__(self) -> None:
        self._gate = SocketGate()
        self.cancelled = False
        self._lock = threading.Lock()

    def resume(self) -> None:
        """Allow the next request after a previous cancel."""
        with self._lock:
            self.cancelled = False
        self._gate.reset()

    def abort(self) -> None:
        with self._lock:
            self.cancelled = True
        self._gate.abort()

    def open(
        self,
        request: urllib.request.Request,
        *,
        timeout: float,
        context: ssl.SSLContext,
    ) -> Any:
        with self._lock:
            if self.cancelled:
                raise TransferCancelled()
        self._gate.reset()
        opener = urllib.request.build_opener(
            _TrackingHTTPHandler(self._gate),
            _TrackingHTTPSHandler(self._gate, context),
        )
        try:
            response = opener.open(request, timeout=timeout)
        except TransferCancelled:
            raise
        except Exception as exc:
            if self.cancelled or self._gate.aborted:
                raise TransferCancelled() from exc
            raise
        return _GuardedResponse(response, self)


_ACTIVE = AbortableHttp()


def active_http() -> AbortableHttp:
    return _ACTIVE


def open_abortable(
    request: urllib.request.Request,
    *,
    timeout: float,
    context: ssl.SSLContext,
) -> Any:
    return _ACTIVE.open(request, timeout=timeout, context=context)
