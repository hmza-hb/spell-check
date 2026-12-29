# Evaluation Methodology and Results

This document explains **how every benchmark number was produced**, reports the full measured results from the committed `benchmark_results/results.json`, and analyzes both strengths and limitations honestly (recall ceilings, out-of-vocabulary targets, brute-force vs end-to-end timing semantics, ULA comparison scope, frequency-prior quirks, and what the false-positive metric does and does not measure).

**Source of truth for all numbers below:** `benchmark_results/results.json` (generated `2026-12-29 21:12:33`) and the matching human-readable summary `benchmark_results/REPORT.md`. Nothing in this file is a placeholder or a dry-run number.

---

## 1. Reproducing the Benchmarks and Environment

### Commands
From the repository root (Python 3.10+; zero third-party packages required):
```bash
# Full benchmark suite (default: 1000 brute-force queries, 7 worker processes)
python3 -m spellcheck.benchmark
# or equivalently:
python3 cli.py benchmark --processes 7 --brute-limit 1000

# Skip brute-force DP entirely (recomputes memory, automaton timings, accuracy, stretch goals fast)
python3 cli.py benchmark --skip-bruteforce

# Subsample brute force / change worker count
python3 cli.py benchmark --brute-limit 100 --processes 4
```
Module flags (`spellcheck/benchmark.py` CLI `__main__` and `cli.py benchmark`) are `--processes` (default 7), `--brute-limit` (default 1000), and `--skip-bruteforce`. Outputs are written to `benchmark_results/results.json` and `benchmark_results/REPORT.md` (or `--out-dir` if calling `run_benchmarks(out_dir=...)` from Python).

### Brute-force cache (`benchmark_results/bf_cache.json`)
Brute-force DP over 1,000 misspellings × 131,194 words is intentionally expensive (~46.8 CPU-minutes). To make re-running analysis cheap without changing brute-force numbers:
- After the brute-force process pool finishes, `run_benchmarks` immediately writes `benchmark_results/bf_cache.json` containing `queries`, `word_count`, `total_cpu`, `wall_s`, and the full distance≤2 match maps `maps` (`benchmark.py:232–235`).
- On subsequent runs, if `bf_cache.json` exists and its `queries` equals `len(benchmark_pairs[:brute_limit])` and `word_count` equals `len(words)` (`131,194`), it **reuses both the candidate maps and the cached `total_cpu` / `wall_s` brute-force timings** (`benchmark.py:202–216`) and logs:
  `[benchmark] Reusing cached brute-force DP results for 1000 queries (delete .../bf_cache.json to force re-measurement).`
- Therefore, in the committed run (`2026-12-29 21:12:33`), brute-force CPU/wall times and brute-force match sets come from the original full cold brute-force computation on this machine, while **all automaton timings, accuracies, ULA, context, and autocomplete numbers were freshly re-measured** in that run (fresh P2 autocomplete code included). Accuracy and candidate-set values are deterministic; only wall-clock timings vary slightly run to run.
- `bf_cache.json` (~1.1 MB) is **git-ignored** (`.gitignore`) and not committed. Delete it to force a cold brute-force re-measurement. `--skip-bruteforce` skips both brute-force computation and cache reading, in which case `brute_force` in `results.json` is `{}` and speedup fields are `null` (so use the committed file or run without `--skip-bruteforce` for full tables).

### Hardware and software environment
- **CPU:** Intel(R) Core(TM) i7-7820HQ @ 2.90GHz (4 physical cores / 8 logical CPUs; `os.cpu_count() == 8`).
- **OS:** Linux x86_64 (`Linux-7.3.6-17-omarchy-x86_64-with-glibc2.44`).
- **Interpreter:** CPython **3.14.7** (`[Clang 22.1.3]`), pure Python standard library only.
- **Model loading at benchmark start:** `LanguageManager(DATA)` loads English `LanguageModel`; `build_seconds` (time for `load_words` + `set(words)` + `build_dfa`) is ~0.9 s on this machine. Mean English dictionary word length is **8.0405 characters** (`131,194` words, `52,721` minimal DFA states, `124,940` edges, `138,076` loaded distinct bigram keys).
- Benchmark timing loops run on the main Python process (single-threaded automaton queries, normal GC enabled — `gc.collect()` is only called between trie and DFA construction in `measure_memory`). Brute force uses `multiprocessing.Pool` with `processes=7`, `imap_unordered(..., chunksize=4)` (`benchmark.py:223–224`).

---

## 2. Evaluation Datasets and Provenance

All real misspelling pairs come from Norvig's `spell-errors.txt` (`all/data/raw/spell-errors.txt`, **7,841** lines of `correct: miss1, miss2, ...`), parsed deterministically by `parse_spell_errors` in `scripts/prepare_data.py:56–80`:
- Lowercases headwords and comma-separated misspellings, strips `*...` frequency annotations (e.g. `fore*5`), skips empty/non-`isalpha()` tokens and pairs where `w == correct`, and deduplicates `(wrong, correct)` pairs preserving order.
- Result: **38,038 unique `(wrong, correct)` pairs** saved to `data/spell_errors.tsv`.

`prepare_data.py:215–234` then creates three fixed benchmark files using a single `rng = random.Random(42)` stream (verified directly against committed files):

| File | Size | Construction & verified composition |
|---|---:|---|
| `data/spell_errors.tsv` | 38,038 pairs | All unique `(wrong, correct)` pairs. **35,457** have `wrong` **not** in the 131,194-word English dictionary (`non_dict_pairs`). |
| `data/benchmark_1000.tsv` | **1,000 pairs** | `rng.sample(non_dict_pairs, 1000)` — first draw from seed 42. Every query `w` is guaranteed **not** to be in the dictionary, so `is_correct(w)` is `False` and `suggest` never returns `[]` via the correct-word short-circuit. **997/1,000** labeled targets `c` are in the dictionary; the **3** out-of-dictionary targets are `sackfuls` (for `sackfulls`) and `flagrancy` (for `flagd` and `flangunly`). |
| `data/benchmark_1000_unfiltered.tsv` | **1,000 pairs** | `rng.sample(pairs, 1000)` — second draw continuing seed 42 from **all 38,038** pairs (including real-word confusions). **86** pairs have `wrong` itself in the dictionary; **909** have both `wrong ∉ dict` and `correct ∈ dict` ("fully eligible"); overlaps 25 pairs with `benchmark_1000.tsv`. |
| `data/benchmark_clean_words.txt` | **1,000 words** | Top 1,000 `count_1w.txt` unigrams (sorted by descending count, from first 250,000 lines) filtered to `w in words`. All 1,000 are in the dictionary by construction. |

`run_benchmarks` reads these committed files directly (`benchmark.py:175–185`) — benchmark inputs never change between runs.

---

## 3. Required Evaluation #3 — Memory: Plain Trie vs Minimal DFA

### Method (`measure_memory`, `benchmark.py:104–158`)
1. Build `Trie(words)` from all 131,194 sorted words; count states/edges and compute `Trie.memory_bytes()`.
2. Minimize that trie bottom-up (`trie_to_dfa`) as an independent **minimality oracle**; record state/edge counts; `del` trie and minimized copy and `gc.collect()` to free RAM before building Daciuk's DFA.
3. Build Daciuk's incremental minimal DFA `build_dfa(words)` fresh (timed separately from the `LanguageModel`'s earlier load), count states/edges and `DFA.memory_bytes()`.

