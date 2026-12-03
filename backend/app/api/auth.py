from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from passlib.context import CryptContext
import jwt
from datetime import datetime, timedelta

from app.models.models import UserModel
from app.core.config import SECRET_KEY
from app.core.constants import ROLES, DEPARTMENTS

from fastapi import Depends
from app.core.encryption import encrypt_password
# Re-exported so existing `from app.api.auth import get_current_user` imports keep working.
from app.core.security import get_current_user, require_admin  # noqa: F401

router = APIRouter()

# ----------------------
# Password Context
# ----------------------
pwd_context = CryptContext(
    schemes=["bcrypt_sha256"],
    deprecated="auto"
)

# ----------------------
# Schemas
# ----------------------
class RegisterSchema(BaseModel):
    # Public self-registration never chooses a role. Any extra field a client sends
    # (e.g. "role": "admin") is ignored; accounts are always created as plain "user"
    # and an admin assigns department access afterwards.
    email: str
    password: str = Field(min_length=8, max_length=128)
    name: str


class LoginSchema(BaseModel):
    email: str
    password: str


# ----------------------
# Password Helpers
# ----------------------
def hash_password(password: str) -> str:
    return pwd_context.hash(password)


def verify_password(password: str, hashed: str) -> bool:
    return pwd_context.verify(password, hashed)


# ----------------------
# JWT Helper
# ----------------------
def create_token(user_id: str, role: str) -> str:
    payload = {
        "user_id": str(user_id),
        "role": role,  # add role to JWT for RBAC
        "exp": datetime.utcnow() + timedelta(days=1),
    }
    return jwt.encode(payload, SECRET_KEY, algorithm="HS256")

def get_current_user_id(user: dict = Depends(get_current_user)) -> str:
    return user["user_id"]


