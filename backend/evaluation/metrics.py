"""
Classification, selective-routing, calibration and latency metrics (P3.5-P3.7).
Standard library only. All functions are deterministic.

Conventions
  * A missing prediction (OCR failure, pipeline error, not classified) is the label
    MISSING. It is always counted as incorrect; it is never dropped.
  * "confidence" is whatever score the system emitted. The current system's score is a
    evidence-tier score (how the department was decided), NOT a probability; calibration metrics only describe how
    well it happens to track accuracy.
"""
from __future__ import annotations

import math
from collections import Counter, defaultdict

MISSING = "__missing__"


def _div(a, b):
    return a / b if b else None


# ── Single-label classification ──────────────────────────────────────────────
def classification_report(y_true: list, y_pred: list, labels: list = None) -> dict:
    if len(y_true) != len(y_pred):
        raise ValueError("y_true and y_pred differ in length")
    y_pred = [p if p else MISSING for p in y_pred]
    n = len(y_true)
    if not n:
        return {"n": 0, "accuracy": None, "macro_f1": None, "weighted_f1": None,
                "per_class": {}, "confusion_matrix": {"labels": [], "matrix": []}, "missing": 0}
    labels = sorted(set(labels or []) | set(y_true) | ({p for p in y_pred if p != MISSING}))
    per_class = {}
    for lab in labels:
        tp = sum(1 for t, p in zip(y_true, y_pred) if t == lab and p == lab)
        fp = sum(1 for t, p in zip(y_true, y_pred) if t != lab and p == lab)
        fn = sum(1 for t, p in zip(y_true, y_pred) if t == lab and p != lab)
        prec, rec = _div(tp, tp + fp), _div(tp, tp + fn)
        f1 = _div(2 * tp, 2 * tp + fp + fn)
        per_class[lab] = {"support": tp + fn, "predicted": tp + fp, "precision": prec,
                          "recall": rec, "f1": f1}
    supported = [lab for lab in labels if per_class[lab]["support"]]
    # Standard macro average (as sklearn): over the union of true and predicted labels.
    # A label that is predicted but never true contributes F1 = 0. MISSING is excluded.
    macro_labels = [lab for lab in labels if per_class[lab]["support"] or per_class[lab]["predicted"]]
    f1s = [(per_class[lab]["f1"] or 0.0) for lab in macro_labels]
    cm_labels = labels + ([MISSING] if MISSING in y_pred else [])
    idx = {lab: i for i, lab in enumerate(cm_labels)}
    matrix = [[0] * len(cm_labels) for _ in labels]
    for t, p in zip(y_true, y_pred):
        matrix[idx[t]][idx[p]] += 1
    return {
        "n": n,
        "accuracy": sum(t == p for t, p in zip(y_true, y_pred)) / n,
        "macro_f1": sum(f1s) / len(f1s) if f1s else None,
        "weighted_f1": (sum((per_class[lab]["f1"] or 0.0) * per_class[lab]["support"] for lab in supported)
                        / sum(per_class[lab]["support"] for lab in supported)) if supported else None,
        "macro_precision": _mean([per_class[lab]["precision"] or 0.0 for lab in macro_labels]),
        "macro_recall": _mean([per_class[lab]["recall"] or 0.0 for lab in macro_labels]),
        "macro_labels": macro_labels,
        "missing": sum(1 for p in y_pred if p == MISSING),
        "per_class": per_class,
        # rows = true label, columns = predicted label (MISSING column if any)
        "confusion_matrix": {"rows_true": labels, "columns_predicted": cm_labels, "matrix": matrix},
    }


def _mean(xs):
    xs = list(xs)
    return sum(xs) / len(xs) if xs else None


