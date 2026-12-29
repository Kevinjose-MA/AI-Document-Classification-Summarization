"""P3.2/P3.3: Gemini OCR, scanned-PDF OCR and their integration with routing.
Gemini is always mocked; no network request is ever made."""
import io
import json

import fitz
import pytest
from PIL import Image

from app.services import extractor, llm, ocr

ML_TEXT = "ബിൽ നമ്പർ: SYN/FIN/2024/0342\nആകെ തുക: ₹74,250\n30 ദിവസത്തിനകം തുക അടയ്ക്കേണ്ടതാണ്."
EN_TEXT = ("Tax Invoice No: SYN/FIN/2024/0117\nAmount payable: Rs. 1,86,400 including GST.\n"
           "Payment is due within 30 days. Invoice amount and tax as per the bank payment terms.")


# ── Fakes ─────────────────────────────────────────────────────────────────────
class FakeResponse:
    def __init__(self, text=None, finish="STOP", raise_on_text=False):
        self._text, self._raise = text, raise_on_text

        class _FR:
            name = finish
        part = type("P", (), {"text": text or ""})()
        content = type("C", (), {"parts": [part] if text else []})()
        self.candidates = [type("Cand", (), {"finish_reason": _FR(), "content": content})()]

    @property
    def text(self):
        if self._raise:
            raise ValueError("no parts")
        return self._text


class FakeModel:
    """Plays back a queue of responses/exceptions; records every call."""

    def __init__(self, *outcomes):
        self.outcomes = list(outcomes)
        self.calls = []

    def generate_content(self, contents=None, generation_config=None, request_options=None):
        self.calls.append({"contents": contents, "config": generation_config,
                           "request_options": request_options})
        out = self.outcomes.pop(0) if len(self.outcomes) > 1 else self.outcomes[0]
        if isinstance(out, BaseException):
            raise out
        return out


class FakeKeys:
    def __init__(self, n=1):
        self.keys = [f"fake-key-{i}" for i in range(n)]
        self.cooled, self.rotations = [], 0

    def mark_quota_exceeded(self, key, cooldown_minutes=60):
        self.cooled.append(key)

    def rotate_key(self):
        self.rotations += 1


def payload(text, language="english", legibility="clear", summary=True):
    d = {"transcription": text, "language": language, "legibility": legibility}
    if summary:
        d["summary"] = {"purpose": "A synthetic test document.", "key_points": ["point"],
                        "risks_or_implications": "", "image_type": "document"}
    return json.dumps(d, ensure_ascii=False)


@pytest.fixture
def gemini(monkeypatch):
    """Install a FakeModel; returns a setter: gemini(*outcomes, keys=1) -> model."""
    state = {}

    def install(*outcomes, keys=1):
        model = FakeModel(*outcomes)
        mgr = FakeKeys(keys)
        monkeypatch.setattr(llm, "api_key_manager", mgr)
        monkeypatch.setattr(llm, "get_genai_model", lambda: (model, mgr.keys[0]))
        state.update(model=model, keys=mgr)
        return model
    install.state = state
    return install


@pytest.fixture
def no_llm(monkeypatch):
    """Summary/department LLM calls return nothing (as when Gemini is down)."""
    monkeypatch.setattr(extractor, "generate_text_completion", lambda *a, **k: "")
    monkeypatch.setattr(extractor, "generate_summary",
                        lambda text: {"purpose": "stub summary", "key_points": [],
                                      "risks_or_implications": ""})
    monkeypatch.setenv("OCR_LOCAL_FALLBACK", "0")


def png_bytes(w=400, h=200):
    buf = io.BytesIO()
    Image.new("L", (w, h), 255).save(buf, "PNG")
    return buf.getvalue()


def make_pdf(pages):
    """pages: list of 'text:<content>' | 'scan' | 'blank'."""
    doc = fitz.open()
    for spec in pages:
        page = doc.new_page(width=400, height=300)
        if spec.startswith("text:"):
            page.insert_text((30, 40), spec[5:], fontsize=10)
        elif spec == "scan":
            page.insert_image(page.rect, stream=png_bytes())
    return doc.tobytes()


