# System Architecture and Data Pipeline

This document describes how the components fit together: package layout, runtime objects, request lifecycle, concurrency and locking model, persistence of custom words, and the exact data-preparation pipeline that produced the committed files in `data/`.

For formal automata definitions, proofs, and scoring equations see [`ALGORITHMS.md`](ALGORITHMS.md). For measurement methodology and results see [`EVALUATION.md`](EVALUATION.md). For the endpoint-by-endpoint reference see [`USER_GUIDE.md`](USER_GUIDE.md).

---

## 1. High-Level Overview

```
Browser (vanilla HTML/CSS/JS in web/)          CLI (cli.py)
        │  fetch / JSON (same origin)               │ direct Python calls
        ▼                                          ▼
┌──────────────────────────────────────────────────────────────┐
│ app.py  — ThreadingHTTPServer + BaseHTTPRequestHandler       │
│   • static files: web/index.html, style.css, app.js          │
│   • JSON routes: /api/check, /api/suggest, /api/autocomplete, │
│     /api/nfa, /api/trace, /api/memory, /api/benchmarks[/quick]│
│   • shared AppState (LanguageManager + memory/quick caches)  │
└───────────────┬──────────────────────────────────────────────┘
                │
                ▼
┌───────────────────────────┐     ┌──────────────────────────────┐
│ spellcheck/spellcheck.py  │────▶│ spellcheck/language.py       │
│ tokenize / check_text     │     │ LanguageManager (lazy cache, │
│ Unicode + Urdu TOKEN_RE   │     │ custom-word persistence)     │
└───────────────────────────┘     │ LanguageModel (per language, │
                                  │ RLock, DFA + overlay DFA)    │
                                  └───────┬──────────────────────┘
                                          │
                    ┌─────────────────────┼──────────────────────────┐
                    ▼                     ▼                          ▼
     ┌──────────────────────────┐ ┌──────────────────────┐ ┌────────────────────────┐
     │ spellcheck/dictionary.py │ │ spellcheck/search.py │ │ spellcheck/universal.py │
     │ build_dfa (Daciuk)       │ │ Suggester, Intersect.│ │ ULA (shared ε-closure   │
     │ trie_to_dfa, Trie, DFA   │ │ lockstep DFA∩Lev/OSA │ │ graph, bitmask compile)│
     └──────────────────────────┘ │ autocomplete (exact  │ └────────────────────────┘
                                  │ & typo-tolerant)     │            ▲
     ┌──────────────────────────┐ └──────────┬───────────┘            │
     │ spellcheck/levenshtein.py│            │                        │
     │ LevenshteinNFA,          │◀───────────┴────────────────────────┘
     │ determinize, intersect,  │  uses LevenshteinAutomaton (row stepping),
     │ row automaton, distances │  edit_steps, distances, DFAStates
     └──────────────────────────┘
```

**Zero runtime dependencies outside the Python standard library.** There are no `pip install` steps, no `requirements.txt` dependencies, and no imports of `wordfreq`, `numpy`, `flask`, `fastapi`, etc. in any application, test, benchmark, or data-preparation code. Frontend is plain HTML, CSS, and vanilla JavaScript (SVG rendering for automaton graphs, DOM `contenteditable` for the editor — no frameworks, no CDN assets required, works fully offline).

---

## 2. Module Map

| Path | Lines / key symbols | Responsibility |
|---|---|---|
| `app.py` | `SAMPLE_TEXTS`, `AppState`, `build_nfa_inspector`, `run_quick_benchmark`, `Handler`, `create_server`, `main` | HTTP server on stdlib `ThreadingHTTPServer`; serializes automata to JSON; guards input lengths/counts; serves `web/`; manages per-process caches (`_memory_cache`, `quick_results`). |
| `cli.py` | subcommands `serve`, `check`, `suggest`, `complete`, `add`, `stats`, `nfa`, `benchmark`, `test` | Terminal interface mirroring all engine capabilities; JSON flags for scripting; `--strict` exit codes for linting files/stdin. |
| `run.sh` | bash script | Launcher: `cd` to repo root, checks `python3`, starts `app.py` forwarding all CLI args (e.g. `./run.sh --port 8080`). If `data/english_words.txt` or `data/english_freq.tsv` is missing/empty it runs `scripts/prepare_data.py` first (data files are already committed, so this is only a fallback). |
| `spellcheck/__init__.py` | `__version__` | Package metadata version string (returned by `/api/health` and `/api/meta`). |
| `spellcheck/dictionary.py` | `Node` (`__slots__`), `Trie`, `DFA`, `build_dfa`, `trie_to_dfa`, `estimate_compact_dfa_bytes`, `load_words` | Acyclic dictionary automata: plain trie, Daciuk incremental minimal DFA from sorted words, bottom-up trie minimizer (used as independent minimality oracle and for comparison), state/edge/byte counting. |
| `spellcheck/levenshtein.py` | `levenshtein_distance`, `damerau_levenshtein_distance`, `build_table`, `edit_steps`, `LevenshteinNFA`, `determinize`, `DFAStates`, `intersect_dfas`, `LevenshteinAutomaton` (`RowState`), `_step_row` | Explicit `(i, e)` Levenshtein NFA with ε-moves and simulation helpers; subset determinization; explicit DFA×DFA product intersection; row-based Levenshtein and OSA automata for fast lockstep traversal. |
| `spellcheck/universal.py` | `UniversalLevenshteinAutomaton` | Query-independent ULA for a given `k`: configuration bitmasks `(o, e)` for `o ∈ [-k,k]`, `e ∈ [|o|,k]`; shared universal graph and cached ε-closures; `compile(query)` subset construction producing a `DFAStates` for that query. |
| `spellcheck/search.py` | `KEY_POS`, `key_distance`, `substitution_cost`, `typing_cost`, `lcs_length`, `Intersector`, `Suggestion`, `Suggester`, `trace_search` | Lockstep DFA ∩ Levenshtein/OSA retrieval with row interning and per-row transition caching; Damerau disjoint-transposition decomposition + exact OSA filter; ULA retrieval; QWERTY keyboard typing cost; unigram + LCS + length + bigram scoring; exact and 3-phase typo-tolerant autocomplete; instrumented search trace for the inspector UI. |
| `spellcheck/language.py` | `LANGUAGES`, `load_freq`, `load_bigrams`, `LanguageModel`, `LanguageManager` | Per-language model lifecycle (lazy loading, per-model `RLock`, base DFA + small custom-word DFA overlay, frequency and bigram tables, stats, trie-vs-DFA memory comparison) and atomic JSON persistence of custom words. |
| `spellcheck/spellcheck.py` | `TOKEN_RE`, `tokenize`, `check_text` | Script-aware tokenization with exact character offsets, Urdu punctuation exclusion, English `'s` possessives, per-token correctness and suggestion lookup, previous-correct-word bigram context propagation. |
| `spellcheck/benchmark.py` | `_bf_one` (brute-force two-row DP worker), `measure_memory`, `run_benchmarks`, `render_report_markdown`, CLI `python3 -m spellcheck.benchmark` | Full evaluation suite producing `benchmark_results/results.json` and `benchmark_results/REPORT.md`, plus local `bf_cache.json` so repeated runs do not recompute 46 CPU-minutes of brute-force DP. |
| `scripts/prepare_data.py` | `build_english`, `build_roman_urdu`, `build_urdu` | Pure-stdlib, reproducible generator for all files in `data/` from raw corpora in `all/` (see §5). |
| `web/index.html`, `web/style.css`, `web/app.js` | 4 tabs (`data-tab` slugs `editor`, `lookup`, `inspector`, `benchmarks` — labels below and in `docs/USER_GUIDE.md`) | Interactive UI: live spell-check editor with underlines and click-to-fix, suggestion lookup + exact/tolerant autocomplete card, NFA/DFA inspector with SVG graph and step simulation, lockstep trace, and benchmark cards with live mini-benchmark runner. |
| `tests/` | `test_dictionary.py`, `test_levenshtein.py`, `test_search_languages.py`, `test_universal.py`, `test_spellcheck_api.py`, `helpers.py` | 36 unit and integration tests (§7). |

