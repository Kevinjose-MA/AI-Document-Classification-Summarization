"""
Single source of truth for request authentication.

The JWT only identifies *who* is calling. Role, department membership and the
active flag are always read from the database, so an admin demoting or
deactivating a user takes effect on that user's very next request rather than
when their token expires.
"""
from typing import Optional

import jwt
from fastapi import Depends, HTTPException
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from mongoengine.errors import ValidationError

from app.core.config import SECRET_KEY
from app.core.constants import DEPARTMENTS
from app.models.models import UserModel

bearer_scheme = HTTPBearer(auto_error=False)

_UNAUTHORIZED = HTTPException(
    status_code=401,
    detail="Not authenticated",
    headers={"WWW-Authenticate": "Bearer"},
)


def _decode(token: str) -> dict:
    try:
        return jwt.decode(token, SECRET_KEY, algorithms=["HS256"])
    except jwt.ExpiredSignatureError:
        raise HTTPException(status_code=401, detail="Token expired",
                            headers={"WWW-Authenticate": "Bearer"})
    except jwt.InvalidTokenError:
        raise HTTPException(status_code=401, detail="Invalid token",
                            headers={"WWW-Authenticate": "Bearer"})


def _load_user(user_id: Optional[str]) -> Optional[UserModel]:
    if not user_id:
        return None
    try:
        return UserModel.objects(id=user_id).first()
    except (ValidationError, Exception):
        return None


def principal_from_user(user: UserModel) -> dict:
    """The dict shape every route receives as `user`."""
    role = (user.role or "user").lower()
    departments = {d.lower() for d in (user.departments or []) if d}
    if role in DEPARTMENTS:
        # Legacy model: a department-named role means membership of that department.
        departments.add(role)
    return {
        "user_id": str(user.id),
        "role": role,
        "departments": sorted(departments),
        "org_id": user.org_id or None,   # tenant; None only for pre-migration accounts
    }


PASSWORD_CHANGE_REQUIRED = "password_change_required"


def get_current_user_model(
    credentials: Optional[HTTPAuthorizationCredentials] = Depends(bearer_scheme),
) -> UserModel:
    """The authenticated account, even if it still has to change its temporary password."""
    if credentials is None or not credentials.credentials:
        raise _UNAUTHORIZED
    payload = _decode(credentials.credentials)
    user = _load_user(payload.get("user_id"))
    if user is None or not user.is_active:
        raise _UNAUTHORIZED
    return user


def get_current_user(user: UserModel = Depends(get_current_user_model)) -> dict:
    # A temporary password (set by an admin) only unlocks /auth/change-password.
    if user.must_change_password:
        raise HTTPException(status_code=403, detail=PASSWORD_CHANGE_REQUIRED)
    return principal_from_user(user)


def require_admin(user: dict = Depends(get_current_user)) -> dict:
    if user.get("role") != "admin":
        raise HTTPException(status_code=403, detail="Admin access required")
    return user
