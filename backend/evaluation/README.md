# P3 — Bilingual OCR, research dataset and evaluation pipeline

This folder evaluates the **implemented** system: the same `extract_clauses_from_bytes`
pipeline that ingestion uses on Render. It runs offline: no MongoDB, no file storage, no
production uploads. The only network access is to Gemini when you run `predict`.

> Research question: *risk-controlled multi-department document classification and
> routing with confidence-aware human deferral for bilingual (English/Malayalam)
> organisational workflows.* No novelty is claimed here. That needs the literature review
> and experimental comparison first.

---

## 1. Architecture (what P3 changed)

```
upload ─► ingestion.ingest_file ─► extractor.extract_clauses_from_bytes
                                     │
             ┌───────────────────────┼─────────────────────────────┐
           image                    PDF                    DOCX/TXT/CSV/EML
             │                       │                              │
   ocr.gemini_transcribe   ocr.extract_pdf_text           existing text extraction
   (1 request: verbatim    per page: text layer, or                 │
    text + summary)        Gemini OCR if the page is                │
             │             scanned or its layer is garbled          │
             └───────────────────────┴──────────────┬───────────────┘
                                                    ▼
                           _enrich_text: summary → classify_department
                           → _estimate_confidence → _resolve_routing_status
                           + quality gates (OCR failed/partial/illegible → review)
```

| File | Role |
|---|---|
| `app/services/ocr.py` | Gemini transcription, PDF page OCR, garbled-layer detection, typed failures |
| `app/services/extractor.py` | Entry point now OCRs images/scans, classifies the transcription and records `routing_reason`, `classification`, `extraction` and `processing` in the returned metadata |
| `app/services/ingestion.py` | Writes `routing_reason`, the classification method, an extraction summary and timings to the existing audit-log `metadata` DictField |
| `evaluation/` | Dataset schema/validation, predictions, metrics, report, synthetic dataset |

**No database schema change.** Review reasons go into the existing
`summary.data_quality_notes`, which the document viewer already shows, and into the
audit log's existing `metadata` dict. API responses are unchanged apart from these values.

## 2. OCR workflow

### Images (PNG/JPG)
1. **One** Gemini request (`GEMINI_MODEL`, default `models/gemini-3.5-flash-lite`, temperature 0, JSON response; runs before 2026-12-19 requested `gemini-2.5-flash`, which Google has served as 3.5 Flash-Lite since 2026-12-01) returns
   `transcription`, `language`, `legibility` and a short `summary`.
2. The prompt requires a verbatim transcription in the original script: no translation,
   no summarising, numbers and identifiers preserved, and `[illegible]` for unreadable parts.
   Text inside the image is treated as untrusted data.
3. The transcription goes through the **existing** department classifier and routing
   rules. Images are no longer hard-coded to `general`.
4. Gates (always `routing_status = review`, with the reason in `data_quality_notes`):

| Situation | Classified? | Reason recorded |
|---|---|---|
| Gemini failed (quota, timeout, network, blocked, malformed, truncated, no key) | **No** | `OCR unavailable (…)` |
| No text in image | No | `No text found in image` |
| `[illegible]` markers or legibility partial | Yes | `Partially illegible image …` |
| Fewer than 30 characters | Yes | `Very little text extracted from image` |
| Gemini failed, a local engine (Tesseract/Paddle) produced text | Yes | `… text from a local OCR engine needs verification` |

Local engines run **only after** Gemini fails, and only where installed (e.g. a laptop).
On Render they are absent and fail fast. Set `OCR_LOCAL_FALLBACK=0` to disable them.

### PDFs
For each page, in order, one page in memory at a time:
* **Text layer usable** → used as before. Digital English PDFs produce exactly the same
  text as `extract_text_from_pdf`, and this is tested.
* **Scanned** (under 30 characters of text, page has images) → rendered with PyMuPDF at
  `OCR_DPI` (default 170, capped at 2200 px per side) and transcribed by Gemini.
* **Garbled text layer** → OCR'd, and the garbled text is never used. Many Malayalam
  PDFs embed shaped glyphs without a correct Unicode mapping, so their "text" comes out
  as Arabic/Hebrew/Hangul code points or vowel signs split from their consonants. The
  detector flags such characters and orphan combining marks; at least 3 of them and at
  least 2% of visible characters means garbled.
* Blank pages without images are skipped.

| PDF status | Behaviour |
|---|---|
| `ok` | classified and routed normally |
| `partial` (some scanned pages failed or were over `OCR_MAX_PAGES`) | classified on the text obtained, **forced to review**: `Incomplete extraction: …` |
| `failed` / `empty` | **not classified**, review |
| `corrupt` | not classified, review: `PDF could not be parsed` |
| `encrypted` | unchanged: `locked` |

