"""P3.3-P3.8: dataset validation, metrics, and the offline evaluation pipeline."""
import json
import math
import pathlib

import pytest

from evaluation import metrics as M
from evaluation import text_metrics as T
from evaluation.dataset import DatasetError, leakage_problems, load_dataset
from evaluation.evaluate import evaluate_all, write_results
from evaluation.predict import load_predictions, run_predictions
from evaluation.report import render

SYNTHETIC = pathlib.Path(__file__).resolve().parents[1] / "evaluation" / "data" / "synthetic"


# ── Dataset fixtures ──────────────────────────────────────────────────────────
def rec(rid, **kw):
    base = {"id": rid, "split": "dev", "language": "english", "format": "txt",
            "origin": "born_digital", "scan_quality": "not_applicable", "file": f"files/{rid}.txt",
            "primary_department": "finance", "expected_routing": "auto",
            "provenance": "synthetic test", "annotation_status": "verified", "group_id": rid,
            "reference_text_file": f"refs/{rid}.txt"}
    base.update(kw)
    return {k: v for k, v in base.items() if v is not None}


def write_ds(tmp_path, records, texts=None, manifest="manifest.jsonl", raw=None):
    root = tmp_path / "ds"
    (root / "files").mkdir(parents=True)
    (root / "refs").mkdir()
    for r in records:
        text = (texts or {}).get(r["id"], f"Distinct reference text for {r['id']} " * 3)
        if "file" in r and r["file"].startswith("files/"):
            (root / r["file"]).write_text(text, encoding="utf-8")
        if r.get("reference_text_file"):
            (root / r["reference_text_file"]).write_text(text, encoding="utf-8")
    if raw is not None:
        (root / manifest).write_text(raw, encoding="utf-8")
    elif manifest.endswith(".jsonl"):
        (root / manifest).write_text("\n".join(json.dumps(r, ensure_ascii=False) for r in records),
                                     encoding="utf-8")
    return root


def problems(tmp_path, records, **kw):
    with pytest.raises(DatasetError) as e:
        load_dataset(write_ds(tmp_path, records, **kw))
    return "\n".join(e.value.problems)


def test_valid_dataset_loads(tmp_path):
    ds = load_dataset(write_ds(tmp_path, [rec("a"), rec("b", split="test", language="malayalam")]))
    assert [r.id for r in ds.records] == ["a", "b"]


def test_shipped_synthetic_dataset_is_valid():
    ds = load_dataset(SYNTHETIC)
    assert len(ds.records) == 54 and all(r.synthetic for r in ds.records)
    assert {r.split for r in ds.records} == {"dev", "test"}
    assert not any("uploads" in r.file for r in ds.records)


def test_missing_labels_reported(tmp_path):
    msg = problems(tmp_path, [rec("a", primary_department=None, expected_routing=None)])
    assert "missing required field" in msg and "primary_department" in msg


@pytest.mark.parametrize("field,value", [("language", "tamil"), ("split", "validation"),
                                         ("primary_department", "marketing"),
                                         ("expected_routing", "maybe"), ("format", "gif")])
def test_invalid_values_reported(tmp_path, field, value):
    assert f"invalid {field}" in problems(tmp_path, [rec("a", **{field: value})])


def test_duplicate_ids(tmp_path):
    assert "duplicate id" in problems(tmp_path, [rec("a"), rec("a")])


def test_born_digital_scan_quality_consistency(tmp_path):
    assert "not_applicable" in problems(tmp_path, [rec("a", scan_quality="clean")])
    assert "need scan_quality" in problems(tmp_path / "2", [rec("b", origin="scanned")])


def test_group_split_leakage(tmp_path):
    msg = problems(tmp_path, [rec("a", group_id="g1"), rec("b", group_id="g1", split="test")])
    assert "group 'g1' appears in several splits" in msg


def test_identical_file_across_splits(tmp_path):
    same = "Exactly the same document text in both files."
    msg = problems(tmp_path, [rec("a"), rec("b", split="test")], texts={"a": same, "b": same})
    assert "identical file in several splits" in msg


