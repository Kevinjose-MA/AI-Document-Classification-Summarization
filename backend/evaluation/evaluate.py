"""
Assemble all evaluation sections from a dataset + a predictions file (P3.4-P3.8).
Deterministic: same inputs -> byte-identical results.json.
"""
from __future__ import annotations

import json
import pathlib

from app.core.constants import DEPARTMENTS
from evaluation import metrics as M
from evaluation import text_metrics as T
from evaluation.dataset import Dataset, summarize

TARGET_RISKS = (0.05, 0.10)
OCR_METHODS = ("gemini_ocr", "mixed", "local_ocr_fallback")
PREDICTION_SOURCES = {"keyword": "classifier", "llm": "classifier", "document_type": "classifier",
                      "keyword_fallback": "keyword_fallback", "default": "default_general",
                      "not_classified": "unclassified", None: "unclassified"}
POLICY_NOTE = ("Risk-coverage curves and dev-chosen thresholds evaluate a HYPOTHETICAL policy "
               "'auto-route iff confidence >= t'. The deployed policy "
               "(extractor._resolve_routing_status plus OCR/quality gates) also applies "
               "sensitivity rules and review gates; its real outcome is reported under 'routing'. "
               "Do not present threshold results as the behaviour of the deployed system.")
SAMPLE_NOTE = ("Records derived from the same source text are strongly correlated. Count "
               "independent sources (group_id), not records: with the bundled synthetic set "
               "(18 sources, 9 per split) calibration, thresholds and group differences are "
               "illustrative only and support no statistical conclusion.")
MIN_CALIBRATION_N = 20
CONFIDENCE_NOTE = ("The system's 'confidence' is an evidence-tier score for the department "
                   "decision (extractor._estimate_confidence), not a probability of correct "
                   "classification. Calibration figures describe how well it tracks accuracy; "
                   "they do not make it a calibrated probability.")


def _ok(pred) -> bool:
    return bool(pred) and pred.get("status") == "ok"


def _join(ds: Dataset, preds: dict, splits) -> list:
    rows = []
    for rec in ds.records:
        if rec.split not in splits:
            continue
        pred = preds.get(rec.id)
        rows.append({"rec": rec, "pred": pred, "has_prediction": _ok(pred)})
    return rows


def _breakdowns(rows, fn, attrs=("language", "origin", "scan_quality", "format")):
    out = {}
    for attr in attrs:
        groups = M.group_by(rows, lambda r: getattr(r["rec"], attr))
        out[f"by_{attr}"] = {k: fn(v) for k, v in groups.items()}
    return out


# ── OCR ──────────────────────────────────────────────────────────────────────
def evaluate_ocr(ds: Dataset, rows: list) -> dict:
    per_doc = []
    for r in rows:
        rec, pred = r["rec"], r["pred"]
        if not rec.reference_text_file:
            continue
        reference = ds.reference_text(rec)
        prediction = pred.get("predicted_text") if _ok(pred) else None
        strict = T.score_pair(reference, prediction, "strict")
        relaxed = T.score_pair(reference, prediction, "relaxed")
        extraction = (pred or {}).get("extraction") or {}
        method = extraction.get("method") if _ok(pred) else None
        per_doc.append({
            "id": rec.id, "split": rec.split, "language": rec.language, "format": rec.format,
            "origin": rec.origin, "scan_quality": rec.scan_quality,
            "extraction_method": method or "unknown",
            "ocr_applied": method in OCR_METHODS,
            "prediction_status": (pred or {}).get("status", "missing"),
            "extraction_status": extraction.get("status"),
            "cer": strict["cer"], "wer": strict["wer"],
            "cer_relaxed": relaxed["cer"], "wer_relaxed": relaxed["wer"],
            "ref_chars": strict["ref_chars"], "hyp_chars": strict["hyp_chars"],
            "flag": strict["flag"], "illegible_markers": strict["illegible_markers"],
            "_strict": strict, "_relaxed": relaxed,
        })

    def agg(docs):
        return {"strict": T.aggregate([d["_strict"] for d in docs]),
                "relaxed": T.aggregate([d["_relaxed"] for d in docs])}

    # Bucketed by what the system actually did (extraction.method), not by dataset
    # origin: e.g. a born-digital Malayalam PDF with a garbled text layer is OCR'd.
    ocr_docs = [d for d in per_doc if d["ocr_applied"]]
    text_layer = [d for d in per_doc if d["extraction_method"] == "text_layer"]
    unknown = [d for d in per_doc if not d["ocr_applied"] and d["extraction_method"] != "text_layer"]
    result = {"documents_with_reference": len(per_doc),
              "bucketing": "by actual extraction method (prediction extraction.method)",
              "ocr_documents": agg(ocr_docs),
              "text_layer_documents": agg(text_layer),
              "no_extraction_or_unknown": agg(unknown),
              "by_extraction_method": {k: agg(v) for k, v in
                                       M.group_by(per_doc, lambda d: d["extraction_method"]).items()}}
    for attr in ("language", "format", "scan_quality", "origin"):
        result[f"ocr_by_{attr}"] = {k: agg(v) for k, v in M.group_by(ocr_docs, lambda d: d[attr]).items()}
    result["per_document"] = [{k: v for k, v in d.items() if not k.startswith("_")} for d in per_doc]
    return result