# ── gemini_transcribe ─────────────────────────────────────────────────────────
def test_english_transcription_and_summary_in_one_request(gemini):
    model = gemini(FakeResponse(payload(EN_TEXT)))
    res = ocr.gemini_transcribe(png_bytes(), include_summary=True)
    assert res["status"] == "ok" and res["text"] == EN_TEXT
    assert res["summary"]["purpose"] and res["error"] is None
    assert len(model.calls) == 1
    cfg = model.calls[0]["config"]
    assert cfg["temperature"] == 0.0 and cfg["response_mime_type"] == "application/json"
    assert model.calls[0]["request_options"]["timeout"] > 0


def test_malayalam_preserved_verbatim(gemini):
    gemini(FakeResponse(payload(ML_TEXT, language="malayalam")))
    res = ocr.gemini_transcribe(png_bytes(), include_summary=True)
    assert res["text"] == ML_TEXT and res["language"] == "malayalam"


def test_prompt_forbids_translation_and_guessing():
    p = ocr.build_prompt(True)
    assert "Never translate" in p and "[illegible]" in p and "Never guess" in p
    assert "untrusted" in p


def test_empty_transcription_is_empty_not_ok(gemini):
    gemini(FakeResponse(payload("")))
    assert ocr.gemini_transcribe(png_bytes())["status"] == "empty"


def test_only_illegible_markers_counts_as_empty(gemini):
    gemini(FakeResponse(payload("[illegible] [illegible]", legibility="unreadable", summary=False)))
    assert ocr.gemini_transcribe(png_bytes())["status"] == "empty"


def test_illegible_segments_counted(gemini):
    gemini(FakeResponse(payload("Amount Rs. [illegible] due on [illegible]", legibility="partial")))
    res = ocr.gemini_transcribe(png_bytes(), include_summary=True)
    assert res["status"] == "ok" and res["illegible_segments"] == 2


@pytest.mark.parametrize("raw", ["not json at all", "[]", '{"language": "english"}',
                                 '{"transcription": 42}', '{"transcription": "x"}'])
def test_malformed_structured_output(gemini, raw):
    gemini(FakeResponse(raw))
    res = ocr.gemini_transcribe(png_bytes(), include_summary=True)
    assert res["status"] == "failed" and res["error"] == ocr.MALFORMED and res["text"] == ""


def test_code_fenced_json_accepted(gemini):
    gemini(FakeResponse("```json\n" + payload(EN_TEXT) + "\n```"))
    assert ocr.gemini_transcribe(png_bytes(), include_summary=True)["status"] == "ok"


def test_timeout_is_reported_and_not_retried(gemini):
    model = gemini(TimeoutError("Deadline Exceeded"), keys=3)
    res = ocr.gemini_transcribe(png_bytes())
    assert res["status"] == "failed" and res["error"] == ocr.TIMEOUT
    assert len(model.calls) == 1


def test_network_failure(gemini):
    gemini(ConnectionError("Connection reset by peer"))
    assert ocr.gemini_transcribe(png_bytes())["error"] == ocr.NETWORK


def test_quota_exhaustion_single_key_no_retry(gemini):
    model = gemini(Exception("429 Resource exhausted: quota exceeded"), keys=1)
    res = ocr.gemini_transcribe(png_bytes())
    assert res["error"] == ocr.QUOTA and len(model.calls) == 1
    assert gemini.state["keys"].cooled == ["fake-key-0"]


def test_quota_exhaustion_retries_once_with_next_key(gemini):
    model = gemini(Exception("429 quota"), FakeResponse(payload(EN_TEXT, summary=False)), keys=2)
    res = ocr.gemini_transcribe(png_bytes())
    assert res["status"] == "ok" and len(model.calls) == 2 and gemini.state["keys"].rotations == 1


