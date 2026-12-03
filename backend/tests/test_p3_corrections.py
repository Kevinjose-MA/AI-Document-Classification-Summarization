"""P3 correction pass: D1-D4 (OCR gates, credential logging) and M1-M4 (evaluation)."""
import ast
import io
import json
import logging
import pathlib

import fitz
import pytest
from PIL import Image

from app.services import extractor, llm, ocr
from evaluation import metrics as M
from evaluation.dataset import load_dataset
from evaluation.evaluate import evaluate_all, prediction_source
from evaluation.report import render

FAKE_KEYS = ["AIzaFAKEKEY-first-0123456789abcdefghijk", "AIzaFAKEKEY-second-9876543210zyxwvuts"]
EN_TEXT = ("Tax Invoice No: SYN/FIN/2024/0117\nAmount payable: Rs. 1,86,400 including GST.\n"
           "Payment is due within 30 days. Invoice amount and tax as per the bank payment terms.")


def _assert_no_credentials(text):
    for key in FAKE_KEYS:
        for n in (8, 12, 20, len(key)):
            assert key[:n] not in text, f"{n}-char key prefix leaked"


# ── D2: credentials never printed or logged ─────────────────────────────────
@pytest.fixture
def real_manager(monkeypatch):
    mgr = llm.APIKeyManager.__new__(llm.APIKeyManager)
    mgr.__init__()
    mgr.keys = list(FAKE_KEYS)
    monkeypatch.setattr(llm, "api_key_manager", mgr)
    return mgr


def test_key_manager_output_has_no_key_material(real_manager, capsys):
    for key in FAKE_KEYS:
        real_manager.mark_quota_exceeded(key)
    real_manager.get_available_key()                   # "all keys on cooldown" branch
    out = capsys.readouterr().out
    assert "key #1" in out and "key #2" in out
    _assert_no_credentials(out)


def test_generate_text_completion_errors_are_redacted(real_manager, monkeypatch, capsys, caplog):
    leaking = Exception(f"429 quota exceeded for {FAKE_KEYS[0]} (prefix {FAKE_KEYS[1][:20]})")
    monkeypatch.setattr(llm, "get_genai_model", lambda: (_ for _ in ()).throw(leaking))
    with caplog.at_level(logging.DEBUG):
        assert llm.generate_text_completion("hi", max_retries=2) == ""
    _assert_no_credentials(capsys.readouterr().out + caplog.text)


def test_ocr_quota_path_never_prints_key(real_manager, monkeypatch, capsys, caplog):
    class Model:
        def generate_content(self, **kw):
            raise Exception(f"429 Resource exhausted for key {FAKE_KEYS[0]}")
    monkeypatch.setattr(llm, "get_genai_model", lambda: (Model(), real_manager.keys[0]))
    buf = io.BytesIO()
    Image.new("L", (50, 50), 255).save(buf, "PNG")
    with caplog.at_level(logging.DEBUG):
        res = ocr.gemini_transcribe(buf.getvalue())
    assert res["error"] == ocr.QUOTA
    _assert_no_credentials(capsys.readouterr().out + caplog.text + json.dumps(res))


def test_safe_error_redacts_keys_and_prefixes(real_manager):
    msg = llm.safe_error(ValueError(f"bad key {FAKE_KEYS[0]} / {FAKE_KEYS[1][:12]}"))
    assert "<redacted>" in msg and msg.startswith("ValueError")
    _assert_no_credentials(msg)


def test_llm_module_never_slices_or_formats_a_key():
    """Static guard: no `key[:n]`-style slicing of key variables anywhere in llm.py."""
    tree = ast.parse(pathlib.Path(llm.__file__).read_text(encoding="utf-8"))
    # safe_error slices keys only to *remove* their prefixes from text; it prints nothing.
    tree.body = [n for n in tree.body if getattr(n, "name", None) != "safe_error"]
    for node in ast.walk(tree):
        if isinstance(node, ast.Subscript) and isinstance(node.slice, ast.Slice):
            name = getattr(node.value, "id", "") or getattr(node.value, "attr", "")
            assert "key" not in name.lower(), f"key slicing at line {node.lineno}"