### Settings (all optional; nothing to change on Render)
| Variable | Default | Meaning |
|---|---|---|
| `OCR_MAX_PAGES` | 10 | scanned pages OCR'd per PDF (0–200); excess pages → review |
| `OCR_DPI` | 170 | render resolution (100–220) |
| `OCR_TIMEOUT_SECONDS` | 60 | per Gemini request |
| `OCR_LOCAL_FALLBACK` | 1 | try installed local engines after a Gemini failure |

### Retries and quota
Quota errors mark the key as cooling down and retry **once** with another key, and only
when several `GEMINI_API_n` keys exist. Timeouts, network errors and malformed output
are not retried, to save free quota. Provider error messages are never logged or returned.
Only an error *kind* is kept.

## 3. Limitations of Gemini transcription (state these in the report)
* It is an automatic transcription, **not ground truth**. Vision LLMs can misread and
  occasionally *invent* plausible text. The `[illegible]` instruction reduces but does not
  remove this.
* JSON output can be cut off (`MAX_TOKENS`) on very dense pages. Truncation is detected and
  sends the document to review.
* Each scanned page costs one request, and summaries and ambiguous classifications cost
  more. Free-tier per-minute and per-day limits apply; `OCR_MAX_PAGES` bounds the cost.
* Uses the deprecated `google-generativeai` SDK (unchanged here; migration is a separate task).
* **Privacy:** on the Gemini free tier, Google's terms allow submitted content to be used to
  improve its products. Do not send confidential KMRL documents through the free tier. Use
  synthetic or explicitly authorised documents for experiments, and review the paid-tier or
  enterprise data terms before processing real confidential files.

## 4. Dataset

`evaluation/data/<name>/manifest.jsonl` (or `manifest.csv`), plus files and reference
transcriptions **inside** that directory. Paths that escape the directory, and anything
under an `uploads` folder, are rejected.

| Field | Required | Values / meaning |
|---|---|---|
| `id` | ✓ | stable unique id (`[A-Za-z0-9_.-]`, ≤ 80) |
| `split` | ✓ | `train` · `dev` · `test` |
| `language` | ✓ | `english` · `malayalam` · `code_mixed` |
| `format` | ✓ | `pdf` · `png` · `jpg` · `txt` · `docx` · `eml` (must match the file extension) |
| `origin` | ✓ | `born_digital` · `scanned` · `photo` · `screenshot` |
| `scan_quality` | ✓ | `clean` · `degraded` (non-digital) · `not_applicable` (born-digital) |
| `file` | ✓ | path relative to the dataset directory |
| `primary_department` | ✓ | one of `engineering finance legal hr operations compliance general` |
| `secondary_departments` | | list (JSONL) or `a;b` (CSV); must not repeat the primary |
| `expected_routing` | ✓ | ground-truth routing decision: `auto` or `review` (guideline below) |
| `reference_text_file` | | manually verified transcription (UTF-8) |
| `provenance` | ✓ | where the document came from / authorisation |
| `annotation_status` | ✓ | `draft` · `verified` · `synthetic_by_construction` (test split may not be `draft`) |
| `group_id` | ✓ | documents derived from the same source share a group, and a group must stay in one split |
| `rule_exposure` | | `true` if the author saw the keyword rules when writing it |
| `synthetic`, `notes` | | flags / free text |

**Routing guideline (`expected_routing`).** Use `review` when the document carries personal
data about a named employee, creates legal or contractual obligations, or is materially
illegible to a human. Otherwise use `auto`.

**Leakage checks (run by `validate`).** A `group_id` in several splits, byte-identical files
across splits, and near-duplicate reference texts across splits (character 5-gram
Jaccard ≥ 0.8) are all errors.

**Adding real labelled documents**
1. Use only authorised documents. Remove personal data you don't need, and never copy from
   `backend/uploads` or the production database.
2. Create `evaluation/data/<name>/files/…` and `references/…`. Type or correct each reference
   transcription by hand, checking it against the document, not against the OCR output.
3. Add one manifest line per file. Keep all variants of one source in one `group_id`.
4. Have a second person check labels on the test split, then set `annotation_status: verified`.
5. Run `python -m evaluation validate --dataset evaluation/data/<name>`.

