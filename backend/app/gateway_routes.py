"""The HTTPS gateway's API (see app.gateway)."""

from fastapi import APIRouter, Depends, HTTPException, Request, Response
from pydantic import BaseModel, Field

from app.auth import require_admin
from app.gateway import Gateway, GatewayError

public = APIRouter(prefix="/api/gateway")
admin = APIRouter(prefix="/api/gateway", dependencies=[Depends(require_admin)])


def _gw(request: Request) -> Gateway:
    return request.app.state.gateway


class GatewaySettings(BaseModel):
    enabled: bool
    lan_names: list[str] = Field(default=[], max_length=10)
    tailscale_name: str = Field(default="", max_length=253)


@admin.get("")
async def gateway_status(request: Request) -> dict:
    return await _gw(request).status()


@admin.put("")
async def configure_gateway(request: Request, body: GatewaySettings) -> dict:
    """Turn the gateway on or off, and set the addresses it has certificates for."""
    try:
        return await _gw(request).configure(body.enabled, body.lan_names, body.tailscale_name)
    except GatewayError as exc:
        raise HTTPException(400, str(exc)) from None


@admin.post("/restart")
async def restart_gateway(request: Request) -> dict:
    await _gw(request).apply(force=True)
    return await _gw(request).status()


@public.get("/ca.crt")
async def ca_certificate(request: Request) -> Response:
    """The local certificate authority's root certificate, to install on devices (public: it's
    a certificate, not a secret)."""
    pem = await _gw(request).ca_certificate()
    if not pem:
        raise HTTPException(404, "The gateway hasn't made its certificate authority yet.")
    return Response(
        pem,
        media_type="application/x-x509-ca-cert",
        headers={"Content-Disposition": 'attachment; filename="amy-workspaice-ca.crt"'},
    )
