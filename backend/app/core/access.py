"""
Central document access policy.

Every document route asks this module, instead of re-implementing role checks inline.

Rules (Phase 1 — user + department isolation):
  view          admin | uploader | member of the document's department
  route/review  admin | member of the document's CURRENT department
  delete        admin | uploader                       (unchanged from before)

A caller who may not view a document gets 404, never 403, so document IDs cannot
be probed for existence and no metadata is revealed.

Tenant isolation: `_same_org` is evaluated before every other rule, so even an admin
only ever sees their own organization. Accounts and documents created before
multi-tenancy have org_id None and only match each other.
"""
from typing import Iterable, Optional

from fastapi import HTTPException
from mongoengine.queryset.visitor import Q

from app.models.models import DocumentModel

NOT_FOUND = HTTPException(status_code=404, detail="Document not found")


def is_admin(user: dict) -> bool:
    return user.get("role") == "admin"


def _same_org(user: dict, doc) -> bool:
    return user.get("org_id") == getattr(doc, "org_id", None)


def _is_owner(user: dict, doc) -> bool:
    return str(doc.user_id) == str(user.get("user_id"))


def _in_doc_department(user: dict, doc) -> bool:
    dept = (doc.department or "").lower()
    return bool(dept) and dept in set(user.get("departments") or [])


def can_view(user: dict, doc) -> bool:
    if not _same_org(user, doc):
        return False
    return is_admin(user) or _is_owner(user, doc) or _in_doc_department(user, doc)


def can_route(user: dict, doc) -> bool:
    if not _same_org(user, doc):
        return False
    return is_admin(user) or _in_doc_department(user, doc)


def can_delete(user: dict, doc) -> bool:
    if not _same_org(user, doc):
        return False
    return is_admin(user) or _is_owner(user, doc)


def _load(doc_id: str) -> Optional[DocumentModel]:
    try:
        return DocumentModel.objects(id=doc_id).first()
    except Exception:  # malformed ObjectId etc. -> indistinguishable from "missing"
        return None


def get_viewable_document(doc_id: str, user: dict) -> DocumentModel:
    doc = _load(doc_id)
    if doc is None or not can_view(user, doc):
        raise NOT_FOUND
    return doc


def visible_documents_q(user: dict) -> Q:
    """Query filter equivalent to can_view, for list/search/chat endpoints."""
    same_org = Q(org_id=user.get("org_id"))   # None matches pre-migration documents only
    if is_admin(user):
        return same_org
    return same_org & (Q(user_id=str(user.get("user_id"))) | Q(department__in=list(user.get("departments") or [])))


def visible_documents(user: dict, document_ids: Optional[Iterable[str]] = None):
    qs = DocumentModel.objects(visible_documents_q(user))
    if document_ids:
        from bson import ObjectId
        valid = [i for i in document_ids if ObjectId.is_valid(str(i))]
        if not valid:
            return DocumentModel.objects.none()
        qs = qs.filter(id__in=valid)
    return qs