# ── Multi-label (primary + secondary departments) ────────────────────────────
def multilabel_report(true_sets: list, pred_sets: list) -> dict:
    """Micro/macro P/R/F1, Jaccard and exact-match over department sets."""
    n = len(true_sets)
    if not n:
        return {"n": 0}
    labels = sorted(set().union(*true_sets, *pred_sets))
    tp = sum(len(t & p) for t, p in zip(true_sets, pred_sets))
    fp = sum(len(p - t) for t, p in zip(true_sets, pred_sets))
    fn = sum(len(t - p) for t, p in zip(true_sets, pred_sets))
    mp, mr = _div(tp, tp + fp), _div(tp, tp + fn)
    per = {}
    for lab in labels:
        ltp = sum(1 for t, p in zip(true_sets, pred_sets) if lab in t and lab in p)
        lfp = sum(1 for t, p in zip(true_sets, pred_sets) if lab not in t and lab in p)
        lfn = sum(1 for t, p in zip(true_sets, pred_sets) if lab in t and lab not in p)
        pr, rc = _div(ltp, ltp + lfp), _div(ltp, ltp + lfn)
        per[lab] = {"support": ltp + lfn, "precision": pr, "recall": rc,
                    "f1": (2 * pr * rc / (pr + rc)) if pr and rc else 0.0}
    return {
        "n": n,
        "micro_precision": mp, "micro_recall": mr,
        "micro_f1": (2 * mp * mr / (mp + mr)) if mp and mr else 0.0,
        "macro_f1": _mean(v["f1"] for v in per.values() if v["support"]),
        "jaccard": sum((len(t & p) / len(t | p)) if (t | p) else 1.0 for t, p in zip(true_sets, pred_sets)) / n,
        "exact_match": sum(t == p for t, p in zip(true_sets, pred_sets)) / n,
        "per_label": per,
    }


# ── Selective routing / deferral ─────────────────────────────────────────────
def routing_outcomes(rows: list) -> dict:
    """
    rows: dicts with correct (bool), auto_routed (bool), expected_routing ('auto'|'review').
    Separates the system's routing decision from classification correctness.
    """
    n = len(rows)
    auto = [r for r in rows if r["auto_routed"]]
    review = [r for r in rows if not r["auto_routed"]]
    wrong = [r for r in rows if not r["correct"]]
    wrong_auto = [r for r in auto if not r["correct"]]
    return {
        "n": n,
        "auto_routed": len(auto),
        "deferred_to_review": len(review),
        "coverage": _div(len(auto), n),
        "review_rate": _div(len(review), n),
        "incorrect_auto_routes": len(wrong_auto),
        "selective_risk": _div(len(wrong_auto), len(auto)),           # error among auto-routed
        "overall_error_rate": _div(len(wrong), n),
        "errors_caught_by_review": _div(len(wrong) - len(wrong_auto), len(wrong)),
        "correct_but_deferred": sum(1 for r in review if r["correct"]),
        "routing_decision_agreement": _div(
            sum(1 for r in rows if (r["auto_routed"] and r["expected_routing"] == "auto")
                or (not r["auto_routed"] and r["expected_routing"] == "review")), n),
        "auto_routed_but_expected_review": sum(1 for r in auto if r["expected_routing"] == "review"),
    }


def risk_coverage_curve(confidences: list, correct: list) -> dict:
    """
    Sort by confidence (desc); for each distinct threshold report coverage and risk of
    accepting everything at or above it. AURC = mean selective risk over the curve
    (lower is better). Ties are accepted together, so the curve is well defined.
    """
    pairs = [(c, k) for c, k in zip(confidences, correct) if c is not None]
    n = len(pairs)
    if not n:
        return {"n": 0, "points": [], "aurc": None}
    pairs.sort(key=lambda x: -x[0])
    points, errors, i = [], 0, 0
    while i < n:
        j = i
        while j < n and pairs[j][0] == pairs[i][0]:
            errors += 0 if pairs[j][1] else 1
            j += 1
        points.append({"threshold": pairs[i][0], "coverage": j / n, "risk": errors / j, "accepted": j})
        i = j
    # AURC over per-sample positions (ties share the group's risk)
    risks = []
    for p_prev, p in zip([{"accepted": 0}] + points[:-1], points):
        risks.extend([p["risk"]] * (p["accepted"] - p_prev["accepted"]))
    return {"n": n, "points": points, "aurc": sum(risks) / n,
            "optimal_aurc": _optimal_aurc(sum(1 for _, k in pairs if not k), n)}


def _optimal_aurc(n_err: int, n: int) -> float:
    """AURC of a perfect ranking (all errors last); used to report excess AURC."""
    total = 0.0
    for k in range(1, n + 1):
        total += max(0, k - (n - n_err)) / k
    return total / n


def choose_threshold(confidences: list, correct: list, max_risk: float) -> dict:
    """
    Lowest threshold whose empirical selective risk on THIS data is <= max_risk.
    Fit on the development split only; applying it to test gives an estimate, not a
    guarantee.
    """
    curve = risk_coverage_curve(confidences, correct)
    ok = [p for p in curve["points"] if p["risk"] <= max_risk]
    if not ok:
        return {"threshold": None, "max_risk": max_risk, "dev_coverage": 0.0, "dev_risk": None}
    best = max(ok, key=lambda p: p["coverage"])
    return {"threshold": best["threshold"], "max_risk": max_risk,
            "dev_coverage": best["coverage"], "dev_risk": best["risk"]}


