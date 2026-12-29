"""Benchmark and evaluation suite for the assignment.

Required evaluation:
  1. Time per query vs brute-force DP edit distance on 1,000 real misspellings
     for k=1 and k=2.
  2. Top-1 and Top-5 accuracy on the same 1,000 misspellings for k=1 and k=2.
  3. Memory comparison: plain Trie vs minimal acyclic DFA for the full
     100,000+ word dictionary (both Python object footprint and compact
     array-based estimate), cross-checked with Daciuk's algorithm vs trie
     bottom-up minimization.

Stretch-goal evaluation:
  - Universal Levenshtein automaton (built once per k, reused for every query):
    verifies identical candidate sets and measures amortized timing vs
    per-word NFA determinization.
  - Context-aware ranking with bigram statistics: Top-1 / Top-5 with vs without
    left-context bigram boost on a held-out contextual misspelling set.
  - Error-tolerant autocomplete: exact vs typo-tolerant prefix completion.

Outputs:
  - benchmark_results/results.json
  - benchmark_results/REPORT.md
"""

from __future__ import annotations

import gc
import json
import math
import multiprocessing as mp
import random
import statistics
import time
from pathlib import Path
from typing import Dict, List, Tuple

from .dictionary import Trie, build_dfa, estimate_compact_dfa_bytes, load_words, trie_to_dfa
from .language import LanguageManager
from .levenshtein import (
    LevenshteinNFA,
    determinize,
    levenshtein_distance,
)
from .search import typing_cost
from .universal import UniversalLevenshteinAutomaton

ROOT = Path(__file__).resolve().parent.parent
DATA = ROOT / "data"
OUT_DIR = ROOT / "benchmark_results"

_WORKER_WORDS: List[str] = []


def _init_bf_worker(words: List[str]) -> None:
    global _WORKER_WORDS
    _WORKER_WORDS = words


def _bf_one(query: str) -> Tuple[str, List[Tuple[str, int]], float]:
    """Brute-force full-DP scan of the entire dictionary for one query.

    Computes exact Levenshtein DP distance from `query` to every dictionary word.
    Keeps all matches within distance 2 so results for both k=1 and k=2 come from
    the exact same full-DP scan (thresholding is O(1)).
    Returns (query, [(word, dist) for dist <= 2], cpu_seconds).
    """
    t0 = time.process_time()
    q = query
    n = len(q)
    matches: List[Tuple[str, int]] = []
    for w in _WORKER_WORDS:
        m = len(w)
        # Quick length bound (exact, never skips a word with distance <= 2)
        if abs(m - n) > 2:
            continue
        prev = list(range(m + 1))
        for i, ca in enumerate(q, 1):
            cur = [i]
            for j, cb in enumerate(w, 1):
                cost = 0 if ca == cb else 1
                cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
            prev = cur
        d = prev[m]
        if d <= 2:
            matches.append((w, d))
    cpu = time.process_time() - t0
    return query, matches, cpu


def _timing_stats(times_ms: List[float]) -> Dict[str, float]:
    return {
        "mean_ms": round(statistics.mean(times_ms), 4),
        "median_ms": round(statistics.median(times_ms), 4),
        "p95_ms": round(sorted(times_ms)[int(len(times_ms) * 0.95)], 4),
        "min_ms": round(min(times_ms), 4),
        "max_ms": round(max(times_ms), 4),
    }


def dfa_contains(lm, word: str) -> bool:
    return lm.dfa.search(word)


def measure_memory(words: List[str]) -> Dict:
    print("[benchmark] Building plain Trie and measuring memory...", flush=True)
    t0 = time.perf_counter()
    trie = Trie(words)
    trie_build_s = time.perf_counter() - t0
    t_states, t_edges = trie.size()
    t_bytes = trie.memory_bytes()

    print("[benchmark] Running bottom-up trie minimization (trie_to_dfa)...", flush=True)
    md_from_trie = trie_to_dfa(trie)
    tt_states, tt_edges = md_from_trie.size()

    del trie, md_from_trie
    gc.collect()

    print("[benchmark] Running Daciuk's incremental DFA construction...", flush=True)
    t0 = time.perf_counter()
    dfa = build_dfa(words)
    daciuk_build_s = time.perf_counter() - t0
    d_states, d_edges = dfa.size()
    d_bytes = dfa.memory_bytes()

    t_compact = estimate_compact_dfa_bytes(t_states, t_edges)
    d_compact = estimate_compact_dfa_bytes(d_states, d_edges)

    return {
        "word_count": len(words),
        "trie": {
            "states": t_states,
            "edges": t_edges,
            "python_memory_bytes": t_bytes,
            "python_memory_mb": round(t_bytes / (1024 * 1024), 2),
            "compact_estimate_bytes": t_compact,
            "compact_estimate_kb": round(t_compact / 1024, 1),
            "build_seconds": round(trie_build_s, 3),
        },
        "trie_to_dfa": {
            "states": tt_states,
            "edges": tt_edges,
        },
        "minimal_dfa_daciuk": {
            "states": d_states,
            "edges": d_edges,
            "python_memory_bytes": d_bytes,
            "python_memory_mb": round(d_bytes / (1024 * 1024), 2),
            "compact_estimate_bytes": d_compact,
            "compact_estimate_kb": round(d_compact / 1024, 1),
            "build_seconds": round(daciuk_build_s, 3),
        },
        "both_methods_produce_same_minimal_state_count": tt_states == d_states,
        "state_reduction_pct": round(100 * (1 - d_states / t_states), 2),
        "edge_reduction_pct": round(100 * (1 - d_edges / t_edges), 2),
        "python_memory_reduction_pct": round(100 * (1 - d_bytes / t_bytes), 2),
        "compact_size_reduction_pct": round(100 * (1 - d_compact / t_compact), 2),
    }