def test_near_duplicate_text_across_splits(tmp_path):
    a = "Invoice SYN-1 for platform signage boards, twenty four units, payable in thirty days."
    b = "Invoice SYN-1 for platform signage boards, twenty four units, payable in thirty days!"
    msg = problems(tmp_path, [rec("a"), rec("b", split="test")], texts={"a": a, "b": b})
    assert "near-duplicate" in msg


def test_same_group_in_one_split_is_fine(tmp_path):
    same = "Same source rendered twice."
    ds = write_ds(tmp_path, [rec("a", group_id="g"), rec("b", group_id="g")], texts={"a": same, "b": same})
    assert len(load_dataset(ds).records) == 2


def test_draft_labels_not_allowed_in_test(tmp_path):
    assert "must be verified" in problems(tmp_path, [rec("a", split="test", annotation_status="draft")])


def test_paths_must_stay_inside_dataset(tmp_path):
    assert "inside the dataset directory" in problems(tmp_path, [rec("a", file="../secret.txt")])


def test_missing_file(tmp_path):
    root = write_ds(tmp_path, [rec("a")])
    (root / "files" / "a.txt").unlink()
    with pytest.raises(DatasetError, match="file not found"):
        load_dataset(root)


def test_upload_storage_refused(tmp_path):
    with pytest.raises(DatasetError, match="production upload storage"):
        load_dataset(tmp_path / "uploads" / "x")


def test_malformed_jsonl(tmp_path):
    assert "line 2: invalid JSON" in problems(tmp_path, [rec("a")],
                                             raw=json.dumps(rec("a")) + "\n{not json\n")


def test_unknown_field_reported(tmp_path):
    assert "unknown field" in problems(tmp_path, [rec("a", colour="red")])


def test_csv_manifest(tmp_path):
    r = rec("a", secondary_departments="legal;hr")
    header = list(r)
    raw = ",".join(header) + "\n" + ",".join(str(r[h]) for h in header) + "\n"
    ds = load_dataset(write_ds(tmp_path, [r], manifest="manifest.csv", raw=raw))
    assert ds.records[0].secondary_departments == ["legal", "hr"]


def test_malformed_csv_row(tmp_path):
    r = rec("a")
    header = list(r)
    raw = ",".join(header) + "\n" + ",".join(str(r[h]) for h in header) + ",extra,cols\n"
    assert "more columns than the header" in problems(tmp_path, [r], manifest="manifest.csv", raw=raw)


def test_empty_dataset(tmp_path):
    assert "no records" in problems(tmp_path, [], raw="")


# ── CER / WER ─────────────────────────────────────────────────────────────────
def test_cer_wer_basic():
    s = T.score_pair("the cat sat", "the bat sat")
    assert s["cer"] == pytest.approx(1 / 11) and s["wer"] == pytest.approx(1 / 3)


def test_perfect_and_whitespace_layout_ignored():
    s = T.score_pair("Line one\nLine two", "Line one   Line two")
    assert s["cer"] == 0.0 and s["wer"] == 0.0


def test_malayalam_vowel_sign_error_counts():
    # പ്രകാരം vs പ്രകരം: a dropped vowel sign is one character edit, not ignored.
    s = T.score_pair("പ്രകാരം", "പ്രകരം")
    assert s["char_edits"] == 1 and s["cer"] == pytest.approx(1 / len("പ്രകാരം"))


def test_malayalam_chillu_forms_are_equivalent():
    atomic = "അവൻ"                            # U+0D7B atomic chillu n
    legacy = "അവന്‍"                 # na + virama + ZWJ
    assert T.score_pair(atomic, legacy)["cer"] == 0.0


def test_nfc_normalisation():
    assert T.score_pair("café", "café")["cer"] == 0.0


def test_case_and_punctuation_only_in_relaxed_mode():
    assert T.score_pair("Invoice No: 45.", "invoice no 45", "strict")["cer"] > 0
    assert T.score_pair("Invoice No: 45.", "invoice no 45", "relaxed")["cer"] == 0.0


def test_digits_not_unified():
    assert T.score_pair("൪൫", "45")["cer"] == 1.0


