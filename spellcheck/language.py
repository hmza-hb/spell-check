"""Language models and dictionary management (English, Roman-Urdu, Urdu).

Loads dictionary words, unigram frequencies, and bigram probabilities from
`data/`, builds the minimal acyclic DFA via Daciuk's algorithm, and manages
user-added custom words (persisted in `data/custom_words.json`).
"""

from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from .dictionary import DFA, Trie, build_dfa, load_words, trie_to_dfa
from .search import Suggester

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "data"
CUSTOM_FILE = DATA_DIR / "custom_words.json"

LANGUAGES = {
    "en": {
        "name": "English",
        "native_name": "English",
        "script": "latin",
        "direction": "ltr",
        "words_file": "english_words.txt",
        "freq_file": "english_freq.tsv",
        "bigrams_file": "english_bigrams.tsv",
        "default_alphabet": "abcdefghijklmnopqrstuvwxyz",
    },
    "roman_urdu": {
        "name": "Roman-Urdu",
        "native_name": "Roman Urdu",
        "script": "latin",
        "direction": "ltr",
        "words_file": "roman_urdu_words.txt",
        "freq_file": "roman_urdu_freq.tsv",
        "bigrams_file": None,
        "default_alphabet": "abcdefghijklmnopqrstuvwxyz",
    },
    "urdu": {
        "name": "Urdu",
        "native_name": "اردو",
        "script": "arabic",
        "direction": "rtl",
        "words_file": "urdu_words.txt",
        "freq_file": None,
        "bigrams_file": None,
        "default_alphabet": "ءاآبپتٹثجچحخدڈذرڑزژسشصضطظعغفقکگلمنںوہھۃیےئ",
    },
}


def load_freq(path: Path, words: List[str]) -> Dict[str, float]:
    freq: Dict[str, float] = {}
    if path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 2:
                    try:
                        freq[parts[0]] = float(parts[1])
                    except ValueError:
                        pass
    # Uniform prior for languages without frequency file (scaled by inverse length
    # so common short particles rank sensibly for autocomplete).
    default_prior = 20000.0 if not freq else 1500.0
    for w in words:
        if w not in freq:
            freq[w] = default_prior / max(1, len(w) - 3)
    return freq


def load_bigrams(path: Path) -> Dict[Tuple[str, str], float]:
    bigrams: Dict[Tuple[str, str], float] = {}
    if path and path.exists():
        with path.open(encoding="utf-8") as f:
            for line in f:
                parts = line.rstrip("\n").split("\t")
                if len(parts) == 3:
                    try:
                        bigrams[(parts[0], parts[1])] = float(parts[2])
                    except ValueError:
                        pass
    return bigrams


