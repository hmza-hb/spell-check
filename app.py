#!/usr/bin/env python3
"""Web application and JSON API for the Levenshtein Automata spell checker.

Pure Python standard library (`http.server.ThreadingHTTPServer`) — no external
dependencies, no pip installs required.

Usage:
    python3 app.py [--host 0.0.0.0] [--port 8000]

Endpoints
---------
GET  /                              -> web/index.html
GET  /style.css, /app.js            -> static assets from web/
GET  /api/health                    -> server liveness and loaded languages
GET  /api/meta                      -> languages, dictionary stats, samples
GET  /api/benchmarks                -> full benchmark results (if generated) + cached quick benchmark
GET  /api/nfa?word=&k=&text=        -> Levenshtein NFA graph, simulation steps, determinized DFA, DFA intersection, DP table
GET  /api/trace?word=&k=&...        -> lockstep DFA ∩ Levenshtein search instrumentation
POST /api/check                     -> full text spell check with suggestions
POST /api/suggest                   -> ranked spelling suggestions for one word
POST /api/autocomplete              -> exact and typo-tolerant completions for a prefix
POST /api/add_word                  -> add a custom word (persisted to data/custom_words.json)
POST /api/benchmarks/quick          -> run (or return cached) live mini-benchmark on the full dictionary
"""

from __future__ import annotations

import argparse
import json
import multiprocessing as mp
import os
import threading
import time
import traceback
from concurrent.futures import ProcessPoolExecutor
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import parse_qs, urlparse

from spellcheck import __version__
from spellcheck.benchmark import _bf_one, _init_bf_worker, measure_memory
from spellcheck.language import LANGUAGES, LanguageManager
from spellcheck.levenshtein import (
    LevenshteinNFA,
    build_table,
    damerau_levenshtein_distance,
    determinize,
    intersect_dfas,
    levenshtein_distance,
)
from spellcheck.spellcheck import check_text

ROOT = Path(__file__).resolve().parent
WEB_DIR = ROOT / "web"
DATA_DIR = ROOT / "data"
BENCH_RESULTS_PATH = ROOT / "benchmark_results" / "results.json"

SAMPLE_TEXTS = {
    "en": (
        "Ths is a smple sentnce with a few speling mistaks. "
        "I want to recieve teh adress of the large libary for my freind. "
        "Plese chek my writting and give me sugestions for every wrong word."
    ),
    "roman_urdu": (
        "Main aj school ja raha hoon aur apne doost ko khat likh raha hoon. "
        "Mujhe aapki madad ki zaroorat hai kyunke mera kaam abhi mukammal nahi hua. "
        "Ghar par ktab aur qalm hai."
    ),
    "urdu": (
        "میں آج اسکول جا رہا ہوں اور اپنے دوست کو خط لکھ رہا ہوں۔ "
        "مجھے آپکی مدد کی ضرورت ہے کیونکہ میرا کام ابھی مکمل نہیں ہوا ہے۔ "
        "گھر میں کتب اور قلمم اور خوشبوع ہیں۔"
    ),
}


class AppState:
    """Shared server state: language manager, cached memory/comparison and quick benchmark."""

    def __init__(self, data_dir: Path = DATA_DIR):
        self.data_dir = data_dir
        self.manager = LanguageManager(data_dir)
        self.bench_cache_lock = threading.Lock()
        self.quick_results: Optional[Dict] = None
        self._memory_cache: Dict[str, Dict] = {}

    def preload(self) -> None:
        try:
            self.manager.get("en")
        except Exception:
            traceback.print_exc()

    def memory_for(self, lang: str) -> Dict:
        if lang not in self._memory_cache:
            lm = self.manager.get(lang)
            self._memory_cache[lang] = lm.memory_comparison()
        return self._memory_cache[lang]