def apply_threshold(confidences, correct, threshold) -> dict:
    if threshold is None:
        return {"coverage": 0.0, "risk": None, "accepted": 0}
    acc = [k for c, k in zip(confidences, correct) if c is not None and c >= threshold]
    n = len(confidences)
    return {"coverage": _div(len(acc), n), "risk": _div(sum(1 for k in acc if not k), len(acc)),
            "accepted": len(acc)}


# ── Calibration ──────────────────────────────────────────────────────────────
def reliability(confidences: list, correct: list, bins: int = 10) -> dict:
    """Equal-width bins on [0, 1]; ECE = sum(|acc - conf| * n_bin / n)."""
    pairs = [(min(1.0, max(0.0, c)), k) for c, k in zip(confidences, correct) if c is not None]
    n = len(pairs)
    table = []
    for b in range(bins):
        lo, hi = b / bins, (b + 1) / bins
        members = [(c, k) for c, k in pairs if (lo <= c < hi) or (b == bins - 1 and c == 1.0)]
        if members:
            table.append({"bin": f"[{lo:.1f}, {hi:.1f}{']' if b == bins - 1 else ')'}",
                          "n": len(members),
                          "mean_confidence": sum(c for c, _ in members) / len(members),
                          "accuracy": sum(1 for _, k in members if k) / len(members)})
    ece = sum(abs(r["accuracy"] - r["mean_confidence"]) * r["n"] for r in table) / n if n else None
    brier = sum((c - (1.0 if k else 0.0)) ** 2 for c, k in pairs) / n if n else None
    return {"n": n, "bins": table, "ece": ece, "brier": brier,
            "distinct_values": len({c for c, _ in pairs})}


class IsotonicCalibrator:
    """Pool-adjacent-violators fit of P(correct | score). Fit on dev, apply to test."""

    def __init__(self):
        self.blocks = []  # (max_score_in_block, fitted_value)

    def fit(self, scores, correct):
        pts = sorted((s, 1.0 if k else 0.0) for s, k in zip(scores, correct) if s is not None)
        if not pts:
            raise ValueError("no data to fit")
        merged = []  # [sum_y, count, max_x]
        for x, y in pts:
            if merged and merged[-1][2] == x:
                merged[-1][0] += y
                merged[-1][1] += 1
            else:
                merged.append([y, 1, x])
        stack = []
        for blk in merged:
            stack.append(list(blk))
            while len(stack) > 1 and stack[-2][0] / stack[-2][1] > stack[-1][0] / stack[-1][1]:
                y, c, x = stack.pop()
                stack[-1][0] += y
                stack[-1][1] += c
                stack[-1][2] = x
        self.blocks = [(x, y / c) for y, c, x in stack]
        return self

    def predict(self, score):
        if score is None or not self.blocks:
            return None
        for x, v in self.blocks:
            if score <= x:
                return v
        return self.blocks[-1][1]


# ── Latency ──────────────────────────────────────────────────────────────────
def percentile(values: list, q: float):
    """Linear-interpolation percentile (q in [0, 100])."""
    xs = sorted(v for v in values if v is not None)
    if not xs:
        return None
    k = (len(xs) - 1) * q / 100.0
    lo, hi = math.floor(k), math.ceil(k)
    return xs[lo] + (xs[hi] - xs[lo]) * (k - lo)


def latency_summary(values: list, min_n_for_p95: int = 20) -> dict:
    xs = [v for v in values if v is not None]
    n = len(xs)
    return {"n": n,
            "mean_ms": sum(xs) / n if n else None,
            "median_ms": percentile(xs, 50),
            "p95_ms": percentile(xs, 95) if n >= min_n_for_p95 else None,
            "p95_note": None if n >= min_n_for_p95 else f"not reported (n < {min_n_for_p95})",
            "max_ms": max(xs) if xs else None}


def group_by(items: list, key) -> dict:
    out = defaultdict(list)
    for it in items:
        out[key(it)].append(it)
    return dict(sorted(out.items(), key=lambda kv: str(kv[0])))


def counts(items, key) -> dict:
    return dict(sorted(Counter(key(i) for i in items).items(), key=lambda kv: str(kv[0])))
