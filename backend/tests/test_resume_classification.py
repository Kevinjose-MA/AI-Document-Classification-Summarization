"""
Regression tests: résumés/CVs are routed to HR.

Production incident: a software engineer's résumé was routed to engineering because its
skills and projects matched the engineering keywords ("api", "database", "code", ...)
more often than the HR keywords, and "résumé" (accented) did not match "resume".

No network and no quota: generate_text_completion returns "" (as it does when Gemini fails),
which is also the situation in which the keyword fallback decided the production case.
"""
import pytest

import app.services.extractor as ex
from evaluation.evaluate import prediction_source

SWE_RESUME = (
    "Résumé\nSoftware Engineer\n"
    "Summary: Backend developer with 2 years of experience building REST APIs and data pipelines.\n"
    "Experience: Software Engineering Intern, Acme Tech (2024). Built a FastAPI service and designed "
    "the database schema; improved API latency by 40%. Implemented caching and wrote unit tests for "
    "the code base.\n"
    "Projects: Document intelligence platform - system design, architecture and implementation of an "
    "OCR pipeline; API key rotation.\n"
    "Education: B.Tech in Computer Science, 2025.\n"
    "Skills: Python, JavaScript, React, MongoDB, SQL, Docker, Git."
)
MAINTENANCE_REPORT = (
    "Rolling Stock Maintenance Report - Train Set 07\n"
    "Inspection of bogie suspension and brake system completed at Muttom depot. Wheel profile "
    "measurements within specification.\nReplaced worn brake pads on car 2. Traction motor insulation "
    "test passed. Next preventive maintenance due in 30 days."
)
RECRUITMENT_NOTICE = (
    "Recruitment Notice\nKochi Metro Rail Limited invites applications for the post of Station "
    "Controller.\nEligibility: Diploma in Electrical Engineering with 2 years of experience. Age limit "
    "35.\nCandidates must upload their resume and educational certificates. Selection by written test "
    "and interview.\nSalary: as per company pay scale."
)
TECH_PROJECT_REPORT = (
    "Project Report: CBTC Signalling Upgrade\nThis report describes the system design and architecture "
    "of the communication-based train control upgrade.\nImplementation phases, interface specification "
    "for the zone controller, and integration with the existing database of track circuits."
)
TECH_DOC_MENTIONING_SKILLS = (
    "API Gateway Design Document\nThis specification covers the architecture, database layout and "
    "implementation plan. The team has experience with similar systems; required skills include "
    "Python and SQL. Education sessions for operators are planned."
)


@pytest.fixture(autouse=True)
def gemini_unavailable(monkeypatch):
    monkeypatch.setattr(ex, "generate_text_completion", lambda *a, **k: "")


@pytest.mark.parametrize("filename", ["Kevin_Resume.pdf", "profile.pdf", "document.docx"])
def test_software_engineer_resume_goes_to_hr(filename):
    r = ex.classify_department(SWE_RESUME, filename)
    assert r["department"] == "hr"
    assert r["method"] == "document_type"
    # The keyword evidence is still reported, and on its own it favours engineering.
    assert r["keyword_scores"]["engineering"] > r["keyword_scores"]["hr"]


@pytest.mark.parametrize("filename, heading", [
    ("candidate_cv.pdf", "Software Engineer"),
    ("Anita-CV.pdf", "Profile"),
    ("upload.pdf", "CURRICULUM VITAE"),
    ("upload.pdf", "RESUME"),
    ("upload.pdf", "Résumé"),
    ("upload.pdf", "CV - Anita Thomas"),
])
def test_resume_markers_in_filename_or_heading(filename, heading):
    text = (f"{heading}\nExperience: built APIs and database code.\n"
            "Education: B.Tech.\nSkills: Python.")
    assert ex.classify_department(text, filename)["department"] == "hr"


@pytest.mark.parametrize("name, filename, text, expected_dept, expected_method", [
    ("maintenance report", "bogie_maintenance_report.pdf", MAINTENANCE_REPORT, "engineering", "keyword_fallback"),
    # Whole-word matching: "educational" no longer counts as "education", so HR has 2 hits (not a
    # clear winner) and, with Gemini stubbed out here, the weak keyword fallback still picks hr.
    ("recruitment notice", "recruitment_notice_2026.pdf", RECRUITMENT_NOTICE, "hr", "keyword_fallback"),
    ("technical project report", "signalling_upgrade_project_report.pdf", TECH_PROJECT_REPORT, "engineering", "keyword_fallback"),
    ("tech doc mentioning experience/skills", "api_gateway_design.pdf", TECH_DOC_MENTIONING_SKILLS, "engineering", "keyword_fallback"),
])
def test_non_resume_documents_keep_existing_classification(name, filename, text, expected_dept, expected_method):
    r = ex.classify_department(text, filename)
    assert (r["department"], r["method"]) == (expected_dept, expected_method), name


def test_marker_without_cv_sections_is_not_treated_as_resume():
    """A notice asking applicants to attach a résumé is not itself a résumé."""
    text = "Please attach your resume to the application form and submit it at the counter."
    assert not ex._looks_like_resume(text, "notice.pdf")


def test_cv_sections_without_marker_are_not_treated_as_resume():
    assert not ex._looks_like_resume(TECH_DOC_MENTIONING_SKILLS, "api_gateway_design.pdf")


@pytest.mark.parametrize("filename", ["cvs_pharmacy_invoice.pdf", "resumed_operations.pdf", "cvt_gearbox.pdf"])
def test_marker_must_be_a_whole_word(filename):
    text = "Experience the new service. Skills workshop. Education programme."
    assert not ex._looks_like_resume(text, filename)