> Exact tab button labels and `data-tab` slugs in `web/index.html:29–32` (in order):
> 1. `📝 Spell Check Editor` (`data-tab="editor"`) — editor, Selected word card, Errors in text sidebar.
> 2. `🔍 Suggestions & Autocomplete` (`data-tab="lookup"`) — **Spelling Suggestions & Ranking** card on the left, **Error-Tolerant Autocomplete** card on the right.
> 3. `⚙️ Automaton Inspector` (`data-tab="inspector"`) — **Levenshtein NFA, Determinization & Simulation** card + **Dictionary DFA ∩ Levenshtein Automaton — Lockstep Trace** card.
> 4. `📊 Benchmarks & Evaluation` (`data-tab="benchmarks"`) — benchmark dashboard (Sections 1–4) and **Run live mini-benchmark** button.

---

## 3. Runtime Object Model and Memory Ownership

### 3.1 `LanguageManager` (one per server/CLI process)
- Holds `data_dir: Path`, `custom_path = data_dir / "custom_words.json"`, `_models: dict[str, LanguageModel]`, `_lock: threading.Lock`, and `_custom_raw: dict[str, list[str]]` loaded from `custom_words.json` at construction (tolerates missing/corrupt file by returning `{}`).
- `get(code)`:
  - Unknown `code` falls back to `"en"`.
  - Holds `_lock` while looking up or constructing `LanguageModel(code, custom_words=self._custom_raw.get(code, []), data_dir=self.data_dir)`. Construction is therefore single-flight per process: two concurrent requests asking for `urdu` at the same time never build two models. Model construction takes ~0.8–1.0 s for English and ~0.06–0.08 s for Roman-Urdu/Urdu.
  - Returns cached instance thereafter.
- `add_custom_word(code, word)`:
  - Gets/creates the `LanguageModel`, calls `model.add_word(word)` (normalizes `.lower()` for Latin scripts, strips whitespace, rejects empty strings or strings containing spaces; no-op returning `True` if already in `custom_set`).
  - Under `self._lock`, updates `self._custom_raw[model.code] = list(model.custom_words)` and writes `custom_path.with_suffix(".tmp")` (`data/custom_words.tmp`) followed by atomic `tmp.replace(self.custom_path)` (`data/custom_words.json`), UTF-8 JSON with `ensure_ascii=False, indent=2`.
- `available_languages()` returns metadata dicts `code, name, native_name, direction, script` for all 3 languages.

### 3.2 `LanguageModel` (one per loaded language code)
Constructed once per language and cached by `LanguageManager`:
1. `self.words = load_words(data_dir / words_file)` — sorted, unique list of strings (131,194 for English, 6,185 for Roman-Urdu, 9,807 for Urdu). `self.base_word_set = set(self.words)`.
2. `self.dfa = build_dfa(self.words)` — minimal DFA (Daciuk incremental construction). `build_seconds` measures loading words + building this DFA.
3. `self.freq = load_freq(...)` — `word -> float` count map covering every `word` in `self.words` (see §5.5 for priors).
4. `self.bigrams = load_bigrams(...)` — `{(w1, w2): float}` map; 138,076 entries for English, empty `{}` for Roman-Urdu and Urdu.
5. `self.suggester = Suggester(dfa, freq, bigrams, alphabet, word_count=len(self.words), avg_word_len=mean_len)` — holds `Intersector(dfa)` (flat adjacency arrays) and a lazily populated per-`k` ULA cache `self._universal` and sorted word list cache `_ac_words`.
6. Custom-word overlay (`_rebuild_custom()`):
   - `self.custom_words` (sorted list), `self.custom_set` (set).
   - `self.custom_dfa = build_dfa(sorted(self.custom_set))` — rebuilt **only** when a custom word is added, never touching the base 131k-word DFA. Empty set builds a trivial non-accepting root node cleanly.
   - `self.custom_suggester = Suggester(custom_dfa, freq={w: 1e9}, ...)` — frequency prior `10^9` (`log10 = 9.0`) so user-added words win ranking ties and score far above ordinary unigrams.
