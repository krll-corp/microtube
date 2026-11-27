import json
from urllib.parse import urlencode, urlsplit
from urllib.request import Request as URLRequest, urlopen

from fastapi import Depends, HTTPException, Request
from fastapi.security import HTTPBearer
from microtube_services import service_headers, service_url

bearer = HTTPBearer(auto_error=False)
COOKIE_NAME = "microtube_token"


def check_origin(request: Request):
    origin = request.headers.get("origin")
    if origin and request.method not in ("GET", "HEAD", "OPTIONS"):
        source = urlsplit(origin)
        if (source.scheme, source.hostname) != (request.url.scheme, request.url.hostname):
            raise HTTPException(403, "Cross-site request rejected")


def user_token(request: Request, authorization=Depends(bearer)):
    if authorization is not None:
        return authorization.credentials
    token = request.cookies.get(COOKIE_NAME)
    if token and request.method not in ("GET", "HEAD", "OPTIONS"):
        if not request.headers.get("origin"):
            raise HTTPException(403, "Origin required for cookie authentication")
        check_origin(request)
    return token


def auth_json(path, headers=None, *, timeout=3):
    request = URLRequest(
        service_url("backend-auth", "http://backend-auth:3034") + path,
        headers={**(headers or {}), **service_headers()},
    )
    try:
        with urlopen(request, timeout=timeout) as response:
            return json.load(response)
    except (OSError, ValueError) as error:
        raise HTTPException(503, "Authentication service unavailable") from error


def channel_profiles(owners=(), id=None, *, handle=None, optional=False):
    query = {"owner": sorted({owner for owner in owners if owner})}
    if id is not None:
        query["id"] = str(id)
    if handle is not None:
        query["handle"] = handle
    if not any(query.values()):
        return {}
    try:
        return auth_json("/channels?" + urlencode(query, doseq=True), timeout=3 if optional else 15)
    except HTTPException:
        if optional:
            return {}
        raise


def require_user(token=Depends(user_token)):
    if token is None:
        raise HTTPException(401, "not logged in", headers={"WWW-Authenticate": "Bearer"})
    login_hash = auth_json("/user", {"Authorization": f"Bearer {token}"})
    if not isinstance(login_hash, str) or len(login_hash) != 64:
        raise HTTPException(401, "not logged in", headers={"WWW-Authenticate": "Bearer"})
    return login_hash
