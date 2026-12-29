"""The caller's organization and its department configuration."""
import asyncio

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel

from app.core.security import get_current_user, require_admin
from app.models.ingestion_source import IngestionSourceModel
from app.models.models import DocumentModel, OrganizationModel, UserModel
from app.services.departments import (default_departments, departments_for,
                                      validate_departments)

router = APIRouter()


def _org_or_404(org_id):
    org = OrganizationModel.objects(id=org_id).first() if org_id else None
    if not org:
        raise HTTPException(404, "This account does not belong to an organization yet")
    return org


@router.get("/org")
def get_org(user=Depends(get_current_user)):
    """Readable by every member: the UI needs the department list for dropdowns."""
    org = OrganizationModel.objects(id=user["org_id"]).first() if user.get("org_id") else None
    return {
        "name": org.name if org else None,
        "departments": departments_for(user.get("org_id")),
        "is_default": not (org and org.departments),
    }


class DepartmentsBody(BaseModel):
    departments: list[dict]


def _in_use(org_id, keys: list) -> dict:
    """Removed departments that still hold documents, members or sources."""
    usage = {}
    for k in keys:
        n_docs = DocumentModel.objects(org_id=org_id, department=k).count()
        n_users = UserModel.objects(org_id=org_id, departments=k).count()
        n_src = IngestionSourceModel.objects(org_id=org_id, department=k).count()
        if n_docs or n_users or n_src:
            usage[k] = {"documents": n_docs, "users": n_users, "sources": n_src}
    return usage


@router.put("/org/departments")
async def put_departments(body: DepartmentsBody, admin=Depends(require_admin)):
    org = await asyncio.to_thread(_org_or_404, admin.get("org_id"))
    try:
        new = validate_departments(body.departments)
    except ValueError as e:
        raise HTTPException(422, str(e))
    old_keys = {d["key"] for d in departments_for(str(org.id))}
    removed = sorted(old_keys - {d["key"] for d in new})
    usage = await asyncio.to_thread(_in_use, str(org.id), removed)
    if usage:
        raise HTTPException(409, {"message": "Reassign these departments' documents, members and "
                                             "sources before removing them", "in_use": usage})
    org.departments = new
    await asyncio.to_thread(org.save)
    return {"name": org.name, "departments": new, "is_default": False}


@router.post("/org/departments/reset")
async def reset_departments(admin=Depends(require_admin)):
    """Back to the default departments (same removal check as an edit)."""
    org = await asyncio.to_thread(_org_or_404, admin.get("org_id"))
    defaults = {d["key"] for d in default_departments()}
    removed = sorted({d["key"] for d in departments_for(str(org.id))} - defaults)
    usage = await asyncio.to_thread(_in_use, str(org.id), removed)
    if usage:
        raise HTTPException(409, {"message": "Reassign these departments first", "in_use": usage})
    org.departments = []
    await asyncio.to_thread(org.save)
    return {"name": org.name, "departments": default_departments(), "is_default": True}