7. Locking: `self.lock = threading.RLock()`.
   - `is_correct` does **not** take the lock (base DFA is immutable after construction; `custom_dfa` reference is replaced atomically under lock in writers, and readers do a lock-free pointer read which is atomic in CPython).
   - `suggest`, `autocomplete`, `add_word`, and `memory_comparison` acquire `with self.lock:` (`memory_comparison` holds it while constructing the `Trie` and running `trie_to_dfa`, then releases it before measuring base-DFA sizes). Why: `Suggester` lazily initializes shared mutable caches (`_ac_words`, `_ac_neg_lf`, `_ac_lens`, `_universal[k]`, and `Intersector` per-row caches are per-query local) and `memory_comparison` allocates a full trie (~0.5 s, ~70 MB). Serializing these per language prevents two threads from racing while building `_ac_words` or corrupting lazy state, while still allowing English, Roman-Urdu, and Urdu requests to run in parallel with each other.

### 3.3 `Suggester` and `Intersector` (inside `LanguageModel`)
- `Intersector` precomputes once per DFA:
  - `isf`: list of booleans (is final state),
  - `chars`: sorted list of unique transition characters in the DFA, `c2i` char→column index,
  - `out_edges[state]`: list of `(char_index, next_state)` pairs.
  It stores **no** per-query state — all `lev_words` memoization (`lev_ids`, `lev_rows`, `lev_trans`) is allocated per query on the stack, making `Intersector.lev_words` and `Intersector.search` naturally thread-safe even without external locks.
- `Suggester.suggest` caches `UniversalLevenshteinAutomaton` instances per `k` in `self._universal` and caches the sorted dictionary word array for exact autocomplete (`_ac_words`, `_ac_neg_lf`, `_ac_lens`) on first autocomplete call (~0.5 s one-time cost, then `< 1 ms` per query). Both caches are guarded by `LanguageModel.lock` for all HTTP traffic.

### 3.4 `AppState` (web server state, `app.py`)
Attached as `httpd.app_state` and exposed to handlers via `self.server.app_state`:
- `manager: LanguageManager` — shared across all request threads.
- `bench_cache_lock: threading.Lock` and `quick_results: Optional[dict]` — `run_quick_benchmark` acquires `bench_cache_lock`, computes the mini-benchmark once on first request, and returns the cached `state.quick_results` on every subsequent call until server restart (even if the caller passes a different `queries` value).
- `_memory_cache: dict[str, dict]` — per-language `memory_comparison()` results cached by language code in `memory_for(lang)`. (Reads of this dict occur in `Handler` threads without an explicit mutex; worst-case race is two threads both computing the same pure measurement once and storing equivalent dicts.)

---

## 4. Request Lifecycle and Concurrency

### 4.1 HTTP server and threading model
- `create_server(host, port, data_dir=DATA_DIR, preload=True)` creates `ThreadingHTTPServer((host, port), Handler)` with `daemon_threads = True` (request threads do not block interpreter exit on shutdown).
- If `preload=True` (default), a background daemon thread calls `app_state.preload()` which loads the English `LanguageModel` (~1 s) so the first `/api/meta` or `/api/check` request does not pay construction latency. Roman-Urdu and Urdu load lazily on first request for that language.
- Each HTTP request runs on its own thread spawned by `ThreadingHTTPServer`.
  - CPU-bound Python code holds the GIL, so request threads interleave rather than executing Python bytecode truly in parallel; I/O and JSON serialization release/overlap naturally.
  - Because `LanguageModel.suggest` and `autocomplete` hold `lm.lock`, same-language heavy lookups are effectively serialized, keeping p95 latency stable and preventing cache races.
  - `/api/benchmarks/quick` explicitly uses `multiprocessing.get_context("spawn")` with `ProcessPoolExecutor` (`max_workers = max(1, min(4, os.cpu_count() or 4))`) so brute-force DP worker processes start cleanly without inheriting locked mutexes from HTTP server threads. This runs outside `lm.lock` (only `suggest` timing loop after pool shutdown acquires the lock through `lm.suggester` directly — note `run_quick_benchmark` calls `sug.candidates` and `sug.suggest` directly without `lm.lock`, avoiding deadlock with its own pool workers).
- CORS headers: `Access-Control-Allow-Origin: *` on JSON responses; `do_OPTIONS` responds `204` with `Access-Control-Allow-Methods: GET, POST, OPTIONS` and `Access-Control-Allow-Headers: Content-Type`, so the API can also be called from other local origins/tools.
- Static files: `/` and `/index.html` → `web/index.html`; `/style.css` and `/static/style.css` → `web/style.css`; `/app.js` and `/static/app.js` → `web/app.js`. Path traversal is not possible because paths are matched against a fixed whitelist, never concatenated from URL input.
- Error handling:
  - Malformed JSON body → `400 {"error": "Invalid JSON: ..."}` (`except json.JSONDecodeError` at `app.py:577`). Valid JSON that is not an object (e.g. `[1, 2]` or `"abc"`) raises `ValueError("Expected JSON object body")` which falls into the generic handler → `500 {"error": "Expected JSON object body", "type": "ValueError"}`. Non-numeric strings for integer fields (e.g. `k="abc"`) also raise `ValueError` → `500` with `"type": "ValueError"`. Send well-formed JSON objects with numeric types.
  - `/api/check` with `len(text) > 50_000` → `400 {"error": "Text too long (max 50,000 chars)"}` (note: no `"type"` key on explicit `400` responses).
  - `/api/add_word` with empty/whitespace-only `word` → `400 {"ok": false, "error": "Word must not be empty"}`. (`add_word` with internal spaces returns `ok: false` from `model.add_word` — in HTTP `/api/add_word` only empty strings are pre-rejected with `400`; a multi-word string like `"foo bar"` reaches `manager.add_custom_word`, which returns `False` and HTTP returns `200 {"ok": false, "word": "foo bar", ...}`.)
  - Unknown API path → `404 {"error": "Unknown endpoint ..."}`.
  - Unhandled server exception → traceback printed to server stderr and `500 {"error": str(exc), "type": type(exc).__name__}`.
  - All JSON responses include `"Cache-Control": "no-store"` so browser refreshes always get fresh spell-check and benchmark data.

