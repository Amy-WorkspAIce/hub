"""Hub accounts: users, passwords and sessions.

On first start nobody has an account. The setup page asks for the hub API key (printed in the
logs) once, to prove the person owns the server, and creates the first **admin**. After that
people sign in with a username and password; the browser keeps an HttpOnly session cookie.

Roles: **admin** (manage apps, settings and users) and **member** (see and open apps). The API
key still works as a bearer token for scripts and counts as an admin.

Passwords are hashed with scrypt (stdlib); sessions are random tokens stored hashed, so the
files on disk can't be replayed. Failed sign-ins are rate limited per client address.
"""

import hashlib
import hmac
import re
import secrets
import time
import uuid
from dataclasses import dataclass

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.store import Store

COOKIE = "amy_hub_session"
SESSION_DAYS = 30
ROLES = ("admin", "member")
USERNAME = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
MIN_PASSWORD = 8
# Cookie-authenticated changes must carry this header: a cross-site page can't add it.
CSRF_HEADER = "x-amy-hub"
MAX_FAILURES = 5
FAILURE_WINDOW = 300  # seconds

_bearer = HTTPBearer(auto_error=False)
_SCRYPT = {"n": 2**14, "r": 8, "p": 1}


def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.scrypt(password.encode(), salt=salt, dklen=32, **_SCRYPT)
    return f"scrypt${_SCRYPT['n']}${_SCRYPT['r']}${_SCRYPT['p']}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        _, n, r, p, salt, digest = stored.split("$")
        check = hashlib.scrypt(
            password.encode(), salt=bytes.fromhex(salt), dklen=32, n=int(n), r=int(r), p=int(p)
        )
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(check.hex(), digest)


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


@dataclass
class User:
    id: str
    username: str
    role: str

    @property
    def is_admin(self) -> bool:
        return self.role == "admin"

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "role": self.role}


API_USER = User(id="api-key", username="API key", role="admin")


class Accounts:
    def __init__(self, store: Store):
        self.store = store
        self._failures: dict[str, list[float]] = {}

    # ------------------------------------------------------------- users

    def _users(self) -> dict:
        return self.store.read("users.json")

    def list(self) -> list[dict]:
        users = self._users().values()
        return sorted(
            ({k: v for k, v in u.items() if k != "password"} for u in users),
            key=lambda u: u["created_at"],
        )

    def any(self) -> bool:
        return bool(self._users())

    def find(self, username: str) -> dict | None:
        return next(
            (u for u in self._users().values() if u["username"].lower() == username.lower()), None
        )

    def get(self, user_id: str) -> dict | None:
        return self._users().get(user_id)

    def create(self, username: str, password: str, role: str) -> dict:
        username = username.strip()
        if not USERNAME.match(username):
            raise ValueError("Usernames are 2 to 32 letters, numbers, dots, dashes or underscores.")
        if role not in ROLES:
            raise ValueError("Unknown role")
        self.check_password_rules(password)
        if self.find(username):
            raise ValueError(f"The username '{username}' is taken.")
        user = {
            "id": uuid.uuid4().hex,
            "username": username,
            "role": role,
            "password": hash_password(password),
            "created_at": time.time(),
        }
        self.store.update("users.json", lambda d: d.__setitem__(user["id"], user))
        return {k: v for k, v in user.items() if k != "password"}

    def update(self, user_id: str, role: str | None = None, password: str | None = None) -> dict:
        users = self._users()
        user = users.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if role is not None:
            if role not in ROLES:
                raise ValueError("Unknown role")
            if user["role"] == "admin" and role != "admin" and self._admin_count(users) == 1:
                raise ValueError("You can't remove the last admin.")
        if password is not None:
            self.check_password_rules(password)

        def apply(d: dict) -> None:
            if role is not None:
                d[user_id]["role"] = role
            if password is not None:
                d[user_id]["password"] = hash_password(password)

        self.store.update("users.json", apply)
        if password is not None or role is not None:
            self.end_sessions(user_id)
        return {k: v for k, v in self._users()[user_id].items() if k != "password"}

    def delete(self, user_id: str) -> None:
        users = self._users()
        user = users.get(user_id)
        if user is None:
            raise KeyError(user_id)
        if user["role"] == "admin" and self._admin_count(users) == 1:
            raise ValueError("You can't remove the last admin.")
        self.store.update("users.json", lambda d: d.pop(user_id, None))
        self.end_sessions(user_id)

    @staticmethod
    def _admin_count(users: dict) -> int:
        return sum(1 for u in users.values() if u["role"] == "admin")

    @staticmethod
    def check_password_rules(password: str) -> None:
        if len(password) < MIN_PASSWORD:
            raise ValueError(f"Passwords need at least {MIN_PASSWORD} characters.")

    # ------------------------------------------------------------- sign-in

    def throttled(self, client: str) -> bool:
        now = time.time()
        recent = [t for t in self._failures.get(client, []) if now - t < FAILURE_WINDOW]
        self._failures[client] = recent
        return len(recent) >= MAX_FAILURES

    def failed(self, client: str) -> None:
        self._failures.setdefault(client, []).append(time.time())

    def authenticate(self, username: str, password: str) -> dict | None:
        user = self.find(username)
        if user is None:
            verify_password(
                password, hash_password("timing-equalizer")
            )  # same cost as a real check
            return None
        return user if verify_password(password, user["password"]) else None

    # ------------------------------------------------------------- sessions

    def start_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        now = time.time()
        session = {"user_id": user_id, "created_at": now, "expires_at": now + SESSION_DAYS * 86400}

        def apply(d: dict) -> None:
            for h in [h for h, s in d.items() if s["expires_at"] < now]:
                del d[h]
            d[_token_hash(token)] = session

        self.store.update("sessions.json", apply)
        return token

    def session_user(self, token: str) -> User | None:
        session = self.store.read("sessions.json").get(_token_hash(token))
        if not session or session["expires_at"] < time.time():
            return None
        user = self.get(session["user_id"])
        return User(id=user["id"], username=user["username"], role=user["role"]) if user else None

    def end_session(self, token: str) -> None:
        self.store.update("sessions.json", lambda d: d.pop(_token_hash(token), None))

    def end_sessions(self, user_id: str) -> None:
        def apply(d: dict) -> None:
            for h in [h for h, s in d.items() if s["user_id"] == user_id]:
                del d[h]

        self.store.update("sessions.json", apply)


