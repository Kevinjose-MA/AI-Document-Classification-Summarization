"""
Run the real system on a labelled dataset and save predictions (P3.4-P3.7).

  engine "system"           the deployed pipeline: extract_clauses_from_bytes(enrich=True)
                            -> Gemini OCR, summary, department classification, routing.
                            Needs GEMINI_API in the environment; uses the free quota.
  engine "tesseract-local"  OCR-only comparison on THIS machine (pytesseract + a local
                            Tesseract with eng+mal data). Never a deployment dependency.

No database, file storage or network other than the Gemini API is used. The document
is passed to the pipeline under a neutral filename ("document.<ext>") so filenames that
encode labels cannot leak into keyword classification.
"""
from __future__ import annotations

import datetime as _dt
import json
import pathlib
import subprocess
import time
import traceback

from evaluation.dataset import Dataset

SCHEMA_VERSION = 1


def _git_revision() -> str | None:
    try:
        rev = subprocess.run(["git", "rev-parse", "--short", "HEAD"], capture_output=True,
                             text=True, timeout=10).stdout.strip()
        dirty = subprocess.run(["git", "status", "--porcelain", "--", "app"], capture_output=True,
                               text=True, timeout=30).stdout.strip()
        return f"{rev}{'+uncommitted' if dirty else ''}" if rev else None
    except Exception:
        return None


def _neutral_name(rec) -> str:
    return f"document.{'jpg' if rec.format == 'jpg' else rec.format}"


def predict_system(ds: Dataset, rec, extract=None) -> dict:
    """One record through the production pipeline. `extract` is injectable for tests."""
    if extract is None:
        from app.services.extractor import extract_clauses_from_bytes as extract
    data = ds.file_path(rec).read_bytes()
    t0 = time.perf_counter()
    try:
        result = extract(data, _neutral_name(rec), enrich=True)
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__,
                "wall_ms": round((time.perf_counter() - t0) * 1000, 1)}
    wall = round((time.perf_counter() - t0) * 1000, 1)
    md = result.get("metadata") or {}
    cls = md.get("classification") or {}
    classified = cls.get("method") not in (None, "not_classified")
    text = md.get("ocr_text") if rec.format in ("png", "jpg") else md.get("extracted_text")
    return {
        "status": "ok",
        "predicted_text": text or "",
        "predicted_department": md.get("department") if classified else None,
        "predicted_secondary_departments": None,        # not produced by the system
        "classification_method": cls.get("method"),
        "keyword_scores": cls.get("keyword_scores"),
        "confidence": _float(md.get("confidence")),
        "routing_status": md.get("routing_status"),
        "routing_reason": md.get("routing_reason"),
        "sensitivity": md.get("sensitivity"),
        "detected_language": md.get("language"),
        "extraction": md.get("extraction"),
        "processing": md.get("processing"),
        "wall_ms": wall,
    }


def _float(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def predict_tesseract(ds: Dataset, rec, lang: str = "eng+mal", dpi: int = 170) -> dict:
    """Local OCR baseline: text layer for digital pages, Tesseract for scanned pages/images."""
    import pytesseract
    from PIL import Image
    t0 = time.perf_counter()
    data = ds.file_path(rec).read_bytes()
    try:
        if rec.format in ("png", "jpg"):
            from io import BytesIO
            text = pytesseract.image_to_string(Image.open(BytesIO(data)), lang=lang)
        elif rec.format == "pdf":
            from app.services import ocr

            def tess(png, mime="image/png", include_summary=False):
                from io import BytesIO
                t = pytesseract.image_to_string(Image.open(BytesIO(png)), lang=lang).strip()
                return {"status": "ok" if t else "empty", "text": t, "illegible_segments": 0,
                        "language": None, "error": None}
            text = ocr.extract_pdf_text(data, transcribe=tess, max_ocr_pages=10_000, dpi=dpi)["text"]
        else:
            return {"status": "skipped", "error": "format has no OCR step"}
    except Exception as exc:
        return {"status": "error", "error": type(exc).__name__}
    return {"status": "ok", "predicted_text": text, "wall_ms": round((time.perf_counter() - t0) * 1000, 1)}


def check_tesseract(lang: str = "eng+mal") -> list:
    """Problems preventing the local Tesseract baseline (empty list = ready)."""
    try:
        import pytesseract
        available = set(pytesseract.get_languages(config=""))
    except Exception:
        return ["Tesseract executable not found on this machine (install it locally for the "
                "baseline only; it is not a deployment dependency)"]
    missing = [l for l in lang.split("+") if l not in available]
    return [f"Tesseract language data missing: {', '.join(missing)}"] if missing else []


def run_predictions(ds: Dataset, out_path: pathlib.Path, *, engine: str = "system",
                    splits=("dev", "test"), ids=None, sleep_s: float = 6.0, overwrite: bool = False,
                    extract=None, log=print) -> dict:
    out_path = pathlib.Path(out_path)
    if out_path.exists() and not overwrite:
        raise FileExistsError(f"{out_path} exists; choose a new run name or pass --overwrite")
    if engine == "tesseract-local":
        problems = check_tesseract()
        if problems:
            raise RuntimeError("; ".join(problems))
    elif engine != "system":
        raise ValueError(f"unknown engine {engine!r}")

    records = [r for r in ds.records if r.split in splits and (not ids or r.id in ids)]
    out_path.parent.mkdir(parents=True, exist_ok=True)
    header = {"_run": {"schema_version": SCHEMA_VERSION, "engine": engine,
                       "started_at": _dt.datetime.now(_dt.timezone.utc).isoformat(timespec="seconds"),
                       "code_revision": _git_revision(), "dataset": str(ds.root.as_posix()),
                       "splits": list(splits), "records": len(records),
                       "ocr_model": _system_model() if engine == "system" else "tesseract"}}
    done = {"ok": 0, "error": 0, "skipped": 0}
    with out_path.open("w", encoding="utf-8") as f:
        f.write(json.dumps(header, ensure_ascii=False) + "\n")
        for i, rec in enumerate(records):
            if i and sleep_s > 0 and engine == "system":
                time.sleep(sleep_s)        # stay inside free-tier request-per-minute limits
            try:
                pred = (predict_system(ds, rec, extract=extract) if engine == "system"
                        else predict_tesseract(ds, rec))
            except Exception:
                pred = {"status": "error", "error": traceback.format_exc(limit=1).splitlines()[-1][:200]}
            done[pred["status"]] = done.get(pred["status"], 0) + 1
            f.write(json.dumps({"id": rec.id, "engine": engine, **pred}, ensure_ascii=False) + "\n")
            f.flush()
            log(f"[{i + 1}/{len(records)}] {rec.id}: {pred['status']}")
    return {"path": str(out_path), **done}


def _system_model() -> str:
    from app.services.llm import GEMINI_MODEL  # lazy: the tesseract engine needs no app imports
    return GEMINI_MODEL


def load_predictions(path) -> tuple[dict, dict]:
    """Returns (run_header, {record_id: prediction})."""
    header, preds = {}, {}
    for n, line in enumerate(pathlib.Path(path).read_text(encoding="utf-8").split("\n"), 1):  # JSONL: only \n ends a record; OCR text may hold U+0085
        if not line.strip():
            continue
        row = json.loads(line)
        if "_run" in row:
            header = row["_run"]
            continue
        if row.get("id") in preds:
            raise ValueError(f"duplicate prediction for {row['id']} (line {n})")
        preds[row["id"]] = row
    return header, preds