### 4.2 End-to-end flow of `/api/check` (editor underlining)
1. Browser sends `POST /api/check` with `{text, language, k, damerau, use_bigrams, limit}` after user clicks **Check spelling**, clicks **Load sample text**, or pauses typing when **Live check while typing** is enabled (debounced).
2. `Handler.do_POST` clamps `k` to `[1, 2]` and `limit` to `[1, 15]` (default `k=2`, `damerau=True`, `use_bigrams=False`, `limit=5`).
3. `check_text(text, manager, lang, k, damerau, use_bigrams, limit)`:
   - `lm = manager.get(language)` (unknown language codes resolve to `en` and response `"language"` reports `lm.code`, i.e. `"en"`). `check_text` itself does not lowercase/clamp `k` — clamping to `[1, 2]` happens in the HTTP handler and CLI `choices=[1, 2]` (direct Python callers passing other `k` values get whatever `Suggester` computes).
   - `tokens = tokenize(text)` using `TOKEN_RE` — every token has exact `start`/`end` character offsets into the original Python string (`text[start:end] == token["text"]` guaranteed and unit-tested). Whitespace is skipped so browser rendering maps directly to DOM text nodes without reflow offsets.
   - For each token:
     - `number` or `punct` → `correct: True`, `suggestions: []`, `time_ms: 0.0`, does not change `prev_correct_word`.
     - Otherwise `form = word.lower()` for Latin scripts (Roman-Urdu, English) or unchanged for Arabic script (Urdu).
     - `lm.is_correct(form)` (checks base DFA **or** custom DFA) → `correct: True`, sets `prev_correct_word = form`.
     - Latin possessive `form.endswith("'s")` and `lm.is_correct(form[:-2])` → `correct: True`, sets `prev_correct_word = form[:-2]`.
     - Else misspelled: measures `t0 = perf_counter()`, calls `lm.suggest(form, k=k, limit=limit, damerau=damerau, context_word=prev_correct_word if use_bigrams else None, use_bigrams=use_bigrams, explain=True)` → `error_count += 1`, records `time_ms` rounded to 3 decimals and list of `{word, distance, score, steps, frequency, typing_cost}`.
   - Returns `{language, direction, k, damerau, use_bigrams, tokens, word_count, error_count, check_time_ms}` where `word_count` counts `latin`/`urdu` tokens and `check_time_ms` is the sum of misspelled-token suggestion times.
4. `web/app.js` re-renders the `contenteditable` editor surface via `renderEditor({ preserveCaret, caretOverride })`, wrapping each misspelled token span in `<span class="misspelled" data-start="..." data-end="...">` (CSS wavy red underline) and selected span with blue tint while preserving exact text content and spaces, saves/restores caret position via `getCaretOffset(root)`/`setCaretOffset(root, offset)` (`web/app.js:119–148`), guards against out-of-order async responses with monotonically increasing `state.checkSeq` and an in-flight text comparison (rescheduling after 80 ms if the user kept typing), and populates the **Selected word** card and **Errors in text** sidebar. Clicking a suggestion word (or its **Apply** button) calls `applySuggestion(tok, replacement)` which replaces `text[start:end]` (falling back to `text.indexOf(tok.text)` only if offsets no longer match) and immediately re-checks with caret placed after the replacement (`web/app.js:405–422`). Clicking **`+ Add "<word>"` to dictionary** POSTs `/api/add_word`, shows a toast, updates dictionary stats, and re-checks immediately. Correct words in the editor are also clickable: their card shows badge `correct` and a **Force suggestions** button that POSTs `/api/suggest` without `include_correct` (so the API returns `[]` and the card renders the standard "No dictionary words within edit distance..." box; pass `"include_correct": true` via curl or `cli.py suggest --include-correct` to actually rank neighbours of a correct word). Live typing re-checks are debounced by **380 ms** when **Live check while typing** is enabled.

### 4.3 Exact `/api/nfa` and `/api/trace` semantics (inspector tab)
- `GET /api/nfa?word=&k=&text=&lang=` (`build_nfa_inspector` in `app.py:175`):
  - `k` is clamped to **`[0, 3]`** here (`max(0, min(int(k), 3))` — so the visual inspector can also show `k=0` exact match and `k=3` automata; production suggestion endpoints clamp to `[1, 2]`).
  - Alphabet = `sorted(set(lm.info["default_alphabet"]) | set(word.lower()) | set(text.lower()))`.
  - Builds `LevenshteinNFA(word, k, alphabet)` and `determinize(nfa, alphabet)`.
  - Runs explicit NFA simulation on `text` (`start_closure()` then `step_set` per character, lowercasing `ch` if its lowercase is in `alpha`) recording active `(i, e)` states and `accept` boolean at every position `pos = 0..len(text)`.
  - Computes **explicit DFA product intersection** via `intersect_dfas(dfa, _single_word_dfa(text), alphabet)` where `_single_word_dfa(text)` is the linear DFA `0 -t0-> 1 -t1-> ... -> |text|` accepting only `{text}`. The resulting product DFA accepts iff `text` is accepted by the Levenshtein DFA, so `product_intersection.accepts_text` equals `nfa_accepts_text` and `levenshtein_distance(text, word) <= k` (with lowercase normalization). Because `_single_word_dfa(text)` has only one accepting state (`|text|`), the reachable product automaton has at most **1** reachable accepting state and `state_count ≤ |text| + 1` (typically `|text| + 1` when accepted, or a small acyclic prefix DAG when rejected — e.g. for `word="cat", k=1, text="cats"` product has 5 states and accepts).
  - `nfa` comes from `_nfa_diagram_data` (`app.py:105–162`): a full `(i, e)` grid of `(len(word)+1) * (k+1)` node dicts (`id` `"i,e"`, `i`, `e`, `start` bool, `final` bool, `label` `"(i,e)"`) and grouped edges (`from`, `to`, `label`, `kind` ∈ `epsilon` / `match` / `sub` / `insert` — `kind` is a display heuristic for grouped labels: `"match"` only when a single specific char steps `(i,e)→(i+1,e)`, `"sub"` when `i` increases, else `"insert"`; ε edges have `kind: "epsilon"`), with character-set labels `Σ` (all alphabet chars), single char, `¬{...}` (complement of ≤6 chars), or `|n| chars`. `state_count` and `edge_count` in `nfa` refer to this serialized node/grouped-edge list (e.g. for `word="cat", k=1` that is 8 nodes and **16** grouped edges, whereas raw NFA transition counts reported by `cli.py nfa` and `/api/trace` are **185** character transitions + **3** ε-transitions across the same 8 `(i,e)` states).
  - Returns `determinized_dfa` (`state_count`, `edge_count`, `accept_state_count`, `states` up to 160 `{id, final, subsets}` reconstructed via BFS matching `determinize` state IDs, `accepts_text = dfa.accepts_word(text.lower())`), `product_intersection` (`meaning`, `state_count`, `edge_count`, `accept_state_count` ∈ `{0, 1}`, `accepts_text = prod.accepts_word(text.lower())`), `nfa_accepts_text = nfa.search(text.lower())`, `simulation` (list of `{pos, char, active: [[i,e],...], accept}` for `pos = 0..len(text)`, computed on per-step `ch.lower()` for alphabet members), and `dp` (`table = build_table(text[:24], word[:24])` — pure Levenshtein DP, rows = `text`, columns = `word` — `row_labels = ["ε"] + list(text[:24])`, `col_labels = ["ε"] + list(word[:24])`, `levenshtein_distance` and `damerau_distance` computed exactly via `levenshtein_distance(text.lower(), word.lower())` and `damerau_levenshtein_distance(text.lower(), word.lower())`, plus `distance_capped_for_display` true iff either string is longer than 24 chars).
