from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field
from passlib.context import CryptContext
import jwt
from datetime import datetime, timedelta

from app.models.models import OrganizationModel, UserModel
from app.core.config import SECRET_KEY
from app.core.constants import ROLES
from app.services.departments import department_keys

from fastapi import Depends
from app.core.encryption import encrypt_password
# Re-exported so existing `from app.api.auth import get_current_user` imports keep working.
from app.core.security import get_current_user, get_current_user_model, require_admin  # noqa: F401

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
    # Public sign-up creates a NEW organization and makes the registrant its admin.
    # It can never join an existing organization: people join one only when that
    # organization's admin adds them (POST /auth/users). Any extra field a client
    # sends (e.g. "role") is ignored.
    email: str
    password: str = Field(min_length=8, max_length=128)
    name: str
    organization: str = Field(min_length=2, max_length=120)


class CreateUserSchema(BaseModel):
    email: str
    password: str = Field(min_length=8, max_length=128)   # temporary; shared by the admin
    name: str
    role: str = "user"
    departments: list[str] = []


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


def _unique_username(email: str) -> str:
    base = username = email.split("@")[0]
    suffix = 1
    while UserModel.objects(username=username).first():
        username = f"{base}{suffix}"
        suffix += 1
    return username


def _clean_departments(departments, org_id) -> list:
    allowed = department_keys(org_id)
    depts = sorted({d.lower().strip() for d in departments if d and d.strip()})
    invalid = [d for d in depts if d not in allowed]
    if invalid:
        raise HTTPException(status_code=400,
                            detail=f"Invalid departments {invalid}. Choose from: {allowed}")
    return depts


def _org_name(org_id):
    if not org_id:
        return None
    org = OrganizationModel.objects(id=org_id).first()
    return org.name if org else None


def _user_in_my_org(user_id: str, admin: dict) -> UserModel:
    """404 for users of other organizations, so their ids cannot be probed."""
    try:
        user = UserModel.objects(id=user_id).first()
    except Exception:
        user = None
    if not user or (user.org_id or None) != admin.get("org_id"):
        raise HTTPException(status_code=404, detail="User not found")
    return user


def _active_admins(org_id) -> int:
    return UserModel.objects(role="admin", is_active=True, org_id=org_id).count()


# ----------------------
# Routes
# ----------------------
@router.post("/auth/register")
def register(data: RegisterSchema):
    if UserModel.objects(email=data.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")

    org = OrganizationModel(name=data.organization.strip())
    org.save()
    user = UserModel(
        email=data.email,
        password=hash_password(data.password),
        name=data.name,
        role="admin",               # admin of their own, new, empty organization only
        departments=[],
        username=_unique_username(data.email),
        org_id=str(org.id),
    )
    try:
        user.save()
    except Exception:
        org.delete()                # no orphan organizations
        raise

    return {
        "token": create_token(user.id, user.role),
        "user": {"email": user.email, "name": user.name, "role": user.role, "username": user.username,
                 "organization": org.name},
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
        "user": {"email": user.email, "name": user.name, "role": user.role,
                 "organization": _org_name(user.org_id),
                 "must_change_password": bool(user.must_change_password)},
    }


class ChangePasswordSchema(BaseModel):
    current_password: str = Field(max_length=128)
    new_password: str = Field(min_length=8, max_length=128)


@router.post("/auth/change-password")
def change_password(data: ChangePasswordSchema, user: UserModel = Depends(get_current_user_model)):
    if not verify_password(data.current_password, user.password):
        raise HTTPException(status_code=400, detail="Current password is incorrect")
    if data.new_password == data.current_password:
        raise HTTPException(status_code=400, detail="Choose a password different from the current one")
    user.password = hash_password(data.new_password)
    user.must_change_password = False
    user.save()
    return {"ok": True}

class UpdateUserSchema(BaseModel):
    role:        str | None = None
    is_active:   bool | None = None
    departments: list[str] | None = None


# ── Add these 3 routes at the bottom of auth.py ───────────────

@router.get("/auth/users")
def list_users(admin=Depends(require_admin)):
    """Admin only — list the users of the admin's organization"""
    users = UserModel.objects(org_id=admin.get("org_id")).order_by("-created_at")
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


@router.post("/auth/users", status_code=201)
def create_user(data: CreateUserSchema, admin=Depends(require_admin)):
    """Admin only — add a user to the admin's organization with a temporary password."""
    if UserModel.objects(email=data.email).first():
        raise HTTPException(status_code=400, detail="Email already registered")
    role = data.role.lower()
    if role not in ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {list(ROLES)}")
    user = UserModel(
        email=data.email, password=hash_password(data.password), name=data.name,
        role=role, departments=_clean_departments(data.departments, admin.get("org_id")),
        username=_unique_username(data.email), org_id=admin.get("org_id"),
        must_change_password=True,
    )
    user.save()
    return {"id": str(user.id), "name": user.name, "email": user.email, "role": user.role,
            "departments": list(user.departments), "is_active": user.is_active}


@router.patch("/auth/users/{user_id}")
def update_user(user_id: str, data: UpdateUserSchema, admin=Depends(require_admin)):
    """Admin only — update role and/or active status"""
    user = _user_in_my_org(user_id, admin)

    new_role = data.role.lower() if data.role is not None else user.role
    if new_role not in ROLES:
        raise HTTPException(status_code=400, detail=f"Invalid role. Choose from: {list(ROLES)}")

    new_active = data.is_active if data.is_active is not None else user.is_active

    if data.departments is not None:
        user.departments = _clean_departments(data.departments, admin.get("org_id"))

    # Never allow an organization to lose its last active admin (lock-out protection).
    losing_admin = user.role == "admin" and user.is_active and (new_role != "admin" or not new_active)
    if losing_admin and _active_admins(user.org_id) <= 1:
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
    """Admin only — delete a user of the admin's organization"""
    user = _user_in_my_org(user_id, admin)
    if user.role == "admin" and user.is_active and _active_admins(user.org_id) <= 1:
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