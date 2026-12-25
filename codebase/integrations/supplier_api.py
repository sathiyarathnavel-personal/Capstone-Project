"""Supplier API read client: bounded retries, honours Retry-After, logs every attempt. Reads only - never replays writes."""
from __future__ import annotations

import time

import httpx


def read_capacity(base_url: str, supplier_id: str, max_attempts: int = 3, sleep=time.sleep, max_wait_s: float = 10.0) -> dict:
    attempts = []
    for n in range(1, max_attempts + 1):
        t0 = time.time()
        try:
            r = httpx.get(f"{base_url.rstrip('/')}/suppliers/{supplier_id}/capacity", timeout=10)
        except httpx.HTTPError as e:
            attempts.append(dict(attempt=n, error=e.__class__.__name__, ms=int((time.time() - t0) * 1000)))
            sleep(min(2 ** n * 0.2, max_wait_s))
            continue
        attempts.append(dict(attempt=n, status=r.status_code, retry_after=r.headers.get("Retry-After"), ms=int((time.time() - t0) * 1000)))
        if r.status_code == 200:
            return dict(ok=True, data=r.json(), attempts=attempts)
        if r.status_code == 429 or r.status_code >= 500:
            wait = float(r.headers.get("Retry-After") or 2 ** n * 0.2)
            sleep(min(wait, max_wait_s))
            continue
        break
    return dict(ok=False, data=None, attempts=attempts, error="retries exhausted or non-retryable")
