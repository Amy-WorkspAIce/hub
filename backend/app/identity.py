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
"""

import base64
import hashlib
import hmac
import json
import secrets
import time

TOKEN_SECONDS = 120


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def sign_in_token(secret: str, app_id: str, user_id: str, username: str, role: str) -> str:
    now = int(time.time())
    claims = {"v": 1, "aud": app_id, "sub": user_id, "name": username, "role": role,
              "iat": now, "exp": now + TOKEN_SECONDS, "jti": secrets.token_hex(12)}  # fmt: skip
    payload = _b64(json.dumps(claims, separators=(",", ":")).encode())
    sig = hmac.new(secret.encode(), payload.encode(), hashlib.sha256).digest()
    return f"{payload}.{_b64(sig)}"
