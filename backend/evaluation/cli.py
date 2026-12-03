"""
Command-line workflow (run from backend/):

  python -m evaluation validate  --dataset evaluation/data/synthetic
  python -m evaluation predict   --dataset ... --run NAME [--engine system|tesseract-local]
  python -m evaluation evaluate  --dataset ... --run NAME [--splits dev,test] [--reviews FILE]
  python -m evaluation report    --run NAME

Runs live in evaluation/runs/NAME/: predictions.jsonl, results/results.json,
results/*.csv and results/report.md. Existing runs are never overwritten unless
--overwrite is given; dataset annotations are only ever read.
"""
from __future__ import annotations

import argparse
import json
import os
import pathlib
import re
import sys

EVAL_DIR = pathlib.Path(__file__).resolve().parent
RUNS_DIR = EVAL_DIR / "runs"
_RUN_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$")


def _run_dir(name: str) -> pathlib.Path:
    if not _RUN_RE.match(name):
        raise SystemExit("run name: letters, digits, '_', '-', '.' only")
    return RUNS_DIR / name


def _hermetic_env():
    """The evaluation never needs MongoDB. Inert placeholders (set only if unset) keep app
    imports from failing config validation; nothing connects to them. Gemini keys are read
    the same way the app reads them (environment, or backend/.env via app.services.llm).

    SECRET_KEY and CREDENTIAL_ENCRYPTION_KEY must pass the app's startup validation (a
    Fernet key is necessarily key-shaped), so they are generated per process instead of
    being stored as literals: nothing secret-looking lives in source, and the values are
    discarded when the process exits. The evaluation never signs tokens or encrypts data."""
    import secrets

    from cryptography.fernet import Fernet

    placeholders = {"MONGO_URI": "mongodb://evaluation.invalid:1/unused", "DB_NAME": "evaluation_unused"}
    for k, v in placeholders.items():
        os.environ.setdefault(k, v)
    if not os.environ.get("SECRET_KEY"):
        os.environ["SECRET_KEY"] = secrets.token_urlsafe(48)
    if not os.environ.get("CREDENTIAL_ENCRYPTION_KEY"):
        os.environ["CREDENTIAL_ENCRYPTION_KEY"] = Fernet.generate_key().decode()


def cmd_validate(args) -> int:
    from evaluation.dataset import DatasetError, load_dataset, summarize
    try:
        ds = load_dataset(args.dataset)
    except DatasetError as e:
        print(e, file=sys.stderr)
        return 1
    print(json.dumps(summarize(ds), indent=2, ensure_ascii=False))
    print("Dataset is valid.")
    return 0


def cmd_predict(args) -> int:
    from evaluation.dataset import load_dataset
    from evaluation.predict import run_predictions
    if args.engine == "system":
        from app.services import llm  # loads backend/.env exactly as the application does
        if not any(k for k in llm.api_key_manager.keys):
            print("GEMINI_API is not set: the system engine needs Gemini for OCR and "
                  "classification.", file=sys.stderr)
            return 2
    ds = load_dataset(args.dataset)
    run = _run_dir(args.run)
    summary = run_predictions(ds, run / ("predictions.jsonl" if args.engine == "system"
                                         else f"predictions-{args.engine}.jsonl"),
                              engine=args.engine, splits=tuple(args.splits.split(",")),
                              ids=set(args.ids.split(",")) if args.ids else None,
                              sleep_s=args.sleep, overwrite=args.overwrite)
    print(json.dumps(summary, indent=2))
    return 0


def cmd_evaluate(args) -> int:
    from evaluation.dataset import load_dataset
    from evaluation.evaluate import evaluate_all, load_reviews, write_results
    from evaluation.predict import load_predictions
    from evaluation.report import render
    ds = load_dataset(args.dataset)
    run = _run_dir(args.run)
    pred_file = run / (args.predictions or "predictions.jsonl")
    if not pred_file.is_file():
        print(f"No predictions at {pred_file}; run `predict` first.", file=sys.stderr)
        return 1
    out_dir = run / ("results" if not args.predictions else f"results-{pred_file.stem}")
    if out_dir.exists() and not args.overwrite:
        print(f"{out_dir} exists; pass --overwrite to regenerate.", file=sys.stderr)
        return 1
    header, preds = load_predictions(pred_file)
    results = evaluate_all(ds, header, preds, splits=tuple(args.splits.split(",")),
                           reviews=load_reviews(args.reviews) if args.reviews else None)
    paths = write_results(results, out_dir)
    (out_dir / "report.md").write_text(render(results), encoding="utf-8")
    paths["report"] = str(out_dir / "report.md")
    print(json.dumps(paths, indent=2))
    return 0


def cmd_report(args) -> int:
    from evaluation.report import render
    res = _run_dir(args.run) / (args.results or "results") / "results.json"
    if not res.is_file():
        print(f"No results at {res}; run `evaluate` first.", file=sys.stderr)
        return 1
    print(render(json.loads(res.read_text(encoding="utf-8"))))
    return 0


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="python -m evaluation", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = p.add_subparsers(dest="cmd", required=True)
    v = sub.add_parser("validate", help="validate a labelled dataset")
    v.add_argument("--dataset", required=True)
    v.set_defaults(fn=cmd_validate)

    pr = sub.add_parser("predict", help="run the system (or local Tesseract) on the dataset")
    pr.add_argument("--dataset", required=True)
    pr.add_argument("--run", required=True)
    pr.add_argument("--engine", choices=("system", "tesseract-local"), default="system")
    pr.add_argument("--splits", default="dev,test")
    pr.add_argument("--ids", help="comma-separated record ids (subset)")
    pr.add_argument("--sleep", type=float, default=6.0, help="seconds between documents (quota)")
    pr.add_argument("--overwrite", action="store_true")
    pr.set_defaults(fn=cmd_predict)

    ev = sub.add_parser("evaluate", help="compute all metrics and write results + report")
    ev.add_argument("--dataset", required=True)
    ev.add_argument("--run", required=True)
    ev.add_argument("--predictions", help="file name inside the run (default predictions.jsonl)")
    ev.add_argument("--splits", default="dev,test")
    ev.add_argument("--reviews", help="JSONL of {id, reviewer_department} human decisions")
    ev.add_argument("--overwrite", action="store_true")
    ev.set_defaults(fn=cmd_evaluate)

    rp = sub.add_parser("report", help="print the Markdown report of an evaluated run")
    rp.add_argument("--run", required=True)
    rp.add_argument("--results", help="results directory name inside the run")
    rp.set_defaults(fn=cmd_report)
    return p


def main(argv=None) -> int:
    _hermetic_env()
    args = build_parser().parse_args(argv)
    return args.fn(args)