# ----------------------
# Routes
# ----------------------
@router.post("/auth/register")
def register(data: RegisterSchema):
    if UserModel.objects(email=data.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    # Generate username from email (before @)
    username = data.email.split("@")[  0]

    # Ensure username is unique
    suffix = 1
    base_username = username
    while UserModel.objects(username=username).first():
        username = f"{base_username}{suffix}"
        suffix += 1

    user = UserModel(
        email=data.email,
        password=hash_password(data.password),
        name=data.name,
        role="user",
        departments=[],
        username=username
    )
    user.save()

    return {
        "token": create_token(user.id, user.role),
        "user": {"email": user.email, "name": user.name, "role": user.role, "username": user.username},
    }



@router.post("/auth/login")
def login(data: LoginSchema):
    user = UserModel.objects(email=data.email).first()

    if not user or not verify_password(data.password, user.password):
        raise HTTPException(status_code=401, detail="Invalid credentials")
    if not user.is_active:
        raise HTTPException(status_code=403, detail="Account is deactivated")

    return {
        "token": create_token(user.id, user.role),
        "user": {"email": user.email, "name": user.name, "role": user.role},
    }

class UpdateUserSchema(BaseModel):
    role:        str | None = None
    is_active:   bool | None = None
    departments: list[str] | None = None


# ── Add these 3 routes at the bottom of auth.py ───────────────

@router.get("/auth/users")
def list_users(admin=Depends(require_admin)):
    """Admin only — list all users"""
    users = UserModel.objects().order_by("-created_at")
    return [
        {
            "id":         str(u.id),
            "name":       u.name,
            "username":   u.username,
            "email":      u.email,
            "role":       u.role,
            "departments": list(u.departments or []),
            "is_active":  u.is_active,
            "created_at": u.created_at.isoformat() if u.created_at else None,
        }
        for u in users
    ]


@router.patch("/auth/users/{user_id}")
def update_user(user_id: str, data: UpdateUserSchema, admin=Depends(require_admin)):
    """Admin only — update role and/or active status"""
    user = UserModel.objects(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")

    new_role = data.role.lower() if data.role is not None else user.role
    if new_role not in ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {list(ROLES)}")

    new_active = data.is_active if data.is_active is not None else user.is_active

    if data.departments is not None:
        depts = sorted({d.lower().strip() for d in data.departments if d and d.strip()})
        invalid = [d for d in depts if d not in DEPARTMENTS]
        if invalid:
            raise HTTPException(status_code=400,
                                detail=f"Invalid departments {invalid}. Choose from: {list(DEPARTMENTS)}")
        user.departments = depts

    # Never allow the platform to lose its last active admin (lock-out protection).
    losing_admin = user.role == "admin" and user.is_active and (new_role != "admin" or not new_active)
    if losing_admin and UserModel.objects(role="admin", is_active=True).count() <= 1:
        raise HTTPException(status_code=409, detail="Cannot remove or deactivate the last active admin")

    user.role = new_role
    user.is_active = new_active
    user.save()
    return {
        "id":          str(user.id),
        "name":        user.name,
        "email":       user.email,
        "role":        user.role,
        "departments": list(user.departments or []),
        "is_active":   user.is_active,
    }


@router.delete("/auth/users/{user_id}")
def delete_user(user_id: str, admin=Depends(require_admin)):
    """Admin only — delete a user"""
    user = UserModel.objects(id=user_id).first()
    if not user:
        raise HTTPException(status_code=404, detail="User not found")
    if user.role == "admin" and user.is_active and UserModel.objects(role="admin", is_active=True).count() <= 1:
        raise HTTPException(status_code=409, detail="Cannot delete the last active admin")
    user.delete()
    return {"message": "User deleted"}


from app.models.models import EmailCredentialModel


class EmailCredentialSchema(BaseModel):
    imap_host:      str = "imap.gmail.com"
    imap_port:      int = 993
    email_address:  str
    email_password: str


@router.post("/auth/email-credentials")
def save_email_credentials(
    data: EmailCredentialSchema,
    user: dict = Depends(get_current_user),
):
    """Save IMAP credentials for the currently logged-in user only."""
    user_id       = str(user["user_id"])
    encrypted_pwd = encrypt_password(data.email_password)  # ← encrypt before saving

    cred = EmailCredentialModel.objects(user_id=user_id).first()
    if cred:
        cred.imap_host      = data.imap_host
        cred.imap_port      = data.imap_port
        cred.email_address  = data.email_address
        cred.email_password = encrypted_pwd  # ← encrypted
        cred.is_active      = True
    else:
        cred = EmailCredentialModel(
            user_id        = user_id,
            imap_host      = data.imap_host,
            imap_port      = data.imap_port,
            email_address  = data.email_address,
            email_password = encrypted_pwd,  # ← encrypted
            is_active      = True,
        )
    cred.save()
    # password never returned
    return {
        "message":       "Credentials saved",
        "email_address": cred.email_address,
        "imap_host":     cred.imap_host,
        "imap_port":     cred.imap_port,
    }


@router.get("/auth/email-credentials")
def get_email_credentials(user: dict = Depends(get_current_user)):
    """Returns ONLY the current user's credentials. Password never included."""
    user_id = str(user["user_id"])
    cred = EmailCredentialModel.objects(user_id=user_id).first()
    if not cred:
        raise HTTPException(status_code=404, detail="No email credentials configured")
    return {
        "email_address":  cred.email_address,
        "imap_host":      cred.imap_host,
        "imap_port":      cred.imap_port,
        "is_active":      cred.is_active,
        "last_synced_at": cred.last_synced_at.isoformat() if cred.last_synced_at else None,
        # email_password intentionally excluded
    }


@router.delete("/auth/email-credentials")
def delete_email_credentials(user: dict = Depends(get_current_user)):
    """Delete the current user's email credentials. Only affects the logged-in user."""
    user_id = str(user["user_id"])
    cred = EmailCredentialModel.objects(user_id=user_id).first()
    if not cred:
        raise HTTPException(status_code=404, detail="No credentials found")
    cred.delete()
    return {"message": "Email credentials removed"}