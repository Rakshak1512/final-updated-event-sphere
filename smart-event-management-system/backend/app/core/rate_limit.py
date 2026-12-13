"""
Serverless-safe distributed rate limiting for EventSphere.

Supports:
1. Redis/Upstash storage via SlowAPI when RATE_LIMIT_STORAGE_URI is configured.
2. Firestore atomic fixed-window counters (`_rate_limits` collection) as a
   serverless-safe distributed fallback across Vercel instances when no Redis
   URL is provided.
"""
from datetime import datetime, timedelta, timezone
import hashlib
import logging
import time
from typing import Callable

from fastapi import Depends, HTTPException, Request, status
from google.cloud.firestore import Transaction, transactional
from slowapi import Limiter

from app.core.config import settings
from app.dependencies import get_client_ip

logger = logging.getLogger("app.rate_limit")

_storage_uri = (getattr(settings, "RATE_LIMIT_STORAGE_URI", "") or "").strip() or "memory://"

limiter = Limiter(
    key_func=get_client_ip,
    default_limits=[f"{settings.RATE_LIMIT_PER_MINUTE}/minute"],
    storage_uri=_storage_uri,
)


def _check_firestore_rate_limit(scope: str, identifier: str, max_requests: int, window_seconds: int) -> bool:
    """
    Atomically increment a distributed fixed-window counter in Firestore.
    Returns True if allowed, False if rate limit exceeded.
    """
    from app.core.firebase import get_firestore_db

    now_ts = int(time.time())
    bucket = now_ts // max(1, window_seconds)
    raw_key = f"{scope}:{identifier}:{bucket}"
    doc_id = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()[:40]

    db = get_firestore_db()
    doc_ref = db.collection("_rate_limits").document(doc_id)
    expires_at = datetime.now(timezone.utc) + timedelta(seconds=window_seconds * 2)

    @transactional
    def _increment_txn(txn: Transaction) -> bool:
        snap = doc_ref.get(transaction=txn)
        if snap.exists:
            data = snap.to_dict() or {}
            current = int(data.get("count", 0))
            if current >= max_requests:
                return False
            txn.update(doc_ref, {"count": current + 1, "updated_at": datetime.now(timezone.utc)})
            return True
        txn.set(
            doc_ref,
            {
                "scope": scope,
                "count": 1,
                "bucket": bucket,
                "expires_at": expires_at,
                "updated_at": datetime.now(timezone.utc),
            },
        )
        return True

    txn = db.transaction()
    if isinstance(txn, Transaction):
        return _increment_txn(txn)
    return True


def rate_limit_dep(scope: str, max_requests: int = 10, window_seconds: int = 60) -> Callable:
    """FastAPI dependency enforcing distributed rate limiting per client IP & route scope."""
    def _dependency(request: Request):
        if getattr(settings, "APP_ENV", "").strip().lower() == "test":
            return
        client_ip = get_client_ip(request)
        try:
            allowed = _check_firestore_rate_limit(scope, client_ip, max_requests, window_seconds)
        except Exception as e:
            # Never crash legitimate requests if rate-limit backend is mocked or temporarily unreachable
            logger.warning("Distributed rate limit check skipped (%s): %s", scope, e)
            return

        if not allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Too many requests. Please wait a moment before trying again.",
                headers={"Retry-After": str(window_seconds)},
            )

    return _dependency