# ── D1/D3/D4: incomplete scanned pages force review ─────────────────────────
def _png():
    buf = io.BytesIO()
    Image.new("L", (300, 200), 255).save(buf, "PNG")
    return buf.getvalue()


def make_pdf(pages):
    doc = fitz.open()
    for spec in pages:
        page = doc.new_page(width=400, height=300)
        if spec.startswith("text:"):
            page.insert_text((30, 40), spec[5:], fontsize=10)
        elif spec == "scan":
            page.insert_image(page.rect, stream=_png())
    return doc.tobytes()


def ok(text=EN_TEXT, legibility="clear", illegible=0):
    return {"status": "ok", "text": text, "illegible_segments": illegible, "language": "english",
            "legibility": legibility, "error": None}


def empty(illegible=0):
    return {"status": "empty", "text": "", "illegible_segments": illegible, "language": None,
            "legibility": "unreadable" if illegible else "clear", "error": None}


def seq(*results):
    it = iter(results)
    return lambda png, mime="image/png", include_summary=False: next(it)


@pytest.fixture
def no_llm(monkeypatch):
    monkeypatch.setattr(extractor, "generate_text_completion", lambda *a, **k: "")
    monkeypatch.setattr(extractor, "generate_summary",
                        lambda text: {"purpose": "stub", "key_points": [], "risks_or_implications": ""})
    monkeypatch.setenv("OCR_LOCAL_FALLBACK", "0")


def test_empty_scanned_page_is_incomplete():
    out = ocr.extract_pdf_text(make_pdf(["scan", "scan"]), transcribe=seq(ok(), empty()))
    assert out["status"] == "partial" and out["ocr_pages_empty"] == 1
    assert "no legible text" in ocr.describe_pdf_problem(out)


def test_entirely_illegible_page_is_incomplete_and_counted():
    out = ocr.extract_pdf_text(make_pdf(["scan", "scan"]), transcribe=seq(ok(), empty(illegible=3)))
    assert out["status"] == "partial" and out["illegible_segments"] == 3


def test_gemini_keeps_illegible_count_when_nothing_legible(monkeypatch):
    class Model:
        def generate_content(self, **kw):
            return type("R", (), {"text": json.dumps({"transcription": "[illegible] [illegible]",
                                                      "language": "none", "legibility": "unreadable"}),
                                  "candidates": []})()
    monkeypatch.setattr(llm, "get_genai_model", lambda: (Model(), "k"))
    monkeypatch.setattr(llm, "api_key_manager", type("M", (), {"keys": ["k"]})())
    res = ocr.gemini_transcribe(_png())
    assert res["status"] == "empty" and res["illegible_segments"] == 2


def test_only_scanned_page_empty_means_failed():
    out = ocr.extract_pdf_text(make_pdf(["scan"]), transcribe=seq(empty()))
    assert out["status"] == "failed"


def test_unreadable_page_is_incomplete(monkeypatch):
    real = ocr.page_text_layer
    calls = {"n": 0}

    def flaky(page):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("broken page object")
        return real(page)
    monkeypatch.setattr(ocr, "page_text_layer", flaky)
    data = make_pdf(["text:A long digital first page with plenty of text.", "text:second",
                     "text:A long digital third page with plenty of text."])
    out = ocr.extract_pdf_text(data, transcribe=seq())
    assert out["pages_unreadable"] == 1 and out["status"] == "partial"
    assert "could not be read" in ocr.describe_pdf_problem(out)


def test_render_failure_is_incomplete(monkeypatch):
    monkeypatch.setattr(ocr, "render_page_png", lambda page, dpi: (_ for _ in ()).throw(MemoryError()))
    out = ocr.extract_pdf_text(make_pdf(["text:A long digital page with plenty of text here.", "scan"]),
                               transcribe=seq())
    assert out["status"] == "partial" and out["ocr_errors"] == {ocr.RENDER_FAILED: 1}


