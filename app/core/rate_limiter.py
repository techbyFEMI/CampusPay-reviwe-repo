import ipaddress
import time
from collections import OrderedDict, deque
from threading import Lock

from fastapi import HTTPException, Request, status

from app.core.config import settings


def _trusted_proxy_networks():
    networks = []
    for value in settings.trusted_proxy_cidrs:
        try:
            networks.append(ipaddress.ip_network(value.strip(), strict=False))
        except ValueError:
            # Invalid deployment configuration must not make client-supplied
            # forwarding headers trusted.
            continue
    return networks


def _is_trusted_proxy(address: str, networks) -> bool:
    try:
        client_ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return any(client_ip in network for network in networks)


def _client_ip(request: Request, trusted_networks) -> str:
    peer = request.client.host if request.client else "unknown"
    if not _is_trusted_proxy(peer, trusted_networks):
        return peer

    # Walk X-Forwarded-For from the nearest proxy outward. Trusted proxy hops
    # are skipped; the first untrusted address is the originating client.
    forwarded = request.headers.get("x-forwarded-for", "")
    for candidate in reversed(forwarded.split(",")):
        candidate = candidate.strip()
        if not candidate:
            continue
        try:
            ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if not _is_trusted_proxy(candidate, trusted_networks):
            return candidate

    # Cloudflare's header is accepted only when the socket peer is trusted.
    cloudflare_ip = request.headers.get("cf-connecting-ip", "").strip()
    try:
        return str(ipaddress.ip_address(cloudflare_ip))
    except ValueError:
        return peer

class SimpleRateLimiter:
    def __init__(
        self,
        requests_per_minute: int = 10,
        detail: str | None = None,
        max_tracked_clients: int = 10_000,
    ):
        self.requests_per_minute = requests_per_minute
        self.max_tracked_clients = max_tracked_clients
        self.detail = detail or (
            "Too many authentication attempts. Please wait 1 minute before trying again."
        )
        self.history: OrderedDict[str, deque[float]] = OrderedDict()
        self.lock = Lock()
        self.trusted_proxy_networks = _trusted_proxy_networks()

    def __call__(self, request: Request):
        client_ip = _client_ip(request, self.trusted_proxy_networks)
        now = time.monotonic()
        window_start = now - 60

        with self.lock:
            history = self.history.get(client_ip)
            if history is None:
                history = deque()
                self.history[client_ip] = history
            else:
                self.history.move_to_end(client_ip)

            while history and history[0] <= window_start:
                history.popleft()

            if len(history) >= self.requests_per_minute:
                retry_after = max(1, int(history[0] + 60 - now))
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=self.detail,
                    headers={"Retry-After": str(retry_after)},
                )

            history.append(now)
            if len(self.history) > self.max_tracked_clients:
                self.history.popitem(last=False)

login_rate_limiter = SimpleRateLimiter(requests_per_minute=5)
claim_rate_limiter = SimpleRateLimiter(requests_per_minute=5)
lookup_rate_limiter = SimpleRateLimiter(requests_per_minute=15)
order_rate_limiter = SimpleRateLimiter(requests_per_minute=10)
scan_rate_limiter = SimpleRateLimiter(requests_per_minute=20)
analytics_rate_limiter = SimpleRateLimiter(
    requests_per_minute=30,
    detail="Too many analytics requests. Please wait before trying again.",
)
rep_invitation_rate_limiter = SimpleRateLimiter(
    requests_per_minute=12,
    detail="Too many representative setup attempts. Please wait before trying again.",
)
