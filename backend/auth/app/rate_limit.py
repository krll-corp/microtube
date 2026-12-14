import os
import time
from hmac import digest
from ipaddress import ip_address, ip_network
from socket import SOCK_STREAM, gaierror, getaddrinfo
from threading import Lock

from fastapi import HTTPException, Request


LIMITS = {
    "register": (int(os.getenv("AUTH_REGISTER_LIMIT", "5")), 15 * 60),
    "register_email": (5, 15 * 60),
    "register_ip": (60, 15 * 60),
    "reset_email": (5, 15 * 60),
    "password_code_ip": (60, 15 * 60),
    "login": (int(os.getenv("AUTH_LOGIN_LIMIT", "20")), 5 * 60),
    "login_ip": (int(os.getenv("AUTH_LOGIN_IP_LIMIT", "60")), 5 * 60),
}
if any(limit <= 0 for limit, _ in LIMITS.values()):
    raise ValueError("Authentication rate limits must be positive")

attempts = None
if os.getenv("MICROTUBE_MODAL_APP"):
    import modal
    attempts = modal.Dict.from_name("microtube-auth-attempts", create_if_missing=True)

counters = {}
counter_lock = Lock()


def from_auth_proxy(peer):
    try:
        return any(address[0] == peer for *_, address in getaddrinfo("frontend-auth", None, type=SOCK_STREAM))
    except gaierror:
        return False


def client_ip(request):
    peer = request.client.host if request.client else ""
    forwarded = request.headers.get("x-microtube-client-ip")
    trusted = getattr(request.state, "auth_client_ip", None)
    if trusted is None and forwarded and from_auth_proxy(peer):
        trusted = forwarded
    try:
        address = ip_address(trusted or peer)
    except ValueError:
        return "unknown"
    if address.version == 6:
        return str(address.ipv4_mapped or ip_network((address, 64), strict=False))
    return str(address)


def limit_ip_attempt(action, request: Request):
    address = client_ip(request)
    if attempts is not None:
        address = digest(os.environ["MICROTUBE_SERVICE_TOKEN"].encode(), address.encode(), "sha256").hex()
    limit_attempt(action, address)


def limit_attempt(action, identity):
    limit, window = LIMITS[action]
    key = (action, identity)
    with counter_lock:
        deadline = (int(time.time()) // window + 1) * window
        previous, slot = counters.get(key, (deadline, 0))
        if previous != deadline:
            slot = 0
        while slot < limit:
            # Each slot can be claimed once, including across rolling deploys.
            claimed = attempts is None or attempts.put((*key, deadline, slot), True, skip_if_exists=True)
            slot += 1
            if claimed:
                counters[key] = (deadline, slot)
                return
        counters[key] = (deadline, limit)

    retry = max(1, deadline - int(time.time()))
    raise HTTPException(429, "Too many attempts.",
                        headers={"Retry-After": str(retry), "Cache-Control": "no-store"})


def prune_attempts():
    with counter_lock:
        now = time.time()
        for key in [key for key, (deadline, _) in counters.items() if deadline <= now]:
            del counters[key]