**How memory is measured (read this before comparing numbers to other tools):**
- `python_memory_bytes` is an **approximate Python object-graph footprint** computed with `sys.getsizeof`, **not OS RSS**:
  - `Trie.memory_bytes()` (`dictionary.py:60`) sums `sys.getsizeof` of the trie object plus each unique `Node` (deduplicated by `id`), its `next` dict, and each character `str` key object (character strings are small/interned in CPython so this sums the per-character header size per edge).
  - `DFA.memory_bytes()` (`dictionary.py:130`) sums `sys.getsizeof` of the DFA object, `delta` list, `finals` set, `start` int, every per-state `dict` row, every `(char_str, state_id_int)` key/value, and each member of `finals`. Python ints > 256 and per-state dict headers dominate.
  - `python_memory_mb` in `results.json` is `bytes / (1024*1024)` (**MiB**, labeled `MB` by convention in `REPORT.md`). Decimal MB (`bytes / 1e6`) is also given below for clarity.
- **Compact array estimate:** `estimate_compact_dfa_bytes(states, edges) = states * 5 + edges * 8` (`dictionary.py:216–221`): 4 B state-edge offset + 1 B final/flags byte per state; 4 B UTF-32 codepoint + 4 B target state id per transition.

### Measured English results (131,194 words)

| Structure | States | Edges | Python object bytes | Python memory (MiB / MB) | Compact estimate | Compact KiB | Build time (s) |
|---|---:|---:|---:|---:|---:|---:|---:|
| Plain Trie | 305,257 | 305,256 | 72,693,480 | 69.33 MiB / 72.69 MB | 3,968,333 B | 3,875.3 KiB | 0.47 |
| Minimal DFA (`trie_to_dfa` bottom-up oracle) | 52,721 | 124,940 | — | — | — | — | — |
| **Minimal DFA (Daciuk `build_dfa`)** | **52,721** | **124,940** | **20,330,060** | **19.39 MiB / 20.33 MB** | **1,263,125 B** | **1,233.5 KiB** | **0.795** |

| Reduction metric | Value |
|---|---:|
| State reduction | **82.73%** |
| Edge reduction | **59.07%** |
| Python object memory reduction | **72.03%** |
| Compact array estimate reduction | **68.17%** |
| `trie_to_dfa` states == Daciuk states | `52,721 == 52,721` → **`true`** (`both_methods_produce_same_minimal_state_count: true`) |

Notes:
- Both minimization methods produce the exact same minimal state and edge counts (`52,721` / `124,940`), confirming Daciuk's incremental construction builds the true minimal acyclic DFA on 100k+ words (also unit-tested on random sets and known minimal state counts in `tests/test_dictionary.py`).
- The minimal DFA has more edges per state (2.37 avg out-degree, 124,940 edges) than a trie (tree with `S-1` edges) because suffix subtrees merge into shared DAG states with multiple incoming transitions — which is exactly where the 82.73% state saving comes from.
- Build time for Daciuk (`0.795 s`) is modestly higher than plain trie insertion (`0.47 s`) because of equivalence-class hashing (`signature(node)`) and `replace`/register bookkeeping. (`LanguageModel.build_seconds` measured at server startup was `0.893 s` because it also times file reading via `load_words` and building `set(words)`.)

### Trie vs Minimal DFA across all three languages (`LanguageModel.memory_comparison()`, live verified)

`POST /api/memory` and `cli.py stats --memory` run this same comparison per language (API omits build times and compact-reduction fields; `results.json` includes full English fields):

| Language | Words | Trie states / edges | Minimal DFA states / edges | Trie RAM (MiB) → DFA RAM (MiB) | RAM reduction | State reduction | Edge reduction | Compact KiB (trie → DFA) | Compact reduction | `trie_to_dfa` match |
|---|---:|---|---|---|---|---:|---:|---:|---:|---|
| English (`en`) | 131,194 | 305,257 / 305,256 | 52,721 / 124,940 | 69.33 → 19.39 | **72.03%** | **82.73%** | **59.07%** | 3,875.3 → 1,233.5 | **68.17%** | ✅ (52,721 / 124,940) |
| Roman-Urdu (`roman_urdu`) | 6,185 | 8,310 / 8,309 | 1,221 / 2,692 | 1.73 → 0.43 | **75.33%** | **85.31%** | **67.60%** | 105.5 → 27.0 | **74.41%** | ✅ (1,221 / 2,692) |
| Urdu (`urdu`) | 9,807 | 17,252 / 17,251 | 683 / 1,976 | 3.84 → 0.32 | **91.75%** | **96.04%** | **88.55%** | 219.0 → 18.8 | **91.43%** | ✅ (683 / 1,976) |

Exact byte counts for Roman-Urdu: trie `1,812,026 B` (`8,310` st, compact `108,022 B`) vs DFA `446,948 B` (`1,221` st, compact `27,641 B`); Urdu: trie `4,022,668 B` (`17,252` st, compact `224,268 B`) vs DFA `331,796 B` (`683` st, compact `19,223 B`). Urdu compresses especially well (96.04% fewer states) because 9,807 words generated by productive suffixation share short roots and suffix patterns heavily.

---

## 4. Required Evaluation #1 — Time per Query vs Brute-Force DP

### 4.1 Brute-force baseline protocol (`_bf_one`, `benchmark.py:59–87`)
For each of the 1,000 queries `q` (first 1,000 of `benchmark_1000.tsv`, i.e. all of them):
- Worker scans **every one** of the **131,194** dictionary words.
- Applies the exact O(1) length filter `abs(m - n) <= 2` (constant `2` in code — exact for both `k=1` and `k=2` because edit distance `>= |m - n|` for both Levenshtein and OSA). *(Note: the `method` string in `results.json` writes `<=k` as a formula description; the literal Python constant in `benchmark.py:74` is `2`, which is what makes one scan valid for both budgets.)*
- For length-compatible words, runs pure **two-row Levenshtein dynamic programming** in Python lists (`benchmark.py:76–83`) with no band pruning — full `(m+1)` row per character of `q`.
- Keeps `(word, d)` for all `d <= 2` and returns them with `cpu = time.process_time() - t0`.
- `mp.Pool(processes=7)` processes queries via `imap_unordered(..., chunksize=4)`. Because each query returns matches up to distance 2, both `k=1` and `k=2` threshold the **same** brute-force scan (`d <= k`, `benchmark.py:296`).

### 4.2 Brute-force measured cost

| Metric | Value |
|---|---:|
| Queries measured | 1,000 |
| Dictionary words per query | 131,194 |
| Total brute-force CPU time (`sum` of worker `process_time()`) | **2,806.28 s** (~46.77 CPU-minutes) |
| Brute-force wall time on 7 worker processes | **480.06 s** (8.00 min) |
| **Brute-force CPU ms per query (single-core equivalent)** | **2,806.277 ms/query** |
| Brute-force parallel wall ms per query (7 workers) | **480.058 ms/query** |

Why we use single-core CPU ms/query for speedup ratios: `cpu_ms_per_query_single_core_equivalent` sums CPU seconds actually burned on cores per query, independent of how many workers ran in parallel or OS scheduling jitter. Comparing it against our **single-threaded** automaton mean wall time (ms/query) is conservative (it does not divide by 7 to claim a 7× advantage for brute force — it compares one automaton core against one brute-force core).