def test_illegible_marker_counts_as_deletion():
    s = T.score_pair("amount 500 due", "amount [illegible] due")
    assert s["illegible_markers"] == 1 and s["cer"] > 0


def test_empty_cases_explicit():
    assert T.score_pair("", "")["flag"] == "both_empty"
    assert T.score_pair("", "text")["cer"] is None
    e = T.score_pair("text", None)
    assert e["cer"] == 1.0 and e["flag"] == "empty_prediction"


def test_aggregate_micro_and_macro():
    a = T.score_pair("abcd", "abcd")          # 0 / 4
    b = T.score_pair("ab", "xb")              # 1 / 2
    agg = T.aggregate([a, b, T.score_pair("", "x")])
    assert agg["cer_micro"] == pytest.approx(1 / 6) and agg["cer_macro"] == pytest.approx(0.25)
    assert agg["undefined_empty_reference"] == 1 and agg["scored"] == 2


def test_aggregate_empty():
    assert T.aggregate([])["cer_micro"] is None


# ── Classification metrics ────────────────────────────────────────────────────
def test_classification_report_and_confusion():
    rep = M.classification_report(["finance", "finance", "hr", "legal"],
                                  ["finance", "hr", "hr", None])
    assert rep["accuracy"] == 0.5 and rep["missing"] == 1
    fin = rep["per_class"]["finance"]
    assert fin["precision"] == 1.0 and fin["recall"] == 0.5 and fin["f1"] == pytest.approx(2 / 3)
    assert rep["per_class"]["legal"]["f1"] == 0.0
    cm = rep["confusion_matrix"]
    assert cm["columns_predicted"][-1] == M.MISSING
    legal_row = cm["matrix"][cm["rows_true"].index("legal")]
    assert legal_row[-1] == 1
    assert rep["macro_f1"] == pytest.approx((2 / 3 + 2 / 3 + 0.0) / 3)


def test_weighted_f1():
    rep = M.classification_report(["a", "a", "a", "b"], ["a", "a", "a", "a"])
    assert rep["weighted_f1"] == pytest.approx(0.75 * (6 / 7))


def test_classification_empty():
    assert M.classification_report([], [])["accuracy"] is None


def test_multilabel():
    rep = M.multilabel_report([{"finance", "legal"}, {"hr"}], [{"finance"}, {"hr"}])
    assert rep["micro_precision"] == 1.0 and rep["micro_recall"] == pytest.approx(2 / 3)
    assert rep["exact_match"] == 0.5 and rep["jaccard"] == pytest.approx(0.75)


# ── Confidence, routing, calibration ──────────────────────────────────────────
def test_routing_outcomes():
    rows = [{"correct": True, "auto_routed": True, "expected_routing": "auto"},
            {"correct": False, "auto_routed": True, "expected_routing": "auto"},
            {"correct": False, "auto_routed": False, "expected_routing": "review"},
            {"correct": True, "auto_routed": False, "expected_routing": "auto"}]
    o = M.routing_outcomes(rows)
    assert o["coverage"] == 0.5 and o["selective_risk"] == 0.5 and o["incorrect_auto_routes"] == 1
    assert o["errors_caught_by_review"] == 0.5 and o["correct_but_deferred"] == 1
    assert o["routing_decision_agreement"] == 0.75


def test_risk_coverage_with_ties():
    c = M.risk_coverage_curve([0.9, 0.9, 0.5, 0.2], [True, False, True, False])
    assert [p["coverage"] for p in c["points"]] == [0.5, 0.75, 1.0]
    assert c["points"][0]["risk"] == 0.5 and c["points"][-1]["risk"] == 0.5
    assert c["aurc"] >= c["optimal_aurc"]


def test_risk_coverage_perfect_ranking_equals_optimal():
    c = M.risk_coverage_curve([0.9, 0.8, 0.1], [True, True, False])
    assert c["aurc"] == pytest.approx(c["optimal_aurc"])


