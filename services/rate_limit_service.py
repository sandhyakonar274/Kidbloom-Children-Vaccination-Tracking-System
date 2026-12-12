"""Simple sliding-window rate limiter for authentication & OTP endpoints."""
import time
from collections import defaultdict, deque
from threading import Lock
from flask import request, current_app

_BUCKETS = defaultdict(deque)
_LOCK = Lock()


def reset_rate_limits():
    """Clear all rate-limit counters (useful in automated tests)."""
    with _LOCK:
        _BUCKETS.clear()


def check_rate_limit(scope, identifier=None, max_requests=None, window_seconds=None):
    """
    Return (allowed: bool, retry_after_seconds: int).
    Bypassed only if RATE_LIMIT_ENABLED is explicitly False.
    """
    if current_app.config.get('RATE_LIMIT_ENABLED') is False:
        return True, 0

    limit = max_requests or int(current_app.config.get('AUTH_RATE_LIMIT_MAX', 15))
    window = window_seconds or int(current_app.config.get('AUTH_RATE_LIMIT_WINDOW', 300))
    ip = request.remote_addr or 'unknown'
    key = f"{scope}:{ip}:{identifier or ''}"
    now = time.time()
    cutoff = now - window

    with _LOCK:
        dq = _BUCKETS[key]
        while dq and dq[0] < cutoff:
            dq.popleft()
        if len(dq) >= limit:
            retry_after = max(1, int(dq[0] + window - now))
            return False, retry_after
        dq.append(now)
    return True, 0