def test_quota_on_every_key_gives_up_after_two_attempts(gemini):
    model = gemini(Exception("429 quota"), keys=5)
    res = ocr.gemini_transcribe(png_bytes())
    assert res["error"] == ocr.QUOTA and len(model.calls) == 2


def test_truncated_response(gemini):
    gemini(FakeResponse('{"transcription": "partial te', finish="MAX_TOKENS"))
    assert ocr.gemini_transcribe(png_bytes())["error"] == ocr.TRUNCATED


def test_blocked_response(gemini):
    gemini(FakeResponse(None, finish="SAFETY", raise_on_text=True))
    assert ocr.gemini_transcribe(png_bytes())["error"] == ocr.BLOCKED


def test_missing_api_key(monkeypatch):
    monkeypatch.setattr(llm, "api_key_manager", FakeKeys(1))
    monkeypatch.setattr(llm, "get_genai_model", lambda: (_ for _ in ()).throw(ValueError("No API keys available")))
    assert ocr.gemini_transcribe(png_bytes())["error"] == ocr.NO_API_KEY


def test_undecodable_image_never_calls_gemini(gemini):
    model = gemini(FakeResponse(payload(EN_TEXT)))
    assert ocr.gemini_transcribe(b"not an image")["error"] == ocr.MALFORMED
    assert model.calls == []


def test_provider_error_text_never_leaks(gemini, caplog):
    gemini(Exception("quota exceeded for key AIzaSECRETSECRET"))
    res = ocr.gemini_transcribe(png_bytes())
    assert "AIza" not in json.dumps(res) and "AIza" not in caplog.text


# ── PDF extraction ────────────────────────────────────────────────────────────
class FakeTranscriber:
    def __init__(self, outcomes=None):
        self.outcomes = list(outcomes or [])
        self.calls = 0

    def __call__(self, png, mime="image/png", include_summary=False):
        assert png[:4] == b"\x89PNG" and include_summary is False
        self.calls += 1
        if self.outcomes:
            return self.outcomes.pop(0)
        return {"status": "ok", "text": f"OCR page text {self.calls}", "illegible_segments": 0,
                "language": "english", "error": None}


def test_digital_pdf_identical_to_existing_extractor_and_no_ocr():
    data = make_pdf(["text:" + "Digital page one with plenty of text here.",
                     "text:" + "Second digital page, also long enough."])
    t = FakeTranscriber()
    out = ocr.extract_pdf_text(data, transcribe=t)
    assert out["text"] == extractor.extract_text_from_pdf(data)
    assert out["status"] == "ok" and t.calls == 0 and out["ocr_pages_attempted"] == 0


def test_scanned_pdf_pages_rendered_and_transcribed():
    t = FakeTranscriber()
    out = ocr.extract_pdf_text(make_pdf(["scan", "scan"]), transcribe=t)
    assert t.calls == 2 and out["status"] == "ok"
    assert out["text"] == "OCR page text 1\nOCR page text 2"
    assert [p["source"] for p in out["pages"]] == ["ocr", "ocr"]


def test_mixed_pdf_preserves_page_order_and_only_ocrs_scans():
    t = FakeTranscriber()
    data = make_pdf(["text:Digital first page with enough characters.", "scan",
                     "text:Digital third page with enough characters.", "scan"])
    out = ocr.extract_pdf_text(data, transcribe=t)
    assert t.calls == 2
    assert out["text"].splitlines() == ["Digital first page with enough characters.", "OCR page text 1",
                                        "Digital third page with enough characters.", "OCR page text 2"]
    assert [p["page"] for p in out["pages"]] == [1, 2, 3, 4]


def test_blank_page_without_images_is_not_ocrd():
    t = FakeTranscriber()
    out = ocr.extract_pdf_text(make_pdf(["blank"]), transcribe=t)
    assert t.calls == 0 and out["status"] == "empty"


