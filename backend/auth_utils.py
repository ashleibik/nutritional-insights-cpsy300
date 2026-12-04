"""
Phase 3: shared auth helpers (Seksan)

Every protected endpoint (/api/insights, /api/recipes, /api/auth/me) uses this
file to check the caller's token. Habin's data_bp.py imports from here too.

How the token works:
  1. After a successful login (email/password or GitHub), create_token() makes a
     JWT (JSON Web Token): a small JSON payload such as {"name": ..., "email": ...}
     plus an expiry time, signed with JWT_SECRET.
  2. The frontend keeps the token and sends it on every request as
     Authorization: Bearer <token>.
  3. get_current_user() checks the signature and the expiry. Only the server
     knows JWT_SECRET, so a token that was faked or edited fails the check.

Settings (Function App > Environment variables, never in the repo):
  JWT_SECRET         long random string, e.g. python -c "import secrets; print(secrets.token_hex(32))"
  JWT_EXPIRES_HOURS  optional, default 24

Usage in another blueprint:
    from auth_utils import get_current_user, unauthorized

    user = get_current_user(req)
    if user is None:
        return unauthorized()
"""

import json
import os
from datetime import datetime, timedelta, timezone

import azure.functions as func
import jwt  # PyJWT

JWT_ALGORITHM = "HS256"


def _secret():
    # Read when needed rather than at import time, so a missing setting gives a
    # clear error on the first request instead of breaking every function.
    return os.environ["JWT_SECRET"]


def create_token(user, extra_claims=None, expires_in=None):
    """Sign a JWT for a user dict with id, name, email and provider."""
    now = datetime.now(timezone.utc)
    if expires_in is None:
        expires_in = timedelta(hours=float(os.getenv("JWT_EXPIRES_HOURS", "24")))
    payload = {
        "sub": user["id"],                       # who the token belongs to
        "name": user.get("name", ""),
        "email": user.get("email", ""),
        "provider": user.get("provider", "email"),
        "iat": now,                              # issued at
        "exp": now + expires_in,                 # expires at
    }
    if extra_claims:
        payload.update(extra_claims)
    return jwt.encode(payload, _secret(), algorithm=JWT_ALGORITHM)


def decode_token(token):
    """Return the token's payload, or None if it is missing, faked, edited or expired."""
    if not token:
        return None
    try:
        # algorithms=[...] is required: it stops an attacker from switching the
        # token to "alg": "none" or a different algorithm.
        return jwt.decode(token, _secret(), algorithms=[JWT_ALGORITHM])
    except jwt.InvalidTokenError:  # bad signature, expired, malformed, ...
        return None


def get_current_user(req: func.HttpRequest):
    """Return {id, name, email, provider} for a valid Bearer token, else None."""
    header = req.headers.get("Authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer":
        return None
    claims = decode_token(token.strip())
    # Only login tokens have "sub"; the short-lived GitHub "state" token does not
    # use this function, but checking "purpose" keeps the two from being mixed up.
    if not claims or "sub" not in claims or claims.get("purpose"):
        return None
    return {
        "id": claims["sub"],
        "name": claims.get("name", ""),
        "email": claims.get("email", ""),
        "provider": claims.get("provider", "email"),
    }


def json_error(message, status):
    """Standard error body agreed with the team: {"error": "..."}."""
    return func.HttpResponse(
        json.dumps({"error": message}), status_code=status, mimetype="application/json"
    )


def unauthorized(message="Login required"):
    return json_error(message, 401)
