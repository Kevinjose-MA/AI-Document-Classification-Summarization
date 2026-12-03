"""
Catch-all for unhandled exceptions.

Without this, an unhandled exception is turned into a 500 by Starlette's outermost
ServerErrorMiddleware, which runs *outside* CORSMiddleware. That response has no
Access-Control-Allow-Origin header, so the browser hides it and the frontend only
sees "Network Error". This middleware is registered *inside* CORSMiddleware, so the
generic 500 it returns still carries CORS headers and the UI can show a real message.

What reaches the client: only {"detail": "Internal server error"}. No exception
message, type, stack trace, database detail or configuration value.

What reaches the server log: the exception class, the request method and route
path (no query string, which may carry user input), and the traceback *locations*
(file, line, function). The exception message is deliberately not logged, because
driver/library messages can embed connection strings or user data.

HTTPException and request-validation errors are handled by FastAPI before they get
here, so their status codes and user-facing details are unchanged.
"""
import logging
import traceback

from starlette.responses import JSONResponse

logger = logging.getLogger("ERRORS")

GENERIC_500_BODY = {"detail": "Internal server error"}


def _traceback_locations(exc: BaseException, limit: int = 12) -> str:
    frames = traceback.extract_tb(exc.__traceback__)[-limit:]
    return " <- ".join(f"{f.filename.rsplit('/', 1)[-1].rsplit(chr(92), 1)[-1]}:{f.lineno}:{f.name}"
                       for f in reversed(frames))


class CatchAllExceptionMiddleware:
    """Pure ASGI middleware (no BaseHTTPMiddleware), so streaming/file responses are untouched."""

    def __init__(self, app):
        self.app = app

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        response_started = False

        async def send_wrapper(message):
            nonlocal response_started
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception as exc:  # noqa: BLE001 - this is the last line of defence
            logger.error("Unhandled %s on %s %s | at %s", type(exc).__name__, scope.get("method"),
                         scope.get("path"), _traceback_locations(exc))
            if response_started:
                # Headers are already on the wire; nothing safe can be sent any more.
                return
            response = JSONResponse(GENERIC_500_BODY, status_code=500)
            await response(scope, receive, send)