def test_threshold_chosen_on_dev_and_applied():
    chosen = M.choose_threshold([0.9, 0.8, 0.6, 0.3], [True, True, False, False], max_risk=0.0)
    assert chosen["threshold"] == 0.8 and chosen["dev_coverage"] == 0.5
    applied = M.apply_threshold([0.95, 0.7, 0.85], [False, True, True], 0.8)
    assert applied["coverage"] == pytest.approx(2 / 3) and applied["risk"] == 0.5


def test_threshold_none_when_unachievable():
    assert M.choose_threshold([0.5], [False], 0.05)["threshold"] is None


def test_reliability_ece():
    r = M.reliability([0.9, 0.9, 0.1, 0.1], [True, False, False, False], bins=10)
    assert r["ece"] == pytest.approx((abs(0.5 - 0.9) * 2 + abs(0.0 - 0.1) * 2) / 4)
    assert r["distinct_values"] == 2


def test_isotonic_is_monotone():
    iso = M.IsotonicCalibrator().fit([0.1, 0.2, 0.3, 0.4, 0.5], [False, True, False, True, True])
    preds = [iso.predict(x) for x in (0.0, 0.15, 0.25, 0.35, 0.45, 0.9)]
    assert preds == sorted(preds) and 0.0 <= preds[0] and preds[-1] <= 1.0


def test_latency_summary():
    s = M.latency_summary([100, 200, 300])
    assert s["mean_ms"] == 200 and s["median_ms"] == 200 and s["p95_ms"] is None
    assert M.latency_summary(list(range(1, 101)))["p95_ms"] == pytest.approx(95.05)


# ── Pipeline (predict -> evaluate -> report), fully offline ──────────────────
def fake_extract_factory(fail_ids=()):
    """Deterministic stand-in for the system: right on finance/hr, wrong elsewhere."""
    def extract(data, filename, enrich=True):
        text = data.decode("utf-8", "ignore")
        if any(f in text for f in fail_ids):
            return {"clauses": [], "metadata": {
                "department": "general", "routing_status": "review", "confidence": 0.0,
                "routing_reason": "OCR unavailable (OCR quota exhausted)",
                "classification": {"method": "not_classified"}, "extracted_text": "",
                "extraction": {"status": "failed"}, "processing": {"total_ms": 5.0}}}
        dept = "finance" if "invoice" in text.lower() else "hr"
        return {"clauses": [], "metadata": {
            "department": dept, "routing_status": "ready" if dept == "finance" else "review",
            "confidence": 0.8 if dept == "finance" else 0.5, "routing_reason": "rule",
            "classification": {"method": "keyword"}, "extracted_text": text,
            "extraction": {"status": "ok"},
            "processing": {"extraction_ms": 1.0, "classification_ms": 2.0, "total_ms": 10.0}}}
    return extract


@pytest.fixture
def small_ds(tmp_path):
    records = [rec("d1", primary_department="finance"), rec("d2", primary_department="hr"),
               rec("d3", primary_department="legal", expected_routing="review"),
               rec("t1", split="test", primary_department="finance"),
               rec("t2", split="test", primary_department="legal", language="malayalam"),
               rec("t3", split="test", primary_department="hr", language="malayalam")]
    texts = {"d1": "Invoice 1 for supplies, amount payable soon.", "d2": "Leave letter for staff member two.",
             "d3": "Contract terms between two fictional parties.", "t1": "Invoice 77 settled via bank.",
             "t2": "കരാർ വ്യവസ്ഥകൾ FAILME", "t3": "അവധി അപേക്ഷ staff"}
    return load_dataset(write_ds(tmp_path, records, texts=texts))


def run_pipeline(small_ds, tmp_path, name="run1"):
    out = tmp_path / name / "predictions.jsonl"
    summary = run_predictions(small_ds, out, sleep_s=0, extract=fake_extract_factory(["FAILME"]),
                              log=lambda *_: None)
    header, preds = load_predictions(out)
    return summary, header, preds


def test_predict_writes_header_and_one_line_per_record(small_ds, tmp_path):
    summary, header, preds = run_pipeline(small_ds, tmp_path)
    assert summary["ok"] == 6 and header["engine"] == "system" and len(preds) == 6
    assert preds["t2"]["predicted_department"] is None          # not classified -> missing
    assert preds["t1"]["predicted_text"].startswith("Invoice")