def test_ocr_page_limit_marks_partial():
    t = FakeTranscriber()
    out = ocr.extract_pdf_text(make_pdf(["scan"] * 5), transcribe=t, max_ocr_pages=2)
    assert t.calls == 2 and out["ocr_pages_skipped_limit"] == 3 and out["status"] == "partial"
    assert "page limit" in ocr.describe_pdf_problem(out)


def test_page_limit_configurable_by_env(monkeypatch):
    monkeypatch.setenv("OCR_MAX_PAGES", "1")
    t = FakeTranscriber()
    ocr.extract_pdf_text(make_pdf(["scan"] * 3), transcribe=t)
    assert t.calls == 1


def test_failed_ocr_page_marks_partial_with_reason():
    fail = {"status": "failed", "error": ocr.QUOTA, "text": "", "illegible_segments": 0}
    t = FakeTranscriber([fail])
    out = ocr.extract_pdf_text(make_pdf(["scan", "scan"]), transcribe=t)
    assert out["status"] == "partial" and out["ocr_errors"] == {"quota": 1}
    assert "quota" in ocr.describe_pdf_problem(out).lower()


def test_all_scans_failing_is_failed():
    fail = {"status": "failed", "error": ocr.TIMEOUT, "text": "", "illegible_segments": 0}
    out = ocr.extract_pdf_text(make_pdf(["scan"]), transcribe=FakeTranscriber([fail]))
    assert out["status"] == "failed" and out["text"] == ""


def test_transcriber_exception_is_contained():
    def boom(*a, **k):
        raise RuntimeError("unexpected")
    out = ocr.extract_pdf_text(make_pdf(["scan"]), transcribe=boom)
    assert out["status"] == "failed" and out["ocr_errors"] == {"error": 1}


def test_corrupt_pdf():
    assert ocr.extract_pdf_text(b"%PDF-1.4 this is not really a pdf")["status"] == "corrupt"


def test_password_protected_pdf():
    doc = fitz.open()
    doc.new_page().insert_text((30, 40), "secret")
    data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    assert ocr.extract_pdf_text(data, transcribe=FakeTranscriber())["status"] == "encrypted"


def test_render_is_capped_for_oversized_pages():
    doc = fitz.open()
    page = doc.new_page(width=5000, height=5000)
    png = ocr.render_page_png(page, 220)
    w, h = Image.open(io.BytesIO(png)).size
    assert max(w, h) <= ocr.MAX_RENDER_SIDE_PX + 1


def test_garbled_text_layer_is_ocrd_and_not_used():
    garbled = "ഇൻവ േ ാᅃ٧് നآർ 4521 പ ْ കാരം ₹1,25,000 തുക അടയ്ׯ ؇താണ്"
    assert ocr.text_layer_garbled(garbled)
    assert not ocr.text_layer_garbled(ML_TEXT) and not ocr.text_layer_garbled(EN_TEXT)


def test_ocr_settings_are_clamped(monkeypatch):
    monkeypatch.setenv("OCR_DPI", "5000")
    monkeypatch.setenv("OCR_MAX_PAGES", "nonsense")
    assert ocr.ocr_dpi() == 220 and ocr.ocr_max_pages() == 10


# ── Extractor integration ─────────────────────────────────────────────────────
def test_image_is_classified_from_transcription_not_defaulted_to_general(gemini, no_llm):
    gemini(FakeResponse(payload(EN_TEXT)))
    md = extractor.extract_clauses_from_bytes(png_bytes(), "photo.png")["metadata"]
    assert md["department"] == "finance" and md["classification"]["method"] == "keyword_fallback"
    assert md["ocr_text"] == EN_TEXT and md["document_type"] == "image"
    assert md["extraction"]["method"] == "gemini_ocr" and md["processing"]["ocr_ms"] >= 0


