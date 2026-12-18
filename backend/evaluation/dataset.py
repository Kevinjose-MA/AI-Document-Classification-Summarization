"""
Labelled evaluation dataset: schema, loading (JSONL or CSV) and validation.

A dataset is a directory containing manifest.jsonl (or manifest.csv). Every file the
manifest references must live inside that directory; production storage
(backend/uploads) is refused outright.
"""
from __future__ import annotations

import csv
import hashlib
import json
import pathlib
import re
import unicodedata
from dataclasses import dataclass, field
from typing import Optional

from app.core.constants import DEPARTMENTS

SPLITS = ("train", "dev", "test")
LANGUAGES = ("english", "malayalam", "code_mixed")
FORMATS = ("pdf", "png", "jpg", "txt", "docx", "eml")
ORIGINS = ("born_digital", "scanned", "photo", "screenshot")
SCAN_QUALITIES = ("clean", "degraded", "not_applicable")
ROUTING_DECISIONS = ("auto", "review")
ANNOTATION_STATUSES = ("draft", "verified", "synthetic_by_construction")

REQUIRED_FIELDS = ("id", "split", "language", "format", "origin", "scan_quality", "file",
                   "primary_department", "expected_routing", "provenance",
                   "annotation_status", "group_id")
OPTIONAL_FIELDS = ("reference_text_file", "secondary_departments", "rule_exposure",
                   "synthetic", "notes")
_ID_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,79}$")
NEAR_DUPLICATE_JACCARD = 0.8


@dataclass
class Record:
    id: str
    split: str
    language: str
    format: str
    origin: str
    scan_quality: str
    file: str
    primary_department: str
    expected_routing: str
    provenance: str
    annotation_status: str
    group_id: str
    reference_text_file: Optional[str] = None
    secondary_departments: list = field(default_factory=list)
    rule_exposure: bool = False
    synthetic: bool = False
    notes: str = ""

    @property
    def scanned(self) -> bool:
        return self.origin in ("scanned", "photo")


@dataclass
class Dataset:
    root: pathlib.Path
    records: list

    def file_path(self, rec: Record) -> pathlib.Path:
        return self.root / rec.file

    def reference_text(self, rec: Record) -> Optional[str]:
        if not rec.reference_text_file:
            return None
        return (self.root / rec.reference_text_file).read_text(encoding="utf-8")

    def by_split(self, *splits) -> list:
        return [r for r in self.records if r.split in splits]


class DatasetError(ValueError):
    def __init__(self, problems):
        self.problems = list(problems)
        super().__init__("Invalid dataset:\n  - " + "\n  - ".join(self.problems))


# ── Loading ──────────────────────────────────────────────────────────────────
def _bool(v) -> bool:
    if isinstance(v, bool):
        return v
    return str(v).strip().lower() in ("1", "true", "yes", "y")


def _list(v) -> list:
    if v is None or v == "":
        return []
    if isinstance(v, list):
        return [str(x).strip().lower() for x in v if str(x).strip()]
    return [x.strip().lower() for x in re.split(r"[;|]", str(v)) if x.strip()]


def read_rows(manifest: pathlib.Path) -> list:
    """Raw rows from JSONL or CSV. Malformed lines raise DatasetError with line numbers."""
    problems, rows = [], []
    if manifest.suffix.lower() == ".jsonl":
        for n, line in enumerate(manifest.read_text(encoding="utf-8").split("\n"), 1):  # JSONL: only \n ends a record; text may hold U+0085 etc.
            if not line.strip() or line.lstrip().startswith("//"):
                continue
            try:
                row = json.loads(line)
            except json.JSONDecodeError as e:
                problems.append(f"line {n}: invalid JSON ({e.msg})")
                continue
            if not isinstance(row, dict):
                problems.append(f"line {n}: expected a JSON object")
                continue
            rows.append((n, row))
    elif manifest.suffix.lower() == ".csv":
        with manifest.open(encoding="utf-8", newline="") as f:
            reader = csv.DictReader(f)
            if not reader.fieldnames:
                raise DatasetError(["CSV manifest has no header row"])
            for n, row in enumerate(reader, 2):
                if None in row:
                    problems.append(f"line {n}: more columns than the header")
                    continue
                rows.append((n, {k: v for k, v in row.items() if v not in (None, "")}))
    else:
        raise DatasetError([f"unsupported manifest type: {manifest.name} (use .jsonl or .csv)"])
    if problems:
        raise DatasetError(problems)
    return rows


