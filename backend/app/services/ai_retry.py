"""Reprocess documents whose AI steps failed because the AI service was unavailable.

Run by the scheduler (app.main). A document is retried only while ai_status is
"unavailable" (a reviewer's action sets it to "manual" and stops retries), at most
MAX_RETRIES times. A batch stops at the first document that still fails, so an
exhausted quota is not burned on the rest of the queue.
"""
import logging
import os

from app.models.models import DocumentModel
from app.services import blob_storage, storage
from app.services.departments import departments_for
from app.services.extractor import ai_unavailable, extract_clauses_from_bytes
from app.services.ingestion import _log

logger = logging.getLogger("AI_RETRY")

MAX_RETRIES = 5
BATCH_SIZE = 5


def _load_bytes(doc) -> bytes:
    if doc.storage_provider == "cloudinary" and doc.file_url:
        return blob_storage.load(doc.file_url)[0]
    if doc.file_id:
        return storage.load(doc.file_id)[0]
    if doc.storage_path and os.path.exists(doc.storage_path):
        with open(doc.storage_path, "rb") as f:
            return f.read()
    raise FileNotFoundError(f"no stored file for document {doc.id}")


def retry_one(doc) -> bool:
    """Reprocess one document. Returns True if the AI steps succeeded this time."""
    metadata = extract_clauses_from_bytes(_load_bytes(doc), doc.filename, enrich=True,
                                          departments=departments_for(doc.org_id))
    clauses, metadata = metadata.get("clauses", []), metadata.get("metadata", {})
    ok = not ai_unavailable(metadata)
    doc.ai_retries = (doc.ai_retries or 0) + 1
    if ok:
        old_status, old_dept = doc.routing_status, doc.department
        doc.clauses        = clauses
        doc.summary        = metadata.get("summary", {})
        doc.department     = metadata.get("department", "general").strip().lower()
        doc.sensitivity    = metadata.get("sensitivity", "medium").strip().lower()
        doc.routing_status = metadata.get("routing_status", "review").strip().lower()
        doc.document_type  = metadata.get("document_type")
        doc.risk_level     = metadata.get("risk_level")
        doc.language       = metadata.get("language")
        doc.confidence     = str(metadata.get("confidence", ""))
        doc.ocr_text       = metadata.get("ocr_text", "")
        doc.visual_only    = bool(metadata.get("visual_only", False))
        doc.ai_status      = None
        doc.save()
        _log(doc.id, doc.filename, "reprocessed",
             f"AI service available again; reprocessed. Department '{old_dept}' -> "
             f"'{doc.department}', status '{old_status}' -> '{doc.routing_status}'.",
             agent="ai-retry", from_status=old_status, to_status=doc.routing_status,
             user_id=doc.user_id,
             metadata={"routing_reason": metadata.get("routing_reason"),
                       "confidence": metadata.get("confidence"), "attempt": doc.ai_retries})
    else:
        if doc.ai_retries >= MAX_RETRIES:
            doc.ai_status = "manual"   # give up; it stays in review for a person
            _log(doc.id, doc.filename, "ai_retry_exhausted",
                 f"AI still unavailable after {doc.ai_retries} retries; left for manual review.",
                 agent="ai-retry", to_status=doc.routing_status, user_id=doc.user_id)
        doc.save()
    return ok


def run_ai_retry() -> int:
    """Retry a batch of queued documents. Returns how many succeeded."""
    queue = DocumentModel.objects(ai_status="unavailable").order_by("received_at").limit(BATCH_SIZE)
    done = 0
    for doc in queue:
        try:
            if not retry_one(doc):
                logger.info("AI still unavailable; stopping this batch")
                break
            done += 1
        except Exception as e:   # one bad document must not stop the scheduler
            logger.warning(f"Retry failed for document {doc.id}: {e}")
            doc.ai_retries = (doc.ai_retries or 0) + 1
            if doc.ai_retries >= MAX_RETRIES:
                doc.ai_status = "manual"
            try:
                doc.save()
            except Exception:
                pass
    if done:
        logger.info(f"Reprocessed {done} document(s)")
    return done
