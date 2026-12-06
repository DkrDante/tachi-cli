"""Shared HTTP server bits for the reader and the phone web app."""
from __future__ import annotations

import ssl
import sys
from http.server import ThreadingHTTPServer

# Clients (especially iOS Safari, which pre-opens speculative connections) routinely
# drop sockets mid-request. That's normal, not an error worth a traceback.
_DISCONNECTS = (ConnectionResetError, BrokenPipeError, ConnectionAbortedError, TimeoutError, ssl.SSLError)


class QuietThreadingHTTPServer(ThreadingHTTPServer):
    daemon_threads = True

    def handle_error(self, request, client_address):
        if isinstance(sys.exc_info()[1], _DISCONNECTS):
            return
        super().handle_error(request, client_address)


class QuietTLSServer(QuietThreadingHTTPServer):
    """HTTPS. The TLS handshake runs in the request's own thread, so one slow or
    broken client can't hold up the others."""

    def __init__(self, addr, handler, ctx: ssl.SSLContext):
        self.ctx = ctx
        super().__init__(addr, handler)

    def finish_request(self, request, client_address):
        request.settimeout(20)
        try:
            tls = self.ctx.wrap_socket(request, server_side=True)
        except (ssl.SSLError, OSError):
            return  # plain-http request on the https port, untrusted cert, dropped connection...
        tls.settimeout(120)
        try:
            self.RequestHandlerClass(tls, client_address, self)
        finally:
            try:
                tls.close()
            except OSError:
                pass
