"""Routes for suite email (AMY-276, see app.mail): apps send through the hub; Home asks for
password-reset links and keeps each person's email address."""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field

from app.home import _user, calling_app, home_app
from app.mail import HubMail, PasswordResets, reset_link

log = logging.getLogger(__name__)

apps = APIRouter(prefix="/api/mail")
home = APIRouter(prefix="/api/home", dependencies=[Depends(home_app)])


def _mail(request: Request) -> HubMail:
    return request.app.state.mail


class Attachment(BaseModel):
    filename: str = Field(default="file", max_length=120)
    content_type: str = Field(default="application/octet-stream", max_length=100)
    data: str = Field(max_length=14_000_000)


class CalendarPart(BaseModel):
    method: str = Field(pattern="^(REQUEST|CANCEL|REPLY|PUBLISH)$")
    ics: str = Field(max_length=200_000)


class MailIn(BaseModel):
    to: list[str] = Field(min_length=1, max_length=50)
    subject: str = Field(default="", max_length=250)
    text: str = Field(default="", max_length=100_000)
    html: str | None = Field(default=None, max_length=300_000)
    calendar: CalendarPart | None = None
    attachments: list[Attachment] = Field(default_factory=list, max_length=10)
    reply_key: str | None = Field(default=None, max_length=200)
    for_user: str | None = Field(default=None, max_length=64)


@apps.get("/status")
async def mail_status(request: Request, app_id: str = Depends(calling_app)) -> dict:
    """Whether the calling app can send email now, and whether answers come back."""
    return _mail(request).status(app_id)


@apps.post("")
async def send_mail(request: Request, body: MailIn, app_id: str = Depends(calling_app)) -> dict:
    """Send an app's email through the linked server: ``{"sent", "reason"}``."""
    return await _mail(request).send(app_id, body.model_dump())


class EmailIn(BaseModel):
    email: str = Field(default="", max_length=254)


@home.get("/users/{user_id}/email")
async def get_email(request: Request, user_id: str) -> dict:
    _user(request, user_id)
    user = request.app.state.accounts.get(user_id) or {}
    return {"email": user.get("email") or "", "mail_linked": _mail(request).linked_ok}


@home.put("/users/{user_id}/email")
async def set_email(request: Request, user_id: str, body: EmailIn) -> dict:
    _user(request, user_id)
    try:
        request.app.state.accounts.set_email(user_id, body.email)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    return await get_email(request, user_id)


class ForgotIn(BaseModel):
    who: str = Field(min_length=1, max_length=254)
    client: str = Field(default="", max_length=100)


SENT = (
    "If that account has an email address, a link to set a new password is on its way. "
    "It works for an hour."
)


@home.get("/password-reset")
async def reset_info(request: Request) -> dict:
    """Whether Home can offer "Forgot your password?" by email."""
    mail = _mail(request)
    return {"available": mail.linked_ok and bool(mail.home_url())}


@home.post("/password-reset")
async def forgot(request: Request, body: ForgotIn) -> dict:
    """Send a one-hour link to set a new password. The answer is the same whether or not
    the account exists, so nobody learns who has one."""
    accounts = request.app.state.accounts
    mail = _mail(request)
    client = f"reset:{body.client}"
    if accounts.throttled(client):
        raise HTTPException(429, "Too many tries from here. Wait a few minutes and try again.")
    accounts.failed(client)
    home_url = mail.home_url()
    if not mail.linked_ok or not home_url:
        raise HTTPException(400, "Email isn't set up here. Ask an admin to reset your password.")
    who = body.who.strip()
    user = accounts.find_email(who) if "@" in who else accounts.find(who)
    if user and user.get("email"):
        resets: PasswordResets = request.app.state.resets
        code = resets.create(user["id"])
        text = (
            f"Hi {user['username']},\n\nSomeone (hopefully you) asked to set a new password for "
            f"your Amy-WorkspAIce account. Open this link within an hour to pick one:\n\n"
            f"{reset_link(home_url, code)}\n\nIf it wasn't you, ignore this email: your password "
            "stays as it is."
        )
        sent = await mail.send_self(user["email"], "Set a new password", text)
        if not sent["sent"]:
            log.warning("Password reset email wasn't sent: %s", sent["reason"])
        request.app.state.audit.record("password reset", user["id"], user["username"],
                                       "password", "Asked for a reset link by email")  # fmt: skip
    return {"ok": True, "message": SENT}


class ResetIn(BaseModel):
    code: str = Field(min_length=10, max_length=100)
    password: str = Field(default="", max_length=200)
    client: str = Field(default="", max_length=100)


@home.post("/password-reset/check")
async def reset_check(request: Request, body: ResetIn) -> dict:
    user_id = request.app.state.resets.peek(body.code)
    user = request.app.state.accounts.get(user_id) if user_id else None
    if user is None:
        raise HTTPException(400, "That link has expired or was used. Ask for a new one.")
    return {"username": user["username"]}


@home.post("/password-reset/confirm")
async def reset_confirm(request: Request, body: ResetIn) -> dict:
    accounts = request.app.state.accounts
    client = f"reset:{body.client}"
    if accounts.throttled(client):
        raise HTTPException(429, "Too many tries from here. Wait a few minutes and try again.")
    try:
        accounts.check_password_rules(body.password)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc
    user_id = request.app.state.resets.use(body.code)
    user = accounts.get(user_id) if user_id else None
    if user is None:
        accounts.failed(client)
        raise HTTPException(400, "That link has expired or was used. Ask for a new one.")
    after = accounts.update(user_id, password=body.password)
    request.app.state.audit.record(user["username"], user_id, user["username"], "password",
                                   "Set a new password from an emailed link")  # fmt: skip
    request.app.state.apps.tell_apps_account_changed({**after, "id": user_id}, sign_out=True)
    return {"user": {k: after[k] for k in ("id", "username", "role")}}
