"""Centralized Security Guardrails for CutVelo.

1. Per-IP sliding-window rate limiter (auth login/signup/reset & gift codes).
2. SSRF protection blocking private, loopback, link-local & cloud metadata IPs.
3. Strict media-only path scoping for `?token=` query parameters.
4. Strict CORS origin allowlist (replacing wildcard `*`).
"""

from __future__ import annotations

from collections import deque
import ipaddress
import os
import socket
import threading
import time
from urllib.parse import urlsplit


_RL_LOCK = threading.Lock()
_RL_BUCKETS: dict[tuple[str, str], deque[float]] = {}
_RL_MAX_KEYS = 8192


def reset_rate_limits() -> None:
    """Clear all in-memory rate-limit counters (used by tests)."""
    with _RL_LOCK:
        _RL_BUCKETS.clear()


def client_ip(request_obj) -> str:
    """Resolve best client IP from Flask request (works behind ProxyFix)."""
    addr = str(getattr(request_obj, "remote_addr", "") or "").strip()
    if addr:
        return addr.split("%")[0]
    fwd = str(request_obj.headers.get("X-Forwarded-For") or "").split(",")[0].strip()
    return fwd or "unknown"


def check_rate_limit(bucket: str, key: str, limit: int, window_sec: float) -> tuple[bool, int]:
    """Return (allowed, retry_after_sec) using a thread-safe sliding window."""
    if limit <= 0 or window_sec <= 0:
        return True, 0
    now = time.monotonic()
    cutoff = now - float(window_sec)
    bkey = (str(bucket), str(key or "unknown"))
    with _RL_LOCK:
        if len(_RL_BUCKETS) > _RL_MAX_KEYS:
            # Prune expired buckets to bound memory under IP-spray attacks
            stale = [k for k, dq in _RL_BUCKETS.items() if not dq or dq[-1] <= cutoff]
            for k in stale:
                _RL_BUCKETS.pop(k, None)
            if len(_RL_BUCKETS) > _RL_MAX_KEYS:
                _RL_BUCKETS.clear()
        dq = _RL_BUCKETS.get(bkey)
        if dq is None:
            dq = deque()
            _RL_BUCKETS[bkey] = dq
        while dq and dq[0] <= cutoff:
            dq.popleft()
        if len(dq) >= limit:
            retry_after = max(1, int(round((dq[0] + window_sec) - now)))
            return False, retry_after
        dq.append(now)
        return True, 0


def flask_rate_limit(request_obj, jsonify_fn, bucket: str, limit: int, window_sec: float, message: str = ""):
    """Return a Flask 429 tuple if rate-limited, or None if allowed."""
    if os.environ.get("CUTVELO_DISABLE_RATE_LIMIT") == "1":
        return None
    ip = client_ip(request_obj)
    ok, retry = check_rate_limit(bucket, ip, limit=limit, window_sec=window_sec)
    if ok:
        return None
    msg = message or f"Too many attempts. Please wait {retry}s and try again."
    resp = jsonify_fn(ok=False, error=msg, retry_after=retry)
    resp.status_code = 429
    resp.headers["Retry-After"] = str(retry)
    return resp


# ---------- SSRF Protection ----------

_BLOCKED_HOST_EXACT = frozenset({
    "localhost",
    "localhost.localdomain",
    "ip6-localhost",
    "ip6-loopback",
    "metadata.google.internal",
    "metadata.goog",
    "metadata",
    "instance-data",
})
_BLOCKED_HOST_SUFFIXES = (".localhost", ".local", ".internal", ".home.arpa")


def _is_forbidden_ip(ip_obj) -> bool:
    if isinstance(ip_obj, ipaddress.IPv6Address) and ip_obj.ipv4_mapped:
        ip_obj = ip_obj.ipv4_mapped
    return bool(
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_reserved
        or ip_obj.is_multicast
        or ip_obj.is_unspecified
    )