# ── Classification ───────────────────────────────────────────────────────────
def _cls(rows):
    y_true = [r["rec"].primary_department for r in rows]
    y_pred = [(r["pred"] or {}).get("predicted_department") if r["has_prediction"] else None for r in rows]
    rep = M.classification_report(y_true, y_pred, labels=list(DEPARTMENTS))
    return rep


def prediction_source(r) -> str:
    """classifier | keyword_fallback | default_general | unclassified (M4)."""
    if not r["has_prediction"]:
        return "unclassified"
    return PREDICTION_SOURCES.get((r["pred"] or {}).get("classification_method"), "unclassified")


def _cls_brief(rows):
    rep = _cls(rows)
    brief = {k: rep[k] for k in ("n", "accuracy", "macro_f1", "weighted_f1", "missing")}
    # Strict view: a default "general" guess is not a genuine prediction.
    brief["accuracy_default_as_wrong"] = (
        sum(1 for r in rows if _correct(r) and prediction_source(r) != "default_general") / len(rows)
        if rows else None)
    return brief


def evaluate_classification(rows: list) -> dict:
    out = {"overall": _cls(rows)}
    out.update(_breakdowns(rows, _cls_brief))
    out["by_split"] = {k: _cls_brief(v) for k, v in M.group_by(rows, lambda r: r["rec"].split).items()}
    out["by_classification_method"] = {
        k: _cls_brief(v) for k, v in
        M.group_by(rows, lambda r: (r["pred"] or {}).get("classification_method") or "no_prediction").items()}
    out["by_prediction_source"] = {
        src: {"n": len(v), "correct": sum(1 for r in v if _correct(r)),
              "accuracy": sum(1 for r in v if _correct(r)) / len(v)}
        for src, v in M.group_by(rows, prediction_source).items()}
    out["prediction_source_note"] = (
        "classifier = keyword winner or Gemini answer; keyword_fallback = Gemini unavailable, "
        "best keyword hit used; default_general = no evidence, 'general' assigned; "
        "unclassified = no text / OCR failed / pipeline error (always counted wrong).")
    out["by_rule_exposure"] = {
        ("rule_exposed" if k else "not_rule_exposed"): _cls_brief(v)
        for k, v in M.group_by(rows, lambda r: r["rec"].rule_exposure).items()}

    with_secondary = [r for r in rows if r["rec"].secondary_departments]
    has_sec_pred = any((r["pred"] or {}).get("predicted_secondary_departments") for r in rows)
    if with_secondary:
        true_sets = [{r["rec"].primary_department, *r["rec"].secondary_departments} for r in rows]
        pred_sets = []
        for r in rows:
            p = r["pred"] or {}
            s = set(p.get("predicted_secondary_departments") or [])
            if r["has_prediction"] and p.get("predicted_department"):
                s.add(p["predicted_department"])
            pred_sets.append(s)
        out["multilabel"] = M.multilabel_report(true_sets, pred_sets)
        out["multilabel"]["note"] = (None if has_sec_pred else
                                     "The system predicts one department only; multi-label recall "
                                     "is therefore bounded by the share of single-label documents.")
    else:
        out["multilabel"] = {"note": "No secondary-department labels in the dataset."}
    out["secondary_department_prediction"] = (
        "available" if has_sec_pred else "not produced by the current system")
    out["per_document"] = [{
        "id": r["rec"].id, "split": r["rec"].split, "language": r["rec"].language,
        "format": r["rec"].format, "origin": r["rec"].origin, "scan_quality": r["rec"].scan_quality,
        "true_department": r["rec"].primary_department,
        "predicted_department": (r["pred"] or {}).get("predicted_department") if r["has_prediction"] else None,
        "classification_method": (r["pred"] or {}).get("classification_method"),
        "prediction_source": prediction_source(r),
        "confidence": (r["pred"] or {}).get("confidence"),
        "routing_status": (r["pred"] or {}).get("routing_status"),
        "expected_routing": r["rec"].expected_routing,
        "correct": _correct(r),
    } for r in rows]
    return out