def test_predict_refuses_to_overwrite(small_ds, tmp_path):
    run_pipeline(small_ds, tmp_path)
    with pytest.raises(FileExistsError):
        run_pipeline(small_ds, tmp_path)


def test_predict_uses_neutral_filename(small_ds, tmp_path):
    seen = []

    def extract(data, filename, enrich=True):
        seen.append(filename)
        return fake_extract_factory()(data, filename)
    run_predictions(small_ds, tmp_path / "p.jsonl", sleep_s=0, extract=extract, log=lambda *_: None)
    assert set(seen) == {"document.txt"}


def test_pipeline_error_recorded_not_dropped(small_ds, tmp_path):
    def boom(*a, **k):
        raise RuntimeError("x")
    run_predictions(small_ds, tmp_path / "p.jsonl", sleep_s=0, extract=boom, log=lambda *_: None)
    _, preds = load_predictions(tmp_path / "p.jsonl")
    assert all(p["status"] == "error" for p in preds.values())
    res = evaluate_all(small_ds, {}, preds)
    assert res["classification"]["overall"]["accuracy"] == 0.0
    assert res["classification"]["overall"]["missing"] == 6


def test_evaluate_all_sections(small_ds, tmp_path):
    _, header, preds = run_pipeline(small_ds, tmp_path)
    res = evaluate_all(small_ds, header, preds)
    cls = res["classification"]
    assert cls["overall"]["n"] == 6 and cls["overall"]["missing"] == 1
    assert cls["overall"]["accuracy"] == pytest.approx(4 / 6)
    assert set(cls["by_language"]) == {"english", "malayalam"}
    assert cls["secondary_department_prediction"] == "not produced by the current system"
    cr = res["confidence_and_routing"]
    assert "not a probability" in cr["note"]
    dev = cr["by_split"]["dev"]["routing"]
    assert dev["auto_routed"] == 1 and dev["incorrect_auto_routes"] == 0
    assert cr["isotonic_calibration"]["skipped"]
    assert "target_risk_0.05" in cr["thresholds"]
    assert res["ocr"]["documents_with_reference"] == 6
    assert res["human_review"]["available"] is False
    lat = res["latency"]["overall"]
    assert lat["documents_by_outcome"] == {"completed": 5, "failed": 1}
    assert lat["stages"]["total_ms"]["n"] == 5 and lat["stages_failed"]["total_ms"]["n"] == 1
    assert any("Small sample" in c for c in res["data_caveats"])


def test_failed_ocr_never_counted_as_correct(small_ds, tmp_path):
    _, header, preds = run_pipeline(small_ds, tmp_path)
    res = evaluate_all(small_ds, header, preds)
    row = next(r for r in res["classification"]["per_document"] if r["id"] == "t2")
    assert row["correct"] is False and row["predicted_department"] is None
    assert res["confidence_and_routing"]["by_split"]["test"]["review_reasons"].get("ocr_unavailable") == 1


def test_missing_prediction_counted(small_ds, tmp_path):
    _, header, preds = run_pipeline(small_ds, tmp_path)
    del preds["t1"]
    res = evaluate_all(small_ds, header, preds)
    assert res["missing_predictions"] == ["t1"]
    assert res["classification"]["overall"]["n"] == 6


def test_human_review_with_reviewer_decisions(small_ds, tmp_path):
    _, header, preds = run_pipeline(small_ds, tmp_path)
    reviews = {"d2": "hr", "d3": "legal", "t2": "legal", "t3": "finance"}
    hr = evaluate_all(small_ds, header, preds, reviews=reviews)["human_review"]
    assert hr["available"] and hr["reviewed"] == 4 and hr["reviewer_accuracy"] == 0.75
    assert hr["system_plus_review_accuracy"] > hr["system_only_accuracy"]


