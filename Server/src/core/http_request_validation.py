"""Header validation for local HTTP routes that accept JSON."""

import logging

from starlette.requests import Request
from starlette.responses import JSONResponse


logger = logging.getLogger("mcp-for-unity-server")


def validate_local_json_request(request: Request) -> JSONResponse | None:
    """Reject browser origins and non-JSON media types before reading the body."""
    origin = request.headers.get("origin")
    if origin is not None:
        logger.warning("Rejected browser Origin on %s: %r", request.url.path, origin)
        return JSONResponse(
            {"success": False, "error": "Browser Origin is not allowed"},
            status_code=403,
        )

    content_type = request.headers.get("content-type")
    media_type = (content_type or "").partition(";")[0].strip().lower()
    if media_type != "application/json":
        logger.warning(
            "Rejected Content-Type on %s: %r", request.url.path, content_type
        )
        return JSONResponse(
            {"success": False, "error": "Content-Type must be application/json"},
            status_code=415,
        )

    return None