def _nfa_diagram_data(nfa: LevenshteinNFA, max_group_label_chars: int = 6) -> Dict:
    """Serialize the Levenshtein NFA into grouped nodes/edges suitable for SVG drawing."""
    nodes = []
    for i in range(nfa.n + 1):
        for e in range(nfa.k + 1):
            st = (i, e)
            nodes.append(
                {
                    "id": f"{i},{e}",
                    "i": i,
                    "e": e,
                    "start": st == nfa.start,
                    "final": st in nfa.accepts,
                    "label": f"({i},{e})",
                }
            )

    edges = []
    eps_seen = set()
    for (i, e), dests in sorted(nfa.eps.items()):
        for (j, f) in sorted(dests):
            eps_seen.add(((i, e), (j, f)))
    for (i, e), (j, f) in sorted(eps_seen):
        edges.append({"from": f"{i},{e}", "to": f"{j},{f}", "label": "ε", "kind": "epsilon"})

    # Group character transitions by destination state so the graph stays clean.
    grouped: Dict[Tuple[int, int, int, int], List[str]] = {}
    for (st, ch), dests in nfa.trans.items():
        for dst in dests:
            key = (st[0], st[1], dst[0], dst[1])
            grouped.setdefault(key, []).append(ch)

    alpha_set = set(nfa.alphabet)
    for (i0, e0, i1, e1), chars in sorted(grouped.items()):
        cset = set(chars)
        if cset == alpha_set:
            label = "Σ"
        elif len(cset) == 1:
            label = repr(next(iter(cset))).strip("'\"")
            if label == "'":
                label = "\\'"
        elif len(alpha_set - cset) <= max_group_label_chars:
            missing = "".join(sorted(alpha_set - cset))
            label = f"¬{{{missing}}}"
        else:
            label = f"|{len(cset)}| chars"
        kind = "match" if (i1 == i0 + 1 and e1 == e0 and (i0 >= nfa.n or nfa.word[i0] in cset) and len(cset) == 1) else (
            "sub" if i1 == i0 + 1 and e1 == e0 + 1 else "insert"
        )
        edges.append({"from": f"{i0},{e0}", "to": f"{i1},{e1}", "label": label, "kind": kind})

    return {
        "word": nfa.word,
        "k": nfa.k,
        "n": nfa.n,
        "alphabet": "".join(nfa.alphabet),
        "state_count": len(nodes),
        "edge_count": len(edges),
        "nodes": nodes,
        "edges": edges,
    }


def _single_word_dfa(word: str):
    from spellcheck.levenshtein import DFAStates

    delta: Dict[Tuple[int, str], int] = {}
    for idx, ch in enumerate(word):
        delta[(idx, ch)] = idx + 1
    accepts = {len(word)}
    return DFAStates(delta=delta, start=0, accepts=accepts)


