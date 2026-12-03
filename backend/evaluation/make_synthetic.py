"""
Regenerate the SYNTHETIC example dataset (evaluation/data/synthetic).

    python -m evaluation.make_synthetic [--font-dir C:/Windows/Fonts] [--font Nirmala.ttc]

Every text in data/synthetic/sources/ was written for this project: the organisations,
people and reference numbers are fictional. Each source is rendered as
  * a born-digital PDF,
  * a scanned PDF (image-only page; clean or degraded),
  * an image (clean PNG or degraded "phone photo" JPG).
The source text is the reference transcription for all three, so references are
correct by construction (annotation_status = synthetic_by_construction).

These documents exercise the pipeline; results on them are NOT real-world performance.
A Malayalam-capable font is required (Windows: Nirmala.ttc; Linux: Noto Sans Malayalam).
"""
from __future__ import annotations

import argparse
import html
import io
import json
import pathlib
import random

import fitz
import numpy as np
from PIL import Image, ImageFilter, ImageEnhance

ROOT = pathlib.Path(__file__).resolve().parent / "data" / "synthetic"
LANG = {"en": "english", "ml": "malayalam", "cm": "code_mixed"}
DEPT = {"fin": "finance", "hr": "hr", "leg": "legal", "eng": "engineering",
        "ops": "operations", "cmp": "compliance", "gen": "general"}

# group -> (split, expected_routing). Routing guideline (README): "review" when the
# document carries personal data about a named employee or creates legal/contractual
# obligations; otherwise "auto". Splits keep every department in both dev and test.
GROUPS = {
    "en-hr-01": ("dev", "review"), "en-eng-01": ("dev", "auto"), "en-cmp-01": ("dev", "auto"),
    "en-gen-01": ("dev", "auto"), "ml-fin-01": ("dev", "auto"), "ml-ops-01": ("dev", "auto"),
    "ml-leg-01": ("dev", "review"), "cm-hr-01": ("dev", "review"), "cm-cmp-01": ("dev", "auto"),
    "en-fin-01": ("test", "auto"), "en-leg-01": ("test", "review"), "en-ops-01": ("test", "auto"),
    "ml-hr-01": ("test", "review"), "ml-cmp-01": ("test", "auto"), "ml-eng-01": ("test", "auto"),
    "ml-gen-01": ("test", "auto"), "cm-fin-01": ("test", "auto"), "cm-ops-01": ("test", "auto"),
}
PAGE = fitz.Rect(0, 0, 595, 420)   # A5 landscape keeps images small
RENDER_DPI = 150


def _born_digital(text: str, font_dir: pathlib.Path, font: str) -> fitz.Document:
    doc = fitz.open()
    page = doc.new_page(width=PAGE.width, height=PAGE.height)
    body = "".join(f"<p>{html.escape(line)}</p>" for line in text.splitlines() if line.strip())
    css = (f"@font-face {{font-family: doc; src: url({font});}} "
           "body {font-family: doc; font-size: 12pt;} p {margin: 0 0 6pt 0;}")
    page.insert_htmlbox(PAGE + (40, 36, -40, -36), body, css=css, archive=fitz.Archive(str(font_dir)))
    return doc


def _page_image(doc: fitz.Document) -> Image.Image:
    pix = doc[0].get_pixmap(dpi=RENDER_DPI, colorspace=fitz.csGRAY, alpha=False)
    return Image.open(io.BytesIO(pix.tobytes("png"))).convert("L")


def _degrade(img: Image.Image, seed: int) -> Image.Image:
    rng = random.Random(seed)
    nrng = np.random.RandomState(seed)
    img = img.rotate(rng.uniform(-1.5, 1.5), resample=Image.BICUBIC, expand=True, fillcolor=255)
    img = img.filter(ImageFilter.GaussianBlur(0.9))
    img = ImageEnhance.Contrast(img).enhance(0.7)
    arr = np.asarray(img, dtype=np.float32) + nrng.normal(0, 14, size=img.size[::-1])
    arr = np.clip(arr * 0.92 + 10, 0, 255).astype(np.uint8)       # grey paper, faded ink
    return Image.fromarray(arr, "L")


def _png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.save(buf, "PNG", optimize=True)
    return buf.getvalue()


def _jpg(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("RGB").save(buf, "JPEG", quality=40)
    return buf.getvalue()


def _scanned_pdf(image: bytes) -> bytes:
    doc = fitz.open()
    page = doc.new_page(width=PAGE.width, height=PAGE.height)
    page.insert_image(PAGE, stream=image)
    return _save(doc)


def _save(doc: fitz.Document) -> bytes:
    if any(doc.get_page_fonts(i) for i in range(doc.page_count)):
        doc.subset_fonts()                       # embed only the glyphs used (needs fontTools)
    doc.set_metadata({"producer": "evaluation.make_synthetic", "creator": "synthetic",
                      "creationDate": "", "modDate": ""})
    return doc.tobytes(garbage=3, deflate=True, no_new_id=True)


def build(font_dir: pathlib.Path, font: str) -> list:
    if not (font_dir / font).is_file():
        raise SystemExit(f"Malayalam-capable font not found: {font_dir / font} "
                         "(use --font-dir/--font, e.g. Noto Sans Malayalam)")
    files = ROOT / "files"
    files.mkdir(parents=True, exist_ok=True)
    records = []
    for i, group in enumerate(sorted(GROUPS)):
        split, routing = GROUPS[group]
        lang_code, dept_code, _ = group.split("-")
        text = (ROOT / "sources" / f"{group}.txt").read_text(encoding="utf-8")
        digital = _born_digital(text, font_dir, font)
        clean_img = _page_image(digital)
        scan_quality = "clean" if i % 2 == 0 else "degraded"
        img_quality = "degraded" if i % 2 == 0 else "clean"
        scan_img = clean_img if scan_quality == "clean" else _degrade(clean_img, seed=1000 + i)
        variants = [
            ("dig", "pdf", "born_digital", "not_applicable", _save(digital)),
            # Scanners usually store pages as JPEG; clean scans as lossless PNG.
            ("scan", "pdf", "scanned", scan_quality,
             _scanned_pdf(_png(scan_img) if scan_quality == "clean" else _jpg(scan_img))),
            ("img", "png" if img_quality == "clean" else "jpg",
             "scanned" if img_quality == "clean" else "photo", img_quality,
             _png(clean_img) if img_quality == "clean" else _jpg(_degrade(clean_img, seed=2000 + i))),
        ]
        for tag, fmt, origin, quality, data in variants:
            rid = f"syn-{group}-{tag}"
            (files / f"{rid}.{fmt}").write_bytes(data)
            records.append({
                "id": rid, "split": split, "language": LANG[lang_code], "format": fmt,
                "origin": origin, "scan_quality": quality, "file": f"files/{rid}.{fmt}",
                "reference_text_file": f"sources/{group}.txt",
                "primary_department": DEPT[dept_code], "secondary_departments": [],
                "expected_routing": routing,
                "provenance": "synthetic: text authored for this project; fictional entities",
                "annotation_status": "synthetic_by_construction", "group_id": group,
                "rule_exposure": True, "synthetic": True,
            })
    with (ROOT / "manifest.jsonl").open("w", encoding="utf-8", newline="\n") as f:
        for r in records:
            f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return records


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--font-dir", default="C:/Windows/Fonts")
    ap.add_argument("--font", default="Nirmala.ttc")
    a = ap.parse_args(argv)
    recs = build(pathlib.Path(a.font_dir), a.font)
    print(f"wrote {len(recs)} records to {ROOT / 'manifest.jsonl'}")


if __name__ == "__main__":
    main()
