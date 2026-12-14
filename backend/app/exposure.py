"""Who may reach AURA and who may create an account on it.

By default AURA answers only this computer and belongs to its first account.
Opening it to a network is a deliberate choice, and even then the first account
needs a code that only somebody who can read AURA's own output has.
"""

from __future__ import annotations

import hmac
import ipaddress
import logging
import re
import secrets
from urllib.parse import urlsplit

from sqlalchemy.orm import Session
from starlette.responses import PlainTextResponse

from .config import config
from .models.sql_models import User

logger = logging.getLogger(__name__)
_setup_code = "-".join(secrets.token_hex(2).upper() for _ in range(3))


def is_this_computer(host: str | None) -> bool:
    if host == "localhost":
        return True
    try:
        address = ipaddress.ip_address(host or "")
    except ValueError:
        return False
    mapped = getattr(address, "ipv4_mapped", None)
    return (mapped or address).is_loopback


def has_accounts(db: Session) -> bool:
    return db.query(User.id).filter(User.login_identifier.isnot(None)).first() is not None


def registration(db: Session, client: str | None) -> dict[str, bool]:
    """Whether the caller may create an account, and whether that takes the setup code."""
    claimed = has_accounts(db)
    if config.registration == "open":
        return {"open": True, "first": not claimed, "needs_code": False}
    allowed = config.registration == "first" and not claimed
    return {"open": allowed, "first": not claimed, "needs_code": allowed and not is_this_computer(client)}


def code_matches(code: str | None) -> bool:
    given = re.sub(r"[^0-9A-F]", "", (code or "").upper())
    return hmac.compare_digest(given.encode(), _setup_code.replace("-", "").encode())


def announce(db: Session) -> None:
    """Say in AURA's own output what can be reached, and how to claim it."""
    if is_this_computer(config.host):
        return
    logger.warning("Aura answers on every network this machine is on (HOST=%s). Put HTTPS in front of it before other devices use it.", config.host)
    if not has_accounts(db) and config.registration == "first":
        logger.warning("No account exists yet. Creating the first one from another device needs this setup code: %s", _setup_code)


def _host_of(header: str) -> str:
    try:
        return (urlsplit(f"//{header}").hostname or "").lower()
    except ValueError:
        return ""


def known_host(header: str) -> bool:
    """Names AURA was told to answer to. An address is fine; an unknown name is not.

    A hostile website can point its own name at this computer and then talk to
    AURA as if it were the same site. It cannot do that with a plain address.
    """
    host = _host_of(header)
    if not host:
        return False
    try:
        ipaddress.ip_address(host)
        return True
    except ValueError:
        pass
    named = {_host_of(origin.split("://", 1)[-1].split("/", 1)[0]) for origin in config.cors_allowed_origins}
    extra = {name.strip().lower() for name in config.allowed_hosts.split(",") if name.strip()}
    return host == "localhost" or host in named | extra | {config.host.lower()}


class KnownHostMiddleware:
    """Refuse requests addressed to a name AURA does not go by."""

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] not in ("http", "websocket"):
            await self.app(scope, receive, send)
            return
        header = next((value.decode("latin-1") for name, value in scope["headers"] if name == b"host"), "")
        if known_host(header):
            await self.app(scope, receive, send)
        elif scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            message = "Aura does not answer to this address. Add its name to ALLOWED_HOSTS if it should."
            await PlainTextResponse(message, status_code=421)(scope, receive, send)
