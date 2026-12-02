"""Keep report progress streaming with the installed Starlette gzip version."""
from starlette.middleware.gzip import GZipMiddleware


class ReportGZipMiddleware(GZipMiddleware):
    """Only bypass gzip for the known report SSE route; retain other compression.

    Older Starlette versions buffer small SSE chunks until gzip finishes. An
    explicit route exception avoids private responder APIs and dependency changes.
    Query strings are separate from ASGI's path, so refresh/filter requests match.
    """

    async def __call__(self, scope, receive, send):
        if scope["type"] == "http" and scope.get("path", "").rstrip("/") == "/reports/attainment/stream":
            return await self.app(scope, receive, send)
        return await super().__call__(scope, receive, send)