### Included example: `data/synthetic` (54 records, **synthetic**)
18 short texts written for this project (7 English, 7 Malayalam, 4 code-mixed; 7
departments; fictional entities), each rendered three ways by `make_synthetic.py`:
born-digital PDF, scanned PDF (clean or degraded) and image (clean PNG or degraded JPG).
The split is 9 groups dev and 9 test, with every department in both. References are the
source texts (`synthetic_by_construction`). All records have `rule_exposure: true`
because the author had seen the keyword lists. **Results on this set show pipeline
behaviour, not real-world accuracy.** Regenerate with
`python -m evaluation.make_synthetic` (needs a Malayalam font; Windows: Nirmala.ttc).

## 5. Metrics

**OCR (`text_metrics.py`).** CER is character (code point) edit distance divided by reference
length; WER is word edit distance divided by reference words.
* `strict`: NFC; legacy chillu sequences (consonant + virama + ZWJ) mapped to atomic
  chillu letters, which are the same letter; `[illegible]` removed, so unread text counts
  as deletions; all whitespace and line breaks collapsed, so layout is not scored.
* `relaxed`: strict plus case folding and removal of Unicode punctuation.
* Never normalised: vowel signs, virama, anusvara, ZWNJ. Malayalam and ASCII digits
  are not unified, so a dropped vowel sign is an error.
* Empty reference with non-empty prediction is undefined and reported separately; an empty
  prediction scores CER 1.0. Both micro (pooled) and macro (mean) figures are reported.
* WER is harsh for agglutinative Malayalam, so compare languages on CER.
* Results are bucketed by the extraction method the system **actually used**
  (`extraction.method`: `gemini_ocr`, `mixed`, `local_ocr_fallback` vs `text_layer`), not
  by dataset origin. A born-digital Malayalam PDF whose text layer is garbled gets OCR'd
  and is scored as OCR. Breakdowns by origin are reported in addition.

**Classification (`metrics.py`).** Accuracy, macro and weighted P/R/F1, per-department P/R/F1,
and a confusion matrix with a `__missing__` column. Macro averages use the **union of
true and predicted labels**, as scikit-learn does: a department that is predicted but never
true contributes F1 = 0. Failed OCR or unclassified documents count as **wrong**, never
dropped. Each prediction is labelled by **source**:
* `classifier`: résumé rule (`document_type`), keyword winner or Gemini answer;
* `keyword_fallback`: Gemini unavailable, best keyword hit used;
* `default_general`: no evidence, `general` assigned;
* `unclassified`: OCR failed, no text, or pipeline error.

Accuracy is also reported with `default_general` counted as wrong, because a default
guess is not a genuine prediction. Breakdowns cover split, language, origin
(digital/scanned/photo), scan quality, format, classification method
(`document_type`/`keyword`/`llm`/`keyword_fallback`/`default`/`not_classified`) and rule exposure.
Multi-label metrics (micro/macro F1, Jaccard, exact match) are computed when secondary
labels exist. **The system predicts one department only**, and the report says so.

**Confidence and deferral.** The system's `confidence` is `_estimate_confidence`, an
*evidence-tier score* for the department decision, **not a probability**, and the report
states this. Tiers (`extractor._EVIDENCE_CONFIDENCE`): résumé rule 0.90, Gemini agreeing with the top keyword evidence 0.80, Gemini with no keyword
evidence 0.60, Gemini contradicting keyword evidence 0.50, keyword fallback 0.40, default or
text under 50 characters 0.20. The values only order the tiers against the routing
thresholds. (Before 2026-12-17 it was a text-length/summary-richness heuristic that ignored
the classifier. Until 2026-12-29 a keyword "clear winner" decided alone at 0.85; it was right
only 3 times in 8 on the real set, so keywords now only corroborate or contradict Gemini, and runs
before that date contain the old `keyword` method.) It reports:
* confidence distribution and accuracy per confidence bin (ECE, Brier);
* risk–coverage curve and AURC versus the optimal ranking;
* routing outcomes: auto-routed coverage, deferred count, wrong auto-routes, selective
  risk among auto-routed documents, share of errors caught by review, correct-but-deferred
  documents, agreement with `expected_routing`, and review reasons by category;
* thresholds for target risks of 5% and 10%, **chosen on dev, applied once to test**.
  These are empirical estimates with no guarantee;
* isotonic calibration (pool-adjacent violators) fitted on dev and evaluated on test, run
  only when dev has ≥ 20 records with both correct and incorrect outcomes. Temperature
  scaling is not applicable because there are no logits.

Classification confidence, routing eligibility, the actual routing outcome and the human
review outcome are kept separate.

