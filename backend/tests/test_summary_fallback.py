"""
Regression tests: summaries produced when the AI model is unavailable.

Production incident: Gemini returned 403 ("API key was reported as leaked"), every
summarization call came back empty, and the deterministic fallback quoted sentences from
the document. The UI presented those quotes as an "AI Intelligence Report", and the
fallback even filled "Risks & Implications" with an arbitrary sentence.

These tests use no network and no quota: generate_text_completion is replaced with the
empty string that the real wrapper returns after an API error.
"""
import re

import pytest

import app.services.extractor as ex

# Clearly unrelated to the project description seen in production.
METRO_NOTICE = (
    "Kochi Metro Rail maintenance notice. Track inspection between Aluva and Edappally will "
    "take place on Sunday from 22:00 to 04:00. Trains will run every 20 minutes during this "
    "window. Contractors must submit safety clearance forms before entering the viaduct. "
    "Failure to comply is a safety risk."
)
CANTEEN_MEMO = (
    "Canteen timings are changing from next week. Breakfast will be served from 7:30 to 9:30 "
    "at the Muttom depot. Lunch moves to the first floor of the administrative block. Staff "
    "should carry their ID cards to the counter."
)
PROJECT_DESCRIPTION_MARKERS = ("Railway", "Render", "API key rotation", "clause-level caching",
                               "lazy model loading", "backend performance")


@pytest.fixture
def gemini_unavailable(monkeypatch):
    calls = []

    def _failed_completion(*args, **kwargs):
        calls.append(kwargs.get("max_tokens"))
        return ""          # what generate_text_completion returns after a 403 / any API error

    monkeypatch.setattr(ex, "generate_text_completion", _failed_completion)
    monkeypatch.setattr("time.sleep", lambda s: None)   # skip the per-chunk retry backoff
    return calls


def _all_summary_text(summary):
    return " ".join([summary["purpose"], *summary["key_points"], summary["risks_or_implications"]])


def _normalised(text):
    return re.sub(r"\s+", " ", text).strip()


def test_fallback_is_labelled_and_quotes_only_the_uploaded_document(gemini_unavailable):
    summary = ex.generate_summary(METRO_NOTICE)

    assert gemini_unavailable, "the AI pipeline was attempted first"
    assert summary["summary_status"] == ex.SUMMARY_STATUS_EXTRACTIVE
    assert summary["data_quality_notes"] == ex.EXTRACTIVE_NOTE
    assert summary["purpose"].startswith("Kochi Metro Rail maintenance notice.")

    doc = _normalised(METRO_NOTICE)
    for part in [summary["purpose"], *summary["key_points"], summary["risks_or_implications"]]:
        assert _normalised(part) in doc, f"not quoted from the document: {part!r}"
    for marker in PROJECT_DESCRIPTION_MARKERS:
        assert marker not in _all_summary_text(summary)


def test_fallback_does_not_present_an_arbitrary_sentence_as_a_risk(gemini_unavailable):
    summary = ex.generate_summary(CANTEEN_MEMO)       # no risk-related sentence at all
    assert summary["summary_status"] == ex.SUMMARY_STATUS_EXTRACTIVE
    assert summary["risks_or_implications"] == ""
    assert "Canteen timings" in summary["purpose"]


def test_genuine_risk_sentence_is_still_reported(gemini_unavailable):
    summary = ex.generate_summary(METRO_NOTICE)
    assert summary["risks_or_implications"] == "Failure to comply is a safety risk."


def test_fallback_output_differs_per_document(gemini_unavailable):
    """No cached or shared text: each document's fallback comes from its own content."""
    a, b = ex.generate_summary(METRO_NOTICE), ex.generate_summary(CANTEEN_MEMO)
    assert a["purpose"] != b["purpose"]
    assert "Canteen" not in _all_summary_text(a) and "Metro" not in _all_summary_text(b)


@pytest.mark.parametrize("text", ["", "   ", "Too short.", "12345 67890 " * 6, "#### $$$$ %%%% " * 5])
def test_no_usable_text_gives_explicit_unavailable_state(gemini_unavailable, text):
    summary = ex.generate_summary(text)
    assert summary["summary_status"] == ex.SUMMARY_STATUS_UNAVAILABLE
    assert summary["key_points"] == [] and summary["risks_or_implications"] == ""
    assert summary["purpose"].startswith("Summary unavailable")


def test_malayalam_text_is_usable_for_the_fallback():
    text = "മെട്രോ ട്രെയിനുകൾ ഞായറാഴ്ച വൈകിട്ട് സർവീസ് നിർത്തും. യാത്രക്കാർ ശ്രദ്ധിക്കുക."
    summary = ex._simple_text_summary(text)
    assert summary["summary_status"] == ex.SUMMARY_STATUS_EXTRACTIVE
    assert "മെട്രോ" in summary["purpose"]


def test_ingestion_stores_labelled_fallback_from_the_uploaded_file(gemini_unavailable):
    """Full extractor path for an uploaded .txt while Gemini is failing."""
    body = (METRO_NOTICE + " ") * 3
    result = ex.extract_clauses_from_bytes(body.encode("utf-8"), "metro_notice.txt")
    summary = result["metadata"]["summary"]
    assert summary["summary_status"] == ex.SUMMARY_STATUS_EXTRACTIVE
    assert summary["purpose"].startswith("Kochi Metro Rail maintenance notice.")
    for marker in PROJECT_DESCRIPTION_MARKERS:
        assert marker not in _all_summary_text(summary)
    # Classification/routing still ran and produced its usual fields.
    for key in ("department", "routing_status", "confidence", "sensitivity"):
        assert key in result["metadata"]


def test_successful_ai_summary_is_not_labelled(monkeypatch):
    monkeypatch.setattr(ex, "generate_text_completion", lambda *a, **k: (
        '{"chunk_id": 0, "key_points": ["k"], "local_summary": "s", "entities": {}, '
        '"decisions_or_actions": [], "quality_flags": []}' if k.get("max_tokens") != ex._REDUCE_MAX_TOKENS
        else '{"purpose": "An AI summary of the metro notice.", "key_points": ["k"], '
             '"risks_or_implications": "r"}'))
    summary = ex.generate_summary(METRO_NOTICE)
    assert summary["purpose"] == "An AI summary of the metro notice."
    assert "summary_status" not in summary