# ── Confidence, selective routing, deferral ──────────────────────────────────
def _correct(r) -> bool:
    return r["has_prediction"] and (r["pred"] or {}).get("predicted_department") == r["rec"].primary_department


def _routing_rows(rows):
    return [{"correct": _correct(r),
             "auto_routed": r["has_prediction"] and (r["pred"] or {}).get("routing_status") == "ready",
             "expected_routing": r["rec"].expected_routing} for r in rows]


def _confidences(rows):
    return [(r["pred"] or {}).get("confidence") if r["has_prediction"] else None for r in rows]


def _split_confidence(rows):
    conf = _confidences(rows)
    # Records without a prediction have no confidence; treat as 0 so they are rejected first.
    conf0 = [c if c is not None else 0.0 for c in conf]
    corr = [_correct(r) for r in rows]
    return {
        "n": len(rows),
        "confidence_distribution": M.counts([c for c in conf if c is not None], lambda c: round(c, 2)),
        "reliability": M.reliability(conf0, corr),
        "risk_coverage": M.risk_coverage_curve(conf0, corr),
        "routing": M.routing_outcomes(_routing_rows(rows)),
        "routing_by_language": {k: M.routing_outcomes(_routing_rows(v))
                                for k, v in M.group_by(rows, lambda r: r["rec"].language).items()},
        "routing_by_origin": {k: M.routing_outcomes(_routing_rows(v))
                              for k, v in M.group_by(rows, lambda r: r["rec"].origin).items()},
        "routing_status_counts": M.counts(rows, lambda r: (r["pred"] or {}).get("routing_status")
                                          if r["has_prediction"] else "no_prediction"),
        "review_reasons": M.counts([r for r in rows if r["has_prediction"]
                                    and (r["pred"] or {}).get("routing_status") != "ready"],
                                   lambda r: _reason_category((r["pred"] or {}).get("routing_reason"))),
    }


def _reason_category(reason) -> str:
    reason = (reason or "").lower()
    for key, label in (("ocr unavailable", "ocr_unavailable"), ("illegible", "illegible_text"),
                       ("page limit", "ocr_page_limit"), ("no text", "no_text"),
                       ("could not be parsed", "unreadable_file"),
                       ("department could not", "department_undetermined"),
                       ("sensitivity", "high_sensitivity"), ("below the auto-routing", "low_confidence"),
                       ("little text", "little_text"), ("incomplete", "incomplete_extraction")):
        if key in reason:
            return label
    return "other" if reason else "unspecified"