def build_nfa_inspector(word: str, k: int, text: str, alphabet: str) -> Dict:
    word = word.strip()
    k = max(0, min(int(k), 3))
    alpha = sorted(set(alphabet) | set(word.lower()) | set(text.lower()))
    nfa = LevenshteinNFA(word, k=k, alphabet=alpha)
    dfa = determinize(nfa, alphabet=alpha)

    # Step-by-step NFA simulation on `text`.
    sim_steps = []
    cur = nfa.start_closure()
    sim_steps.append({"pos": 0, "char": "", "active": sorted([list(s) for s in cur]), "accept": nfa.is_accepting(cur)})
    for pos, ch in enumerate(text, 1):
        cur = nfa.step_set(cur, ch.lower() if ch.lower() in alpha else ch)
        sim_steps.append(
            {
                "pos": pos,
                "char": ch,
                "active": sorted([list(s) for s in cur]),
                "accept": nfa.is_accepting(cur),
            }
        )

    # Explicit DFA intersection: product of Levenshtein DFA(word, k) and single-string DFA(text).
    word_dfa = _single_word_dfa(text)
    prod = intersect_dfas(dfa, word_dfa, alphabet=alpha)
    prod_states, prod_edges = prod.size()

    # DFA subset state summary (cap at 160 states for JSON size).
    dfa_states_payload = []
    subsets_by_id: Dict[int, List[Tuple[int, int]]] = {}
    start_cl = nfa.start_closure()
    subsets_by_id[0] = sorted(start_cl)
    # Reconstruct subset mapping via BFS so state ids match determinize()
    from collections import deque

    mapping = {start_cl: 0}
    q = deque([start_cl])
    while q:
        cl = q.popleft()
        cid = mapping[cl]
        for ch in alpha:
            nxt = nfa.step_set(cl, ch)
            if not nxt:
                continue
            if nxt not in mapping:
                mapping[nxt] = len(mapping)
                q.append(nxt)
            subsets_by_id.setdefault(mapping[nxt], sorted(nxt))
    for sid in sorted(subsets_by_id)[:160]:
        dfa_states_payload.append(
            {
                "id": sid,
                "final": sid in dfa.accepts,
                "subsets": [list(s) for s in subsets_by_id[sid]],
            }
        )

    dp_text = text[:24]
    dp_word = word[:24]
    dp_table = build_table(dp_text, dp_word) if (dp_text and dp_word) else []

    return {
        "nfa": _nfa_diagram_data(nfa),
        "determinized_dfa": {
            "state_count": dfa.size()[0],
            "edge_count": dfa.size()[1],
            "accept_state_count": len(dfa.accepts),
            "states": dfa_states_payload,
            "accepts_text": dfa.accepts_word(text.lower()),
        },
        "product_intersection": {
            "meaning": "L(LevenshteinDFA(word, k)) ∩ L(single-string DFA of text)",
            "state_count": prod_states,
            "edge_count": prod_edges,
            "accept_state_count": len(prod.accepts),
            "accepts_text": prod.accepts_word(text.lower()),
        },
        "nfa_accepts_text": nfa.search(text.lower()),
        "simulation": sim_steps,
        "dp": {
            "row_labels": ["ε"] + list(dp_text),
            "col_labels": ["ε"] + list(dp_word),
            "table": dp_table,
            "levenshtein_distance": levenshtein_distance(text.lower(), word.lower()),
            "damerau_distance": damerau_levenshtein_distance(text.lower(), word.lower()),
            "distance_capped_for_display": len(dp_text) < len(text) or len(dp_word) < len(word),
        },
    }


def run_quick_benchmark(state: AppState, n_queries: int = 40, processes: int = 4) -> Dict:
    """Live mini-benchmark: brute-force DP vs automaton on a sample of real misspellings.

    Runs on the *full* 131k-word dictionary using worker processes (bypassing the
    GIL) so brute-force numbers are directly comparable to the full benchmark.
    Cached after first run.
    """
    with state.bench_cache_lock:
        if state.quick_results is not None:
            return state.quick_results

        lm = state.manager.get("en")
        sug = lm.suggester
        words = lm.words
        pairs = [
            tuple(line.rstrip("\n").split("\t"))
            for line in (state.data_dir / "benchmark_1000.tsv").open(encoding="utf-8")
            if line.strip()
        ][:n_queries]

        # Memory measurement on the full dictionary (cached separately so UI can show it early).
        memory = state.memory_for("en")

        nproc = max(1, min(processes, os.cpu_count() or 4))
        t_wall0 = time.perf_counter()
        total_cpu = 0.0
        done = 0
        # Always use "spawn" inside the multi-threaded HTTP server: forking a
        # multi-threaded process can inherit locked mutexes and deadlock workers.
        ctx = mp.get_context("spawn")
        with ProcessPoolExecutor(
            max_workers=nproc,
            mp_context=ctx,
            initializer=_init_bf_worker,
            initargs=(words,),
        ) as pool:
            for _q, _matches, cpu in pool.map(_bf_one, [w for w, _ in pairs]):
                total_cpu += cpu
                done += 1
        bf_wall_s = time.perf_counter() - t_wall0
        bf_cpu_ms = (total_cpu / max(1, done)) * 1000.0

        timing = {}
        accuracy = {}
        for k in (1, 2):
            for dam in (False, True):
                key = f"k={k},damerau={int(dam)}"
                times = []
                t1 = t5 = 0
                for w, c in pairs:
                    a0 = time.perf_counter()
                    _ = sug.candidates(w, k=k, damerau=dam)
                    times.append((time.perf_counter() - a0) * 1000.0)
                    ranked = sug.suggest(w, k=k, limit=5, damerau=dam, explain=False)
                    ws = [s.word for s in ranked]
                    if ws and ws[0] == c:
                        t1 += 1
                    if c in ws:
                        t5 += 1
                mean_ms = sum(times) / len(times)
                accuracy[key] = {"top1_pct": round(100 * t1 / len(pairs), 2), "top5_pct": round(100 * t5 / len(pairs), 2)}
                timing[key] = {
                    "mean_ms": round(mean_ms, 3),
                    "speedup": round(bf_cpu_ms / mean_ms, 1) if mean_ms else None,
                }

        state.quick_results = {
            "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
            "queries": done,
            "dictionary_words": len(words),
            "processes": nproc,
            "brute_force_cpu_ms_per_query": round(bf_cpu_ms, 2),
            "brute_force_wall_seconds_parallel": round(bf_wall_s, 2),
            "timing": timing,
            "accuracy": accuracy,
            "memory": memory,
        }
        return state.quick_results