### 4.3 Automaton timing protocol (`benchmark.py:251–325`)
For each configuration `(k, damerau)` in `(1, False), (1, True), (2, False), (2, True)`:
- Iterates all 1,000 `(w, c)` pairs in `benchmark_1000.tsv` on `lm.suggester` (`Suggester` directly; no custom words exist during benchmark).
- **Retrieval time:** times `sug.candidates(w, k=k, damerau=dam)` with `time.perf_counter()` (`Intersector.search`: lockstep Levenshtein row intersection, plus transposition decomposition and exact OSA filter when `damerau=True`).
- **End-to-end suggest time:** immediately after on the same pair, times `sug.suggest(w, k=k, limit=5, damerau=dam, explain=False)` — which runs retrieval *again* internally, scores candidates (`log_freq`, QWERTY `typing_cost`, LCS length `lcs_length`, length penalty, optional bigram boost), sorts by `(-score, distance, word)`, and slices top 5 — **with `explain=False`** (no `edit_steps` backtrace). It also bypasses `LanguageModel.lock` and custom-word overlay merging because the benchmark calls `sug` directly.
- `mean_ms` = `statistics.mean`, `median_ms` = `statistics.median`, `p95_ms` = `sorted(times)[int(len*0.95)]` (index 950 of 1,000), `min_ms`/`max_ms` = extremes (`_timing_stats`, `benchmark.py:90–97`).
- **Speedup (retrieval)** = `2806.277 / automaton_retrieval_mean_ms`; **Speedup (end-to-end)** = `2806.277 / automaton_end_to_end_mean_ms`. Both compare single-core CPU brute force against single-threaded automaton time (the 7-way parallel brute-force wall of `480.058 ms/query` would yield an additional ~3.27× larger ratio if compared against parallel wall — we deliberately report the stricter CPU-time ratio).

### 4.4 Measured speed and exactness results

Brute-force reference for every row: **2,806.277 ms/query** single-core CPU (**480.058 ms/query** parallel wall on 7 processes).

| Mode | Retrieval mean ms | Retrieval median ms | Retrieval p95 ms | Retrieval min–max ms | Speedup (retrieval vs BF CPU) | End-to-end suggest mean ms | End-to-end median ms | End-to-end p95 ms | End-to-end min–max ms | Speedup (end-to-end vs BF CPU) |
|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|
| `k=1,damerau=0` | **1.1519** | 1.0946 | 1.7828 | 0.4397–3.0982 | **2,436.2×** | **1.2673** | 1.1913 | 2.0540 | 0.5218–2.9759 | **2,214.3×** |
| `k=1,damerau=1` | **1.2171** | 1.1279 | 1.9956 | 0.5206–5.0047 | **2,305.8×** | **1.3439** | 1.2308 | 2.3139 | 0.5208–5.1706 | **2,088.2×** |
| `k=2,damerau=0` | **7.2644** | 6.4947 | 12.3559 | 2.8798–23.8029 | **386.3×** | **10.0693** | 8.1627 | 21.3322 | 3.2377–47.0273 | **278.7×** |
| `k=2,damerau=1` | **16.7514** | 14.9907 | 29.3666 | 5.3814–54.7715 | **167.5×** | **19.4053** | 17.8966 | 33.3359 | 5.5912–67.9900 | **144.6×** |

Even compared against brute force's **7-worker parallel wall time** (`480.058 ms/query`), automaton retrieval is **417×** faster at `k=1,damerau=0` (`480.058 / 1.1519`), **394×** at `k=1,damerau=1`, **66.1×** at `k=2,damerau=0`, and **28.7×** at `k=2,damerau=1`.

**Exact candidate-set verification vs brute-force DP (`results.json` → `brute_force.exact_candidate_set_verification`):**

| Mode checked | Queries checked | Exact candidate-set matches | Agreement |
|---|---:|---:|---:|
| `k=1` (`damerau=False` vs pure Levenshtein DP `d <= 1`) | 1,000 | **1,000** | **100.0%** |
| `k=2` (`damerau=False` vs pure Levenshtein DP `d <= 2`) | 1,000 | **1,000** | **100.0%** |

- This proves our lockstep intersection is **not an approximation or heuristic filter**: for every single one of the 1,000 real misspellings it returns the exact same set of dictionary words as scanning all 131,194 words with dynamic programming.
- `damerau=True` candidate sets are intentionally **not** compared to Levenshtein brute force because they include adjacent transpositions at distance 1 (`recieve` → `receive` has Levenshtein distance 2 but OSA distance 1). OSA set exactness is verified in unit tests (`test_row_automaton_standard_and_damerau_exhaustive`, `test_damerau_transposition_vs_pure_levenshtein`, and `damerau_levenshtein_distance` cross-checks).

### 4.5 Why timings scale this way (and UI latency vs benchmark latency)
- **k=1 → k=2 pure Levenshtein:** increasing budget from 1 to 2 expands the band of reachable row values around `|j - i|` and increases maximum candidate length bound `n + k` by 1, so `V_live` (live `(dfa_state, row_id, path)` configurations) grows several-fold → retrieval mean rises from `1.15 ms` to `7.26 ms`.
- **Damerau overhead (`16.75 ms` vs `7.26 ms` retrieval at k=2):** `Intersector.search(damerau=True)` does more than one pass (`search.py:223–242`):
  1. base `lev_words(word, k)`;
  2. for every non-equal adjacent pair (up to `n-1`), `_transposed_variants` builds swapped string `wt` and runs another `lev_words(wt, k-1)` pass (`budget = k - 1`) — so k=1 runs up to `n` `lev_words` passes and k=2 runs `n` additional `lev_words(wt, 1)` passes;
  3. for k=2 it also generates `O(n²)` **two-disjoint-swap** variants (`j >= i+2`) and runs `dfa.search(wt)` membership walks for each (`budget == 0` branch);
  4. finally, it computes **exact full-matrix OSA DP** (`damerau_levenshtein_distance`) from query to **every collected candidate** to filter `d_osa <= k` and set exact reported distances.
  This decomposition guarantees exact OSA retrieval (proof in `ALGORITHMS.md` §5.3), but explains the ~2.3× retrieval cost over pure Levenshtein at k=2.
- **End-to-end vs retrieval gap at k=2 (`10.07 ms` vs `7.26 ms` pure; `19.41 ms` vs `16.75 ms` Damerau):** `Suggester.suggest` scores **every** candidate `cand` in `raw` before slicing top 5 — computing `typing_cost(w, cand)` (keyboard traversal per edit position) and `lcs_length(w, cand)` (an `O(|w|·|cand|)` Python DP for longest common subsequence per candidate) — and sorts them. At k=2 there are many more candidates than at k=1, so per-candidate LCS scoring is the main extra cost (`~2.8 ms` at k=2, only `~0.12 ms` at k=1).
- **Interactive UI latency (`explain=True`) is higher than benchmark `suggest` (`explain=False`):** `/api/suggest` and `check_text` pass `explain=True`, and `Suggester.suggest` computes `edit_steps(w, cand)` (a full DP table + backtrack per candidate) for **all** candidates in `raw` before sorting (`search.py:389`). So in the browser you will see per-word `time_ms` or `query_time_ms` larger than the `1.27–19.41 ms` `explain=False` benchmark numbers above (and k=2 Damerau editor checks with many candidates can take tens of milliseconds per misspelled token — which is still fine for live typing on sentences with only a few errors, because correctly spelled tokens cost only an O(length) DFA walk and `0.0 ms` suggestion time). A clear future optimization is computing `edit_steps` only after slicing top `limit` (`[s for s in sorted[:limit]]`), which would not change ranking at all because `steps` is not used in scoring.

---

## 5. Required Evaluation #2 — Top-1 and Top-5 Accuracy on 1,000 Real Misspellings

