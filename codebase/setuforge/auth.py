"""Authentication. Roles come from a VERIFIED token, never from a browser-supplied string.

AUTH_MODE=local     demo users + HS256 tokens signed with APP_SECRET (development/tests)
AUTH_MODE=supabase  Supabase Auth JWTs verified via JWKS (SUPABASE_URL) or SUPABASE_JWT_SECRET; role = app_metadata.role
Unknown/missing role => viewer (least privilege).
"""
from __future__ import annotations

import os
import secrets
import time

import httpx
import jwt

ROLES = ("viewer", "analyst", "approver")
_SECRET = os.environ.get("APP_SECRET") or secrets.token_hex(32)
DEMO_USERS = {  # DEMO ONLY: replace via LOCAL_USERS="email:password:role;..." or use Supabase mode
    "analyst@setuforge.demo": ("analyst-demo", "analyst"),
    "approver@setuforge.demo": ("approver-demo", "approver"),
    "viewer@setuforge.demo": ("viewer-demo", "viewer"),
}


def mode() -> str:
    return os.environ.get("AUTH_MODE") or ("supabase" if os.environ.get("SUPABASE_URL") else "local")


def _local_users() -> dict[str, tuple[str, str]]:
    raw = os.environ.get("LOCAL_USERS")
    if not raw:
        return DEMO_USERS
    return {e: (p, r) for e, p, r in (x.split(":") for x in raw.split(";"))}


def login(email: str, password: str) -> dict:
    if mode() == "supabase":
        base, anon = os.environ["SUPABASE_URL"].rstrip("/"), os.environ["SUPABASE_ANON_KEY"]
        r = httpx.post(f"{base}/auth/v1/token?grant_type=password", headers={"apikey": anon}, json={"email": email, "password": password}, timeout=15)
        if r.status_code != 200:
            raise PermissionError("invalid credentials")
        return dict(access_token=r.json()["access_token"], actor=verify(r.json()["access_token"]))
    u = _local_users().get(email)
    if not u or not secrets.compare_digest(u[0], password):
        raise PermissionError("invalid credentials")
    tok = jwt.encode(dict(sub=email, role=u[1], exp=int(time.time()) + 8 * 3600), _SECRET, algorithm="HS256")
    return dict(access_token=tok, actor=verify(tok))


def verify(token: str) -> dict:
    try:
        if mode() == "supabase":
            claims = _verify_supabase(token)
            role = (claims.get("app_metadata") or {}).get("role", "viewer")
            ident = claims.get("email") or claims["sub"]
        else:
            claims = jwt.decode(token, _SECRET, algorithms=["HS256"])
            role, ident = claims.get("role", "viewer"), claims["sub"]
    except jwt.PyJWTError as e:
        raise PermissionError(f"invalid token: {e.__class__.__name__}")
    return dict(id=ident, role=role if role in ROLES else "viewer", auth_mode=mode())


_jwks = None


def _verify_supabase(token: str) -> dict:
    global _jwks
    secret = os.environ.get("SUPABASE_JWT_SECRET")
    alg = jwt.get_unverified_header(token).get("alg")
    if alg == "HS256" and secret:
        return jwt.decode(token, secret, algorithms=["HS256"], audience="authenticated")
    if _jwks is None:
        _jwks = jwt.PyJWKClient(os.environ["SUPABASE_URL"].rstrip("/") + "/auth/v1/.well-known/jwks.json")
    key = _jwks.get_signing_key_from_jwt(token).key
    return jwt.decode(token, key, algorithms=[alg], audience="authenticated")