def evaluate_confidence(rows: list) -> dict:
    by_split = M.group_by(rows, lambda r: r["rec"].split)
    out = {"note": CONFIDENCE_NOTE, "policy_note": POLICY_NOTE, "sample_note": SAMPLE_NOTE,
           "independent_sources": {k: len({r["rec"].group_id for r in v}) for k, v in by_split.items()},
           "by_split": {k: _split_confidence(v) for k, v in by_split.items()}}
    dev, test = by_split.get("dev", []), by_split.get("test", [])
    thr = {"note": "Thresholds are chosen on dev and evaluated once on test. Empirical "
                   "estimates only; no statistical risk guarantee is claimed."}
    if dev and test:
        dc, dk = [c if c is not None else 0.0 for c in _confidences(dev)], [_correct(r) for r in dev]
        tc, tk = [c if c is not None else 0.0 for c in _confidences(test)], [_correct(r) for r in test]
        for risk in TARGET_RISKS:
            chosen = M.choose_threshold(dc, dk, risk)
            thr[f"target_risk_{risk:.2f}"] = {**chosen, "test": M.apply_threshold(tc, tk, chosen["threshold"])}
        if len(dev) >= MIN_CALIBRATION_N and len(set(dk)) == 2:
            iso = M.IsotonicCalibrator().fit(dc, dk)
            calibrated = [iso.predict(c) for c in tc]
            out["isotonic_calibration"] = {
                "fitted_on": "dev", "dev_n": len(dev), "evaluated_on": "test",
                "test_before": {k: M.reliability(tc, tk)[k] for k in ("ece", "brier")},
                "test_after": {k: M.reliability(calibrated, tk)[k] for k in ("ece", "brier")},
                "blocks": [{"score_upto": x, "p_correct": v} for x, v in iso.blocks],
            }
        else:
            out["isotonic_calibration"] = {
                "skipped": f"needs >= {MIN_CALIBRATION_N} dev records with both correct and "
                           f"incorrect predictions (dev n={len(dev)})"}
        out["temperature_scaling"] = ("not applicable: the system exposes no logits or "
                                      "probabilities to rescale")
    else:
        thr["skipped"] = "needs both dev and test records"
    out["thresholds"] = thr
    return out


# ── Human review (optional reviewer decisions) ───────────────────────────────
def evaluate_human_review(rows: list, reviews: dict | None) -> dict:
    deferred = [r for r in rows if not (r["has_prediction"] and (r["pred"] or {}).get("routing_status") == "ready")]
    if not reviews:
        return {"available": False, "deferred_documents": len(deferred),
                "note": "No reviewer decisions supplied (--reviews reviews.jsonl). Human-review "
                        "effectiveness cannot be measured from system output alone."}
    reviewed = [r for r in deferred if r["rec"].id in reviews]
    correct_after = sum(1 for r in reviewed if reviews[r["rec"].id] == r["rec"].primary_department)
    auto_correct = sum(1 for r in rows if r not in deferred and _correct(r))
    return {"available": True, "deferred_documents": len(deferred), "reviewed": len(reviewed),
            "not_reviewed": len(deferred) - len(reviewed),
            "reviewer_accuracy": correct_after / len(reviewed) if reviewed else None,
            "system_plus_review_accuracy": (auto_correct + correct_after) / len(rows) if rows else None,
            "system_only_accuracy": sum(1 for r in rows if _correct(r)) / len(rows) if rows else None}


def load_reviews(path) -> dict:
    out = {}
    for line in pathlib.Path(path).read_text(encoding="utf-8").split("\n"):  # JSONL: only \n ends a record
        if line.strip():
            row = json.loads(line)
            out[row["id"]] = str(row["reviewer_department"]).strip().lower()
    return out


# ── Latency ──────────────────────────────────────────────────────────────────
STAGES = ("extraction_ms", "ocr_ms", "summary_ms", "classification_ms", "routing_ms", "total_ms")


def _outcome(r) -> str:
    """completed | incomplete | failed — latency is reported separately for each."""
    if not r["has_prediction"]:
        return "failed"
    status = ((r["pred"] or {}).get("extraction") or {}).get("status")
    if status in ("failed", "corrupt"):
        return "failed"
    if status in ("partial", "empty"):
        return "incomplete"
    return "completed"


def _stages(rows):
    proc = [((r["pred"] or {}).get("processing") or {}) for r in rows if r["has_prediction"]]
    # ocr_ms is only recorded when OCR actually ran, so absent values are excluded.
    return {s: M.latency_summary([p.get(s) for p in proc]) for s in STAGES}