class LanguageModel:
    """One language's dictionary DFA, frequency/bigram models, and custom overlay."""

    def __init__(self, code: str, custom_words: Optional[List[str]] = None, data_dir: Path = DATA_DIR):
        if code not in LANGUAGES:
            raise ValueError(f"Unsupported language: {code!r}")
        self.code = code
        self.info = LANGUAGES[code]
        self.data_dir = data_dir
        self.lock = threading.RLock()

        t0 = time.perf_counter()
        self.words: List[str] = load_words(str(data_dir / self.info["words_file"]))
        self.base_word_set = set(self.words)
        self.dfa: DFA = build_dfa(self.words)
        build_time = time.perf_counter() - t0

        self.freq: Dict[str, float] = load_freq(
            data_dir / self.info["freq_file"] if self.info["freq_file"] else data_dir / "__none__",
            self.words,
        )
        self.bigrams: Dict[Tuple[str, str], float] = load_bigrams(
            data_dir / self.info["bigrams_file"] if self.info["bigrams_file"] else None
        )
        self.suggester = Suggester(
            self.dfa,
            freq=self.freq,
            bigrams=self.bigrams,
            alphabet=self.info["default_alphabet"],
            word_count=len(self.words),
            avg_word_len=sum(len(w) for w in self.words) / max(1, len(self.words)),
        )
        self.build_seconds = build_time

        self.custom_words: List[str] = sorted(set(custom_words or []))
        self.custom_set = set(self.custom_words)
        self._rebuild_custom()

    def _rebuild_custom(self) -> None:
        self.custom_dfa = build_dfa(sorted(self.custom_set))
        cfreq = {w: 1e9 for w in self.custom_words}  # user words strongly preferred
        self.custom_suggester = Suggester(
            self.custom_dfa, freq=cfreq, alphabet=self.info["default_alphabet"],
            word_count=len(self.custom_words),
            avg_word_len=(sum(len(w) for w in self.custom_words) / len(self.custom_words)) if self.custom_words else 0.0,
        )

    def is_correct(self, word: str) -> bool:
        w = word.lower() if self.info["script"] == "latin" else word
        return self.dfa.search(w) or self.custom_dfa.search(w)

    def suggest(
        self,
        word: str,
        k: int = 2,
        limit: int = 5,
        damerau: bool = True,
        context_word: Optional[str] = None,
        use_bigrams: bool = False,
        use_universal: bool = False,
        explain: bool = True,
        include_correct: bool = False,
    ):
        norm = word.lower() if self.info["script"] == "latin" else word
        with self.lock:
            if self.is_correct(norm) and not include_correct:
                return []
            results = self.suggester.suggest(
                norm,
                k=k,
                limit=limit,
                damerau=damerau,
                context_word=context_word,
                use_bigrams=use_bigrams,
                use_universal=use_universal,
                explain=explain,
                include_correct=include_correct,
            )
            if self.custom_words:
                extra = self.custom_suggester.suggest(
                    norm, k=k, limit=limit, damerau=damerau, explain=explain, include_correct=include_correct
                )
                merged = {s.word: s for s in results}
                for s in extra:
                    if s.word not in merged:
                        merged[s.word] = s
                results = sorted(merged.values(), key=lambda s: (-s.score, s.distance, s.word))[:limit]
            return results

    def autocomplete(self, prefix: str, limit: int = 8, tolerant: bool = False, damerau: bool = True) -> List[str]:
        norm = prefix.lower() if self.info["script"] == "latin" else prefix
        with self.lock:
            out = (
                self.suggester.autocomplete_tolerant(norm, limit=limit * 2, damerau=damerau)
                if tolerant
                else self.suggester.autocomplete(norm, limit=limit * 2)
            )
            if self.custom_words:
                cout = (
                    self.custom_suggester.autocomplete_tolerant(norm, limit=limit, damerau=damerau)
                    if tolerant
                    else self.custom_suggester.autocomplete(norm, limit=limit)
                )
                merged: List[str] = []
                seen = set()
                for w in cout + out:
                    if w not in seen:
                        seen.add(w)
                        merged.append(w)
                out = merged
            return out[:limit]

    def add_word(self, word: str) -> bool:
        w = word.strip().lower() if self.info["script"] == "latin" else word.strip()
        if not w or " " in w:
            return False
        with self.lock:
            if w in self.custom_set:
                return True
            self.custom_set.add(w)
            self.custom_words = sorted(self.custom_set)
            self._rebuild_custom()
        return True

    def stats(self) -> Dict[str, int]:
        st, ed = self.dfa.size()
        out = {
            "word_count": len(self.words),
            "custom_word_count": len(self.custom_words),
            "dfa_states": st,
            "dfa_edges": ed,
            "bigram_count": len(self.bigrams),
        }
        return out

    def memory_comparison(self) -> Dict:
        """Build full trie and compare with minimal DFA (states, edges, bytes)."""
        with self.lock:
            trie = Trie(self.words)
            trie_states, trie_edges = trie.size()
            trie_bytes = trie.memory_bytes()
            tdfa = trie_to_dfa(Trie(self.words))
            tdfa_states, tdfa_edges = tdfa.size()
        dfa_states, dfa_edges = self.dfa.size()
        dfa_bytes = self.dfa.memory_bytes()
        from .dictionary import estimate_compact_dfa_bytes

        return {
            "language": self.code,
            "word_count": len(self.words),
            "trie": {
                "states": trie_states,
                "edges": trie_edges,
                "memory_bytes": trie_bytes,
                "compact_estimate_bytes": estimate_compact_dfa_bytes(trie_states, trie_edges),
            },
            "minimal_dfa": {
                "states": dfa_states,
                "edges": dfa_edges,
                "memory_bytes": dfa_bytes,
                "compact_estimate_bytes": estimate_compact_dfa_bytes(dfa_states, dfa_edges),
            },
            "trie_to_dfa_states": tdfa_states,
            "trie_to_dfa_edges": tdfa_edges,
            "state_reduction_pct": round(100.0 * (1 - dfa_states / max(1, trie_states)), 2),
            "edge_reduction_pct": round(100.0 * (1 - dfa_edges / max(1, trie_edges)), 2),
            "memory_reduction_pct": round(100.0 * (1 - dfa_bytes / max(1, trie_bytes)), 2),
        }


class LanguageManager:
    """Loads and caches language models, persists custom words to JSON."""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self.custom_path = data_dir / "custom_words.json"
        self._models: Dict[str, LanguageModel] = {}
        self._lock = threading.Lock()
        self._custom_raw = self._load_custom_raw()

    def _load_custom_raw(self) -> Dict[str, List[str]]:
        if self.custom_path.exists():
            try:
                with self.custom_path.open(encoding="utf-8") as f:
                    data = json.load(f)
                if isinstance(data, dict):
                    return {k: list(v) for k, v in data.items() if isinstance(v, list)}
            except Exception:
                pass
        return {}

    def _save_custom_raw(self) -> None:
        self.data_dir.mkdir(parents=True, exist_ok=True)
        tmp = self.custom_path.with_suffix(".tmp")
        with tmp.open("w", encoding="utf-8") as f:
            json.dump(self._custom_raw, f, ensure_ascii=False, indent=2)
        tmp.replace(self.custom_path)

    def get(self, code: str) -> LanguageModel:
        if code not in LANGUAGES:
            code = "en"
        with self._lock:
            model = self._models.get(code)
            if model is None:
                model = LanguageModel(code, custom_words=self._custom_raw.get(code, []), data_dir=self.data_dir)
                self._models[code] = model
            return model

    def add_custom_word(self, code: str, word: str) -> bool:
        model = self.get(code)
        ok = model.add_word(word)
        if ok:
            with self._lock:
                self._custom_raw[model.code] = list(model.custom_words)
                self._save_custom_raw()
        return ok

    def available_languages(self) -> List[Dict]:
        return [
            {
                "code": code,
                "name": info["name"],
                "native_name": info["native_name"],
                "direction": info["direction"],
                "script": info["script"],
            }
            for code, info in LANGUAGES.items()
        ]
