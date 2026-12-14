"""The person's own settings."""

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from ..auth import get_current_user
from ..database import get_db
from ..models.pydantic_models import SettingsUpdate
from ..models.sql_models import User
from ..services import desktop, ocr
from ..services.profile import settings_for

router = APIRouter(tags=["settings"])


def _view(user: User) -> dict[str, object]:
    return {**settings_for(user), "username": user.name or "User", "desktop_available": desktop.available(), "ocr_available": ocr.available()}


@router.get("/settings")
def get_settings(user: User = Depends(get_current_user)):
    return _view(user)


@router.put("/settings")
def update_settings(body: SettingsUpdate, db: Session = Depends(get_db), user: User = Depends(get_current_user)):
    changes = body.model_dump(exclude_none=True)
    if name := changes.pop("username", None):
        user.name = name
    user.settings = {**(user.settings or {}), **changes}
    db.commit()
    db.refresh(user)
    return _view(user)