class Handler(BaseHTTPRequestHandler):
    server_version = "LevenshteinSpellCheck/1.0"

    @property
    def state(self) -> AppState:
        return self.server.app_state  # type: ignore[attr-defined]

    # ---------------- helpers ----------------
    def _send_json(self, obj: Any, status: int = 200) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("Access-Control-Allow-Origin", "*")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, path: Path, content_type: str) -> None:
        if not path.exists():
            self._send_json({"error": f"Not found: {path.name}"}, status=404)
            return
        body = path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        self.wfile.write(body)

    def _read_json(self) -> Dict:
        length = int(self.headers.get("Content-Length", "0") or "0")
        if length <= 0:
            return {}
        raw = self.rfile.read(length)
        data = json.loads(raw.decode("utf-8"))
        if not isinstance(data, dict):
            raise ValueError("Expected JSON object body")
        return data

    def log_message(self, fmt: str, *args) -> None:  # quieter, concise logging
        msg = fmt % args
        if "/api/" not in msg or " 500 " in msg or " 400 " in msg:
            super().log_message(fmt, *args)

    # ---------------- HTTP verbs ----------------
    def do_OPTIONS(self) -> None:
        self.send_response(204)
        self.send_header("Access-Control-Allow-Origin", "*")
        self.send_header("Access-Control-Allow-Methods", "GET, POST, OPTIONS")
        self.send_header("Access-Control-Allow-Headers", "Content-Type")
        self.end_headers()

    def do_GET(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        qs = parse_qs(parsed.query)
        try:
            if path in ("/", "/index.html"):
                return self._send_file(WEB_DIR / "index.html", "text/html; charset=utf-8")
            if path in ("/style.css", "/static/style.css"):
                return self._send_file(WEB_DIR / "style.css", "text/css; charset=utf-8")
            if path in ("/app.js", "/static/app.js"):
                return self._send_file(WEB_DIR / "app.js", "application/javascript; charset=utf-8")

            if path == "/api/health":
                return self._send_json(
                    {
                        "status": "ok",
                        "version": __version__,
                        "loaded_languages": sorted(self.state.manager._models.keys()),
                        "time": time.strftime("%H:%M:%S"),
                    }
                )

            if path == "/api/meta":
                return self._handle_meta()

            if path == "/api/benchmarks":
                return self._handle_benchmarks()

            if path == "/api/nfa":
                word = qs.get("word", ["cat"])[0]
                k = int(qs.get("k", ["1"])[0])
                text = qs.get("text", [word])[0]
                lang = qs.get("lang", ["en"])[0]
                lm = self.state.manager.get(lang)
                alpha = lm.info["default_alphabet"]
                return self._send_json(build_nfa_inspector(word, k, text, alpha))

            if path == "/api/trace":
                word = qs.get("word", ["recieve"])[0]
                k = int(qs.get("k", ["2"])[0])
                damerau = qs.get("damerau", ["1"])[0] in ("1", "true", "True")
                universal = qs.get("universal", ["0"])[0] in ("1", "true", "True")
                context = qs.get("context", [""])[0] or None
                bigrams = qs.get("bigrams", ["0"])[0] in ("1", "true", "True")
                lang = qs.get("lang", ["en"])[0]
                lm = self.state.manager.get(lang)
                norm = word.lower() if lm.info["script"] == "latin" else word
                info = lm.suggester.trace_search(
                    norm,
                    k=k,
                    damerau=damerau,
                    use_universal=universal,
                    limit=8,
                    context_word=context,
                    use_bigrams=bigrams,
                )
                # Also compute explicit NFA -> DFA determinization sizes for this word/k.
                alpha = sorted(set(lm.info["default_alphabet"]) | set(norm))
                nfa = LevenshteinNFA(norm, k=k, alphabet=alpha)
                dfa = determinize(nfa, alphabet=alpha)
                info["explicit_nfa_dfa"] = {
                    "nfa_states": len(nfa.states),
                    "nfa_transitions_plus_epsilon": sum(len(v) for v in nfa.trans.values()) + sum(len(v) for v in nfa.eps.values()),
                    "determinized_dfa_states": dfa.size()[0],
                    "determinized_dfa_transitions": dfa.size()[1],
                }
                return self._send_json(info)

            self._send_json({"error": f"Unknown endpoint {path}"}, status=404)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc), "type": type(exc).__name__}, status=500)

    def do_POST(self) -> None:
        parsed = urlparse(self.path)
        path = parsed.path
        try:
            body = self._read_json()
            if path == "/api/check":
                text = str(body.get("text", ""))
                if len(text) > 50_000:
                    return self._send_json({"error": "Text too long (max 50,000 chars)"}, status=400)
                lang = str(body.get("language", "en"))
                k = max(1, min(2, int(body.get("k", 2))))
                damerau = bool(body.get("damerau", True))
                use_bigrams = bool(body.get("use_bigrams", False))
                limit = max(1, min(15, int(body.get("limit", 5))))
                return self._send_json(check_text(text, self.state.manager, lang, k, damerau, use_bigrams, limit))

            if path == "/api/suggest":
                lang = str(body.get("language", "en"))
                lm = self.state.manager.get(lang)
                word = str(body.get("word", "")).strip()
                k = max(1, min(2, int(body.get("k", 2))))
                limit = max(1, min(20, int(body.get("limit", 5))))
                damerau = bool(body.get("damerau", True))
                bigrams = bool(body.get("use_bigrams", False))
                context_word = body.get("context_word") or None
                universal = bool(body.get("use_universal", False))
                include_correct = bool(body.get("include_correct", False))
                t0 = time.perf_counter()
                res = lm.suggest(
                    word,
                    k=k,
                    limit=limit,
                    damerau=damerau,
                    context_word=context_word,
                    use_bigrams=bigrams and lm.code == "en",
                    use_universal=universal,
                    explain=True,
                    include_correct=include_correct,
                )
                dt_ms = (time.perf_counter() - t0) * 1000.0
                engine = "Universal Levenshtein Automaton (compiled from shared ULA)" if (universal and not damerau) else (
                    "Row-based Damerau-Levenshtein automaton ∩ minimal DFA" if damerau else "Row-based Levenshtein automaton ∩ minimal DFA"
                )
                return self._send_json(
                    {
                        "word": word,
                        "language": lm.code,
                        "is_correct": lm.is_correct(word),
                        "k": k,
                        "damerau": damerau,
                        "use_universal": universal and not damerau,
                        "include_correct": include_correct,
                        "engine": engine,
                        "query_time_ms": round(dt_ms, 3),
                        "suggestions": [
                            {
                                "word": s.word,
                                "distance": s.distance,
                                "score": s.score,
                                "steps": s.steps,
                                "frequency": s.frequency,
                                "typing_cost": s.typing_cost,
                            }
                            for s in res
                        ],
                    }
                )

            if path == "/api/autocomplete":
                lang = str(body.get("language", "en"))
                lm = self.state.manager.get(lang)
                prefix = str(body.get("prefix", "")).strip()
                limit = max(1, min(25, int(body.get("limit", 8))))
                damerau = bool(body.get("damerau", True))
                t0 = time.perf_counter()
                exact = lm.autocomplete(prefix, limit=limit, tolerant=False, damerau=damerau) if prefix else []
                t1 = time.perf_counter()
                tol = lm.autocomplete(prefix, limit=limit, tolerant=True, damerau=damerau) if prefix else []
                t2 = time.perf_counter()
                return self._send_json(
                    {
                        "prefix": prefix,
                        "language": lm.code,
                        "exact": exact,
                        "tolerant": tol,
                        "exact_time_ms": round((t1 - t0) * 1000.0, 3),
                        "tolerant_time_ms": round((t2 - t1) * 1000.0, 3),
                    }
                )

            if path == "/api/add_word":
                lang = str(body.get("language", "en"))
                word = str(body.get("word", "")).strip()
                if not word:
                    return self._send_json({"ok": False, "error": "Word must not be empty"}, status=400)
                ok = self.state.manager.add_custom_word(lang, word)
                lm = self.state.manager.get(lang)
                return self._send_json({"ok": ok, "word": word, "stats": lm.stats(), "is_correct": lm.is_correct(word)})

            if path == "/api/benchmarks/quick":
                n = int(body.get("queries", 40))
                n = max(5, min(100, n))
                res = run_quick_benchmark(self.state, n_queries=n)
                return self._send_json({"ok": True, "quick": res})

            if path == "/api/memory":
                lang = str(body.get("language", "en"))
                return self._send_json(self.state.memory_for(lang))

            self._send_json({"error": f"Unknown endpoint {path}"}, status=404)
        except json.JSONDecodeError as exc:
            self._send_json({"error": f"Invalid JSON: {exc}"}, status=400)
        except Exception as exc:
            traceback.print_exc()
            self._send_json({"error": str(exc), "type": type(exc).__name__}, status=500)

    # ---------------- endpoint helpers ----------------
    def _handle_meta(self) -> None:
        mgr = self.state.manager
        langs = []
        for info in mgr.available_languages():
            lm = mgr.get(info["code"])
            item = dict(info)
            item["stats"] = lm.stats()
            item["default_alphabet"] = lm.info["default_alphabet"]
            item["sample_text"] = SAMPLE_TEXTS.get(info["code"], "")
            langs.append(item)
        return self._send_json({"version": __version__, "languages": langs, "samples": SAMPLE_TEXTS})

    def _handle_benchmarks(self) -> None:
        full = None
        if BENCH_RESULTS_PATH.exists():
            try:
                full = json.loads(BENCH_RESULTS_PATH.read_text(encoding="utf-8"))
            except Exception:
                full = None
        return self._send_json(
            {
                "available": full is not None,
                "results": full,
                "quick": self.state.quick_results,
            }
        )


