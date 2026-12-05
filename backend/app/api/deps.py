import hmac

from fastapi import Header, HTTPException, Query, status

from app.config import get_settings


def require_api_key(x_api_key: str | None = Header(default=None),
                    api_key: str | None = Query(default=None, include_in_schema=False)) -> str:
    """Simple shared-secret auth. The query parameter is only for <iframe>/<img> file previews."""
    expected = get_settings().api_key
    supplied = x_api_key or api_key or ""
    if not expected or not hmac.compare_digest(supplied.encode(), expected.encode()):
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Invalid or missing API key")
    return "api-key-user"
