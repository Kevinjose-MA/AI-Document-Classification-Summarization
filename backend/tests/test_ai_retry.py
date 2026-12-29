"""AI-outage flag and automatic reprocessing."""
import pytest

from app.models.models import DocumentModel
from app.services import ai_retry
from app.services import extractor as ex


@pytest.mark.parametrize("metadata, expected", [
    ({}, False),
    ({"extraction": {"error": "quota"}}, True),
    ({"extraction": {"ocr_errors": {"timeout": 1}}}, True),
    ({"extraction": {"ocr_errors": {"blocked": 1}}}, False),          # content problem, not outage
    ({"classification": {"llm_error": True}}, True),
    ({"classification": {"llm_error": False, "method": "default"}}, False),
    ({"summary": {"summary_status": ex.SUMMARY_STATUS_EXTRACTIVE}}, True),
    ({"summary": {"summary_status": ex.SUMMARY_STATUS_UNAVAILABLE}}, False),  # no text, retry won't help
])
def test_ai_unavailable(metadata, expected):
    assert ex.ai_unavailable(metadata) is expected


def _doc(**kw):
    d = DocumentModel(user_id="u1", filename="a.pdf", file_hash=kw.pop("h", "h1"), file_id="f1",
                      department="general", routing_status="review", ai_status="unavailable", **kw)
    d.save()
    return d


GOOD = {"clauses": [], "metadata": {"department": "finance", "routing_status": "ready", "sensitivity": "low",
                                    "confidence": 0.8, "summary": {"purpose": "p"}, "classification": {}}}
STILL_DOWN = {"clauses": [], "metadata": {"department": "general", "routing_status": "review",
                                          "classification": {"llm_error": True}}}


@pytest.fixture
def stub(monkeypatch):
    monkeypatch.setattr(ai_retry, "_load_bytes", lambda doc: b"%PDF")
    def use(result):
        monkeypatch.setattr(ai_retry, "extract_clauses_from_bytes", lambda *a, **k: result)
    return use


def test_successful_retry_updates_document_and_clears_flag(stub):
    DocumentModel.objects.delete()
    stub(GOOD)
    d = _doc()
    assert ai_retry.run_ai_retry() == 1
    d.reload()
    assert (d.department, d.routing_status, d.ai_status, d.ai_retries) == ("finance", "ready", None, 1)


def test_batch_stops_at_first_failure_and_gives_up_after_max(stub):
    DocumentModel.objects.delete()
    stub(STILL_DOWN)
    a, b = _doc(h="h1"), _doc(h="h2")
    assert ai_retry.run_ai_retry() == 0
    a.reload(); b.reload()
    assert (a.ai_retries, b.ai_retries) == (1, 0)          # quota not burned on the rest
    a.update(set__ai_retries=ai_retry.MAX_RETRIES - 1); a.reload()
    ai_retry.retry_one(a)
    assert a.ai_status == "manual" and a.routing_status == "review"


def test_reviewed_documents_are_not_retried(stub):
    DocumentModel.objects.delete()
    stub(GOOD)
    d = _doc(); d.update(set__ai_status="manual")
    assert ai_retry.run_ai_retry() == 0
    d.reload()
    assert d.department == "general"