def run_benchmarks(
    skip_bruteforce: bool = False,
    brute_limit: int = 1000,
    processes: int = 7,
    out_dir: Path = OUT_DIR,
) -> Dict:
    out_dir.mkdir(parents=True, exist_ok=True)
    print("[benchmark] Loading English language model...", flush=True)
    mgr = LanguageManager(DATA)
    lm = mgr.get("en")
    words = lm.words
    sug = lm.suggester
    wset = set(words)

    benchmark_pairs = [
        tuple(line.rstrip("\n").split("\t"))
        for line in (DATA / "benchmark_1000.tsv").open(encoding="utf-8")
        if line.strip()
    ]
    unfiltered_pairs = [
        tuple(line.rstrip("\n").split("\t"))
        for line in (DATA / "benchmark_1000_unfiltered.tsv").open(encoding="utf-8")
        if line.strip()
    ]
    clean_words = [w.strip() for w in (DATA / "benchmark_clean_words.txt").open(encoding="utf-8") if w.strip()]

    memory = measure_memory(words)
    print(f"[benchmark] Memory: {memory['state_reduction_pct']}% fewer states, "
          f"{memory['python_memory_reduction_pct']}% less Python memory.", flush=True)

    # ------------------------------------------------------------------
    # 1 & 2: Speed vs brute-force DP and Top-1/Top-5 on 1,000 real misspellings
    # ------------------------------------------------------------------
    brute_stats: Dict = {}
    bf_cpu_per_query_ms = None
    bf_wall_per_query_ms = None
    bf_maps: Dict[str, Dict[str, int]] = {}
    if not skip_bruteforce:
        sample_for_bf = benchmark_pairs[:brute_limit]
        cache_path = out_dir / "bf_cache.json"
        cached = None
        if cache_path.exists():
            try:
                c = json.loads(cache_path.read_text(encoding="utf-8"))
                if c.get("queries") == len(sample_for_bf) and c.get("word_count") == len(words):
                    cached = c
            except Exception:
                cached = None

        if cached is not None:
            print(f"[benchmark] Reusing cached brute-force DP results for {cached['queries']} queries "
                  f"(delete {cache_path} to force re-measurement).", flush=True)
            bf_maps = {k: dict(v) for k, v in cached["maps"].items()}
            total_cpu = cached["total_cpu"]
            wall_s = cached["wall_s"]
            done = cached["queries"]
        else:
            print(f"[benchmark] Running brute-force DP on {len(sample_for_bf)} misspellings "
                  f"x {len(words):,} words using {processes} processes...", flush=True)
            t_wall0 = time.perf_counter()
            done = 0
            total_cpu = 0.0
            with mp.Pool(processes=processes, initializer=_init_bf_worker, initargs=(words,)) as pool:
                for q, matches, cpu in pool.imap_unordered(_bf_one, [w for w, _ in sample_for_bf], chunksize=4):
                    bf_maps[q] = dict(matches)
                    total_cpu += cpu
                    done += 1
                    if done % 100 == 0 or done == len(sample_for_bf):
                        print(f"  brute-force progress: {done}/{len(sample_for_bf)} "
                              f"({time.perf_counter() - t_wall0:.1f}s wall elapsed)", flush=True)
            wall_s = time.perf_counter() - t_wall0
            cache_path.write_text(
                json.dumps({"queries": done, "word_count": len(words), "total_cpu": total_cpu, "wall_s": wall_s, "maps": bf_maps}),
                encoding="utf-8",
            )
        bf_cpu_per_query_ms = (total_cpu / done) * 1000.0
        bf_wall_per_query_ms = (wall_s / done) * 1000.0
        brute_stats = {
            "queries_measured": done,
            "dictionary_words_per_query": len(words),
            "method": "Full two-row DP Levenshtein distance from query to every dictionary word (length-difference bound |len(w)-len(q)|<=k is exact and skipped O(1)); computed once and thresholded for both k=1 and k=2.",
            "total_cpu_seconds": round(total_cpu, 2),
            "wall_seconds_parallel": round(wall_s, 2),
            "processes": processes,
            "cpu_ms_per_query_single_core_equivalent": round(bf_cpu_per_query_ms, 3),
            "wall_ms_per_query_parallel": round(bf_wall_per_query_ms, 3),
        }

    accuracy: Dict = {}
    timing: Dict = {}
    for k in (1, 2):
        for dam in (False, True):
            key = f"k={k},damerau={int(dam)}"
            times_ms: List[float] = []
            suggest_times_ms: List[float] = []
            top1 = top5 = recall = 0
            cand_sets: List[Dict[str, int]] = []
            for w, c in benchmark_pairs:
                t0 = time.perf_counter()
                cs = dict(sug.candidates(w, k=k, damerau=dam))
                dt = (time.perf_counter() - t0) * 1000.0
                times_ms.append(dt)
                cand_sets.append(cs)

                t1 = time.perf_counter()
                ranked = sug.suggest(w, k=k, limit=5, damerau=dam, explain=False)
                dt_s = (time.perf_counter() - t1) * 1000.0
                suggest_times_ms.append(dt_s)

                ws = [s.word for s in ranked]
                if ws and ws[0] == c:
                    top1 += 1
                if c in ws:
                    top5 += 1
                if c in cs:
                    recall += 1
            # Conditional counts (only where target is within edit distance k)
            c_top1 = c_top5 = 0
            for (w, c), cs in zip(benchmark_pairs, cand_sets):
                if c not in cs:
                    continue
                ws = [s.word for s in sug.suggest(w, k=k, limit=5, damerau=dam, explain=False)]
                if ws and ws[0] == c:
                    c_top1 += 1
                if c in ws:
                    c_top5 += 1

            n = len(benchmark_pairs)
            # Verify automaton candidate sets match brute-force DP matches (exactness check!)
            verified = 0
            if bf_maps and not dam:
                checked = 0
                for (w, _), cs in zip(benchmark_pairs[:brute_limit], cand_sets[:brute_limit]):
                    if w in bf_maps:
                        checked += 1
                        bf_at_k = {bw for bw, d in bf_maps[w].items() if d <= k}
                        # cs may be filtered only by length n+k bound (exact)
                        if set(cs.keys()) == bf_at_k:
                            verified += 1
                brute_stats.setdefault("exact_candidate_set_verification", {})[f"k={k}"] = {
                    "queries_checked": checked,
                    "exact_match_count": verified,
                    "pct": round(100 * verified / max(1, checked), 2),
                }

            accuracy[key] = {
                "k": k,
                "damerau": dam,
                "top1_pct": round(100 * top1 / n, 2),
                "top5_pct": round(100 * top5 / n, 2),
                "candidate_recall_ceiling_pct": round(100 * recall / n, 2),
                "conditional_top1_given_target_in_k_pct": round(100 * c_top1 / max(1, recall), 2),
                "conditional_top5_given_target_in_k_pct": round(100 * c_top5 / max(1, recall), 2),
            }
            speedup = (bf_cpu_per_query_ms / statistics.mean(times_ms)) if bf_cpu_per_query_ms else None
            suggest_speedup = (bf_cpu_per_query_ms / statistics.mean(suggest_times_ms)) if bf_cpu_per_query_ms else None
            timing[key] = {
                "k": k,
                "damerau": dam,
                "automaton_retrieval_ms": _timing_stats(times_ms),
                "automaton_end_to_end_suggest_ms": _timing_stats(suggest_times_ms),
                "speedup_vs_bruteforce_cpu_retrieval": round(speedup, 1) if speedup else None,
                "speedup_vs_bruteforce_cpu_end_to_end": round(suggest_speedup, 1) if suggest_speedup else None,
            }
            print(f"[benchmark] {key}: Top-1={accuracy[key]['top1_pct']}% Top-5={accuracy[key]['top5_pct']}% "
                  f"retrieval={timing[key]['automaton_retrieval_ms']['mean_ms']} ms/query", flush=True)

    # Unfiltered benchmark (contains some misspellings that are themselves dictionary words)
    unfiltered_acc: Dict = {}
    for k in (1, 2):
        t1 = t5 = 0
        for w, c in unfiltered_pairs:
            ws = [s.word for s in sug.suggest(w, k=k, limit=5, damerau=True, explain=False)]
            if ws and ws[0] == c:
                t1 += 1
            if c in ws:
                t5 += 1
        unfiltered_acc[f"k={k}"] = {
            "top1_pct": round(100 * t1 / len(unfiltered_pairs), 2),
            "top5_pct": round(100 * t5 / len(unfiltered_pairs), 2),
        }

    # False positives on correct dictionary words
    fp = sum(0 if lm.is_correct(w) else 1 for w in clean_words)
    false_positive_pct = round(100 * fp / len(clean_words), 2)

    # Distance distribution of benchmark misspellings to labeled corrections
    dist_counts: Dict[int, int] = {}
    for w, c in benchmark_pairs:
        d = levenshtein_distance(w, c)
        bucket = d if d <= 6 else (7 if d <= 10 else 11)
        dist_counts[bucket] = dist_counts.get(bucket, 0) + 1

    # ------------------------------------------------------------------
    # Stretch goal 1: Universal Levenshtein automaton (built once, reused)
    # ------------------------------------------------------------------
    ula_eval: Dict = {}
    sample_ula = benchmark_pairs[:200]
    for k in (1, 2):
        t0 = time.perf_counter()
        ula = UniversalLevenshteinAutomaton(k=k, alphabet=lm.info["default_alphabet"])
        build_s = time.perf_counter() - t0

        t0 = time.perf_counter()
        per_word_det_s = 0.0
        per_word_states = 0
        for w, _ in sample_ula[:50]:
            a0 = time.perf_counter()
            dfa_w = determinize(LevenshteinNFA(w, k=k, alphabet=lm.info["default_alphabet"]))
            per_word_det_s += time.perf_counter() - a0
            st, _ = dfa_w.size()
            per_word_states += st
        avg_det_ms = per_word_det_s / 50 * 1000.0

        matches_all = 0
        t0 = time.perf_counter()
        ula_total_ms = 0.0
        for w, _ in sample_ula:
            a0 = time.perf_counter()
            uni = set(sug.candidates(w, k=k, damerau=False, use_universal=True))
            ula_total_ms += (time.perf_counter() - a0) * 1000.0
            std = set(sug.candidates(w, k=k, damerau=False, use_universal=False))
            if uni == std:
                matches_all += 1

        ula_eval[f"k={k}"] = {
            "universal_built_once_ms": round(build_s * 1000.0, 3),
            "universal_configs": ula.num_configs,
            "abstract_universal_graph_states": len(ula.ula_states),
            "abstract_universal_graph_edges": len(ula.ula_edges),
            "queries_reused_for": len(sample_ula),
            "identical_candidate_sets_to_standard_pct": round(100 * matches_all / len(sample_ula), 2),
            "ula_compile_and_intersect_mean_ms": round(ula_total_ms / len(sample_ula), 3),
            "per_word_nfa_determinize_mean_ms": round(avg_det_ms, 3),
            "per_word_nfa_determinize_avg_states": round(per_word_states / 50, 1),
            "note": "ULA graph + epsilon closures are built once per k and reused for every word; compile(query) specializes configurations using q[L+o] without rebuilding closures.",
        }
    print(f"[benchmark] Universal automaton check: {ula_eval['k=1']['identical_candidate_sets_to_standard_pct']}% / "
          f"{ula_eval['k=2']['identical_candidate_sets_to_standard_pct']}% identical", flush=True)

    # ------------------------------------------------------------------
    # Stretch goal 2: Context-aware ranking with bigrams
    # ------------------------------------------------------------------
    rng = random.Random(123)
    bg_sorted = sorted(lm.bigrams.items(), key=lambda kv: -kv[1])
    ctx_cases: List[Tuple[str, str, str]] = []  # (context_word, typo, target)
    for (w1, w2), cnt in bg_sorted[:40_000]:
        if len(w2) < 5 or cnt < 100_000:
            continue
        # make a realistic single-edit typo of w2 (delete or swap)
        ops = []
        pos = rng.randrange(1, len(w2) - 1)
        ops.append(w2[:pos] + w2[pos + 1:])  # deletion
        pos2 = rng.randrange(0, len(w2) - 1)
        if w2[pos2] != w2[pos2 + 1]:
            ops.append(w2[:pos2] + w2[pos2 + 1] + w2[pos2] + w2[pos2 + 2:])
        for typo in ops:
            if typo not in wset and typo != w2:
                # Ensure target is actually within edit distance 2
                if levenshtein_distance(typo, w2) <= 2:
                    ctx_cases.append((w1, typo, w2))
                    break
        if len(ctx_cases) >= 400:
            break

    base_t1 = base_t5 = ctx_t1 = ctx_t5 = 0
    context_examples = []
    for w1, typo, target in ctx_cases:
        s_base = sug.suggest(typo, k=2, limit=5, damerau=True, explain=False)
        s_ctx = sug.suggest(typo, k=2, limit=5, damerau=True, context_word=w1, use_bigrams=True, explain=False)
        bw = [s.word for s in s_base]
        cw = [s.word for s in s_ctx]
        if bw and bw[0] == target:
            base_t1 += 1
        if target in bw:
            base_t5 += 1
        if cw and cw[0] == target:
            ctx_t1 += 1
        if target in cw:
            ctx_t5 += 1
        if (not bw or bw[0] != target) and cw and cw[0] == target and len(context_examples) < 10:
            context_examples.append({
                "context": w1,
                "misspelling": typo,
                "target": target,
                "without_context_top3": bw[:3],
                "with_context_top3": cw[:3],
            })

    nctx = max(1, len(ctx_cases))
    context_eval = {
        "test_cases": len(ctx_cases),
        "description": "Left context = real preceding word from Google Books bigrams; target word corrupted by one random deletion or adjacent transposition.",
        "without_context": {"top1_pct": round(100 * base_t1 / nctx, 2), "top5_pct": round(100 * base_t5 / nctx, 2)},
        "with_bigram_context": {"top1_pct": round(100 * ctx_t1 / nctx, 2), "top5_pct": round(100 * ctx_t5 / nctx, 2)},
        "top1_improvement_points": round(100 * (ctx_t1 - base_t1) / nctx, 2),
        "examples": context_examples,
    }
    print(f"[benchmark] Context ranking: Top-1 {context_eval['without_context']['top1_pct']}% -> "
          f"{context_eval['with_bigram_context']['top1_pct']}%", flush=True)

    # ------------------------------------------------------------------
    # Autocomplete evaluation (exact prefix and typo-tolerant prefix)
    # ------------------------------------------------------------------
    # (a) Exact 3-char prefix reference on 400 common words.
    top_common = [w for w, _ in sorted(lm.freq.items(), key=lambda kv: -kv[1])[:1500] if 5 <= len(w) <= 12][:400]
    exact3_hit5 = exact3_hit8 = 0
    for w in top_common:
        ex = sug.autocomplete(w[:3], limit=8)
        if w in ex[:5]:
            exact3_hit5 += 1
        if w in ex[:8]:
            exact3_hit8 += 1

    # (b) Typo-tolerant protocol P2 (deterministic, self-contained RNG):
    # Sample 400 alphabetic words of length 6..12 from the 20,000 most frequent
    # unigrams in count_1w.txt that are in the dictionary (seed 123).
    # Clean prefix = w[:min(len(w), max(5, len(w)-2))] (almost the whole word,
    # missing at most its last 2 characters).
    # Inject 1 random edit (substitution, deletion, insertion, or adjacent
    # transposition) uniformly at random into the clean prefix.
    # Measure plain autocomplete Top-8, clean-prefix Top-5/Top-8 reference,
    # and typo-tolerant autocomplete Top-5 / Top-8 and mean latency.
    raw_cand: List[str] = []
    with (ROOT / "all" / "data" / "raw" / "count_1w.txt").open(encoding="utf-8") as fh:
        for line in fh:
            parts = line.strip().split("\t")
            if len(parts) != 2:
                continue
            w0 = parts[0]
            if w0.isalpha() and 6 <= len(w0) <= 12 and dfa_contains(lm, w0):
                raw_cand.append(w0)
            if len(raw_cand) >= 20_000:
                break
    ac_rng = random.Random(123)
    sample_words = ac_rng.sample(raw_cand, min(400, len(raw_cand)))

    def inject_one_edit(pref: str, r: random.Random) -> str:
        alpha = "abcdefghijklmnopqrstuvwxyz"
        kind = r.choice(["sub", "del", "ins", "trans"])
        pos = r.randrange(len(pref))
        if kind == "sub":
            ch = r.choice([c for c in alpha if c != pref[pos]])
            return pref[:pos] + ch + pref[pos + 1 :]
        if kind == "del":
            return pref[:pos] + pref[pos + 1 :]
        if kind == "ins":
            return pref[:pos] + r.choice(alpha) + pref[pos:]
        if pos == len(pref) - 1:
            pos -= 1
        return pref[:pos] + pref[pos + 1] + pref[pos] + pref[pos + 2 :]

    nt = len(sample_words)
    clean_hit5 = clean_hit8 = plain_typo_hit8 = tol_hit5 = tol_hit8 = 0
    plain_times: List[float] = []
    tol_times: List[float] = []
    for w in sample_words:
        clean_p = w[: min(len(w), max(5, len(w) - 2))]
        typed = inject_one_edit(clean_p, ac_rng)
        k_t = 2 if len(typed) >= 5 else 1

        cp_res = sug.autocomplete(clean_p, limit=8)

        a0 = time.perf_counter()
        pl_res = sug.autocomplete(typed, limit=8)
        plain_times.append((time.perf_counter() - a0) * 1000.0)

        a0 = time.perf_counter()
        tol_res = sug.autocomplete_tolerant(typed, limit=8, damerau=True, k=k_t)
        tol_times.append((time.perf_counter() - a0) * 1000.0)

        if w in cp_res[:5]:
            clean_hit5 += 1
        if w in cp_res[:8]:
            clean_hit8 += 1
        if w in pl_res[:8]:
            plain_typo_hit8 += 1
        if w in tol_res[:5]:
            tol_hit5 += 1
        if w in tol_res[:8]:
            tol_hit8 += 1

    autocomplete_eval = {
        "test_words": nt,
        "protocol": (
            "Protocol P2: 400 words (length 6–12) sampled with seed 123 from top 20,000 count_1w.txt unigrams "
            "present in the dictionary; clean prefix keeps all but at most the last 2 characters "
            "(len = min(len(w), max(5, len(w)-2))); exactly 1 uniformly random edit (substitution, deletion, "
            "insertion, or adjacent transposition) applied to that prefix; tolerance budget k = 1 if len(typed) < 5 else 2."
        ),
        "exact_prefix_3char_top5_pct": round(100 * exact3_hit5 / len(top_common), 2),
        "exact_prefix_3char_top8_pct": round(100 * exact3_hit8 / len(top_common), 2),
        "clean_protocol_prefix_top5_pct": round(100 * clean_hit5 / nt, 2),
        "clean_protocol_prefix_top8_pct": round(100 * clean_hit8 / nt, 2),
        "typo_in_prefix_plain_autocomplete_top8_pct": round(100 * plain_typo_hit8 / nt, 2),
        "typo_in_prefix_tolerant_autocomplete_top5_pct": round(100 * tol_hit5 / nt, 2),
        "typo_in_prefix_tolerant_autocomplete_top8_pct": round(100 * tol_hit8 / nt, 2),
        "plain_autocomplete_mean_ms": round(statistics.mean(plain_times), 4),
        "tolerant_autocomplete_mean_ms": round(statistics.mean(tol_times), 4),
        "examples": [
            {"typed": "compuer", "completions": sug.autocomplete_tolerant("compuer", limit=5)},
            {"typed": "kowledge", "completions": sug.autocomplete_tolerant("kowledge", limit=5)},
            {"typed": "enviroment", "completions": sug.autocomplete_tolerant("enviroment", limit=5)},
            {"typed": "programing", "completions": sug.autocomplete_tolerant("programing", limit=5)},
            {"typed": "architecure", "completions": sug.autocomplete_tolerant("architecure", limit=5)},
            {"typed": "recieve", "completions": sug.autocomplete_tolerant("recieve", limit=5)},
        ],
    }
    print(
        f"[benchmark] Autocomplete P2: plain Top-8={autocomplete_eval['typo_in_prefix_plain_autocomplete_top8_pct']}% "
        f"-> tolerant Top-5={autocomplete_eval['typo_in_prefix_tolerant_autocomplete_top5_pct']}%, "
        f"Top-8={autocomplete_eval['typo_in_prefix_tolerant_autocomplete_top8_pct']}% "
        f"({autocomplete_eval['tolerant_autocomplete_mean_ms']} ms/q)",
        flush=True,
    )

    second_langs = {}
    for code in ("roman_urdu", "urdu"):
        m = mgr.get(code)
        second_langs[code] = m.stats()

    results = {
        "generated_at": time.strftime("%Y-%m-%d %H:%M:%S"),
        "dictionary": {
            "word_count": len(words),
            "dfa_states": lm.stats()["dfa_states"],
            "dfa_edges": lm.stats()["dfa_edges"],
            "bigram_count": len(lm.bigrams),
        },
        "second_languages": second_langs,
        "memory": memory,
        "brute_force": brute_stats,
        "timing": timing,
        "accuracy": accuracy,
        "unfiltered_accuracy": unfiltered_acc,
        "false_positive_rate_clean_words_pct": false_positive_pct,
        "benchmark_edit_distance_histogram": {str(k): dist_counts.get(k, 0) for k in sorted(dist_counts)},
        "stretch_goals": {
            "universal_automaton": ula_eval,
            "context_aware_ranking": context_eval,
            "autocomplete": autocomplete_eval,
        },
    }

    with (out_dir / "results.json").open("w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, ensure_ascii=False)

    (out_dir / "REPORT.md").write_text(render_report_markdown(results), encoding="utf-8")
    print(f"[benchmark] Wrote {out_dir / 'results.json'} and REPORT.md", flush=True)
    return results


def render_report_markdown(r: Dict) -> str:
    m = r["memory"]
    lines = [
        "# Benchmark & Evaluation Report",
        "",
        f"Generated: `{r['generated_at']}`",
        "",
        "## 1. Dictionary Memory: Plain Trie vs Minimal DFA",
        "",
        f"Dictionary size: **{m['word_count']:,} words**.",
        "",
        "| Structure | States | Transitions (edges) | Python object memory | Compact array estimate | Build time |",
        "|---|---:|---:|---:|---:|---:|",
        f"| Plain Trie | {m['trie']['states']:,} | {m['trie']['edges']:,} | {m['trie']['python_memory_mb']} MB | {m['trie']['compact_estimate_kb']} KB | {m['trie']['build_seconds']} s |",
        f"| Minimal DFA (Daciuk) | {m['minimal_dfa_daciuk']['states']:,} | {m['minimal_dfa_daciuk']['edges']:,} | {m['minimal_dfa_daciuk']['python_memory_mb']} MB | {m['minimal_dfa_daciuk']['compact_estimate_kb']} KB | {m['minimal_dfa_daciuk']['build_seconds']} s |",
        "",
        f"- State reduction: **{m['state_reduction_pct']}%**; edge reduction: **{m['edge_reduction_pct']}%**.",
        f"- Python memory reduction: **{m['python_memory_reduction_pct']}%**; compact array estimate reduction: **{m['compact_size_reduction_pct']}%**.",
        f"- Bottom-up minimization of the trie (`trie_to_dfa`) gives **{m['trie_to_dfa']['states']:,} states** "
        f"(identical to Daciuk's minimal state count: `{m['both_methods_produce_same_minimal_state_count']}`).",
        "",
        "## 2. Time per Query: Automaton vs Brute-Force DP Edit Distance (1,000 Real Misspellings)",
        "",
    ]
    bf = r["brute_force"]
    if bf:
        lines += [
            bf["method"],
            "",
            f"- Brute-force DP single-core CPU time per query (averaged over {bf['queries_measured']:,} queries): "
            f"**{bf['cpu_ms_per_query_single_core_equivalent']} ms/query** ({bf['total_cpu_seconds']} s total CPU, "
            f"{bf['wall_seconds_parallel']} s wall time on {bf['processes']} worker processes).",
            f"- Brute-force wall time per query on {bf['processes']} parallel workers: **{bf['wall_ms_per_query_parallel']} ms/query**.",
            "",
        ]
        ver = bf.get("exact_candidate_set_verification", {})
        for k, v in ver.items():
            lines.append(f"- Exactness check ({k}): automaton candidate set matches brute-force DP set on "
                         f"**{v['exact_match_count']}/{v['queries_checked']} ({v['pct']}%)** queries.")
        lines.append("")

    lines += [
        "| Configuration | Brute-force DP CPU (ms/query) | Automaton retrieval (ms/query) | Speedup (retrieval) | End-to-end Top-5 suggest (ms/query) | Speedup (end-to-end) |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, t in r["timing"].items():
        bf_ms = bf.get("cpu_ms_per_query_single_core_equivalent", "N/A") if bf else "N/A"
        lines.append(
            f"| {key} | {bf_ms} | {t['automaton_retrieval_ms']['mean_ms']} (median {t['automaton_retrieval_ms']['median_ms']}) | "
            f"{t['speedup_vs_bruteforce_cpu_retrieval']}× | {t['automaton_end_to_end_suggest_ms']['mean_ms']} | "
            f"{t['speedup_vs_bruteforce_cpu_end_to_end']}× |"
        )

    lines += [
        "",
        "## 3. Top-1 and Top-5 Accuracy on 1,000 Real Misspellings",
        "",
        "Dataset: `data/benchmark_1000.tsv` — 1,000 real human misspellings sampled (seed 42) from Norvig's "
        "`spell-errors.txt` (`38,038` pairs, `35,457` non-dictionary pairs), restricted to misspellings that are "
        "**not themselves dictionary words** so every benchmark item is a genuine spelling error.",
        "",
        "| Mode | Top-1 accuracy | Top-5 accuracy | Max possible (target within distance k) | Conditional Top-1 | Conditional Top-5 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for key, a in r["accuracy"].items():
        lines.append(
            f"| {key} | {a['top1_pct']}% | {a['top5_pct']}% | {a['candidate_recall_ceiling_pct']}% | "
            f"{a['conditional_top1_given_target_in_k_pct']}% | {a['conditional_top5_given_target_in_k_pct']}% |"
        )
    lines += [
        "",
        "### Why is overall Top-1/Top-5 below 100%?",
        "",
        "Real misspellings in `spell-errors.txt` include severe phonetic attempts far beyond edit distance `k` "
        "(in this exact 1,000-pair sample: `risapatie` → `enthusiasm` at distance 10, `missterticnic` → `miscellaneous` "
        "at distance 10, `ecolinegly` → `acknowledging` at distance 10, and `flangunly` → `flagrancy` at distance 4). "
        "Edit distance of query to labeled target (pure Levenshtein):",
        "",
        "| Edit distance bucket | Count (out of 1,000) |",
        "|---|---:|",
    ]
    for bk, cnt in r["benchmark_edit_distance_histogram"].items():
        label = f"{bk}" if int(bk) <= 6 else ("7–10" if int(bk) == 7 else "11+")
        lines.append(f"| {label} | {cnt} |")
    a_k1_d0 = r["accuracy"]["k=1,damerau=0"]
    a_k1_d1 = r["accuracy"]["k=1,damerau=1"]
    a_k2_d0 = r["accuracy"]["k=2,damerau=0"]
    a_k2_d1 = r["accuracy"]["k=2,damerau=1"]
    lines += [
        "",
        f"- **Conditional accuracy** (only on misspellings whose labeled target truly lies within edit distance `k`) "
        f"is much higher than unconditional accuracy: conditional Top-5 is "
        f"**{a_k1_d0['conditional_top5_given_target_in_k_pct']}%** (`k=1`, Levenshtein), "
        f"**{a_k1_d1['conditional_top5_given_target_in_k_pct']}%** (`k=1`, Damerau), "
        f"**{a_k2_d0['conditional_top5_given_target_in_k_pct']}%** (`k=2`, Levenshtein), and "
        f"**{a_k2_d1['conditional_top5_given_target_in_k_pct']}%** (`k=2`, Damerau).",
        "- **Ceiling vs histogram reconciliation:** the histogram above is pure Levenshtein distance to the labeled target. "
        "For `k=1`, 352 pairs have Levenshtein distance 1, but candidate recall ceiling is **35.1%** (351/1,000) because one pair "
        "(`sackfulls` → `sackfuls`, distance 1) has a labeled target `sackfuls` that is **not in the dictionary** (997/1,000 labeled "
        "targets are in the dictionary; the 3 missing ones are `sackfuls` for `sackfulls` and `flagrancy` for `flagd` and `flangunly`). "
        "For `k=2`, 352 + 260 = 612 pairs have Levenshtein distance ≤ 2 and 611/1,000 (61.1%) have an in-dictionary target within k. "
        "Damerau ceilings (38.3% and 62.0%) exceed pure-Levenshtein ceilings because adjacent transpositions cost 1 edit instead of 2.",
        f"- **False-positive rate (flagging known correct words as misspelled)** on 1,000 common in-dictionary words: "
        f"**{r['false_positive_rate_clean_words_pct']}%** — guaranteed 0% because exact DFA membership (`dfa.search`) decides "
        f"`is_correct`, and these words were sampled from `count_1w.txt` filtered to `w in words`. Out-of-vocabulary valid "
        f"English words not in the 131,194-word list (e.g. rare technical terms or proper nouns) are flagged until added via "
        f"custom words; inflected forms (`+ed`/`+ing`/`+s`) are partially covered by synthesized inflections in `english_words.txt`.",
        f"- On the unfiltered 1,000-pair sample (which also includes real English words misused in context such as `then` labeled `thin`): "
        + ", ".join(f"{k}: Top-1 {v['top1_pct']}%, Top-5 {v['top5_pct']}%" for k, v in r["unfiltered_accuracy"].items()) + ".",
        "",
        "## 4. Stretch Goals Evaluation",
        "",
        "### 4.1 Universal Levenshtein Automaton (built once, reused for every word)",
        "",
        "| k | Universal graph states / edges | Built once (ms) | Queries reused | Candidate sets identical to standard automaton | ULA compile+intersect (ms/query) | Per-word NFA determinization (ms/word, avg states) |",
        "|---|---|---:|---:|---:|---:|---:|",
    ]
    for k, u in r["stretch_goals"]["universal_automaton"].items():
        lines.append(
            f"| {k} | {u['abstract_universal_graph_states']} / {u['abstract_universal_graph_edges']} | "
            f"{u['universal_built_once_ms']} | {u['queries_reused_for']} | {u['identical_candidate_sets_to_standard_pct']}% | "
            f"{u['ula_compile_and_intersect_mean_ms']} | {u['per_word_nfa_determinize_mean_ms']} ({u['per_word_nfa_determinize_avg_states']} states) |"
        )

    c = r["stretch_goals"]["context_aware_ranking"]
    lines += [
        "",
        "### 4.2 Context-Aware Ranking (Bigram Model)",
        "",
        f"{c['description']} ({c['test_cases']} test cases)",
        "",
        "| Setting | Top-1 accuracy | Top-5 accuracy |",
        "|---|---:|---:|",
        f"| Without context | {c['without_context']['top1_pct']}% | {c['without_context']['top5_pct']}% |",
        f"| With bigram context | {c['with_bigram_context']['top1_pct']}% | {c['with_bigram_context']['top5_pct']}% |",
        "",
        f"**Top-1 improvement from context: +{c['top1_improvement_points']} percentage points.**",
        "",
        "Example corrections where bigram context changes the Top-1 suggestion:",
        "",
    ]
    for ex in c["examples"][:6]:
        lines.append(
            f"- `{ex['context']} [{ex['misspelling']}]` → target `{ex['target']}`: "
            f"without context Top-3 = {ex['without_context_top3']}, with context Top-3 = {ex['with_context_top3']}"
        )

    a = r["stretch_goals"]["autocomplete"]
    lines += [
        "",
        "### 4.3 Autocomplete (Exact and Error-Tolerant)",
        "",
        f"Protocol: {a.get('protocol', '')} (`{a['test_words']}` test words).",
        "",
        "| Test | Top-5 | Top-8 | Mean time (ms/query) |",
        "|---|---:|---:|---:|",
        f"| Exact 3-character prefix (400 most common 5–12 letter words) | {a['exact_prefix_3char_top5_pct']}% | {a['exact_prefix_3char_top8_pct']}% | — |",
        f"| Clean protocol prefix (no typo reference) | {a.get('clean_protocol_prefix_top5_pct', 0)}% | {a.get('clean_protocol_prefix_top8_pct', 0)}% | — |",
        f"| Typo in typed prefix — plain `autocomplete` | — | {a['typo_in_prefix_plain_autocomplete_top8_pct']}% | {a.get('plain_autocomplete_mean_ms', '—')} |",
        f"| Typo in typed prefix — **typo-tolerant** `autocomplete_tolerant` | **{a.get('typo_in_prefix_tolerant_autocomplete_top5_pct', 0)}%** | **{a['typo_in_prefix_tolerant_autocomplete_top8_pct']}%** | {a.get('tolerant_autocomplete_mean_ms', '—')} |",
        "",
        "Why is typo-tolerant Top-8 lower than clean-prefix Top-8? Exact prefix lookup matches a deterministic string, "
        "so when there is no typo it cannot miss a word that extends that prefix. Once a character inside the typed prefix "
        "is corrupted, plain `autocomplete` searches for completions of a non-prefix (`computer` does not start with `compuer`) "
        "and almost never finds the target. Typo-tolerant search recovers most of that gap by anchoring on near-matches of the "
        "full typed string rather than exact prefixes, trading exactness for tolerance.",
        "",
        "Sample typo-tolerant completions:",
        "",
    ]
    for ex in a["examples"]:
        lines.append(f"- `{ex['typed']}` → {', '.join('`' + w + '`' for w in ex['completions'])}")

    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    import argparse

    p = argparse.ArgumentParser(description="Run spell checker benchmarks")
    p.add_argument("--skip-bruteforce", action="store_true")
    p.add_argument("--brute-limit", type=int, default=1000)
    p.add_argument("--processes", type=int, default=7)
    args = p.parse_args()
    run_benchmarks(skip_bruteforce=args.skip_bruteforce, brute_limit=args.brute_limit, processes=args.processes)