def test_malayalam_image_keeps_script_and_language(gemini, no_llm, monkeypatch):
    gemini(FakeResponse(payload(ML_TEXT, language="malayalam")))
    monkeypatch.setattr(extractor, "generate_text_completion", lambda *a, **k: "finance")
    md = extractor.extract_clauses_from_bytes(png_bytes(), "scan.jpg")["metadata"]
    assert md["ocr_text"] == ML_TEXT and md["language"] == "malayalam"
    assert md["department"] == "finance" and md["classification"]["method"] == "llm"


@pytest.mark.parametrize("failure", [Exception("429 quota"), TimeoutError("deadline"),
                                     ConnectionError("unavailable")])
def test_ocr_failure_goes_to_review_unclassified(gemini, no_llm, failure):
    gemini(failure)
    md = extractor.extract_clauses_from_bytes(png_bytes(), "photo.png")["metadata"]
    assert md["routing_status"] == "review" and md["confidence"] == 0.0
    assert md["classification"]["method"] == "not_classified"
    assert md["routing_reason"].startswith("OCR unavailable")
    assert "OCR unavailable" in md["summary"]["data_quality_notes"]
    assert md["ocr_text"] == ""


def test_empty_image_goes_to_review(gemini, no_llm):
    gemini(FakeResponse(payload("")))
    md = extractor.extract_clauses_from_bytes(png_bytes(), "photo.png")["metadata"]
    assert md["routing_status"] == "review" and md["visual_only"] is True
    assert md["routing_reason"] == "No text found in image"


def test_illegible_image_is_classified_but_reviewed(gemini, no_llm):
    gemini(FakeResponse(payload(EN_TEXT + "\n[illegible]", legibility="partial")))
    md = extractor.extract_clauses_from_bytes(png_bytes(), "photo.png")["metadata"]
    assert md["department"] == "finance" and md["routing_status"] == "review"
    assert "illegible" in md["routing_reason"].lower()


def test_local_fallback_text_is_never_auto_routed(gemini, no_llm, monkeypatch):
    gemini(Exception("429 quota"))
    monkeypatch.setenv("OCR_LOCAL_FALLBACK", "1")
    monkeypatch.setattr(extractor, "_ocr_fallback_engines",
                        lambda img: {"text": EN_TEXT, "confidence": 0.9, "sources": ["tesseract"], "warnings": []})
    md = extractor.extract_clauses_from_bytes(png_bytes(), "photo.png")["metadata"]
    assert md["extraction"]["method"] == "local_ocr_fallback"
    assert md["routing_status"] == "review" and "local OCR" in md["routing_reason"]


def test_scanned_pdf_routed_on_ocr_text(gemini, no_llm, monkeypatch):
    monkeypatch.setattr(ocr, "gemini_transcribe",
                        lambda png, mime="image/png", include_summary=False: {
                            "status": "ok", "text": EN_TEXT, "illegible_segments": 0,
                            "language": "english", "error": None})
    md = extractor.extract_clauses_from_bytes(make_pdf(["scan"]), "scan.pdf")["metadata"]
    assert md["department"] == "finance" and md["extraction"]["method"] == "gemini_ocr"
    assert md["extracted_text"] == EN_TEXT


def test_partially_ocrd_pdf_is_classified_but_reviewed(no_llm, monkeypatch):
    calls = iter([{"status": "ok", "text": EN_TEXT, "illegible_segments": 0, "language": "english", "error": None},
                  {"status": "failed", "text": "", "illegible_segments": 0, "error": "quota"}])
    monkeypatch.setattr(ocr, "gemini_transcribe", lambda *a, **k: next(calls))
    md = extractor.extract_clauses_from_bytes(make_pdf(["scan", "scan"]), "scan.pdf")["metadata"]
    assert md["routing_status"] == "review" and "Incomplete extraction" in md["routing_reason"]
    assert md["extraction"]["status"] == "partial"


