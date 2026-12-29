"""Full-text spell checking and tokenization for Latin and Urdu scripts."""

from __future__ import annotations

import re
import time
from typing import Dict, List, Optional

from .language import LanguageManager, LanguageModel

# Matches Latin words (with internal apostrophes/hyphens), Urdu/Arabic letters
# (including Urdu-specific letters and combining vowel marks, but EXCLUDING Urdu
# punctuation such as `۔` U+06D4, `،` U+060C, `؟` U+061F, `؛` U+061B and digits),
# ASCII/Arabic-Indic numbers, or single non-space symbols.
TOKEN_RE = re.compile(
    r"[A-Za-z]+(?:['-][A-Za-z]+)*|[\u0621-\u065F\u0671-\u06D3]+|[0-9\u0660-\u0669]+|\s+|[^\w\s]|\w+",
    re.UNICODE,
)


def tokenize(text: str) -> List[Dict]:
    tokens = []
    for m in TOKEN_RE.finditer(text):
        tok = m.group(0)
        if tok.isspace():
            continue
        kind = "word"
        if tok.isdigit():
            kind = "number"
        elif any("\u0621" <= ch <= "\u06D3" for ch in tok):
            kind = "urdu"
        elif re.fullmatch(r"[A-Za-z]+(?:['-][A-Za-z]+)*", tok):
            kind = "latin"
        elif not tok.isalnum():
            kind = "punct"
        tokens.append({"text": tok, "start": m.start(), "end": m.end(), "kind": kind})
    return tokens


def _lookup_form(word: str, lm: LanguageModel) -> str:
    if lm.info["script"] == "latin":
        return word.lower()
    return word


def check_text(
    text: str,
    manager: LanguageManager,
    language: str = "en",
    k: int = 2,
    damerau: bool = True,
    use_bigrams: bool = False,
    limit: int = 5,
) -> Dict:
    """Check `text` and return per-token correctness and spelling suggestions.

    Only misspelled words trigger DFA ∩ Levenshtein candidate searches.
    Previous correctly spelled word is tracked for bigram context-aware ranking.
    """
    lm = manager.get(language)
    tokens = tokenize(text)
    results: List[Dict] = []
    prev_correct_word: Optional[str] = None
    total_check_ms = 0.0
    error_count = 0

    for tok in tokens:
        raw = tok["text"]
        start, end = tok["start"], tok["end"]
        if tok["kind"] in ("number", "punct"):
            results.append(
                {
                    "text": raw,
                    "start": start,
                    "end": end,
                    "kind": tok["kind"],
                    "correct": True,
                    "suggestions": [],
                    "time_ms": 0.0,
                }
            )
            continue

        form = _lookup_form(raw, lm)
        if lm.is_correct(form):
            prev_correct_word = form
            results.append(
                {
                    "text": raw,
                    "start": start,
                    "end": end,
                    "kind": tok["kind"],
                    "correct": True,
                    "suggestions": [],
                    "time_ms": 0.0,
                }
            )
            continue

        # Also accept case-insensitive possessive stripping for English ("world's")
        if tok["kind"] == "latin" and form.endswith("'s") and lm.is_correct(form[:-2]):
            prev_correct_word = form[:-2]
            results.append(
                {
                    "text": raw,
                    "start": start,
                    "end": end,
                    "kind": tok["kind"],
                    "correct": True,
                    "suggestions": [],
                    "time_ms": 0.0,
                }
            )
            continue

        t0 = time.perf_counter()
        ctx = prev_correct_word if use_bigrams else None
        sug = lm.suggest(
            form,
            k=k,
            limit=limit,
            damerau=damerau,
            context_word=ctx,
            use_bigrams=use_bigrams,
            explain=True,
        )
        dt_ms = (time.perf_counter() - t0) * 1000.0
        total_check_ms += dt_ms
        error_count += 1
        results.append(
            {
                "text": raw,
                "start": start,
                "end": end,
                "kind": tok["kind"],
                "correct": False,
                "suggestions": [
                    {
                        "word": s.word,
                        "distance": s.distance,
                        "score": s.score,
                        "steps": s.steps,
                        "frequency": s.frequency,
                        "typing_cost": s.typing_cost,
                    }
                    for s in sug
                ],
                "time_ms": round(dt_ms, 3),
            }
        )

    return {
        "language": lm.code,
        "direction": lm.info["direction"],
        "k": k,
        "damerau": damerau,
        "use_bigrams": use_bigrams,
        "tokens": results,
        "word_count": sum(1 for t in results if t["kind"] in ("latin", "urdu")),
        "error_count": error_count,
        "check_time_ms": round(total_check_ms, 3),
    }