def find_manifest(root: pathlib.Path) -> pathlib.Path:
    for name in ("manifest.jsonl", "manifest.csv"):
        if (root / name).is_file():
            return root / name
    raise DatasetError([f"no manifest.jsonl or manifest.csv in {root}"])


def _inside(root: pathlib.Path, rel: str) -> Optional[pathlib.Path]:
    p = (root / rel).resolve()
    try:
        p.relative_to(root.resolve())
    except ValueError:
        return None
    return p


def load_dataset(root, *, check_files: bool = True, check_leakage: bool = True) -> Dataset:
    root = pathlib.Path(root)
    if "uploads" in {part.lower() for part in root.resolve().parts}:
        raise DatasetError(["datasets must not be read from production upload storage"])
    rows = read_rows(find_manifest(root))
    problems, records, seen = [], [], {}

    for line, row in rows:
        where = f"line {line} ({row.get('id', '?')})"
        unknown = set(row) - set(REQUIRED_FIELDS) - set(OPTIONAL_FIELDS)
        if unknown:
            problems.append(f"{where}: unknown field(s) {sorted(unknown)}")
        missing = [f for f in REQUIRED_FIELDS if not str(row.get(f, "")).strip()]
        if missing:
            problems.append(f"{where}: missing required field(s) {missing}")
            continue
        vals = {f: str(row[f]).strip() for f in REQUIRED_FIELDS}
        for f in ("split", "language", "format", "origin", "scan_quality",
                  "primary_department", "expected_routing", "annotation_status"):
            vals[f] = vals[f].lower()
        allowed = {"split": SPLITS, "language": LANGUAGES, "format": FORMATS, "origin": ORIGINS,
                   "scan_quality": SCAN_QUALITIES, "primary_department": DEPARTMENTS,
                   "expected_routing": ROUTING_DECISIONS, "annotation_status": ANNOTATION_STATUSES}
        for f, options in allowed.items():
            if vals[f] not in options:
                problems.append(f"{where}: invalid {f} {vals[f]!r} (allowed: {', '.join(options)})")
        if not _ID_RE.match(vals["id"]):
            problems.append(f"{where}: id must be 1-80 chars of letters, digits, '_', '-', '.'")
        if vals["id"] in seen:
            problems.append(f"{where}: duplicate id (first on line {seen[vals['id']]})")
        seen.setdefault(vals["id"], line)
        if vals["origin"] == "born_digital" and vals["scan_quality"] != "not_applicable":
            problems.append(f"{where}: born_digital documents must use scan_quality not_applicable")
        if vals["origin"] != "born_digital" and vals["scan_quality"] == "not_applicable":
            problems.append(f"{where}: {vals['origin']} documents need scan_quality clean or degraded")
        ext = pathlib.PurePosixPath(vals["file"]).suffix.lower().lstrip(".")
        if ext.replace("jpeg", "jpg") != vals["format"]:
            problems.append(f"{where}: file extension .{ext} does not match format {vals['format']}")

        secondary = _list(row.get("secondary_departments"))
        bad = [d for d in secondary if d not in DEPARTMENTS]
        if bad:
            problems.append(f"{where}: invalid secondary department(s) {bad}")
        if vals["primary_department"] in secondary:
            problems.append(f"{where}: secondary_departments repeats the primary department")

        ref = (row.get("reference_text_file") or "").strip() or None
        for label, rel in (("file", vals["file"]), ("reference_text_file", ref)):
            if rel is None:
                continue
            p = _inside(root, rel)
            if p is None:
                problems.append(f"{where}: {label} must be inside the dataset directory")
            elif check_files and not p.is_file():
                problems.append(f"{where}: {label} not found: {rel}")
        if vals["annotation_status"] == "draft" and vals["split"] == "test":
            problems.append(f"{where}: test records must be verified (annotation_status is draft)")

        records.append(Record(**vals, reference_text_file=ref, secondary_departments=secondary,
                              rule_exposure=_bool(row.get("rule_exposure", False)),
                              synthetic=_bool(row.get("synthetic", False)),
                              notes=str(row.get("notes", ""))))

    if not records and not problems:
        problems.append("dataset contains no records")
    if problems:
        raise DatasetError(problems)
    ds = Dataset(root=root, records=records)
    if check_leakage:
        leaks = leakage_problems(ds, check_files=check_files)
        if leaks:
            raise DatasetError(leaks)
    return ds