@pytest.mark.parametrize("legibility", ["partial", "unreadable"])
def test_low_legibility_page_is_incomplete(legibility):
    out = ocr.extract_pdf_text(make_pdf(["scan"]), transcribe=seq(ok(legibility=legibility)))
    assert out["ocr_pages_low_legibility"] == 1 and out["status"] == "partial"


def test_clear_scans_remain_complete():
    out = ocr.extract_pdf_text(make_pdf(["scan", "scan"]), transcribe=seq(ok(), ok()))
    assert out["status"] == "ok" and ocr.describe_pdf_problem(out) is None


@pytest.mark.parametrize("second", [empty(), empty(illegible=2), ok(legibility="partial"),
                                    {"status": "failed", "text": "", "illegible_segments": 0, "error": "quota"}])
def test_one_bad_page_forces_whole_document_to_review(no_llm, monkeypatch, second):
    monkeypatch.setattr(ocr, "gemini_transcribe", seq(ok(), second))
    md = extractor.extract_clauses_from_bytes(make_pdf(["scan", "scan"]), "scan.pdf")["metadata"]
    assert md["routing_status"] == "review"
    assert "Incomplete extraction" in md["routing_reason"]


def test_image_entirely_illegible_reason(no_llm, monkeypatch):
    monkeypatch.setattr(ocr, "gemini_transcribe", lambda *a, **k: {**empty(illegible=4), "summary": None,
                                                                    "engine": "gemini", "attempts": 1,
                                                                    "duration_ms": 1.0})
    md = extractor.extract_clauses_from_bytes(_png(), "x.png")["metadata"]
    assert md["routing_status"] == "review" and md["routing_reason"] == "Image text entirely illegible"


# ── M2: OCR duration only when OCR ran ──────────────────────────────────────
def test_ocr_ms_absent_for_digital_pdf_present_for_scanned(no_llm, monkeypatch):
    digital = extractor.extract_clauses_from_bytes(
        make_pdf(["text:Invoice payment amount tax bank invoice payment GST due."]), "d.pdf")
    assert "ocr_ms" not in digital["metadata"]["processing"]
    monkeypatch.setattr(ocr, "gemini_transcribe", seq(ok()))
    scanned = extractor.extract_clauses_from_bytes(make_pdf(["scan"]), "s.pdf")
    assert "ocr_ms" in scanned["metadata"]["processing"]


# ── M3: macro over union of true and predicted labels ───────────────────────
def test_macro_f1_includes_predicted_only_labels():
    rep = M.classification_report(["finance", "finance"], ["finance", "legal"])
    # finance F1 = 2/3, legal (predicted, never true) F1 = 0 -> macro = 1/3 (sklearn-equivalent)
    assert rep["macro_f1"] == pytest.approx(1 / 3)
    assert rep["macro_labels"] == ["finance", "legal"]
    assert rep["weighted_f1"] == pytest.approx(2 / 3)


def test_unused_labels_and_missing_not_in_macro():
    rep = M.classification_report(["hr", "hr"], ["hr", None], labels=["hr", "finance", "legal"])
    assert rep["macro_labels"] == ["hr"] and rep["macro_f1"] == pytest.approx(2 / 3)


# ── M1, M2, M4 through evaluate_all ─────────────────────────────────────────
def _ds(tmp_path, records):
    root = tmp_path / "ds"
    (root / "files").mkdir(parents=True)
    with (root / "manifest.jsonl").open("w", encoding="utf-8") as f:
        for r in records:
            (root / r["file"]).write_text(f"reference {r['id']} " * 4, encoding="utf-8")
            f.write(json.dumps({"split": "test", "language": "english", "format": "pdf",
                                "origin": "born_digital", "scan_quality": "not_applicable",
                                "expected_routing": "auto", "provenance": "test",
                                "annotation_status": "verified", "group_id": r["id"],
                                "reference_text_file": r["file"], **r}) + "\n")
    return load_dataset(root)