**Hypothetical threshold policy vs deployed routing (M5).** The risk–coverage curve,
AURC and dev-chosen thresholds evaluate a *hypothetical* rule: "auto-route if
confidence ≥ t". The **deployed** policy is different. It is
`extractor._resolve_routing_status` (confidence ≥ 0.75, or ≥ 0.55 with low sensitivity;
high sensitivity always goes to review), plus the OCR and quality gates (failed, partial
or illegible extraction, or a `default` department, always go to review). Its real outcome
is reported under `routing` (coverage, deferrals, wrong auto-routes). Threshold results
say what a confidence-only policy *would* do on this data. They are not the behaviour of
the deployed system and must not be reported as such.

**Sample size (M6).** Records derived from one source text (digital, scan, image) are
strongly correlated, so the unit of evidence is the **independent source** (`group_id`).
The results report the number of independent sources per split. The bundled synthetic
set has **18 sources (9 dev, 9 test)**. That is not enough for meaningful calibration,
threshold selection, per-department or per-language comparisons, or any statistical
conclusion. On this set, calibration and threshold outputs only show that the code
works. No confidence intervals are computed.

**Human review.** Optional `--reviews reviews.jsonl` with lines
`{"id": "...", "reviewer_department": "..."}`. It gives reviewer accuracy on deferred
documents and system-plus-review accuracy against system-only accuracy. Without
reviewer data this section says it cannot be measured.

**Latency.** From the pipeline's own stage timers (`extraction_ms`, `ocr_ms`, `summary_ms`,
`classification_ms`, `routing_ms`, `total_ms`) plus Gemini OCR failures, OCR pages, and
pages skipped by the limit. Mean and median are reported; p95 only when n ≥ 20. Latency is reported separately
for **completed**, **incomplete** (partial/empty) and **failed** documents. `ocr_ms` is
recorded only for documents where OCR actually ran, so documents without OCR don't
dilute OCR timings. These are
measured on the machine running `predict`, including network time, so they are **not**
production throughput.

## 6. Reproduction (run from `backend/`)

```bash
# 1. validate the dataset (schema, labels, leakage)
python -m evaluation validate --dataset evaluation/data/synthetic

# 2. run the real system (uses GEMINI_API from the environment or backend/.env)
#    ~54 documents × 1–3 Gemini requests; --sleep keeps under free-tier RPM limits.
#    The production app shares this quota: consider a separate key, or run --splits dev first.
python -m evaluation predict --dataset evaluation/data/synthetic --run synthetic-2026-12 --sleep 6

# 3. metrics + machine-readable results + Markdown report
python -m evaluation evaluate --dataset evaluation/data/synthetic --run synthetic-2026-12
python -m evaluation report --run synthetic-2026-12

# optional local OCR baseline (laptop only; needs Tesseract with eng + mal data)
python -m evaluation predict  --dataset evaluation/data/synthetic --run synthetic-2026-12 --engine tesseract-local
python -m evaluation evaluate --dataset evaluation/data/synthetic --run synthetic-2026-12 --predictions predictions-tesseract-local.jsonl
```

Outputs go to `evaluation/runs/<run>/`: `predictions.jsonl` (one header line with engine,
model, code revision and time), then `results/results.json`,
`ocr_per_document.csv`, `classification_per_document.csv` and `report.md`. Runs are
git-ignored and never overwritten without `--overwrite`. Annotations are only read.
**Label results clearly:** "Gemini (deployed engine)" versus "Tesseract eng+mal (local
evaluation only, not deployed)". Tesseract is never a Render dependency.

Tests: `PYTHONDONTWRITEBYTECODE=1 python -m pytest tests/test_ocr.py tests/test_evaluation.py`

## 7. Known limitations
* The keyword rules are English-only and cover 4 of 7 departments (hr, finance, legal,
  engineering). Malayalam and operations/compliance/general documents depend on the
  Gemini fallback, and without Gemini they get `default` or `keyword_fallback` (both forced
  to review). Keywords match whole words (plural -s/-es allowed), not substrings.
* The Gemini prompt describes each department's responsibilities
  (`extractor.DEPARTMENT_RESPONSIBILITIES`). These descriptions were added after the
  2026-12-17 synthetic **dev** run showed `general` was never chosen; confirm them against
  the real organisation's department charter.
* No secondary-department prediction; no calibrated probability.
* The garbled-layer detector was developed on PyMuPDF-generated Malayalam PDFs. It still
  needs checking on real legacy-font (e.g. ISM/ASCII-font) Malayalam PDFs, whose text may be
  Latin gibberish that this detector cannot see.
* Gemini output is non-deterministic across model versions even at temperature 0. Record
  the run date and model with every result.
* The synthetic set is small, authored with knowledge of the rules, and rendered from one
  font. It is a pipeline test bed, not evidence of real-world accuracy.