# ------------------------------------------------------------- dependencies


def current_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> User:
    """The signed-in user: a session cookie, or the API key as a bearer token (scripts)."""
    if credentials is not None:
        if hmac.compare_digest(
            credentials.credentials.encode(), request.app.state.api_key.encode()
        ):
            return API_USER
        raise HTTPException(
            status.HTTP_401_UNAUTHORIZED, "Invalid API key", headers={"WWW-Authenticate": "Bearer"}
        )
    token = request.cookies.get(COOKIE)
    user = request.app.state.accounts.session_user(token) if token else None
    if user is None:
        raise HTTPException(status.HTTP_401_UNAUTHORIZED, "Sign in to continue")
    if request.method not in ("GET", "HEAD", "OPTIONS") and request.headers.get(CSRF_HEADER) != "1":
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Missing request header")
    return user


def _status_account(request: Request, credentials: HTTPAuthorizationCredentials | None):
    """A service account given the hub's read-only status (see service_accounts.HUB)."""
    if credentials is None or credentials.credentials == request.app.state.api_key:
        return None
    sa = getattr(request.app.state, "service_accounts", None)
    account = sa.status_reader(credentials.credentials) if sa else None
    if account is None:
        return None
    if request.method not in ("GET", "HEAD"):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Service accounts can only read the hub.")
    return User(id=f"service:{account['id']}", username=account["name"], role="status")


def status_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> User:
    """Anyone signed in, or a service account that may read the hub's status."""
    return _status_account(request, credentials) or current_user(request, credentials)


def status_admin(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> User:
    """Admins, or a service account that may read the hub's status."""
    found = _status_account(request, credentials)
    return found or require_admin(current_user(request, credentials))


def require_admin(user: User = Depends(current_user)) -> User:
    if not user.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Only admins can do that")
    return user


def set_session_cookie(response, request: Request, token: str) -> None:
    secure = request.url.scheme == "https" or request.headers.get("x-forwarded-proto") == "https"
    response.set_cookie(
        COOKIE,
        token,
        max_age=SESSION_DAYS * 86400,
        httponly=True,
        samesite="lax",
        secure=secure,
        path="/",
    )
