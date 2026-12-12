"""Local username/password authentication endpoints."""

import hmac
from datetime import datetime

from fastapi import APIRouter, Depends, HTTPException, Request, Response, status
from pydantic import BaseModel, Field
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..auth import (
    REFRESH_DAYS,
    authenticate_credentials,
    create_access_token,
    create_refresh_token,
    create_websocket_ticket,
    get_current_user,
    hash_password,
    user_for_refresh,
    verify_password,
)
from ..config import config
from ..database import get_db, utc_now
from ..models.sql_models import User
from ..utils.security import limiter

router = APIRouter(prefix="/auth", tags=["auth"])


class Credentials(BaseModel):
    identifier: str = Field(min_length=3, max_length=255)
    password: str = Field(min_length=8, max_length=512)


class BootstrapRequest(Credentials):
    bootstrap_token: str = Field(min_length=1, max_length=512)


class UserResponse(BaseModel):
    id: int
    identifier: str
    name: str
    is_active: bool
    created_at: datetime


class TokenResponse(BaseModel):
    access_token: str
    token_type: str = "bearer"
    expires_in: int


class PasswordChange(BaseModel):
    current_password: str = Field(min_length=1, max_length=512)
    new_password: str = Field(min_length=8, max_length=512)


_COOKIE = "aura_session"
_COOKIE_PATH = "/api/auth"


def _remember(request: Request, response: Response, user: User) -> None:
    # Unreadable by scripts, never sent cross-site, and only to the auth routes.
    response.set_cookie(
        _COOKIE, create_refresh_token(user), max_age=REFRESH_DAYS * 86400, path=_COOKIE_PATH,
        httponly=True, samesite="strict", secure=request.url.scheme == "https",
    )


def _access(user: User) -> TokenResponse:
    token, expires_in = create_access_token(user.id)
    return TokenResponse(access_token=token, expires_in=expires_in)


def _normalize(identifier: str) -> str:
    return identifier.strip().lower()


def _safe_user(user: User) -> UserResponse:
    return UserResponse(
        id=user.id,
        identifier=user.login_identifier or "",
        name=user.name,
        is_active=user.is_active,
        created_at=user.created_at,
    )


@router.post(
    "/register", response_model=UserResponse, status_code=status.HTTP_201_CREATED
)
@limiter.limit("5/minute")
def register(request: Request, credentials: Credentials, db: Session = Depends(get_db)):
    identifier = _normalize(credentials.identifier)
    if db.query(User).filter(User.login_identifier == identifier).first() is not None:
        raise HTTPException(
            status_code=409, detail="Registration could not be completed"
        )
    user = User(
        name=identifier.split("@", 1)[0][:100],
        login_identifier=identifier,
        password_hash=hash_password(credentials.password),
        is_active=True,
        created_at=utc_now(),
    )
    db.add(user)
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Registration could not be completed"
        ) from exc
    return _safe_user(user)


@router.post("/login", response_model=TokenResponse)
@limiter.limit("10/minute")
def login(request: Request, response: Response, credentials: Credentials, db: Session = Depends(get_db)):
    user = authenticate_credentials(db, credentials.identifier, credentials.password)
    if user is None:
        raise HTTPException(
            status_code=401,
            detail="Invalid authentication credentials",
            headers={"WWW-Authenticate": "Bearer"},
        )
    _remember(request, response, user)
    return _access(user)


@router.post("/refresh", response_model=TokenResponse)
@limiter.limit("60/minute")
def refresh(request: Request, response: Response, db: Session = Depends(get_db)):
    """Exchange the sign-in cookie for a fresh access token."""
    user = user_for_refresh(db, request.cookies.get(_COOKIE))
    if user is None:
        raise HTTPException(status_code=401, detail="Sign in to continue")
    _remember(request, response, user)
    return _access(user)


@router.post("/logout", status_code=204)
def logout(response: Response):
    response.delete_cookie(_COOKIE, path=_COOKIE_PATH)


@router.post("/password", response_model=TokenResponse)
@limiter.limit("10/minute")
def change_password(
    request: Request,
    response: Response,
    body: PasswordChange,
    db: Session = Depends(get_db),
    user: User = Depends(get_current_user),
):
    """Change the password; other signed-in browsers lose their session."""
    if not verify_password(body.current_password, user.password_hash):
        raise HTTPException(status_code=403, detail="The current password is not right.")
    user.password_hash = hash_password(body.new_password)
    db.commit()
    db.refresh(user)
    _remember(request, response, user)
    return _access(user)


@router.get("/me", response_model=UserResponse)
def me(user: User = Depends(get_current_user)):
    return _safe_user(user)


@router.post("/ws-ticket")
@limiter.limit("30/minute")
def websocket_ticket(request: Request, user: User = Depends(get_current_user)):
    """Issue a one-use browser WebSocket ticket instead of putting a bearer token in a URL."""
    return {"ticket": create_websocket_ticket(user.id), "expires_in": 30}


@router.post("/bootstrap", response_model=UserResponse)
@limiter.limit("3/hour")
def bootstrap(
    request: Request, credentials: BootstrapRequest, db: Session = Depends(get_db)
):
    if not config.auth_bootstrap_token or not hmac.compare_digest(
        credentials.bootstrap_token, config.auth_bootstrap_token
    ):
        raise HTTPException(status_code=404, detail="Bootstrap unavailable")
    legacy_users = (
        db.query(User)
        .filter(User.login_identifier.is_(None))
        .order_by(User.id.asc())
        .all()
    )
    if len(legacy_users) != 1:
        raise HTTPException(status_code=409, detail="Bootstrap is not available")
    user = legacy_users[0]
    user.login_identifier = _normalize(credentials.identifier)
    user.password_hash = hash_password(credentials.password)
    user.is_active = True
    try:
        db.commit()
        db.refresh(user)
    except IntegrityError as exc:
        db.rollback()
        raise HTTPException(
            status_code=409, detail="Bootstrap could not be completed"
        ) from exc
    return _safe_user(user)
