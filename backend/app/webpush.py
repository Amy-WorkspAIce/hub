"""Real browser push for the suite's notifications (AMY-282).

Home registers a service worker and asks the browser for a push subscription with the hub's
VAPID public key; the subscription (the push service's address and the browser's keys) is kept
with the person's one notification setting. When a notification goes out (now, after quiet
hours, or in the digest) the hub also sends it to each of the person's browsers, so it shows
with Home closed, on a phone too once Home is added to the home screen.

The payload is encrypted for the browser as RFC 8291 says (``aes128gcm``) and the request is
signed with VAPID (RFC 8292). The key pair is made once and kept in the hub's secrets.
"""

import base64
import json
import os
import secrets
import struct
import time
from urllib.parse import urlsplit

from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import ec
from cryptography.hazmat.primitives.asymmetric.utils import decode_dss_signature
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF

FILE = "webpush.json"
RECORD_SIZE = 4096
TTL_SECONDS = 24 * 3600
MAX_SUBSCRIPTIONS = 10


class PushError(ValueError):
    pass


def b64u(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode()


def unb64u(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + "=" * (-len(text) % 4))


def _public_bytes(key: ec.EllipticCurvePublicKey) -> bytes:
    point = serialization.PublicFormat.UncompressedPoint
    return key.public_bytes(serialization.Encoding.X962, point)


def _hkdf(salt: bytes, ikm: bytes, info: bytes, length: int) -> bytes:
    return HKDF(algorithm=hashes.SHA256(), length=length, salt=salt, info=info).derive(ikm)


def encrypt(payload: bytes, p256dh: str, auth: str, *, salt: bytes | None = None,
            server_key: ec.EllipticCurvePrivateKey | None = None) -> bytes:  # fmt: skip
    """The request body for one subscription: an ``aes128gcm`` record (RFC 8188/8291)."""
    try:
        ua_public = unb64u(p256dh)
        auth_secret = unb64u(auth)
        ua_key = ec.EllipticCurvePublicKey.from_encoded_point(ec.SECP256R1(), ua_public)
    except (ValueError, TypeError) as exc:
        raise PushError("That browser subscription's keys aren't valid.") from exc
    salt = salt or os.urandom(16)
    server_key = server_key or ec.generate_private_key(ec.SECP256R1())
    as_public = _public_bytes(server_key.public_key())
    shared = server_key.exchange(ec.ECDH(), ua_key)
    ikm = _hkdf(auth_secret, shared, b"WebPush: info\x00" + ua_public + as_public, 32)
    cek = _hkdf(salt, ikm, b"Content-Encoding: aes128gcm\x00", 16)
    nonce = _hkdf(salt, ikm, b"Content-Encoding: nonce\x00", 12)
    if len(payload) > RECORD_SIZE - 17 - 86:
        raise PushError("A push message is at most about 4 KB.")
    body = AESGCM(cek).encrypt(nonce, payload + b"\x02", None)
    header = salt + struct.pack("!IB", RECORD_SIZE, len(as_public)) + as_public
    return header + body


class Vapid:
    """The hub's VAPID key pair, made once."""

    def __init__(self, store):
        self.store = store
        self._key: ec.EllipticCurvePrivateKey | None = None

    def key(self) -> ec.EllipticCurvePrivateKey:
        if self._key is not None:
            return self._key
        saved = self.store.read(FILE).get("private")
        if not saved:
            made = ec.generate_private_key(ec.SECP256R1())
            pem = made.private_bytes(serialization.Encoding.PEM,
                                     serialization.PrivateFormat.PKCS8,
                                     serialization.NoEncryption()).decode()  # fmt: skip

            def change(data: dict) -> None:
                data.setdefault("private", pem)

            saved = self.store.update(FILE, change)["private"]
        key = serialization.load_pem_private_key(saved.encode(), password=None)
        if not isinstance(key, ec.EllipticCurvePrivateKey):
            raise PushError("The hub's push key isn't an EC key.")
        self._key = key
        return key

    def public_key(self) -> str:
        """For ``PushManager.subscribe({applicationServerKey})``."""
        return b64u(_public_bytes(self.key().public_key()))

    def header(self, endpoint: str, subject: str) -> str:
        parts = urlsplit(endpoint)
        claims = {"aud": f"{parts.scheme}://{parts.netloc}", "exp": int(time.time()) + 12 * 3600,
                  "sub": subject}  # fmt: skip
        head = b64u(json.dumps({"typ": "JWT", "alg": "ES256"}).encode())
        body = b64u(json.dumps(claims, separators=(",", ":")).encode())
        der = self.key().sign(f"{head}.{body}".encode(), ec.ECDSA(hashes.SHA256()))
        r, s = decode_dss_signature(der)
        sig = b64u(r.to_bytes(32, "big") + s.to_bytes(32, "big"))
        return f"vapid t={head}.{body}.{sig}, k={self.public_key()}"


def clean_subscription(sub: dict, label: str = "") -> dict:
    """A browser's ``PushSubscription.toJSON()``, checked."""
    endpoint = str(sub.get("endpoint") or "")
    keys = sub.get("keys") or {}
    if not endpoint.startswith("https://") or len(endpoint) > 1000:
        raise PushError("A push subscription's address starts with https://.")
    p256dh, auth = str(keys.get("p256dh") or ""), str(keys.get("auth") or "")
    try:
        if len(unb64u(p256dh)) != 65 or len(unb64u(auth)) != 16:
            raise ValueError
    except (ValueError, TypeError):
        raise PushError("That browser subscription's keys aren't valid.") from None
    return {
        "id": secrets.token_hex(6),
        "endpoint": endpoint,
        "p256dh": p256dh,
        "auth": auth,
        "label": " ".join(label.split())[:80] or "A browser",
        "added": time.time(),
    }