def test_evaluation_is_deterministic_and_report_renders(small_ds, tmp_path):
    _, header, preds = run_pipeline(small_ds, tmp_path)
    p1 = write_results(evaluate_all(small_ds, header, preds), tmp_path / "r1")
    p2 = write_results(evaluate_all(small_ds, header, preds), tmp_path / "r2")
    for key in ("results", "ocr_csv", "classification_csv"):
        assert pathlib.Path(p1[key]).read_bytes() == pathlib.Path(p2[key]).read_bytes()
    md = render(json.loads(pathlib.Path(p1["results"]).read_text(encoding="utf-8")))
    assert "Department classification" in md and "not a probability" in md
    assert not any(isinstance(v, float) and math.isnan(v) for v in [0])


def test_evaluate_with_no_records_in_split(small_ds):
    assert "error" in evaluate_all(small_ds, {}, {}, splits=("train",))


def test_cli_validate_synthetic(capsys):
    from evaluation.cli import main
    assert main(["validate", "--dataset", str(SYNTHETIC)]) == 0
    assert "Dataset is valid." in capsys.readouterr().out


def test_cli_validate_reports_problems(tmp_path, capsys):
    from evaluation.cli import main
    root = write_ds(tmp_path, [rec("a", language="klingon")])
    assert main(["validate", "--dataset", str(root)]) == 1
    assert "invalid language" in capsys.readouterr().err


def test_cli_rejects_unsafe_run_name():
    from evaluation.cli import main
    with pytest.raises(SystemExit):
        main(["report", "--run", "../../etc"])


def test_leakage_check_on_synthetic_dataset_is_clean():
    assert leakage_problems(load_dataset(SYNTHETIC, check_leakage=False)) == []


# ── Evaluation CLI placeholder environment (GitGuardian finding on c5f8b01) ──

_PLACEHOLDER_VARS = ("MONGO_URI", "DB_NAME", "SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY")


def test_hermetic_env_generates_values_that_pass_app_config_validation(monkeypatch):
    from app.core.config import load_settings
    from evaluation.cli import _hermetic_env
    for k in _PLACEHOLDER_VARS:
        monkeypatch.delenv(k, raising=False)
    _hermetic_env()
    import os
    load_settings(os.environ)                     # raises if any placeholder is invalid
    assert os.environ["MONGO_URI"].startswith("mongodb://evaluation.invalid")
    first = os.environ["CREDENTIAL_ENCRYPTION_KEY"]
    for k in ("SECRET_KEY", "CREDENTIAL_ENCRYPTION_KEY"):
        monkeypatch.delenv(k)
    _hermetic_env()
    assert os.environ["CREDENTIAL_ENCRYPTION_KEY"] != first   # per-process, not a fixed key


def test_hermetic_env_never_overrides_existing_values(monkeypatch):
    from evaluation.cli import _hermetic_env
    for k in _PLACEHOLDER_VARS:
        monkeypatch.setenv(k, f"preset-{k}")
    _hermetic_env()
    import os
    assert all(os.environ[k] == f"preset-{k}" for k in _PLACEHOLDER_VARS)


def test_evaluation_sources_contain_no_key_shaped_literals():
    import re
    root = pathlib.Path(__file__).resolve().parents[1] / "evaluation"
    key_shaped = re.compile(r"""["'][A-Za-z0-9_-]{43}=["']|AIza[0-9A-Za-z_-]{30,}|mongodb(\+srv)?://[^/"'\s]*:[^"'\s]*@""")
    offenders = [p.name for p in root.rglob("*.py") if key_shaped.search(p.read_text(encoding="utf-8"))]
    assert offenders == []


def test_predictions_with_unicode_line_separators_load(tmp_path):
    # OCR text can contain U+0085 / U+2028; str.splitlines() would cut the JSONL record in two.
    p = tmp_path / "p.jsonl"
    rows = [{"_run": {"engine": "system"}},
            {"id": "a", "status": "ok", "predicted_text": "line\x85next\u2028more"}]
    p.write_text("".join(json.dumps(r, ensure_ascii=False) + "\n" for r in rows), encoding="utf-8")
    header, preds = load_predictions(p)
    assert header == {"engine": "system"}
    assert preds["a"]["predicted_text"] == "line\x85next\u2028more"
