"""Hub accounts: users, passwords and sessions.

On first start nobody has an account. The setup page asks for the hub API key (printed in the
logs) once, to prove the person owns the server, and creates the first **admin**. After that
people sign in with a username and password; the browser keeps an HttpOnly session cookie.

Roles: **admin** (manage apps, settings and users) and **member** (see and open apps). The API
key still works as a bearer token for scripts and counts as an admin.

**Per-app roles** (AMY-156): the suite role is the default in every app, and ``app_roles`` can
override it app by app (``{"tasks": "admin"}``: a member everywhere but an admin in Tasks). The
hub puts the role for that app in the tokens it signs, so apps need no change. Only a suite
admin can use the Admin Dashboard; an app admin manages only that app.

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

from amy_common.mail import valid_address
from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from app.store import Store

COOKIE = "amy_hub_session"
SESSION_DAYS = 30
ROLES = ("admin", "member")
APP_ID = re.compile(r"^[a-z0-9][a-z0-9-]{0,39}$")
USERNAME = re.compile(r"^[A-Za-z0-9_.-]{2,32}$")
MIN_PASSWORD = 8
CSRF_HEADER = "x-amy-hub"
MAX_FAILURES = 5
FAILURE_WINDOW = 300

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
        return self.role in ("admin", "service")

    def public(self) -> dict:
        return {"id": self.id, "username": self.username, "role": self.role}


API_USER = User(id="api-key", username="API key", role="admin")


class Accounts:
    def __init__(self, store: Store):
        self.store = store
        self._failures: dict[str, list[float]] = {}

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

    def find_email(self, email: str) -> dict | None:
        want = (email or "").strip().lower()
        if not want:
            return None
        return next(
            (u for u in self._users().values() if (u.get("email") or "").lower() == want), None
        )

    def set_email(self, user_id: str, email: str) -> dict:
        """The person's email address, for password resets and the daily digest (AMY-276).
        Empty takes it away. An address is one person's only."""
        email = (email or "").strip()
        if email and not valid_address(email):
            raise ValueError(f"{email} isn't an email address.")
        other = self.find_email(email) if email else None
        if other and other["id"] != user_id:
            raise ValueError("Another account already uses that email address.")
        if user_id not in self._users():
            raise KeyError(user_id)

        def apply(d: dict) -> None:
            if email:
                d[user_id]["email"] = email
            else:
                d[user_id].pop("email", None)

        self.store.update("users.json", apply)
        return {k: v for k, v in self._users()[user_id].items() if k != "password"}

    @staticmethod
    def clean_app_roles(app_roles: dict | None, role: str) -> dict[str, str]:
        """Per-app overrides, keeping only those that differ from the suite role."""
        out = {}
        for app_id, r in (app_roles or {}).items():
            if not APP_ID.match(str(app_id)) or r not in ROLES:
                raise ValueError(f"Unknown app or role: {app_id} {r}")
            if r != role:
                out[app_id] = r
        return out

    @staticmethod
    def role_in(user: dict, app_id: str) -> str:
        """The person's role in one app: its override, else the suite role."""
        return (user.get("app_roles") or {}).get(app_id, user["role"])

    def create(
        self, username: str, password: str, role: str, app_roles: dict | None = None
    ) -> dict:
        username = username.strip()
        if not USERNAME.match(username):
            raise ValueError("Usernames are 2 to 32 letters, numbers, dots, dashes or underscores.")
        if role not in ROLES:
            raise ValueError("Unknown role")
        overrides = self.clean_app_roles(app_roles, role)
        self.check_password_rules(password)
        if self.find(username):
            raise ValueError(f"The username '{username}' is taken.")
        user = {
            "id": uuid.uuid4().hex,
            "username": username,
            "role": role,
            "app_roles": overrides,
            "password": hash_password(password),
            "created_at": time.time(),
        }
        self.store.update("users.json", lambda d: d.__setitem__(user["id"], user))
        return {k: v for k, v in user.items() if k != "password"}

    def update(
        self,
        user_id: str,
        role: str | None = None,
        password: str | None = None,
        app_roles: dict | None = None,
    ) -> dict:
        users = self._users()
        user = users.get(user_id)
        if user is None:
            raise KeyError(user_id)
        suite = role if role is not None else user["role"]
        if app_roles is None and role is not None:
            app_roles = {**(user.get("app_roles") or {})}
        overrides = self.clean_app_roles(app_roles, suite) if app_roles is not None else None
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
            if overrides is not None:
                d[user_id]["app_roles"] = overrides
            if password is not None:
                d[user_id]["password"] = hash_password(password)

        self.store.update("users.json", apply)
        if password is not None or role is not None:
            self.end_sessions(user_id)
        return {k: v for k, v in self._users()[user_id].items() if k != "password"}

    def rename(self, user_id: str, username: str) -> dict:
        """A new username for the account (AMY-274); apps are told separately."""
        username = username.strip()
        users = self._users()
        if user_id not in users:
            raise KeyError(user_id)
        if not USERNAME.match(username):
            raise ValueError("Usernames are 2 to 32 letters, numbers, dots, dashes or underscores.")
        taken = self.find(username)
        if taken and taken["id"] != user_id:
            raise ValueError(f"The username '{username}' is taken.")
        self.store.update("users.json", lambda d: d[user_id].__setitem__("username", username))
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
            verify_password(password, hash_password("timing-equalizer"))
            return None
        return user if verify_password(password, user["password"]) else None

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


def current_user(
    request: Request, credentials: HTTPAuthorizationCredentials | None = Depends(_bearer)
) -> User:
    """The signed-in user: a session cookie, or the API key as a bearer token (scripts)."""
    if credentials is not None:
        if hmac.compare_digest(
            credentials.credentials.encode(), request.app.state.api_key.encode()
        ):
            return API_USER
        account = _service_account(request, credentials)
        if account is not None:
            return account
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


def _service_account(request: Request, credentials: HTTPAuthorizationCredentials | None):
    """A service account given the hub (see service_accounts.HUB), if the route's scope is
    among its scopes (else 403, naming the scope)."""
    if credentials is None:
        return None
    sa = getattr(request.app.state, "service_accounts", None)
    account = sa.hub_account(credentials.credentials) if sa else None
    if account is None:
        return None
    from app.scopes import SCOPES, hub_scopes

    request.state.scopes = frozenset(hub_scopes(account["apps"].get("hub")))
    SCOPES.check(request)
    return User(id=f"service:{account['id']}", username=account["name"], role="service")


def status_user(user: User = Depends(current_user)) -> User:
    """Anyone signed in, or a service account with the route's scope."""
    return user


def status_admin(user: User = Depends(current_user)) -> User:
    """Admins, or a service account with the route's scope."""
    return require_admin(user)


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