# ── Leakage checks ───────────────────────────────────────────────────────────
def _norm_for_dup(text: str) -> str:
    text = unicodedata.normalize("NFC", text).casefold()
    return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", text)).strip()


def _shingles(text: str, n: int = 5) -> set:
    t = _norm_for_dup(text)
    return {t[i:i + n] for i in range(max(1, len(t) - n + 1))} if t else set()


def jaccard(a: set, b: set) -> float:
    if not a and not b:
        return 1.0
    return len(a & b) / len(a | b)


def leakage_problems(ds: Dataset, *, check_files: bool = True) -> list:
    """Same group, identical file bytes, or near-identical reference text across splits."""
    problems = []
    group_split = {}
    for r in ds.records:
        group_split.setdefault(r.group_id, set()).add(r.split)
    for g, splits in sorted(group_split.items()):
        if len(splits) > 1:
            problems.append(f"leakage: group {g!r} appears in several splits {sorted(splits)}")

    if check_files:
        by_hash = {}
        for r in ds.records:
            p = ds.file_path(r)
            if p.is_file():
                by_hash.setdefault(hashlib.sha256(p.read_bytes()).hexdigest(), []).append(r)
        for recs in by_hash.values():
            if len({r.split for r in recs}) > 1:
                problems.append("leakage: identical file in several splits: "
                                + ", ".join(f"{r.id}({r.split})" for r in recs))

    refs = []
    for r in ds.records:
        if r.reference_text_file and check_files and (ds.root / r.reference_text_file).is_file():
            try:
                refs.append((r, _shingles(ds.reference_text(r))))
            except OSError:
                pass
    for i in range(len(refs)):
        for j in range(i + 1, len(refs)):
            (a, sa), (b, sb) = refs[i], refs[j]
            if a.split != b.split and a.group_id != b.group_id and jaccard(sa, sb) >= NEAR_DUPLICATE_JACCARD:
                problems.append(f"leakage: near-duplicate text across splits: {a.id}({a.split}) "
                                f"~ {b.id}({b.split})")
    return problems


def summarize(ds: Dataset) -> dict:
    from collections import Counter
    c = lambda attr: dict(sorted(Counter(getattr(r, attr) for r in ds.records).items()))
    return {
        "records": len(ds.records),
        "by_split": c("split"), "by_language": c("language"), "by_format": c("format"),
        "by_origin": c("origin"), "by_scan_quality": c("scan_quality"),
        "by_primary_department": c("primary_department"),
        "by_annotation_status": c("annotation_status"),
        "with_reference_text": sum(1 for r in ds.records if r.reference_text_file),
        "with_secondary_labels": sum(1 for r in ds.records if r.secondary_departments),
        "synthetic": sum(1 for r in ds.records if r.synthetic),
        "rule_exposure": sum(1 for r in ds.records if r.rule_exposure),
    }
