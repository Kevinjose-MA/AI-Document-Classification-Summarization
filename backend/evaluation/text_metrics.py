"""
CER / WER with a documented, Malayalam-safe normalisation (P3.4).

Normalisation (applied identically to reference and prediction):
  strict   1. Unicode NFC (canonical composition; never NFKC, which can alter text).
           2. Legacy Malayalam chillu sequences  consonant + VIRAMA + ZWJ  are mapped
              to the atomic chillu letters (U+0D7A-U+0D7F). Both encode the same letter;
              OCR engines and keyboards emit either form.
           3. "[illegible]" markers are removed (unread text then counts as deletions).
           4. All whitespace runs, including line breaks, become one space; trimmed.
              Layout/line breaks are not scored.
  relaxed  strict + case folding + removal of Unicode punctuation (category P*).

Kept on purpose: vowel signs, virama, anusvara, visarga, ZWNJ and digits (Malayalam and
ASCII digits are NOT unified), so meaningful Malayalam distinctions still count as errors.

CER = character (Unicode code point) edit distance / reference length.
WER = word edit distance / reference word count (words split on whitespace).
A Malayalam "word" is usually a long agglutinated form, so WER is much harsher than
CER for Malayalam; compare languages on CER.
"""
from __future__ import annotations

import re
import unicodedata

ILLEGIBLE = "[illegible]"
_VIRAMA, _ZWJ = "്", "‍"
_CHILLU = {"ണ": "ൺ", "ന": "ൻ", "ര": "ർ",
           "ല": "ൽ", "ള": "ൾ", "ക": "ൿ"}
_CHILLU_RE = re.compile("([" + "".join(_CHILLU) + "])" + _VIRAMA + _ZWJ)
_WS_RE = re.compile(r"\s+")


def normalize(text: str, mode: str = "strict") -> str:
    if mode not in ("strict", "relaxed"):
        raise ValueError("mode must be 'strict' or 'relaxed'")
    text = unicodedata.normalize("NFC", text or "")
    text = _CHILLU_RE.sub(lambda m: _CHILLU[m.group(1)], text)
    text = text.replace(ILLEGIBLE, " ")
    if mode == "relaxed":
        text = text.casefold()
        text = "".join(" " if unicodedata.category(c).startswith("P") else c for c in text)
    return _WS_RE.sub(" ", text).strip()


def edit_distance(ref, hyp) -> int:
    """Levenshtein distance over two sequences (O(len(ref)*len(hyp)) time, O(len) memory)."""
    if len(ref) < len(hyp):
        ref, hyp = hyp, ref
    if not hyp:
        return len(ref)
    prev = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        cur = [i]
        for j, h in enumerate(hyp, 1):
            cur.append(min(prev[j] + 1, cur[j - 1] + 1, prev[j - 1] + (r != h)))
        prev = cur
    return prev[-1]


def score_pair(reference: str, prediction: str, mode: str = "strict") -> dict:
    """
    Per-document CER/WER. Empty cases are explicit:
      reference empty, prediction empty     -> cer = wer = 0.0, flag 'both_empty'
      reference empty, prediction non-empty -> cer = wer = None (undefined), flag 'empty_reference'
      prediction empty (or missing)         -> cer = wer = 1.0 (all deletions), flag 'empty_prediction'
    """
    ref = normalize(reference, mode)
    hyp = normalize(prediction or "", mode)
    ref_words, hyp_words = ref.split(" ") if ref else [], hyp.split(" ") if hyp else []
    out = {"ref_chars": len(ref), "hyp_chars": len(hyp), "ref_words": len(ref_words),
           "char_edits": None, "word_edits": None, "cer": None, "wer": None, "flag": None,
           "illegible_markers": (prediction or "").count(ILLEGIBLE)}
    if not ref:
        if not hyp:
            out.update(char_edits=0, word_edits=0, cer=0.0, wer=0.0, flag="both_empty")
        else:
            out.update(flag="empty_reference")
        return out
    ce, we = edit_distance(ref, hyp), edit_distance(ref_words, hyp_words)
    out.update(char_edits=ce, word_edits=we, cer=ce / len(ref), wer=we / len(ref_words))
    if not hyp:
        out["flag"] = "empty_prediction"
    return out


def aggregate(scores: list) -> dict:
    """Micro (total edits / total reference) and macro (mean of documents) CER/WER."""
    valid = [s for s in scores if s["cer"] is not None]
    n = len(valid)
    out = {"documents": len(scores), "scored": n,
           "undefined_empty_reference": sum(1 for s in scores if s["flag"] == "empty_reference"),
           "empty_predictions": sum(1 for s in scores if s["flag"] == "empty_prediction")}
    if not n:
        return {**out, "cer_micro": None, "wer_micro": None, "cer_macro": None, "wer_macro": None}
    ref_c = sum(s["ref_chars"] for s in valid)
    ref_w = sum(s["ref_words"] for s in valid)
    return {**out,
            "cer_micro": (sum(s["char_edits"] for s in valid) / ref_c) if ref_c else 0.0,
            "wer_micro": (sum(s["word_edits"] for s in valid) / ref_w) if ref_w else 0.0,
            "cer_macro": sum(s["cer"] for s in valid) / n,
            "wer_macro": sum(s["wer"] for s in valid) / n}