def _latency(rows):
    proc = [((r["pred"] or {}).get("processing") or {}) for r in rows if r["has_prediction"]]
    n_all = len(rows)
    by_outcome = M.group_by(rows, _outcome)
    failures = len(by_outcome.get("failed", []))
    return {
        "documents": n_all,
        "documents_by_outcome": {k: len(v) for k, v in by_outcome.items()},
        "stages": _stages(by_outcome.get("completed", [])),          # successful documents
        "stages_incomplete": _stages(by_outcome.get("incomplete", [])),
        "stages_failed": _stages(by_outcome.get("failed", [])),
        "processing_failure_rate": failures / n_all if n_all else None,
        "gemini_ocr_failures": sum(p.get("gemini_ocr_failures") or 0 for p in proc),
        "ocr_pages": sum(p.get("ocr_pages") or 0 for p in proc),
        "ocr_pages_skipped_limit": sum(p.get("ocr_pages_skipped_limit") or 0 for p in proc),
    }


def evaluate_latency(rows: list) -> dict:
    out = {"overall": _latency(rows),
           "note": "Measured on the machine that ran `predict`, including Gemini network time. "
                   "Not a production throughput figure."}
    out["by_format"] = {k: _latency(v) for k, v in M.group_by(rows, lambda r: r["rec"].format).items()}
    out["by_language"] = {k: _latency(v) for k, v in M.group_by(rows, lambda r: r["rec"].language).items()}
    return out


# ── Everything ───────────────────────────────────────────────────────────────
def evaluate_all(ds: Dataset, run_header: dict, preds: dict, *, splits=("dev", "test"),
                 reviews: dict | None = None) -> dict:
    rows = _join(ds, preds, splits)
    if not rows:
        return {"error": "no dataset records in the requested splits", "splits": list(splits)}
    missing = [r["rec"].id for r in rows if r["pred"] is None]
    return {
        "dataset": summarize(ds),
        "run": run_header,
        "splits_evaluated": list(splits),
        "records_evaluated": len(rows),
        "missing_predictions": missing,
        "prediction_status": M.counts(rows, lambda r: (r["pred"] or {}).get("status", "missing")),
        "data_caveats": _caveats(ds, rows),
        "ocr": evaluate_ocr(ds, rows),
        "classification": evaluate_classification(rows),
        "confidence_and_routing": evaluate_confidence(rows),
        "human_review": evaluate_human_review(rows, reviews),
        "latency": evaluate_latency(rows),
    }


def _caveats(ds, rows) -> list:
    c = []
    recs = [r["rec"] for r in rows]
    if recs and all(r.synthetic for r in recs):
        c.append("All evaluated documents are synthetic. Results describe pipeline behaviour on "
                 "synthetic data and are not real-world performance.")
    elif any(r.synthetic for r in recs):
        c.append(f"{sum(r.synthetic for r in recs)} of {len(recs)} evaluated documents are synthetic.")
    exposed = sum(r.rule_exposure for r in recs)
    if exposed:
        c.append(f"{exposed} documents were written with knowledge of the keyword rules "
                 "(rule_exposure); their keyword-classification results may be optimistic.")
    if len(recs) < 50:
        c.append(f"Small sample (n={len(recs)}): differences between groups are not "
                 "statistically reliable.")
    return c


def write_results(results: dict, out_dir: pathlib.Path) -> dict:
    """results.json + per-document CSVs. Returns written paths."""
    import csv
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    paths = {"results": out_dir / "results.json"}
    paths["results"].write_text(json.dumps(results, ensure_ascii=False, indent=2, sort_keys=True),
                                encoding="utf-8")
    per_doc = results.get("ocr", {}).get("per_document") or []
    if per_doc:
        paths["ocr_csv"] = out_dir / "ocr_per_document.csv"
        with paths["ocr_csv"].open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(per_doc[0]))
            w.writeheader()
            w.writerows(per_doc)
    cls_docs = results.get("classification", {}).get("per_document") or []
    if cls_docs:
        paths["classification_csv"] = out_dir / "classification_per_document.csv"
        with paths["classification_csv"].open("w", encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=list(cls_docs[0]))
            w.writeheader()
            w.writerows(cls_docs)
    return {k: str(v) for k, v in paths.items()}
