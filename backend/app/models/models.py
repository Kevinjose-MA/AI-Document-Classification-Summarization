from mongoengine import (
    Document,
    StringField,
    DateTimeField,
    ListField,
    DictField,
    BooleanField,
    IntField,
)
from datetime import datetime

from app.core.constants import ROLES


class OrganizationModel(Document):
    """A customer (tenant). Every user, document, audit entry and source belongs to one."""
    name        = StringField(required=True, max_length=120)
    created_at  = DateTimeField(default=datetime.utcnow)
    # [{key, label, responsibility, keywords}]; empty = default departments
    # (validated by app.services.departments.validate_departments)
    departments = ListField(DictField(), default=list)

    meta = {"collection": "organizations"}


class UserModel(Document):
    email      = StringField(required=True, unique=True)
    password   = StringField(required=True)
    name       = StringField()
    username   = StringField(unique=True, required=True)
    role       = StringField(
        choices=ROLES,  # app.core.constants — kept in sync with admin validation
        default="user"
    )
    departments = ListField(StringField(), default=[])
    created_at  = DateTimeField(default=datetime.utcnow)
    is_active   = BooleanField(default=True)
    # None only for accounts created before multi-tenancy (see scripts/migrate_to_orgs.py).
    org_id      = StringField(default=None)
    # Set for accounts an admin created with a temporary password; cleared by /auth/change-password.
    must_change_password = BooleanField(default=False)

    meta = {"collection": "users", "indexes": ["email", "username", "org_id"]}


class EmailCredentialModel(Document):
    user_id       = StringField(required=True, unique=True)
    imap_host     = StringField(required=True, default="imap.gmail.com")
    imap_port     = IntField(default=993)
    email_address = StringField(required=True)
    email_password = StringField(required=True)
    is_active     = BooleanField(default=True)
    connected_at  = DateTimeField(default=datetime.utcnow)
    last_synced_at = DateTimeField()

    meta = {"collection": "email_credentials", "indexes": ["user_id"]}


class DocumentModel(Document):
    user_id    = StringField(required=True)
    org_id     = StringField(default=None)   # the uploader's organization
    filename   = StringField(required=True)
    file_hash  = StringField(required=True)
    file_size  = IntField()
    content_type = StringField()
    version    = IntField(default=1)
    source     = StringField(default="manual")   # manual | email | maximo | scan | whatsapp | cloud_link
    purpose    = StringField()
    received_at = DateTimeField(default=datetime.utcnow)

    # ── Storage ───────────────────────────────────────────────────────────────
    # file_id        → GridFS object ID (new — cloud, works from any machine)
    # storage_path   → local filesystem path (legacy — kept for old documents)
    # public_id      → Cloudinary public ID when using external blob storage
    # file_url       → External URL for preview/download
    # storage_provider → storage backend name: cloudinary | gridfs | local
    # Only one of file_id / file_url / storage_path will be used for new documents.
    file_id          = StringField(default=None)   # GridFS ID
    storage_path     = StringField(default=None)   # legacy local path
    storage_provider = StringField(default="gridfs")
    public_id        = StringField(default=None)
    file_url         = StringField(default=None)

    encrypted_external = BooleanField(default=False)

    summary        = DictField()
    department     = StringField()
    sensitivity    = StringField()
    routing_status = StringField()
    clauses        = ListField(DictField())
    status         = StringField(default="processing")

    # AI enrichment fields
    document_type = StringField(default=None)
    risk_level    = StringField(default=None)
    language      = StringField(default=None)
    confidence    = StringField(default=None)
    ocr_text      = StringField(default="")
    visual_only   = BooleanField(default=False)
    # "unavailable": an AI step failed (quota/outage) and the document is queued for an
    # automatic retry; "manual": a reviewer acted, so retries stop. None = AI ran normally.
    ai_status     = StringField(default=None)
    ai_retries    = IntField(default=0)

    # Audit / escalation
    escalated_at  = DateTimeField(default=None)
    reviewed_at   = DateTimeField(default=None)
    reviewed_by   = StringField(default=None)

    # Legacy
    title      = StringField()
    url        = StringField()
    uploadedBy = StringField()
    uploadedAt = DateTimeField()
    __v        = IntField()

    meta = {
        "collection": "documents",
        "indexes": ["user_id", "department", "file_hash", "routing_status", "received_at"],
        "strict": False,
    }


class AuditLogModel(Document):
    """Every agent decision logged here for PS2 auditability requirement."""
    document_id  = StringField(required=True)
    filename     = StringField()
    event        = StringField(required=True)   # ingested | classified | routed | reviewed | escalated | failed | retried
    detail       = StringField()                # human-readable description
    agent        = StringField()                # ocr | classifier | router | escalation | human
    from_status  = StringField()
    to_status    = StringField()
    user_id      = StringField()                # set if a human triggered this
    metadata     = DictField()                  # any extra context (confidence, department, etc.)
    timestamp    = DateTimeField(default=datetime.utcnow)
    org_id       = StringField(default=None)   # copied from the document on save

    def clean(self):
        # Every writer gets tenant scoping without passing org_id explicitly.
        if self.org_id is None and self.document_id:
            try:
                doc = DocumentModel.objects(id=self.document_id).only("org_id").first()
            except Exception:
                doc = None
            self.org_id = getattr(doc, "org_id", None)

    meta = {
        "collection": "audit_logs",
        "indexes": ["document_id", "timestamp", "event", "org_id"],
        "ordering": ["-timestamp"],
    }