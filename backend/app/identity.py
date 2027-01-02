"""Signing people in to apps with their hub account.

Apps that declare ``identity_env`` get a secret from the hub. When someone clicks Open, the
hub gives the app (through the URL, after ``#amy-id=``) a token that says who they are,
signed with that secret. The app checks it and starts a session of its own, so each person
sees their own things there and the app's key never reaches the browser.

Token: ``<payload>.<signature>``, both base64url (no padding). The payload is JSON:
``{"v": 1, "aud": <app id>, "sub": <hub user id>, "name": <username>, "role": "admin" |
"member", "iat": <unix time>, "exp": <iat + 120>, "jti": <random>}``; the signature is
HMAC-SHA256 of the payload text with the app's secret. Apps accept a token once, before it
expires.

Access tokens (ADR-0017) carry ``"kind": "access"`` and last 5 minutes: Home sends them as a
bearer token to call an app's API as the person. Apps accept them until they expire.
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

TOKEN_SECONDS = 120
ACCESS_SECONDS = 300


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_in_token(secret: str, app_id: str, user_id: str, username: str, role: str,
                  **extra: object) -> str:  # fmt: skip
    """``extra``: the person's ``prefs`` (AMY-263), so the app has them from the first sign-in."""
    now = int(time.time())
    claims = {**extra, "v": 1, "aud": app_id, "sub": user_id, "name": username, "role": role,
              "iat": now, "exp": now + TOKEN_SECONDS, "jti": secrets.token_hex(12)}  # fmt: skip
    return _sign(secret, claims)


def access_token(secret: str, app_id: str, user_id: str, username: str, role: str,
                 **extra: object) -> str:  # fmt: skip
    """For Home to call the app's API as this person (ADR-0017): kind "access", 5 minutes,
    usable more than once, and it starts no session."""
    now = int(time.time())
    claims = {**extra, "v": 1, "kind": "access", "aud": app_id, "sub": user_id, "name": username,
              "role": role, "iat": now, "exp": now + ACCESS_SECONDS}  # fmt: skip
    return _sign(secret, claims)


def event_token(
    secret: str, app_id: str, kind: str, user_id: str, username: str, **extra: object
) -> str:
    """An account event for an app: ``account-deleted`` (with ``hand_to``), ``account-changed``
    (the person's ``role`` there, ``sign_out``, ``prefs``), ``account-renamed`` (``new_name``)
    or ``devices`` (their phone-sync devices): single use, 5 minutes."""
    now = int(time.time())
    claims = {**extra, "v": 1, "kind": kind, "aud": app_id, "sub": user_id, "name": username,
              "iat": now, "exp": now + ACCESS_SECONDS, "jti": secrets.token_hex(12)}  # fmt: skip
    return _sign(secret, claims)


def read_app_call(token: str, secret_of) -> str | None:
    """The app id an app-call token was signed by, or None.

    Apps that take hub accounts call the hub (``GET /api/people/directory``) with a token
    signed by their own hub secret: ``{"kind": "app-call", "iss": <app id>, "aud": "hub",
    "exp": <at most 2 minutes ahead>}``. ``secret_of(app_id)`` gives that app's secret."""
    payload, _, sig = token.partition(".")
    try:
        claims = json.loads(base64.urlsafe_b64decode(payload + "=" * (-len(payload) % 4)))
        given = base64.urlsafe_b64decode(sig + "=" * (-len(sig) % 4))
    except (ValueError, TypeError):
        return None
    if not isinstance(claims, dict) or claims.get("kind") != "app-call":
        return None
    app_id, exp = claims.get("iss"), claims.get("exp")
    if claims.get("aud") != "hub" or not isinstance(app_id, str) or not isinstance(exp, int):
        return None
    now = time.time()
    if exp < now or exp > now + TOKEN_SECONDS + 30:
        return None
    secret = secret_of(app_id)
    if not secret:
        return None
    want = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return app_id if hmac.compare_digest(want, given) else None


def _sign(secret: str, claims: dict) -> str:
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(sig)}"