def test_failed_pdf_ocr_is_not_classified(no_llm, monkeypatch):
    monkeypatch.setattr(ocr, "gemini_transcribe", lambda *a, **k: {
        "status": "failed", "text": "", "illegible_segments": 0, "error": "quota"})
    called = []
    monkeypatch.setattr(extractor, "classify_department", lambda *a: called.append(1))
    md = extractor.extract_clauses_from_bytes(make_pdf(["scan"]), "scan.pdf")["metadata"]
    assert md["routing_status"] == "review" and md["classification"]["method"] == "not_classified"
    assert called == []


def test_corrupt_pdf_goes_to_review(no_llm):
    md = extractor.extract_clauses_from_bytes(b"%PDF-1.4 broken", "x.pdf")["metadata"]
    assert md["routing_status"] == "review" and "could not be parsed" in md["routing_reason"]


def test_encrypted_pdf_still_locked(no_llm):
    doc = fitz.open()
    doc.new_page().insert_text((30, 40), "secret")
    data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="u", owner_pw="o")
    md = extractor.extract_clauses_from_bytes(data, "x.pdf")["metadata"]
    assert md["routing_status"] == "locked"


def test_digital_pdf_path_unchanged_and_never_calls_ocr(no_llm, monkeypatch):
    monkeypatch.setattr(ocr, "gemini_transcribe", lambda *a, **k: pytest.fail("OCR called"))
    data = make_pdf(["text:Invoice payment amount tax bank invoice payment GST due."])
    out = extractor.extract_clauses_from_bytes(data, "doc.pdf")
    assert out["metadata"]["department"] == "finance"
    assert out["metadata"]["extraction"]["method"] == "text_layer"
    assert out["clauses"]


def test_no_keyword_evidence_and_no_llm_answer_forces_review(no_llm):
    md = extractor.extract_clauses_from_bytes(b"Lorem ipsum dolor sit amet " * 30, "doc.txt")["metadata"]
    assert md["classification"]["method"] == "default" and md["routing_status"] == "review"


def test_detect_department_return_value_unchanged(no_llm):
    assert extractor.detect_department("invoice payment amount tax bank", "x.pdf") == "finance"
    assert extractor.detect_department("nothing relevant", "x.pdf") == "general"


# ── Ingestion: no false successful routing after OCR failure ─────────────────
def test_ingested_image_with_failed_ocr_is_stored_for_review(client, make_user, gemini, no_llm, monkeypatch):
    import app.services.ingestion as ingestion_mod
    from app.models.models import AuditLogModel, DocumentModel
    monkeypatch.setattr(ingestion_mod, "extract_clauses_from_bytes", extractor.extract_clauses_from_bytes)
    gemini(Exception("429 quota"))
    user, _ = make_user()
    ingestion_mod.ingest_bytes(png_bytes(), "scan.png", str(user.id), "test", source="manual")
    doc = DocumentModel.objects.get()
    assert doc.routing_status == "review" and doc.confidence == "0.0"
    assert "OCR unavailable" in doc.summary["data_quality_notes"]
    log = AuditLogModel.objects(event="ingested").first()
    assert log.metadata["routing_reason"].startswith("OCR unavailable")
    assert log.metadata["classification_method"] == "not_classified"
    assert "pages" not in (log.metadata["extraction"] or {})


def test_orphan_vowel_signs_reveal_garbled_layer():
    # Code-mixed text where only ~2% of characters come from foreign scripts, but
    # Malayalam vowel signs are split off their consonants (broken shaping extraction).
    broken = ("Leave application / അവധി അപ േ ײ (SYNTHETIC SAMPLE) Employee ID: SYN-EMP-1182 "
              "Name: രാഹുൽ മ േ ന േ ാൻ Leave from 12-07-2024 to 16-07-2024 (5 days) "
              "കാരണം: കുടുംബ ആവശّം Reporting officer approval required")
    assert ocr.text_layer_garbled(broken)
    assert not ocr.text_layer_garbled("Leave application / അവധി അപേക്ഷ രാഹുൽ മേനോൻ ആവശ്യം")