def test_marker_deep_in_body_does_not_count():
    text = ("Station operations bulletin. " * 20) + "Experience and skills of staff. Resume duties on Monday."
    assert not ex._looks_like_resume(text, "bulletin.pdf")


def test_evaluation_counts_document_type_as_classifier_prediction():
    row = {"has_prediction": True, "pred": {"classification_method": "document_type"}}
    assert prediction_source(row) == "classifier"


# ── Whole-word keyword matching, responsibility prompt, weak-fallback review ──

def test_keywords_match_whole_words_only():
    text = "Monday agenda: standard capital works and syntax review."
    assert ex._detect_sensitivity(text, "minutes.pdf") != "high"      # no "nda"
    assert ex.classify_department(text, "minutes.pdf")["keyword_scores"] == {}   # no api/tax


def test_keywords_still_match_plurals_and_file_name_words():
    assert ex._term_count(ex._haystack("Two invoices attached.", "x.pdf"), "invoice") == 1
    assert ex._term_count(ex._haystack("", "john_cv.pdf"), "cv") == 1


def test_llm_prompt_lists_department_responsibilities(monkeypatch):
    prompts = []
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: prompts.append(p) or "general")
    r = ex.classify_department("The office will be closed on Friday.", "notice.pdf")
    assert r == {"department": "general", "method": "llm", "keyword_scores": {}, "llm_error": False}
    for dept in ex.DEPARTMENTS:
        assert f"- {dept}: {ex.DEPARTMENT_RESPONSIBILITIES[dept]}" in prompts[0]


def test_weak_keyword_fallback_is_sent_to_review():
    # Tied finance/legal evidence is ambiguous; Gemini is stubbed out, so the weak fallback decides.
    text = "The invoice refers to the agreement. " * 40
    summary = {"purpose": "x" * 80, "key_points": ["a", "b", "c", "d", "e"]}
    meta = ex._enrich_text(text, "note.pdf", summary=summary, timings={})
    assert meta["classification"]["method"] == "keyword_fallback"
    assert meta["confidence"] == ex._EVIDENCE_CONFIDENCE["keyword_fallback"]
    assert meta["routing_status"] == "review"
    assert "AI classifier was unavailable" in meta["routing_reason"]


# ── Evidence-based confidence ──

LONG = "x" * 60

@pytest.mark.parametrize("classification, expected", [
    ({"department": "hr", "method": "document_type", "keyword_scores": {"engineering": 9}}, 0.90),
    ({"department": "legal", "method": "llm", "keyword_scores": {"legal": 2, "finance": 1}}, 0.80),
    ({"department": "legal", "method": "llm", "keyword_scores": {"legal": 2, "finance": 2}}, 0.80),
    ({"department": "general", "method": "llm", "keyword_scores": {}}, 0.60),
    ({"department": "hr", "method": "llm", "keyword_scores": {"finance": 2}}, 0.50),
    ({"department": "finance", "method": "keyword_fallback", "keyword_scores": {"finance": 1}}, 0.40),
    ({"department": "general", "method": "default", "keyword_scores": {}}, 0.20),
])
def test_confidence_follows_classification_evidence(classification, expected):
    assert ex._estimate_confidence(LONG, classification) == expected


def test_confidence_low_for_very_short_text():
    c = {"department": "finance", "method": "llm", "keyword_scores": {"finance": 5}}
    assert ex._estimate_confidence("invoice", c) == 0.20


def test_llm_only_auto_routes_only_when_low_sensitivity():
    assert ex._resolve_routing_status(0.60, "low", "general") == "ready"
    assert ex._resolve_routing_status(0.60, "medium", "general") == "review"
    assert ex._resolve_routing_status(0.80, "medium", "legal") == "ready"


# ── Keywords never decide alone (real-set finding: keyword "clear winner" right 3/8) ──

STRONG_FINANCE = "Invoice payment budget invoice payment audit invoice. " * 5


def test_strong_keywords_still_ask_the_llm_and_agreement_auto_routes(monkeypatch):
    calls = []
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: calls.append(p) or "finance")
    summary = {"purpose": "x" * 80, "key_points": ["a"]}
    meta = ex._enrich_text(STRONG_FINANCE, "note.pdf", summary=summary, timings={})
    assert calls, "a keyword clear winner must not skip the LLM"
    assert meta["classification"]["method"] == "llm"
    assert meta["confidence"] == ex._EVIDENCE_CONFIDENCE["llm_corroborated"]


def test_llm_disagreeing_with_strong_keywords_goes_to_review(monkeypatch):
    monkeypatch.setattr(ex, "generate_text_completion", lambda p, **k: "compliance")
    summary = {"purpose": "x" * 80, "key_points": ["a"]}
    meta = ex._enrich_text(STRONG_FINANCE, "note.pdf", summary=summary, timings={})
    assert meta["department"] == "compliance"
    assert meta["confidence"] == ex._EVIDENCE_CONFIDENCE["llm_contradicted"]
    assert meta["routing_status"] == "review"


def test_llm_exception_is_marked_as_outage(monkeypatch):
    def boom(*a, **k):
        raise RuntimeError("429 quota exceeded")
    monkeypatch.setattr(ex, "generate_text_completion", boom)
    r = ex.classify_department(STRONG_FINANCE, "note.pdf")
    assert r["method"] == "keyword_fallback" and r["llm_error"] is True