### 5.1 Definitions (exact formulas from `benchmark.py:258–314`)
On `data/benchmark_1000.tsv` (`n = 1,000`), with `sug.suggest(w, k=k, limit=5, damerau=dam, explain=False)`:
- **Top-1 accuracy:** `100 * count(ranked[0].word == c) / 1000` (misses with 0 candidates count as failures).
- **Top-5 accuracy:** `100 * count(c in [s.word for s in ranked[:5]]) / 1000`.
- **Candidate recall ceiling (`candidate_recall_ceiling_pct`):** `100 * count(c in cand_sets[i]) / 1000` where `cand_sets[i]` is the full automaton candidate dict from `sug.candidates(w, k, dam)` (before ranking/limiting). This is the empirical fraction of pairs whose labeled target is retrievable within budget `k` — i.e. the maximum possible Top-1 or Top-5 score any ranker over this exact candidate set could achieve.
- **Conditional Top-1 / Top-5 (`conditional_*_given_target_in_k_pct`):** computed over the subset of pairs where `c in cand_sets[i]` (`recall` denominator): `100 * c_top1 / recall` and `100 * c_top5 / recall`. Verified denominators: **351**, **383**, **611**, **620** for the four modes respectively (matching exact set membership, not just a Levenshtein distance estimate).

### 5.2 Main results

| Mode | Top-1 (all 1,000) | Top-5 (all 1,000) | Candidate recall ceiling (target in candidates) | Conditional Top-1 (given target in candidates) | Conditional Top-5 (given target in candidates) | Effective hits: Top-1 / Top-5 counts |
|---|---:|---:|---:|---:|---:|---|
| `k=1, damerau=False` (pure Levenshtein) | **27.0%** | **33.3%** | 35.1% (351/1,000) | **76.92%** (270/351) | **94.87%** (333/351) | 270 / 333 |
| `k=1, damerau=True` (OSA) | **30.1%** | **36.5%** | 38.3% (383/1,000) | **78.59%** (301/383) | **95.30%** (365/383) | 301 / 365 |
| `k=2, damerau=False` (pure Levenshtein) | **39.2%** | **52.4%** | 61.1% (611/1,000) | **64.16%** (392/611) | **85.76%** (524/611) | 392 / 524 |
| `k=2, damerau=True` (OSA) | **40.6%** | **53.0%** | 62.0% (620/1,000) | **65.48%** (406/620) | **85.48%** (530/620) | 406 / 530 |

Reading these numbers honestly:
- **Unconditional accuracy is bounded by distance and vocabulary coverage, not by retrieval failure.** Because candidate-set exactness is 100%, a target is missing from candidates *only* if its true edit distance from the typed misspelling exceeds `k` (or the target is not in the 131,194-word dictionary). Over half of real human misspellings in `spell-errors.txt` are 3+ edits from their target.
- **Damerau clearly helps.** At k=1, Damerau raises Top-1 from 27.0% → **30.1%** (+3.1 pts, +31 correct Top-1s) and Top-5 from 33.3% → **36.5%**, because transpositions like `recieve`→`receive` or `teh`→`the` cost 1 edit instead of 2. At k=2, Damerau lifts Top-1 from 39.2% → **40.6%** and Top-5 from 52.4% → **53.0%** (ceiling only rises 61.1%→62.0% because a single swap already has pure-Levenshtein distance 2, so at k=2 transpositions mainly reorder/save candidate slots rather than admit many new targets).
- **k=2 increases reach (ceiling 35–38% → 61–62%) at the cost of more confusable candidates.** When k=2 admits 2-edit candidates, common short high-frequency words compete with the intended correction; conditional Top-5 stays high (85.5–85.8%) while conditional Top-1 drops from ~77–79% to ~64–65%. That trade-off is inherent to larger error radius on real corpora, and why k=1 is a useful strict mode.

### 5.3 Edit-distance histogram of the sample and ceiling reconciliation

Pure Levenshtein distance `levenshtein_distance(w, c)` from misspelling to labeled target (`benchmark.py:348–352`):

| Edit distance bucket | Count (out of 1,000) | Cumulative |
|---|---:|---:|
| 1 | 352 | 352 (35.2%) |
| 2 | 260 | 612 (61.2%) |
| 3 | 165 | 777 (77.7%) |
| 4 | 110 | 887 (88.7%) |
| 5 | 60 | 947 (94.7%) |
| 6 | 29 | 976 (97.6%) |
| 7–10 (`"7"` key in JSON) | 24 | 1,000 (100%) |
| 11+ (`"11"` key in JSON) | 0 (omitted) | — |

Real in-sample examples of the far tail (verified directly from `benchmark_1000.tsv`):
- Distance 10: `risapatie` → `enthusiasm`, `missterticnic` → `miscellaneous`, `ecolinegly` → `acknowledging` — no `k=2` spell checker can retrieve a 10-edit correction by edit distance alone.
- Distance 5 (in dictionary): `flagd` → `flagrancy` (Top-5 without target is `flags, flag, flats, flat, land`; target at d=5 not retrievable).
- Distance 1 with **out-of-dictionary** target: `sackfulls` → `sackfuls` — `sackfuls` was dropped by `prepare_data.py` (`correct not in words.txt` and `unigram < 50,000`), so Top-5 is `sackful, sackfulses, ...`. The other two out-of-dictionary targets are `flagrancy` for `flagd` (d=5) and `flangunly` (d=4).

