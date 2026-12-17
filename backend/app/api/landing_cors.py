"""CORS for the public website: it may call the waitlist and demo request endpoints, nothing else.

The app's own CORS policy (main.py) allows only the app's origin. This middleware runs
outside it and, for those public paths only, answers the browser's preflight and marks
the response as readable by the website. Every other path is untouched.
"""

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import Response
from starlette.types import ASGIApp, Message, Receive, Scope, Send

# The only paths the website may call.
PUBLIC_PATHS = frozenset({"/api/waitlist", "/api/demo-requests"})


def parse_origins(value: str) -> frozenset[str]:
    """LANDING_ORIGIN as a set: comma-separated, without trailing slashes."""
    return frozenset(origin.strip().rstrip("/") for origin in value.split(",") if origin.strip())


class LandingCORSMiddleware:
    def __init__(self, app: ASGIApp, origins: str) -> None:
        self.app = app
        self.origins = parse_origins(origins)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self.origins or scope["path"].rstrip("/") not in PUBLIC_PATHS:
            await self.app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        origin = headers.get("origin", "")
        if origin not in self.origins:
            await self.app(scope, receive, send)
            return

        cors = {"Access-Control-Allow-Origin": origin, "Vary": "Origin"}
        if scope["method"] == "OPTIONS" and "access-control-request-method" in headers:
            preflight = Response(
                status_code=204,
                headers={
                    **cors,
                    "Access-Control-Allow-Methods": "POST",
                    "Access-Control-Allow-Headers": "Content-Type",
                    "Access-Control-Max-Age": "600",
                },
            )
            await preflight(scope, receive, send)
            return

        async def send_with_cors(message: Message) -> None:
            if message["type"] == "http.response.start":
                response_headers = MutableHeaders(scope=message)
                for key, value in cors.items():
                    response_headers[key] = value
                # The website never sends cookies or auth: never allow credentials for it.
                if "access-control-allow-credentials" in response_headers:
                    del response_headers["access-control-allow-credentials"]
            await send(message)

        await self.app(scope, receive, send_with_cors)