def create_server(host: str = "0.0.0.0", port: int = 8000, data_dir: Path = DATA_DIR, preload: bool = True) -> ThreadingHTTPServer:
    httpd = ThreadingHTTPServer((host, port), Handler)
    httpd.daemon_threads = True
    httpd.app_state = AppState(data_dir)  # type: ignore[attr-defined]
    if preload:
        threading.Thread(target=httpd.app_state.preload, daemon=True).start()  # type: ignore[attr-defined]
    return httpd


def main() -> None:
    parser = argparse.ArgumentParser(description="Spell checker & autocomplete web app")
    parser.add_argument("--host", default=os.environ.get("HOST", "0.0.0.0"))
    parser.add_argument("--port", type=int, default=int(os.environ.get("PORT", "8000")))
    parser.add_argument("--no-preload", action="store_true", help="Do not preload English model in background")
    args = parser.parse_args()

    httpd = create_server(args.host, args.port, preload=not args.no_preload)
    print("=" * 68)
    print("  Levenshtein Automata Spell Checker & Autocomplete")
    print(f"  Web UI : http://localhost:{args.port}/")
    print(f"  API    : http://localhost:{args.port}/api/health")
    print("  Languages: English (en), Roman-Urdu (roman_urdu), Urdu (urdu)")
    print("  Press Ctrl+C to stop.")
    print("=" * 68, flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down...")
    finally:
        httpd.server_close()


if __name__ == "__main__":
    main()