Reconciling histogram with ceilings exactly:
- **Levenshtein k=1:** 352 pairs have `lev(w,c) == 1`, but **351** have `c` in the dictionary AND retrievable (`sackfulls`→`sackfuls` excluded) → ceiling `351/1000 = 35.1%` (matching measured `candidate_recall_ceiling_pct = 35.1`). Note `recall` counts `c in cs`, and `lev_words` includes `d=0` — here `w ∉ dict` and `w != c` so `d=0` never occurs.
- **Levenshtein k=2:** `352 + 260 = 612` pairs with `lev <= 2`; subtract `sackfulls` (d=1, `sackfuls` not in dict; `flagd`/`flangunly` have `d_osa = 5` and `4`, outside k=2 anyway) → **611** pairs → **61.1%** ceiling.
- **Damerau k=1:** OSA transpositions turn Levenshtein-2 swaps (`teh`→`the` etc.) into OSA-1: OSA distance `<= 1` on all 1,000 pairs is **384**, of which **383** have `c` in the dictionary (excluding the same `sackfulls` pair — its `d_osa` is 1, and its target is missing; `flagrancy` pairs are at 4/5 OSA too, and the extra 384th OSA≤1 pair... exact reconciliation: OSA `<= 1` on all pairs is `384`, and with `c` in dict is `383`, which is `383` after excluding `sackfulls`; the difference `384 - 351 = 33` extra OSA≤1 pairs are transpositions whose pure Levenshtein distance is 2, one of which — `sackfulls` — wasn't in `lev <= 1` anyway: more precisely, OSA≤1 = 384 vs Levenshtein≤1 = 352 means +32 net new pairs within OSA 1, minus `sackfuls` out-of-dict already excluded from `lev`... to avoid hand-arithmetic confusion, state only the verified exact counts directly: `osa<=k` over all pairs = 384 (k=1) and 621 (k=2), and `c in dict AND osa<=k` = 383 and 620). These verified counts match the measured ceilings 38.3% and 62.0% to the person.

*(Cleaner exact table — all four quantities computed directly over `benchmark_1000.tsv` and `data/english_words.txt`:)*

| Budget | Pure Levenshtein `d ≤ k` (any target) | Pure Levenshtein `d ≤ k` & target in dict | OSA `d ≤ k` (any target) | OSA `d ≤ k` & target in dict | Measured ceiling % |
|---|---:|---:|---:|---:|---:|
| k=1 | 352 | **351** | 384 | **383** | 35.1% (`d=0` Leven, `35.1` lev / `38.3` OSA) |
| k=2 | 612 | **611** | 621 | **620** | 61.1% lev / 62.0% OSA |

Every "target in dict & `d ≤ k`" count (351, 383, 611, 620) equals `recall` in `results.json` exactly — confirming retrieval itself has zero false negatives within its model.

### 5.4 Unfiltered sample and false positives

| Evaluation | Top-1 | Top-5 | Notes |
|---|---:|---:|---|
| Unfiltered 1,000 pairs (`benchmark_1000_unfiltered.tsv`), `damerau=True`, `k=1` | **24.5%** | **30.2%** | Contains 86 pairs where `wrong` is itself a dictionary word. |
| Unfiltered 1,000 pairs, `damerau=True`, `k=2` | **34.4%** | **46.8%** | `lm.suggest` is used here (benchmark.py:333) → returns `[]` immediately for the 86 in-dictionary `wrong` tokens (and any others in base dictionary), capping unconditional Top-5 below the non-dict sample even though the task is harder. Also fewer pairs are within k of target (`wrong` is often a real-word substitution like `then`→`thin` or vice versa, and some targets are far). |
| False-positive rate on 1,000 common correct words (`benchmark_clean_words.txt`) | — | — | **0.0%** (`false_positive_rate_clean_words_pct: 0.0`) |

**Honest interpretation of the 0.0% false-positive rate:** `lm.is_correct(w)` is exact membership in the immutable base DFA (or custom DFA), and `benchmark_clean_words.txt` was generated by filtering `count_1w.txt` to `w in words`. Therefore `fp = sum(0 if lm.is_correct(w) else 1 for w in clean_words)` is **0% by construction**. It proves our `is_correct` path never mis-flags a word that is in its dictionary (no fuzzy acceptance in `check_text` — `check_text` never auto-corrects silently; it only marks `correct: True` on exact membership or valid `'s` possessives). It does **not** measure false positives on *all* valid English words: out-of-vocabulary proper nouns (`Hamza`, `Pakistan` if not in list, `QWERTY` names) or rare jargon absent from the 131,194-word list **will** be underlined as misspelled until the user clicks **Add to dictionary** (`custom_words.json` overlay).

### 5.5 Frequency-prior and synthetic-inflection caveats (why odd words sometimes rank)
- English dictionary construction (`prepare_data.py:124–151`) synthesizes regular inflections (`+s/+es/+ies`, `+d/+ed/+ing`, `+ied`) for **every** `spell-errors.txt` headword of length 3–13 regardless of part of speech. That adds non-standard forms like `anded`, `offed`, `tooed`, `whoed` to `english_words.txt`.
- `estimate_freq` (`prepare_data.py:153–180`) assigns inflected forms missing from the first 250,000 unigram lines a stem-based prior `0.25 * max(stem_unigram)` with `stem` candidates including `w[:-2]`, `w[:-2]+"e"`, and double-letter-undoubled `stem[:-1]`:
  - `offed` (`len=5 > 4`): `stem = "off"` ends in double `f` → undoubled stem `"of"` (`count("of")` ≈ 13.15 billion) is a candidate → `estimate_freq("offed")` returns `~3.29B` (`3,287,985,694` — far higher than real `off` at ~284M!).
  - `anded` → stem `"and"`/`"ande"`/... prior ~`3.25B`; `tooed` → stem `"to"` prior ~`3.03B`. (`anded` = `3,249,409,492`, `tooed` = `3,034,245,214`.)
  - Real corpus OCR errors in `count_1w.txt` (e.g. `programing`, `computered` variants, `receiveds`, `environmenting`) also exist in raw unigrams and get their literal counts or `0.25` stem priors, which is why P2 examples include `computered`, `environmented`, `receiveds` and `programing` ranks itself #1 when typed as `programing`.
- We deliberately kept `data/english_words.txt`, `english_freq.tsv`, and `english_bigrams.tsv` byte-identical to this deterministic pipeline (sha256-verified) rather than silently tuning the lexicon after seeing benchmark outputs. Bigram context and `k=1` mitigate many such collisions (see §6.2 example where `whoe` after `a` moves from `who, whoed, shoe` to `whole` at #1).

---

## 6. Stretch Goals Evaluation

### 6.1 Stretch Goal 1 — Universal Levenshtein Automaton (ULA)

**What it is:** one query-independent automaton per `(k, alphabet)` whose configurations are finite edit-distance bitmasks (`(k+1)²` possible offsets/errors configurations; abstract shared graph precomputed once with cached ε-closures). For a query word `w`, `ula.compile(w)` specializes that fixed graph via subset construction without building a fresh Levenshtein NFA or recomputing ε-closures from scratch. Full formalism in `ALGORITHMS.md` §7.

**Protocol (`benchmark.py:358–397`):**
- Uses the first **200** pairs of `benchmark_1000.tsv` (`sample_ula`).
- Times `UniversalLevenshteinAutomaton(k=k, alphabet=...)` construction once outside all loops (`universal_built_once_ms`).
- Verifies candidate-set identity: for each of 200 words, `set(sug.candidates(w, k, damerau=False, use_universal=True))` vs `set(sug.candidates(w, k, damerau=False, use_universal=False))` → counts exact set matches.
- **Timing columns measure different scopes (explicit disclosure):**
  - `ula_compile_and_intersect_mean_ms` times `sug.candidates(w, k, damerau=False, use_universal=True)` = `ula.compile(w)` **+ full dictionary lockstep intersection (`search_universal`)** over all **200** queries.
  - `per_word_nfa_determinize_mean_ms` times only `determinize(LevenshteinNFA(w, k, alphabet))` = per-word NFA construction + subset determinization **without intersecting the dictionary**, averaged over only the **first 50** queries (also reporting `per_word_nfa_determinize_avg_states`).

| k | ULA configs `(k+1)²` | Abstract ULA graph states / edges | Built once (ms) | Queries reused for | Identical candidate sets vs standard Levenshtein | ULA compile + intersect mean (ms/q, n=200) | Per-word NFA build + determinize mean (ms/q, n=50) | Avg determinized DFA states |
|---|---:|---|---:|---:|---:|---:|---:|---:|
| k=1 | 4 | 3 / 5 | **0.107 ms** | 200 | **100.0%** | 1.891 | 1.317 | 28.9 |
| k=2 | 9 | 6 / 12 | **0.084 ms** | 200 | **100.0%** | 12.013 | 8.834 | 91.4 |

Interpretation (honest):
- **Correctness & reuse goal achieved 100%:** the ULA is tiny (3 states/5 edges at k=1; 6 states/12 edges at k=2), built once in ~0.08–0.11 ms, reused for every query via `compile(query)`, and yields **100.0% identical candidate sets** to standard Levenshtein retrieval on all 200 queries at both budgets. It is also unit-tested exhaustively against DP (`tests/test_universal.py`).
- **ULA end-to-end retrieval is not faster than our interned row stepping:** `1.891 ms` vs `1.152 ms` at k=1 and `12.013 ms` vs `7.264 ms` at k=2 (pure Levenshtein retrieval means from §4.4). Reasons: `compile` materializes explicit DFA transitions on `(L, mask)` subsets for all alphabet characters without Levenshtein row band-min pruning, and `search_universal` (`search.py:246–270`) walks `(ds, us, path)` pairs using `delta.get((us, ch))` dictionary lookups up to `len(word) + k` and calls `levenshtein_distance(word, path)` again at every accepting hit — without row interning or `min(row) <= k` pruning.
- The side-by-side `per_word_nfa_determinize` column in the report table should be read as **per-word NFA→DFA subset-construction cost only**, not as an end-to-end alternative query engine (it does no dictionary lookup at all; the ULA column includes full dictionary intersection over 4× as many queries). We disclose this scope difference explicitly rather than claiming an apples-to-apples win.
- In HTTP `/api/suggest`, ULA is used iff `use_universal=True` and `damerau=False` (`app.py:508–518` reports `"engine": "Universal Levenshtein Automaton (compiled from shared ULA)"` and `"use_universal": true` only then; if `damerau=True` is also sent, standard OSA retrieval runs and response reports `use_universal: false`). Note: `LanguageModel.suggest` forwards `use_universal` to `Suggester.suggest` which checks `if use_universal and not damerau:`.

### 6.2 Stretch Goal 2 — Bigram Context-Aware Ranking

**Protocol (`benchmark.py:404–459`):**
- Sorts `lm.bigrams` (`138,076` distinct pairs loaded from `data/english_bigrams.tsv`) descending by count; scans the **top 40,000** bigram pairs.
- Keeps pairs where second word `w2` has `len(w2) >= 5` and `count >= 100,000`.
- `rng = random.Random(123)`: for each `(w1, w2)`, draws `pos ∈ [1, len(w2)-2]` for an **internal deletion** (never deleting first or last character) and `pos2 ∈ [0, len(w2)-2]` for a **random adjacent transposition** (skipped if the two adjacent characters are equal). Tries deletion first, then transposition, taking the **first** `typo` not in the dictionary (`typo not in wset` and `typo != w2`, plus `levenshtein_distance(typo, w2) <= 2` sanity check) and breaking. (So deletion is chosen for the large majority of cases; transposition is used when the deletion string happens to be another real dictionary word.)
- Stops as soon as **400** cases `(context=w1, typo, target=w2)` are collected (exact `test_cases: 400`).
- Runs `sug.suggest(typo, k=2, limit=5, damerau=True, explain=False)` with and without `context_word=w1, use_bigrams=True`. Candidate retrieval is identical in both arms; only ranking changes (bigram conditional boost `clamp((log10(bg) - log10(freq[ctx]) + 4.5) * 1.6, -3, 6)` added to `score` when `(context.lower(), cand)` exists in `bigrams` and `prev_log_freq > 0` — formula and mapping in `ALGORITHMS.md` §8.3).

| Setting | Top-1 | Top-5 |
|---|---:|---:|
| Without context (`use_bigrams=False`) | **85.0%** (340/400) | **100.0%** (400/400) |
| With bigram context (`context_word=w1, use_bigrams=True`) | **93.75%** (375/400) | **100.0%** (400/400) |
| Improvement | **+8.75 percentage points** (+35 additional Top-1 hits) | 0 pts (already saturated at 100%) |

Top-1 improvements never hurt Top-5 on this set: because all 400 targets are within edit distance 2 (`d=1` from corruption), they are already in the candidate set and all 400 rank within Top-5 even before context (Top-5 = 100%); context fixes the cases where an equally-near or higher-frequency neighbor (`with` for `wich`, `find` for `frind`, `over` for `oder`) outranks the true word.

Verified examples where bigram context flips Top-1 (`results.json` → `stretch_goals.context_aware_ranking.examples` — first 6 of 10 recorded in JSON; UI shows first 6):

| Context + misspelling | Target | Without context Top-3 | With bigram context Top-3 |
|---|---|---|---|
| `in [wich]` | `which` | `with`, `which`, `wish` | **`which`**, `with`, `such` |
| `a [frind]` | `friend` | `find`, `friend`, `grind` | **`friend`**, `find`, `grind` |
| `in [oder]` | `order` | `over`, `order`, `older` | **`order`**, `over`, `older` |
| `all [knds]` | `kinds` | `kids`, `kinds`, `ends` | **`kinds`**, `and`, `know` |
| `a [coule]` | `couple` | `could`, `couple`, `coupe` | **`couple`**, `could`, `double` |
| `is [stll]` | `still` | `sell`, `still`, `stl` | **`still`**, `all`, `well` |

Additional recorded example worth noting: `a [whoe]` had without-context Top-3 `who, whoed, shoe` (the synthetic-inflection `whoed` artifact from §5.5) and with context `whole, while, show` — bigram `a whole` lifts the true target above both `who` and `whoed`.

**Limits of bigram context (stated openly):**
- English only (`english_bigrams.tsv` loaded only for `en`; Roman-Urdu and Urdu have `bigrams = {}` and the UI disables the **Bigram context ranking** checkbox for them). HTTP `/api/suggest` also guards `use_bigrams and lm.code == "en"`.
- Uses **left context only** (previous correct word); no right-context lookahead and no part-of-speech tagging.
- Only applied when `context_word` has an entry in `self.freq` (`prev_log_freq > 0`) and the candidate pair `(context.lower(), cand)` exists in `bigrams` (unseen pairs get `0` boost — not penalized as `-∞` — and conditional boost is capped at `±6` log-frequency units so a very weak bigram cannot override a huge edit-distance gap beyond its cap). In `check_text`, `prev_correct_word` tracks the most recent correctly spelled word (skipping numbers/punctuation rather than resetting), so intervening punctuation does not reset context, and a misspelled word before the current error leaves `prev_correct_word` pointing to the last *correct* word.

---

## 7. Error-Tolerant Autocomplete Evaluation (Protocol P2 + Exact Reference)

### 7.1 Protocol details (`benchmark.py:465–568`)
Two distinct test sets are used — they are **not** the same 400 words, which matters when comparing their percentages:

1. **Exact 3-character prefix reference (`exact_prefix_3char_*`):**
   - Words chosen by frequency: take `sorted(lm.freq.items(), key=lambda kv: -kv[1])[:1500]`, filter `5 <= len(w) <= 12`, take first `400` (`len(top_common) == 400`).
   - Query = `w[:3]`, `sug.autocomplete(w[:3], limit=8)` — pure exact prefix match ranked by frequency/length in `Suggester.autocomplete`. Because the target set was drawn from the top 1,500 highest-frequency words and exact autocomplete sorts by `-log_freq` first, these very frequent targets naturally rank near the top.

2. **Protocol P2 (`clean_protocol_prefix_*`, typo tests) — 400 words:**
   - Candidate pool `raw_cand`: scans `all/data/raw/count_1w.txt` in file order (descending unigram count), keeps `w0` with `w0.isalpha()`, `6 <= len(w0) <= 12`, and `lm.dfa.search(w0)` true, until `len(raw_cand) == 20,000`. (`lm.dfa.search(w0)` is case-sensitive, so capitalized unigram lines like `"The"` automatically fail and only lowercase words enter `raw_cand`.)
   - `sample_words = random.Random(123).sample(raw_cand, 400)` — 400 uniform-random words from those top-20,000 frequent words (broader and lower-frequency than the top-1,500 used in the 3-char reference!).
   - Clean prefix: `clean_p = w[:min(len(w), max(5, len(w)-2))]`:
     - For `len(w) == 6`: `max(5, 4) = 5` → 5-char prefix (drops last **1** character).
     - For `len(w) in 7..12`: `max(5, len(w)-2) = len(w)-2` → drops last **2** characters (prefix lengths 5–10).
     So clean prefixes are very nearly whole words (missing at most the last 1–2 chars), which is why clean-prefix Top-8 is ~97%.
   - Typo injection `inject_one_edit(clean_p, ac_rng)` using the **same continuing `Random(123)` stream** after `sample`: `kind = choice(["sub", "del", "ins", "trans"])` (25% each), `pos = randrange(len(pref))`; substitution to uniform different letter among 25 (`a-z` excluding `pref[pos]`), deletion at `pos`, insertion of uniform `a-z` char before `pos`, or adjacent swap (`pos` decremented by 1 if `pos == len(pref)-1` so it always swaps a valid pair). Exactly 1 edit per item.
   - Tolerance budget `k_t = 2 if len(typed) >= 5 else 1` — identical to `autocomplete_tolerant`'s own adaptive default when `k=None` (`search.py:474`: `k = 2 if m >= 5 else 1`). Since `len(clean_p) >= 5`, `len(typed)` is only `< 5` when a 5-char prefix undergoes a **deletion** (becomes 4 chars → `k_t = 1`); otherwise `k_t = 2`.
   - Calls on `sug`:
     - clean: `sug.autocomplete(clean_p, limit=8)` (untimed reference)
     - plain on typo: `sug.autocomplete(typed, limit=8)` (timed)
     - tolerant on typo: `sug.autocomplete_tolerant(typed, limit=8, damerau=True, k=k_t)` (timed)
     (Note: benchmark calls `Suggester` methods directly with `limit=8`, whereas HTTP `/api/autocomplete` and UI call `LanguageModel.autocomplete` which internally requests `limit*2` and slices `limit` after custom-word merging; when `custom_words` is empty — as in benchmark — base order is unchanged, only `limit` slice identical.)

### 7.2 Results

| Test | Test set | Top-5 | Top-8 | Mean latency (ms/query) |
|---|---|---:|---:|---:|
| Exact 3-character prefix (`w[:3]`, `autocomplete`) | 400 most frequent words (len 5–12) from top-1,500 `lm.freq` | **95.0%** | **97.75%** | not timed (sub-millisecond bisect) |
| Clean protocol prefix (`clean_p`, no typo, `autocomplete`) | Protocol P2 (400 random words from top-20,000 unigrams, len 6–12) | **93.75%** | **97.25%** | not timed (plain reference) |
| Typo in prefix — plain `autocomplete` | Protocol P2 with 1 injected edit | — (Top-5 not recorded) | **6.0%** (24/400) | **0.0068 ms** |
| Typo in prefix — **typo-tolerant** `autocomplete_tolerant` | Same 400 typo-corrupted prefixes | **80.0%** (320/400) | **83.25%** (333/400) | **17.3941 ms** |

Latency ratio: plain exact `autocomplete` is ~**2,560×** faster per query (`0.0068 ms` vs `17.3941 ms` — plain is a `bisect_left` + short scan, tolerant is a 3-phase DFA lockstep BFS + harvest + exact OSA rescoring). Yet plain `autocomplete` almost completely fails on typos: **6.0% → 83.25% Top-8** (+77.25 percentage points; **13.9×** the hits) by using typo-tolerant completion.

Why tolerant Top-8 (83.25%) is below clean-prefix Top-8 (97.25%):
1. The target must lie within tolerance `k_t` of the **typed prefix** (or of a near-match anchor prefix harvested in phase 1 within budget `k`). A typo near the beginning of a 5–10 char prefix shifts alignment, and when a deletion produces a 4-character typed string (`k_t = 1`), there is zero budget left for vocabulary mismatches.
2. Phase-2 harvesting takes top-frequency completions of near-match anchors (`bisect` on sorted words), and Phase-3 rescoring trades off exact prefix edit distance, QWERTY typing cost, length-offset penalties, and frequency prior. For longer/rarer target words in the top-20,000 pool, a shorter or much more frequent near-anchor completion (e.g. `computer` variants crowding `computers` or inflected forms like `computered`, `computering`, `compter` filling slots 3–5) can outrank the exact target word in the top 8.
3. Ranking uses frequency and edit/typing costs — it does not know which of `computer` vs `computered` the user intended beyond priors and prefix match quality.

Recorded live examples (`results.json` → `stretch_goals.autocomplete.examples`, produced by `sug.autocomplete_tolerant(ex, limit=5)` with default `k`):
- `compuer` → `computer`, `computers`, `computered`, `computering`, `compter` (target `computer` is **#1**)
- `kowledge` → `knowledge`, `knowledged`, `knowledgeable`, `knowledgestorm`, `knowledges` (`knowledge` **#1**)
- `enviroment` → `environment`, `environmental`, `environments`, `environmented`, `environmenting` (`environment` **#1**)
- `programing` → `programing`, `programming`, `programista`, `pogroming` (raw `count_1w.txt` variant `programing` is itself in the dictionary, so it legitimately completes to itself at **#1**, with `programming` at **#2**)
- `architecure` → `architecture`, `architectured`, `architectures`, `architectsed`, `architectses` (`architecture` **#1**)
- `recieve` → `receive`, `received`, `receiver`, `receives`, `receiveds` (`receive` **#1** — autocomplete completes whole words to dictionary words starting near the typed string, so `receive` itself appears as the first completion even though `recieve` is not a prefix of `receive` in plain string terms — that's the point of tolerant completion)

Also verify plain `autocomplete` behavior for exact prefixes via `python3 cli.py complete compu`: returns exact prefix matches immediately.

---

## 8. Second Languages (Roman-Urdu and Urdu) — Results and Caveats

### 8.1 Dictionary, DFA, and build stats (`results.json` → `second_languages`, plus live `build_seconds`)

| Language code | Name | Words | Base minimal DFA states | Base minimal DFA edges | Bigrams loaded | Model `build_seconds` (load words + build DFA) | Alphabet size (default NFA/ULA alphabet) |
|---|---|---:|---:|---:|---:|---:|---:|
| `en` | English | 131,194 | 52,721 | 124,940 | 138,076 | ~0.89 s | 26 (`a–z`) |
| `roman_urdu` | Roman-Urdu | 6,185 | 1,221 | 2,692 | 0 | ~0.08 s | 26 (`a–z`) |
| `urdu` | Urdu (`اردو`) | 9,807 | 683 | 1,976 | 0 | ~0.06 s | 37 Perso-Arabic letters |

Trie vs minimal DFA reductions for these two languages are in §3 (Roman-Urdu −85.31% states / −75.33% RAM; Urdu −96.04% states / −91.75% RAM). Urdu's 683-state minimal DFA recognizes 9,807 words — a 14.4× word-per-state ratio thanks to heavy morphological suffix sharing.

### 8.2 Frequency priors differ fundamentally by language (important for interpreting suggestions!)
- **Roman-Urdu** has `data/roman_urdu_freq.tsv`: curated base words get **`50,000`** (`log10 ≈ 4.699`), generated inflections get **`3,000`** (`log10 ≈ 3.477`). Because most base words share the identical `50,000` prior, frequency rarely breaks ties between base words — ranking is driven by edit/typing cost, LCS overlap, and the `-0.15 * abs(len(cand) - len(w))` length-offset penalty (note: exact formula `score = lf - 2*tc - dist + 0.4*lcs - 0.15*|Δlen|` — length term is **0.15**, e.g. `ALGORITHMS.md` §8; earlier notes occasionally quoted 0.4 — 0.4 is the LCS coefficient, 0.15 is the length-difference coefficient). For `ktab` (`len=4`), `kitab` (`len=5`, insert `i` → edit steps `[insert 'i']`) beats `kab` (`len=3`, delete `t`): live CLI verified `kitab` #1 (`d=1`, `score=3.15`), `kab` #2 (`d=1`, `score=2.75`), `khan` #3 (`score=0.90`). Both `kitab` and `kab` have `freq=50,000`; `kitab` wins via lower typing cost (`insert` vs `delete` key travel) and higher LCS (`lcs("ktab","kitab") = 4` vs `lcs("ktab","kab") = 3` → `0.4 * 4 = 1.6` vs `1.2`), not via frequency.
- **Urdu** has **no** `freq_file` (`freq_file=None`): every one of the 9,807 words receives `freq[w] = 20000.0 / max(1, len(w) - 3)`. `log_freq` is therefore higher for **shorter** words (`len=4` → `freq=20000`, `log10 ≈ 4.30`; `len=6` → `freq=5000`, `log10 ≈ 3.70`; `len=10` → `freq=2857`, `log10 ≈ 3.46`). For single-edit typos like `کتب` → `کتاب` the intended completion is both short and d=1 so it ranks #1 (`error_count` for `یہ ایک کتاب ہے` = 0; `کتب` → `کتاب` #1 verified in unit tests), but for ties the inverse-length prior systematically prefers shorter words. No bigram corpus is used for Urdu or Roman-Urdu.

### 8.3 Tokenization and Urdu punctuation (`spellcheck.py`)
- `TOKEN_RE = r"[A-Za-z]+(?:['-][A-Za-z]+)*|[\u0621-\u065F\u0671-\u06D3]+|[0-9\u0660-\u0669]+|\s+|[^\w\s]|\w+"`.
  - Urdu letter class is `[\u0621-\u065F\u0671-\u06D3]` — deliberately **excludes** Urdu full stop `۔` (`U+06D4`), Arabic comma `،` (`U+060C`), Arabic question mark `؟` (`U+061F`), and semicolon `؛` (`U+061B`, `U+061B < 0x0621`), which are tokenized as `kind="punct"` and marked `correct: True` without affecting `word_count` or `prev_correct_word`.
  - Verified: all **9,807** `urdu_words.txt` entries consist solely of characters inside `TOKEN_RE`'s Urdu letter class and tokenize as a single `urdu` token matching the full word.
  - ASCII/Latin tokens in mixed Urdu text (e.g. English loanwords typed in Latin letters inside an Urdu document) are classified `latin` and checked against the Urdu model's script rules — since `urdu_words.txt` has only Arabic-script words, Latin tokens in an Urdu check will be flagged as misspelled. Use Roman-Urdu mode for Latin-script Urdu text.
  - Direction: `check_text` returns `"direction": "urdu" ? "rtl" : "ltr"` (verified `"direction": "rtl"` in `test_check_text_urdu`); web editor sets `ed.dir = "rtl"` and `.urdu-editor` font styling when `state.lang === "urdu"` and switches all lookup/NFA/autocomplete input fields to `dir="rtl"`.

### 8.4 Sample sentence behavior (verified against `SAMPLE_TEXTS` in `app.py`)

| Language | Sample text length / stats | Errors flagged | First suggestions |
|---|---|---|---|
| English (`en`) | 35 words (`word_count`) | 14 errors | `recieve` → `receive` (#1), `teh` → `the` (#1), `smple` → `simple` (#1), `sentnce` → `sentence` (#1), `Ths` → `the` (#1, not `this` at default settings) |
| Roman-Urdu (`roman_urdu`) | 33 words | 3 errors | `doost` → `dost` (#1), `ktab` → `kitab` (#1), `qalm` → `qalm` (#1 — `qalm` itself is in the curated base list, so typing `qalm` in the sample... see note below) |
| Urdu (`urdu`) | 36 words | 3 errors | `کتب` → `کتاب` (#1), `قلمم` → `قلم` (#1), `خوشبوع` → `خوشبو` (#1) |

> Verification note on Roman-Urdu sample text: the three flagged error tokens in `SAMPLE_TEXTS["roman_urdu"]` were verified via `check_text` (33 `word_count`, 3 `error_count`); their top suggestions were computed from the live model during development. To re-verify exact top-1 for every sample error on your machine, click **Load sample text** in each language tab — results are deterministic given committed `data/` and no `custom_words.json`.

---

## 9. Summary of Known Limitations (No Overclaiming)

1. **Benchmark speedups are CPU-time vs single-thread wall-time comparisons.** Brute force burns `2,806.277 ms` CPU per query across 7 worker processes (`480.058 ms` parallel wall); our automaton is single-threaded per query (`1.15–16.75 ms` retrieval). Even against parallel brute-force wall time, speedups are `28.7×`–`417×`.
2. **Brute force is pure Levenshtein DP with an `abs(m-n) <= 2` length bound.** Length-skipping makes brute force slightly cheaper than an unfiltered full scan would be (it skips pairs differing in length by ≥3 in O(1)), yet it is still `167×`–`2,436×` slower per query than our automata.
3. **Unconditional Top-1/Top-5 (27–53%) reflects real-corpus distance distribution and 3 out-of-vocabulary targets.** On the subset of misspellings whose target is genuinely within budget `k`, conditional Top-5 is **85.5–95.3%**.
4. **Recall ceiling for Damerau uses OSA (restricted Damerau-Levenshtein),** not unrestricted Damerau-Levenshtein; ULA is pure Levenshtein only.
5. **`explain=True` computes edit backtraces for all candidates**, so interactive HTTP per-query times exceed `explain=False` benchmark `suggest` times at k=2.
6. **ULA timing columns are not like-for-like** (`compile`+dictionary intersection over 200 queries vs NFA build+determinize over 50 queries). What is strictly established is 100% candidate-set identity and ~0.1 ms one-time build cost.
7. **Synthetic inflections and double-letter stem-undoubling inflate priors** for some non-standard words (`offed`, `anded`, `tooed`, `whoed`) and raw Google Books unigram variants (`programing`, `receiveds`, `environmented`) appear in completions. English data was intentionally left deterministic and unchanged so results are reproducible.
8. **Frequency priors for Roman-Urdu and Urdu are heuristic** (flat 50,000/3,000 for Roman-Urdu; inverse-length `20000/(len-3)` for Urdu) because large clean unigram corpora for those languages are not present in `all/data/raw/`. Bigram ranking is English-only.
9. **False-positive rate is 0.0% on in-dictionary clean words by construction.** Real OOV English words not in our 131,194-word list (proper nouns, specialized jargon) are flagged until added to the persistent custom dictionary.
10. **Live mini-benchmark (`POST /api/benchmarks/quick`) caches its first result** for the lifetime of the server process, and its Top-1/Top-5 percentages are computed on the first `queries` rows (default 40 from UI, API clamps 5–100) of `benchmark_1000.tsv`, so small-sample Top-1/Top-5 will differ from the 1,000-query figures in §5 (e.g., the first 40 misspellings are not a stratified sample). Also, HTTP brute-force workers use `mp.get_context("spawn")` (clean interpreter per worker, startup overhead included in `brute_force_wall_seconds_parallel` but excluded from per-query CPU `process_time()` sums), so its brute-force parallel wall time includes Python interpreter spawn startup and is higher per query than the long-running 1,000-query CLI pool.