- `GET /api/trace?word=&k=&damerau=&universal=&context=&bigrams=&lang=`:
  - Calls `lm.suggester.trace_search(norm, k, damerau, use_universal, limit=8, context_word=context, use_bigrams=bigrams)`:
    - Times **pure candidate retrieval** (`inter.search` in standard mode, or ULA compile + single lockstep walk in universal non-Damerau mode) as `retrieval_ms`.
    - In standard mode, runs a separate untimed pure-Levenshtein instrumentation pass to count `visited_dfa_states`, `visited_dfa_lev_pairs`, `lockstep_transitions_examined`, `pruned_by_levenshtein`, `levenshtein_states_materialized`, and `levenshtein_transitions_cached`. Note: those walk statistics describe **pure Levenshtein** traversal even when `damerau=True` (whereas `candidate_count` and `candidates_sample` come from the full Damerau `inter.search`, and `suggestions` come from `self.suggest` with the requested `damerau`, `context_word`, `use_bigrams`). In ULA mode `use_universal` in the response reflects the requested flag and the walk counts ULA states/pairs.
    - Times `self.suggest(...)` (end-to-end ranking with `explain=True`) as `suggest_ms`.
    - Estimates full brute-force DP table cells across all dictionary words as `brute_force_estimated_char_comparisons = int(word_count * (avg_word_len + 1) * (len(w) + 1))`, using exact mean dictionary word length (`avg_word_len`, e.g. `8.0405` characters for English).
  - `app.py` additionally attaches `explicit_nfa_dfa` (`nfa_states`, `nfa_transitions_plus_epsilon`, `determinized_dfa_states`, `determinized_dfa_transitions`) built from `LevenshteinNFA(norm, k, alphabet)` + `determinize`.

---

## 5. Data Pipeline and Provenance (`scripts/prepare_data.py`)

