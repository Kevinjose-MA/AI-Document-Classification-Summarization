"""
Request body size limit, enforced as raw ASGI middleware.

Starlette parses (and spools) an entire multipart body before a route runs, so a
per-route size check alone cannot stop a client from streaming gigabytes at the
server. This middleware rejects oversized requests up front via Content-Length and
also counts streamed bytes for requests that omit it (chunked transfer).
"""
import json

from app.services.file_validation import MAX_UPLOAD_BYTES, MAX_UPLOAD_MB

# Multipart framing + form fields on top of the file itself.
MAX_REQUEST_BYTES = MAX_UPLOAD_BYTES + 1024 * 1024


class _BodyTooLarge(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(self, app, max_bytes: int = MAX_REQUEST_BYTES):
        self.app = app
        self.max_bytes = max_bytes

    async def _reject(self, send):
        body = json.dumps({"detail": f"Request too large. Maximum upload size is {MAX_UPLOAD_MB:g} MB."}).encode()
        await send({"type": "http.response.start", "status": 413,
                    "headers": [(b"content-type", b"application/json"),
                                (b"content-length", str(len(body)).encode())]})
        await send({"type": "http.response.body", "body": body})

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            return await self.app(scope, receive, send)

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    if int(value) > self.max_bytes:
                        return await self._reject(send)
                except ValueError:
                    return await self._reject(send)

        received = 0
        response_started = False

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _BodyTooLarge()
            return message

        async def tracking_send(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, limited_receive, tracking_send)
        except _BodyTooLarge:
            if not response_started:
                await self._reject(send)