def _pred(rid, method, dept, status="ok", extraction_method="text_layer", total=10.0, ocr_ms=None):
    proc = {"total_ms": total}
    if ocr_ms is not None:
        proc["ocr_ms"] = ocr_ms
    return {"id": rid, "status": "ok", "predicted_text": f"reference {rid} " * 4,
            "predicted_department": None if method == "not_classified" else dept,
            "classification_method": method, "confidence": 0.5, "routing_status": "review",
            "extraction": {"method": extraction_method, "status": status}, "processing": proc}


def test_evaluation_buckets_methods_sources_and_latency(tmp_path):
    ds = _ds(tmp_path, [
        {"id": "a", "file": "files/a.pdf", "primary_department": "finance"},
        {"id": "b", "file": "files/b.pdf", "primary_department": "general", "language": "malayalam"},
        {"id": "c", "file": "files/c.pdf", "primary_department": "legal"},
        {"id": "d", "file": "files/d.pdf", "primary_department": "hr"},
    ])
    preds = {
        "a": _pred("a", "keyword", "finance"),                                  # genuine, text layer
        "b": _pred("b", "default", "general", extraction_method="gemini_ocr",  # born-digital but OCR'd
                   total=900.0, ocr_ms=800.0),
        "c": _pred("c", "keyword_fallback", "hr"),
        "d": _pred("d", "not_classified", None, status="failed", extraction_method="gemini_ocr",
                   total=50.0, ocr_ms=40.0),
    }
    res = evaluate_all(ds, {}, preds, splits=("test",))
    ocr_eval = res["ocr"]
    # M1: bucketed by actual method, although every record is born_digital
    assert ocr_eval["ocr_documents"]["strict"]["documents"] == 2
    assert ocr_eval["text_layer_documents"]["strict"]["documents"] == 2
    assert set(ocr_eval["by_extraction_method"]) == {"gemini_ocr", "text_layer"}
    # M4: prediction sources
    cls = res["classification"]
    assert cls["by_prediction_source"] == {
        "classifier": {"n": 1, "correct": 1, "accuracy": 1.0},
        "default_general": {"n": 1, "correct": 1, "accuracy": 1.0},
        "keyword_fallback": {"n": 1, "correct": 0, "accuracy": 0.0},
        "unclassified": {"n": 1, "correct": 0, "accuracy": 0.0}}
    assert cls["overall"]["accuracy"] == 0.5
    assert cls["by_split"]["test"]["accuracy_default_as_wrong"] == 0.25
    assert {d["id"]: d["prediction_source"] for d in cls["per_document"]}["b"] == "default_general"
    # M2: completed vs failed latency; OCR time only from documents where OCR ran
    lat = res["latency"]["overall"]
    assert lat["documents_by_outcome"] == {"completed": 3, "failed": 1}
    assert lat["stages"]["ocr_ms"]["n"] == 1 and lat["stages"]["ocr_ms"]["mean_ms"] == 800.0
    assert lat["stages_failed"]["total_ms"]["mean_ms"] == 50.0
    # M5/M6 documented in results and report
    cr = res["confidence_and_routing"]
    assert "HYPOTHETICAL" in cr["policy_note"] and "independent" in cr["sample_note"]
    assert cr["independent_sources"] == {"test": 4}
    md = render(res)
    assert "Prediction source" in md and "HYPOTHETICAL" in md and "Failed" in md


def test_prediction_source_mapping():
    row = lambda m, has=True: {"has_prediction": has, "pred": {"classification_method": m}}
    assert [prediction_source(row(m)) for m in ("keyword", "llm", "keyword_fallback", "default",
                                                "not_classified", None)] == [
        "classifier", "classifier", "keyword_fallback", "default_general", "unclassified", "unclassified"]
    assert prediction_source(row("keyword", has=False)) == "unclassified"