### 5.1 How `data/` is generated — and why we never need `wordfreq`
`scripts/prepare_data.py` is **pure Python stdlib** (`random`, `re`, `pathlib`). It never imports `wordfreq` (the string `wordfreq` appears only in comments). It reads exclusively from `all/`:
- `all/filesss/words.txt` (100,000 unique words on disk — originally generated offline by `all/filesss/make_words.py` using `wordfreq`, which is why comments mention `wordfreq`),
- `all/data/raw/count_1w.txt` (333,333 unigram count lines, Norvig/Google Books 1-gram format),
- `all/data/raw/count_2w.txt` (286,358 bigram count lines),
- `all/data/raw/spell-errors.txt` (7,841 `correct: miss1, miss2, ...` lines — Norvig's real human spelling-error collection).

`if __name__ == "__main__"` calls `build_english()`, `build_roman_urdu()`, `build_urdu()` in order. All outputs in `data/` are **committed to git**, so users and graders never need to run `prepare_data.py` (and `./run.sh` only invokes it if the core English dictionary files are absent). Running it is deterministic and overwrites `data/{english_words.txt, english_freq.tsv, english_bigrams.tsv, spell_errors.tsv, benchmark_1000.tsv, benchmark_1000_unfiltered.tsv, benchmark_clean_words.txt, roman_urdu_words.txt, roman_urdu_freq.tsv, urdu_words.txt}` identically — it never writes `data/custom_words.json`.

### 5.2 English dictionary (`english_words.txt`: 131,194 words)
`build_english()` (`prepare_data.py:83–151`):
1. **Base list:** from `all/filesss/words.txt`, keep tokens matching `re.fullmatch(r"[a-z]+", w.lower())` with `len(w) > 1` or `w in ("a", "i")` (drops stray 1-letter tokens other than `a`, `i` → ~99,998 base words).
2. **Unigram counts loaded:** `load_unigram_counts(count_1w.txt, max_lines=250_000)` reads the **first 250,000 lines** of `count_1w.txt` (file is already sorted descending by frequency), keeps `w = parts[0].lower()` matching `[a-z]+` with count `n > 0` and `(len(w) > 1 or w in ("a", "i"))`, storing `max` count if a lowercase key repeats (`count_1w.txt` has both `The` and `the` lines).
3. **Top unigram expansion:** adds the **top 60,000** unigram entries by count into `words` (already clean `[a-z]+` and length-filtered by `load_unigram_counts`).
4. **Spell-error corpus targets:** `parse_spell_errors(spell-errors.txt)` parses `correct: miss1, miss2` lines:
   - `correct` lowercased, must be `.isalpha()`.
   - Each comma-separated misspelling lowercased; `fore*5` frequency suffix stripped at `*`; skip if empty, non-alphabetic (`not w.isalpha()`), or `w == correct`.
   - Deduplicated preserving order via `seen` set → **38,038 unique `(wrong, correct)` pairs** written to `data/spell_errors.tsv` (`wrong\tcorrect`).
   - A target `correct` is added to `words` if `correct in words or unigram.get(correct, 0.0) >= 50_000` (avoids adding noisy non-English or typo headwords that only appear once in `spell-errors.txt`).
5. **Misspelling blacklist:** `wrong_set = {w for w, _ in pairs}`, `correct_set = {c for _, c in pairs}`:
   `blacklist = {w for w in wrong_set if w not in correct_set and unigram.get(w, 0.0) < 10_000_000}`.
   Removed from `words` (`words -= blacklist`). This deliberately removes leaked Google Books OCR errors such as `recieve`, `teh`, `adress` from the dictionary (otherwise `suggest("recieve")` would see `recieve` as correctly spelled and return `[]`). Tokens that are themselves listed as correct headwords for other errors (like `then`, `thin`, `form`, `from`) or have huge real counts (≥10M) are **not** blacklisted.
6. **Synthesized inflections of error-corpus targets:** for `inflect_bases = {c for _, c in pairs if 3 <= len(c) <= 13}` (length 3–13 correct headwords):
   - Plural/`s`: `+es` if ends in `s, x, z, ch, sh`; `c[:-1] + "ies"` if ends in consonant + `y` (`len(c) > 2`); `+s` if it does not end in `s`.
   - Past tense & gerund: if ends in `e` → `+d` and `c[:-1] + "ing"` (or `+ing` unchanged when ending in `ee`); otherwise `+ed` and `+ing`.
   - Past tense of consonant+`y` (`len > 2`): `c[:-1] + "ied"`.
   - Filtered to `re.fullmatch(r"[a-z]+", w)` and `w not in blacklist`, unioned into `words`.
   - Asserts `len(words) >= 100_000`, writes sorted list → **131,194 words**.

> **Why this matters for the 1,000-misspelling benchmark:** `non_dict_pairs` (misspellings `w` not in the final 131,194-word dictionary) is **35,457** of the 38,038 pairs — verified directly from committed files. Because known misspellings below 10M unigram count are blacklisted, sampled benchmark errors are genuinely flagged as errors by `check_text`.

### 5.3 English frequencies (`english_freq.tsv`)
For each `w` in sorted `words`, `estimate_freq(w)` (`prepare_data.py:153–180`):
1. If `w` is in `unigram` (first 250,000 lines of `count_1w.txt`, case-folded) → exact `unigram[w]`.
2. Otherwise build candidate stems `cands`:
   - `ies` (`len > 4`): `w[:-3] + "y"`.
   - `es` (`len > 3`): `w[:-2]`.
   - `s` (`len > 2`): `w[:-1]`.
   - `ing` (`len > 5`): `stem = w[:-3]` → `[stem, stem + "e"]`, plus `stem[:-1]` if `len(stem) > 2 and stem[-1] == stem[-2]` (undoubling, e.g., `running` → `run` after `runn`/`runne`).
   - `ed` (`len > 4`): `stem = w[:-2]` → `[stem, stem + "e"]`, plus `stem[:-1]` if `len(stem) > 2 and stem[-1] == stem[-2]` (e.g., `stopped` → `stopp`/`stoppe`/`stop` → finds `stop`).
3. `best = max(0.25 * unigram[stem])` over candidate stems present in `unigram`.
4. Fallback `800.0` if no stem matched.

**Known quirk (documented, not hidden, English data deliberately unchanged):**
Because `inflect_bases` includes **every** error-corpus headword without part-of-speech filtering, non-verbs/non-nouns get regular verb inflections (`and` → `anded`, `anding`; `too` → `tooed`, `tooing`; `off` → `offed`, `offing`; `of` is protected from blacklist because `off` is... `of` is base word). `offed` is written into `english_freq.tsv` even though its line in `count_1w.txt` (line 254,188) lies beyond `max_lines=250_000`. Then `estimate_freq("offed")` sees `stem = "off"` ending in double `f`, so `stem[:-1]` = `"of"` is also a candidate stem — and `of` has count ~13.15 billion, giving `offed` a frequency prior of `0.25 × 13.15B ≈ 3.29B` (`off` itself has ~284M). Similarly `anded` gets `0.25 × count("and") ≈ 3.25B` and `tooed` gets `0.25 × count("to") ≈ 3.03B`. Consequently synthetic forms like `anded` or `whoed` occasionally appear in suggestion lists (`whoed` appeared at #2 for `whoe` without context before bigram re-ranking lifted `whole` to #1). We left `data/english_words.txt`, `english_freq.tsv`, and `english_bigrams.tsv` **byte-identical** (sha256-verified) so every reported accuracy number matches the committed dictionary.

### 5.4 English bigrams (`english_bigrams.tsv` → 138,076 loaded pairs)
Scans `all/data/raw/count_2w.txt` top-to-bottom. For each line `phrase<TAB>cnt`:
- `w1, w2` = `phrase.lower().split()` if exactly 2 tokens.
- Both `w1` and `w2` must be in the final 131,194-word dictionary `wset`.
- `cnt` parsed via `int(float(cnt))`.
- Appends until **`len(bigrams) == 150_000`**, then stops and writes all 150,000 `(w1\tw2\tn)` lines to `data/english_bigrams.tsv`.
Why does `len(lm.bigrams)` equal **138,076** rather than 150,000? `count_2w.txt` contains differently capitalized raw phrases (e.g. `In The` and `in the` or `a A` variants) that normalize via `.lower()` to the **same `(w1, w2)` key**. `load_bigrams` inserts rows into a Python dict `bigrams[(parts[0], parts[1])] = float(parts[2])`, so duplicate normalized keys overwrite earlier ones, collapsing 150,000 TSV lines into **138,076 distinct `(w1, w2)` pairs** (verified by counting unique key pairs in the TSV). Last occurrence's count wins (not summed).

### 5.5 Benchmark sample files (`prepare_data.py:215–234`)
All drawn with a single `rng = random.Random(42)` stream in this exact sequence (order matters for reproducibility):
1. `non_dict_pairs = [(w, c) for (w, c) in pairs if w not in words]` — **35,457** pairs (verified).
   - `benchmark_1000.tsv`: `rng.sample(non_dict_pairs, 1_000)` → **1,000** `(wrong, correct)` tab-separated pairs. Every misspelling `w` is guaranteed **not** to be in the dictionary, so `lm.suggest(w)` never short-circuits to `[]` via `is_correct`. **997** of the 1,000 labeled targets `c` are in the dictionary (3 are rare corpus headwords such as `sackfuls` that failed the `words.txt` / `unigram >= 50,000` filter).
2. `sample_all = rng.sample(pairs, 1_000)` — drawn from **all 38,038** pairs (using the continued RNG state).
   - `benchmark_1000_unfiltered.tsv`: **1,000** pairs. Includes **86** pairs whose `wrong` string is itself in the dictionary (real-word misuses in the raw corpus, such as homophone/confusable substitutions), and overlaps 25 pairs with `benchmark_1000.tsv`.
3. `benchmark_clean_words.txt`: first **1,000** words of `[w for w, _ in sorted(unigram.items(), key=lambda kv: -kv[1]) if w in words]` — the 1,000 most frequent `count_1w.txt` tokens present in our dictionary, all guaranteed in-vocabulary.

### 5.6 Roman-Urdu dictionary (`roman_urdu_words.txt` / `roman_urdu_freq.tsv`: 6,185 words)
`build_roman_urdu()` (`prepare_data.py:366–430`):
- Starts from whitespace-separated tokens in three curated constant blocks in the script: `ROMAN_URDU_BASE`, `ROMAN_URDU_EXTRA`, and `ROMAN_URDU_COMMON_ADD` (the latter extended with common everyday Roman-Urdu vocabulary such as `doost` context words, body/food/time/school terms so sample sentences only contain the intended typos). `raw_words` remembers these base tokens (`base_set`).
- Keeps `[a-z]+` tokens of length ≤16, then adds inflectional variants of stems of length 3–9 (skipping stems already ending in `on`, `ain`, `ay`, `ai`, `ao`):
  - Consonant-final stems: `+o`, `+on` (oblique/plural).
  - Vowel-`a`-final stems: `+ye` (and `+a` already present); other stems: `+a`, `+e`, `+i`.
- Drops tokens outside length 1–14 or non-alphabetic, and removes pure English gloss words that appeared as translations in the curated lists (`english_glosses - {"match", "phone", "bill", "card", "cool", "hot", "juice", "case"}` — those 8 common loanwords are intentionally kept).
- Writes sorted **6,185** unique words to `data/roman_urdu_words.txt` and writes `data/roman_urdu_freq.tsv` with heuristic priors:
  - **50,000** for tokens in `base_set` (curated base vocabulary),
  - **3,000** for generated inflections (the `elif w in base_set: 15000` branch is unreachable because the `if w in base_set` branch catches all base tokens first).
- `load_freq` reads these explicit values so every Roman-Urdu word has either `log10(50000) ≈ 4.699` or `log10(3000) ≈ 3.477` as its frequency prior.
- `bigrams_file` is `None` → `bigrams = {}` → `bigram_count = 0`.

### 5.7 Urdu dictionary (`urdu_words.txt`: 9,807 words, Arabic/Perso-Arabic script)
`build_urdu()` (`prepare_data.py:536–571`):
- Tokens from `URDU_BASE`, `URDU_NOUNS`, `URDU_WORDS_EXTRA`, `URDU_COMMON_ADD` plus all forms in `URDU_VERBS_ROOTS` tuples, keeping tokens whose characters all lie in `\u0600`–`\u06FF`.
- Productive noun suffixes on every word of length ≥2: `یں`, `وں`, `ات`, `ہے`, `ہیں`, `کا` (from `" کا"`), `کی` (`" کی"`), `کے` (`" کے"`), appended directly without space after `.strip()` (`w + "کا"` etc.) and filtered to `\u0600`–`\u06FF`.
- Common adjectives block plus `+ی`, `+ا`, `+ے`, `+یں` forms.
- Final filter `all('\u0600' <= ch <= '\u06FF')`, sorted set → **9,807** words in `data/urdu_words.txt`.
- **Verified tokenizer compatibility:** although `build_urdu` accepts the wider `\u0600–\u06FF` range, we verified that **0 characters** in the 9,807 generated words fall outside `TOKEN_RE`'s letter ranges `[\u0621-\u065F\u0671-\u06D3]`, and **all 9,807 words** tokenize into exactly one `kind="urdu"` token whose `text` equals the word.
- Frequencies: `freq_file = None` → `load_freq` uses `default_prior = 20000.0` → `freq[w] = 20000.0 / max(1, len(w) - 3)` for every word (inverse-length prior — shorter words get higher `log_freq`). `bigram_count = 0`.
- Rendering: `direction = "rtl"`, `native_name = "اردو"`, `script = "arabic"`, `default_alphabet` is 37 Perso-Arabic letters (`ءاآبپتٹثجچحخدڈذرڑزژسشصضطظعغفقکگلمنںوہھۃیےئ`) used for NFA alphabet and ULA.

---

## 6. File and Directory Layout (Repository Root)

```
.
├── app.py                        # Stdlib HTTP server + JSON API + inspector/trace builders
├── cli.py                        # Terminal CLI (9 subcommands)
├── run.sh                        # One-command launcher (./run.sh --port 8000)
├── README.md                     # Project overview, quick start, real results, links to docs/
├── .gitignore                    # Ignores __pycache__, data/custom_words.json, bf_cache.json
├── spellcheck/
│   ├── __init__.py               # __version__
│   ├── dictionary.py             # Trie, DFA, Daciuk build_dfa, trie_to_dfa, memory accounting
│   ├── levenshtein.py            # Distances, DP table, edit_steps, LevenshteinNFA, determinize, intersect_dfas, row automaton
│   ├── universal.py              # Universal Levenshtein Automaton (bitmask configs + shared closures)
│   ├── search.py                 # Intersector, Suggester, typing_cost, autocomplete, trace_search
│   ├── language.py               # LANGUAGES config, LanguageModel, LanguageManager, persistence
│   ├── spellcheck.py             # TOKEN_RE, tokenize, check_text
│   └── benchmark.py              # Full benchmark suite + Markdown report generator + bf_cache
├── scripts/
│   └── prepare_data.py           # Reproducible stdlib generator for data/ from all/ raw corpora
├── data/                         # Committed dictionaries, frequencies, bigrams, benchmark samples
│   ├── english_words.txt         # 131,194 words
│   ├── english_freq.tsv          # 131,194 rows
│   ├── english_bigrams.tsv       # 150,000 lines (138,076 unique w1 w2 keys when loaded)
│   ├── roman_urdu_words.txt      # 6,185 words
│   ├── roman_urdu_freq.tsv       # 6,185 rows (50,000 base / 3,000 inflected priors)
│   ├── urdu_words.txt            # 9,807 words
│   ├── spell_errors.tsv          # 38,038 unique (wrong, correct) pairs
│   ├── benchmark_1000.tsv        # 1,000 non-dictionary misspellings (seed 42)
│   ├── benchmark_1000_unfiltered.tsv  # 1,000 unfiltered pairs (next seed-42 draw)
│   ├── benchmark_clean_words.txt # 1,000 frequent in-dictionary words
│   └── custom_words.json         # (not committed) created only when user adds custom words
├── web/
│   ├── index.html                # 4-tab UI shell
│   ├── style.css                 # Styling, wavy underlines, RTL Urdu styles, SVG graph styles
│   └── app.js                    # Vanilla JS: state, API client, editor, inspector, benchmarks
├── benchmark_results/
│   ├── results.json              # Committed full benchmark output (source of truth for numbers)
│   ├── REPORT.md                 # Committed auto-generated Markdown summary
│   └── bf_cache.json             # (git-ignored, local) cached brute-force DP maps + CPU/wall totals
├── docs/
│   ├── ALGORITHMS.md             # Automata theory, invariants, proofs, scoring formulas, complexity
│   ├── ARCHITECTURE.md           # This file
│   ├── EVALUATION.md             # Benchmark methodology, full tables, ceiling analysis, caveats
│   ├── USER_GUIDE.md             # Web UI guide, CLI reference, REST API schemas, curl examples, FAQ
│   └── SPEC_AUDIT.md             # Assignment OCR transcription note, all/ audit, traceability matrix
├── tests/
│   ├── __init__.py
│   ├── helpers.py                # Shared cached manager + symlinked temp-dir isolation helper
│   ├── test_dictionary.py        # Trie/DFA/Daciuk/trie_to_dfa tests
│   ├── test_levenshtein.py       # Distance DP, NFA, determinization, OSA row automaton, edit steps
│   ├── test_search_languages.py  # Intersection exactness, ranking, autocomplete, Roman-Urdu/Urdu
│   ├── test_universal.py         # ULA config counts, language equivalence, candidate-set equality
│   └── test_spellcheck_api.py    # Tokenizer, Urdu punctuation, custom words, HTTP server endpoints
└── all/                          # Original pre-existing submission — PRESERVED UNTOUCHED (read-only)
    ├── data/raw/                 # Raw input corpora consumed by scripts/prepare_data.py
    ├── filesss/                  # Partial trie/DFA prototype + words.txt (audited in SPEC_AUDIT.md)
    ├── spell-checker/            # Standalone 5-word test script (audited)
    └── suggest.py                # Broken prototype (imports missing wordfreq / levenshtein)
```

---

## 7. Testing and Isolation Strategy

- **Test runner:** stdlib `unittest` — `python3 -m unittest discover -s tests -t . -v` or `python3 cli.py test` (identical discovery of `tests/test*.py`, 36 tests total).
- **Isolation of mutable state:**
  - `tests/helpers.py` provides `shared_manager()` (process-wide cached read-only `LanguageManager` over `data/`) for tests that never add custom words.
  - Any test that exercises `add_word` or HTTP write endpoints calls `make_isolated_data_dir()`, which creates a fresh `/tmp/spelltest_XXXX/` directory and **symlinks** all committed data files into it (fast — no 7 MB copies), omitting `custom_words.json`. The HTTP server integration test starts `create_server("127.0.0.1", 0, data_dir=tmp, preload=False)` (OS-assigned ephemeral port `0`, so it never collides with a running server on port 8000) in a daemon thread and cleans up with `cleanup_dir` (`shutil.rmtree`) in `tearDownClass`/`tearDown`. Consequently `data/custom_words.json` is **never** created in the working tree by running the test suite.
- Exact test inventory (36 tests — verified via `grep -c "def test_" tests/test_*.py`):
  - `tests/test_dictionary.py` (7): `test_trie_and_dfa_recognize_same_language`, `test_minimal_dfa_state_counts_known_cases`, `test_daciuk_matches_bottom_up_minimization_random_sets`, `test_unsorted_input_rejected_and_duplicates_ignored`, `test_prefix_navigation`, `test_compact_memory_estimate_formula`, `test_real_dictionary_minimization_reduces_memory`.
  - `tests/test_levenshtein.py` (7): `test_known_distances`, `test_table_bottom_right_matches_distance`, `test_edit_steps_non_trivial`, `test_nfa_and_dfa_match_dp_exhaustively`, `test_dfa_smaller_or_equal_conceptual_states`, `test_intersect_dfas_product_matches_brute_force`, `test_row_automaton_standard_and_damerau_exhaustive`.
  - `tests/test_search_languages.py` (10): `test_lockstep_candidates_equal_bruteforce_dp`, `test_typical_corrections_top1`, `test_correct_word_returns_no_suggestions_by_default` (also asserts `lm.suggest(..., include_correct=True)` ranks `"computer"` for `"computer"`), `test_damerau_transposition_vs_pure_levenshtein`, `test_keyboard_distance_costs`, `test_universal_automaton_candidates_match_standard`, `test_bigram_context_changes_top1`, `test_autocomplete_exact_and_tolerant`, `test_roman_urdu_and_urdu_models`, `test_custom_words_persist_to_disk_without_touching_real_data`.
  - `tests/test_universal.py` (3): `test_num_configs_formula`, `test_compiled_query_matches_dp_exhaustively`, `test_ula_matches_dp_on_english_sized_strings`.
  - `tests/test_spellcheck_api.py` (9): 4 pure text/tokenizer tests (`test_tokenize_offsets_exact`, `test_check_text_flags_misspellings_and_preserves_offsets`, `test_check_text_urdu`, `test_urdu_punctuation_not_absorbed_into_words`) and 5 HTTP integration tests against an ephemeral-port `ThreadingHTTPServer` on an isolated symlinked temp data dir (`test_static_files_served`, `test_health_and_meta`, `test_check_suggest_autocomplete_endpoints`, `test_nfa_and_trace_endpoints`, `test_add_word_persists_in_isolated_server_state`).
  - Note: `/api/memory` and `/api/benchmarks/quick` (which build a full trie and spawn a process pool, respectively) are **not** run inside the unit test suite so `unittest` stays fast (~16 s); both are smoke-tested live against the running server (see `README.md`).
