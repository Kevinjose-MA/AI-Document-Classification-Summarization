"""Concise Markdown report generated from results.json (P3.8). Numbers only from results."""
from __future__ import annotations


def _f(v, pct=False, digits=3):
    if v is None:
        return "—"
    return f"{v * 100:.1f}%" if pct else (f"{v:.{digits}f}" if isinstance(v, float) else str(v))


def _ms(v):
    return "—" if v is None else f"{v:,.0f} ms"


def _table(headers, rows):
    out = ["| " + " | ".join(headers) + " |", "|" + "---|" * len(headers)]
    out += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return "\n".join(out)


def render(results: dict) -> str:
    if "error" in results:
        return f"# Evaluation report\n\n{results['error']}\n"
    run, ds = results.get("run") or {}, results["dataset"]
    lines = ["# P3 evaluation report", "",
             f"- Engine: `{run.get('engine', '?')}` · OCR model: `{run.get('ocr_model', '?')}` · "
             f"code revision: `{run.get('code_revision') or 'unknown'}` · run started: {run.get('started_at', '?')}",
             f"- Splits evaluated: {', '.join(results['splits_evaluated'])} · records: "
             f"{results['records_evaluated']} · prediction status: {results['prediction_status']}",
             f"- Dataset: {ds['records']} records; languages {ds['by_language']}; origins {ds['by_origin']}",
             ""]
    if results["missing_predictions"]:
        lines.append(f"- **Missing predictions** (counted as incorrect): {', '.join(results['missing_predictions'])}")
    if results["data_caveats"]:
        lines += ["", "## Caveats", ""] + [f"- {c}" for c in results["data_caveats"]]

    # OCR
    ocr = results["ocr"]
    lines += ["", "## OCR quality (CER / WER)", "",
              "Strict = NFC + chillu canonicalisation + whitespace collapse; relaxed also folds case "
              "and drops punctuation. Micro = total edits / total reference length. Documents are "
              "bucketed by the extraction method the system actually used, not by dataset origin.", ""]
    rows = []
    def add(label, a):
        s, r = a["strict"], a["relaxed"]
        rows.append([label, s["scored"], _f(s["cer_micro"]), _f(s["wer_micro"]),
                     _f(r["cer_micro"]), _f(r["wer_micro"]), s["empty_predictions"]])
    add("OCR'd documents (all)", ocr["ocr_documents"])
    for key, title in (("ocr_by_language", "language"), ("ocr_by_format", "format"),
                       ("ocr_by_scan_quality", "scan quality"), ("ocr_by_origin", "origin")):
        for k, a in ocr.get(key, {}).items():
            add(f"{title}: {k}", a)
    add("Text layer only (no OCR)", ocr["text_layer_documents"])
    if ocr["no_extraction_or_unknown"]["strict"]["documents"]:
        add("No extraction / unknown", ocr["no_extraction_or_unknown"])
    for k, a in ocr.get("by_extraction_method", {}).items():
        add(f"method: {k}", a)
    lines.append(_table(["Group", "n", "CER", "WER", "CER relaxed", "WER relaxed", "empty preds"], rows))

    # Classification
    c = results["classification"]
    o = c["overall"]
    lines += ["", "## Department classification (primary)", "",
              f"Accuracy {_f(o['accuracy'], True)} · macro-F1 {_f(o['macro_f1'])} · weighted-F1 "
              f"{_f(o['weighted_f1'])} · n={o['n']} · missing predictions {o['missing']} (counted wrong). "
              f"Macro averages use the union of true and predicted labels.", "",
              "Prediction source (only `classifier` is a genuine prediction):", ""]
    lines.append(_table(["Source", "n", "Correct", "Accuracy"],
                        [[k, v["n"], v["correct"], _f(v["accuracy"], True)]
                         for k, v in c.get("by_prediction_source", {}).items()]))
    lines += ["", f"_{c.get('prediction_source_note', '')}_", ""]
    rows = []
    for key in ("by_split", "by_language", "by_origin", "by_scan_quality", "by_format",
                "by_classification_method", "by_rule_exposure"):
        for k, v in c.get(key, {}).items():
            rows.append([f"{key[3:].replace('_', ' ')}: {k}", v["n"], _f(v["accuracy"], True),
                         _f(v.get("accuracy_default_as_wrong"), True), _f(v["macro_f1"]), v["missing"]])
    lines.append(_table(["Group", "n", "Accuracy", "Acc. (default=wrong)", "Macro-F1", "Missing"], rows))
    lines += ["", "Per-department (overall):", ""]
    lines.append(_table(["Department", "Support", "Precision", "Recall", "F1"],
                        [[k, v["support"], _f(v["precision"]), _f(v["recall"]), _f(v["f1"])]
                         for k, v in o["per_class"].items() if v["support"] or v["predicted"]]))
    cm = o["confusion_matrix"]
    if cm.get("matrix"):
        lines += ["", "Confusion matrix (rows = true, columns = predicted):", ""]
        lines.append(_table([""] + cm["columns_predicted"],
                            [[t] + row for t, row in zip(cm["rows_true"], cm["matrix"]) if any(row)]))
    lines += ["", f"- Secondary departments: {c['secondary_department_prediction']}. "
                  f"{c['multilabel'].get('note') or ''}"]

    # Confidence & routing
    cr = results["confidence_and_routing"]
    lines += ["", "## Confidence, automatic routing and deferral", "", f"> {cr['note']}", "",
              f"> {cr.get('policy_note', '')}", "", f"> {cr.get('sample_note', '')}",
              f"> Independent sources per split: {cr.get('independent_sources', {})}", ""]
    rows = []
    for split, s in cr["by_split"].items():
        rt = s["routing"]
        rows.append([split, rt["n"], _f(rt["coverage"], True), rt["deferred_to_review"],
                     rt["incorrect_auto_routes"], _f(rt["selective_risk"], True),
                     _f(rt["errors_caught_by_review"], True), _f(s["reliability"]["ece"]),
                     _f(s["risk_coverage"]["aurc"]), s["reliability"]["distinct_values"]])
    lines.append(_table(["Split", "n", "Auto-routed", "Deferred", "Wrong auto-routes", "Risk (auto)",
                         "Errors caught", "ECE", "AURC", "Distinct conf."], rows))
    thr = cr.get("thresholds", {})
    for k, v in thr.items():
        if k.startswith("target_risk_"):
            lines.append(f"- Dev threshold for risk ≤ {v['max_risk']:.0%}: {_f(v['threshold'])} "
                         f"(dev coverage {_f(v['dev_coverage'], True)}) → test coverage "
                         f"{_f(v['test']['coverage'], True)}, test risk {_f(v['test']['risk'], True)}")
    if thr.get("skipped"):
        lines.append(f"- Threshold selection skipped: {thr['skipped']}")
    iso = cr.get("isotonic_calibration")
    if iso:
        lines.append(f"- Isotonic calibration: {iso.get('skipped') or 'test ECE ' + _f(iso['test_before']['ece']) + ' → ' + _f(iso['test_after']['ece'])}")
    hr = results["human_review"]
    lines += ["", "## Human review", "",
              f"- Deferred documents: {hr['deferred_documents']}. " +
              (f"Reviewer accuracy {_f(hr['reviewer_accuracy'], True)}; system+review accuracy "
               f"{_f(hr['system_plus_review_accuracy'], True)} vs system only "
               f"{_f(hr['system_only_accuracy'], True)}." if hr["available"] else hr["note"])]

    # Latency
    lat = results["latency"]
    ov = lat["overall"]
    lines += ["", "## Latency", "", f"> {lat['note']}", "",
              f"Documents by outcome: {ov.get('documents_by_outcome', {})}. Stage timings below are "
              "for completed documents; incomplete and failed documents are listed separately. "
              "OCR time is only recorded for documents where OCR ran.", ""]
    for title, key in (("Completed", "stages"), ("Incomplete (partial/empty)", "stages_incomplete"),
                       ("Failed", "stages_failed")):
        st = ov.get(key) or {}
        if not any(v["n"] for v in st.values()):
            continue
        lines += [f"**{title}**", ""]
        lines.append(_table(["Stage", "n", "Mean", "Median", "p95"],
                            [[k.replace("_ms", ""), v["n"], _ms(v["mean_ms"]), _ms(v["median_ms"]),
                              _ms(v["p95_ms"]) if v["p95_ms"] is not None else v["p95_note"]]
                             for k, v in st.items() if v["n"]]))
        lines.append("")
    lines += ["", f"- Processing failure rate {_f(ov['processing_failure_rate'], True)}; Gemini OCR "
                  f"failures {ov['gemini_ocr_failures']}; OCR pages {ov['ocr_pages']}; pages skipped by "
                  f"the OCR page limit {ov['ocr_pages_skipped_limit']}."]
    rows = [[f"format: {k}", v["documents"], _ms(v["stages"]["total_ms"]["median_ms"])]
            for k, v in lat["by_format"].items()]
    rows += [[f"language: {k}", v["documents"], _ms(v["stages"]["total_ms"]["median_ms"])]
             for k, v in lat["by_language"].items()]
    lines += ["", _table(["Group", "n", "Median total"], rows), ""]
    return "\n".join(lines)