def assert_public_http_url(url: str, resolve_dns: bool = True) -> str:
    """Validate that `url` is a public http(s) URL and does not target private/metadata IPs."""
    raw = str(url or "").strip()
    if not raw:
        raise ValueError("Enter a valid http:// or https:// URL.")
    parsed = urlsplit(raw)
    scheme = (parsed.scheme or "").lower()
    if scheme not in ("http", "https"):
        raise ValueError("Only public http:// and https:// URLs are allowed.")
    host = (parsed.hostname or "").strip().lower().rstrip(".")
    if not host:
        raise ValueError("Enter a valid URL with a public hostname.")
    if host in _BLOCKED_HOST_EXACT or any(host.endswith(sfx) for sfx in _BLOCKED_HOST_SUFFIXES):
        raise ValueError("Local, private, and cloud-metadata URLs are blocked for security.")

    # Direct IP literal check (handles decimal/hex/IPv6/IPv4-mapped literals)
    try:
        ip = ipaddress.ip_address(host.split("%")[0])
    except ValueError:
        ip = None
    if ip is not None:
        if _is_forbidden_ip(ip):
            raise ValueError("Private, loopback, and metadata IP addresses are blocked for security.")
        return raw

    if resolve_dns:
        try:
            infos = socket.getaddrinfo(host, parsed.port or (443 if scheme == "https" else 80), type=socket.SOCK_STREAM)
        except socket.gaierror:
            raise ValueError(f"Could not resolve hostname '{host}'. Check the URL and try again.") from None
        except Exception:
            raise ValueError("Could not validate the URL hostname.") from None
        if not infos:
            raise ValueError(f"Could not resolve hostname '{host}'.")
        for info in infos:
            addr_str = str(info[4][0]).split("%")[0]
            try:
                resolved_ip = ipaddress.ip_address(addr_str)
            except ValueError:
                continue
            if _is_forbidden_ip(resolved_ip):
                raise ValueError("URLs pointing to private, loopback, or internal network addresses are blocked.")
    return raw


# ---------- Media-Only Query Token Scoping ----------

def is_media_query_token_path(path: str) -> bool:
    """Only allow `?token=` query params on GET/HEAD media & download streams, never JSON APIs."""
    p = str(path or "")
    if any(
        p.endswith(sfx)
        for sfx in (
            "/cover",
            "/poster",
            "/video",
            "/audio",
            "/file",
            "/preview",
            "/tiktok-video",
            "/tiktok-pack",
            "/tiktok-caption",
            "/bundle",
            "/post-pack",
        )
    ):
        return True
    if "/thumbnail-options/" in p:
        return True
    if p.startswith("/api/studio/") and "/exports/" in p:
        return True
    if p.startswith("/api/montage/") and ("/frame" in p or "/storyboard" in p or "/video" in p):
        return True
    if p.startswith("/api/transitions/") and ("/video" in p or "/thumb" in p or "/preview" in p):
        return True
    return False


# ---------- Strict CORS Origin Allowlist ----------

_DEFAULT_ALLOWED_ORIGINS = frozenset({
    "https://cutvelo.app",
    "https://www.cutvelo.app",
    "https://relay-cloud-lcl2.onrender.com",
    "capacitor://localhost",
    "ionic://localhost",
})


def allowed_cors_origin(origin: str, request_host_url: str = "") -> str | None:
    """Return `origin` if explicitly trusted for CORS, else None (blocks untrusted websites)."""
    orig = str(origin or "").strip()
    if not orig:
        return None
    if request_host_url and orig == request_host_url.rstrip("/"):
        return orig
    if orig in _DEFAULT_ALLOWED_ORIGINS:
        return orig

    extra = os.environ.get("CUTVELO_ALLOWED_ORIGINS", "")
    if extra:
        allowed_extra = {item.strip().rstrip("/") for item in extra.split(",") if item.strip()}
        if "*" in allowed_extra:
            return orig
        if orig in allowed_extra:
            return orig

    try:
        parsed = urlsplit(orig)
        scheme = (parsed.scheme or "").lower()
        host = (parsed.hostname or "").lower()
    except Exception:
        return None

    # Local PC Desktop webviews & dev loops
    if scheme in ("http", "https") and host in ("127.0.0.1", "localhost"):
        return orig
    # First-party CutVelo subdomains over HTTPS
    if scheme == "https" and (host == "cutvelo.app" or host.endswith(".cutvelo.app")):
        return orig
    return None
