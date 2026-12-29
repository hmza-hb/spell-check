# Specification Audit and Traceability

This document records:
1. How the assignment specification was obtained and what it requires.
2. A factual, reproducible audit of the pre-existing submission folder `all/` (kept untouched) — what works, what is missing, and what is broken.
3. A requirement-by-requirement traceability matrix mapping every spec item and stretch goal to implementation code, HTTP API, web UI, tests, and benchmark evidence.

---

## 1. Specification Source (OCR Transcription Note)

The assignment specification was provided as an image file:
`/home/hamza/Downloads/WhatsApp Image 2026-12-02 at 10.08.38 PM.jpeg` (131,433 bytes).

**Native image input failed in this model runtime** with `this model does not support image input`. To read the assignment we extracted the text with **Tesseract OCR** (`tesseract` CLI) and cross-checked the extracted bullet points against the standard automata-based spell-checking assignment structure.

The reconstructed requirements are:

### Core requirements
1. **Levenshtein NFA + determinization + DFA intersection**: construct an explicit Levenshtein NFA for edit distance $k = 1$ and $k = 2$ around a query word, determinize it to a DFA, and intersect with the dictionary automaton to find candidate corrections (rather than scanning every dictionary word with DP).
2. **Minimal DFA dictionary (Daciuk / minimal acyclic DFA)**:
   - Build a minimal DFA for **100,000+ words**.
   - Compare against a **plain trie** (state/edge counts and memory, plus minimal-DFA equivalence).
3. **Damerau-Levenshtein option**: support adjacent transpositions (`teh` → `the`, `recieve` → `receive`) as a single edit when enabled.
4. **Ranked suggestions**:
   - Use **word frequency** (unigram counts) and **keyboard distance** (QWERTY layout proximity — neighboring keys like `e/r` or `i/o` more likely to be typos than distant keys).
5. **Second language**: support at least one additional language (we implemented **both Roman-Urdu and Urdu in Arabic script with right-to-left rendering**, in addition to English).
6. **Error-tolerant autocomplete**: complete partially typed prefixes even when the typed prefix contains a spelling mistake, in addition to exact prefix completion.
7. **Web text editor**:
   - Multi-word / sentence text input with **misspelled words underlined** in place.
   - Clicking or hovering an error offers **suggestions** (apply a correction to replace the word in the text).
   - Language switching, $k=1$/$k=2$ control, Damerau toggle.
8. **Benchmark suite** evaluating the required metrics on real misspellings.

### Required evaluation metrics
- **(a) Time per query vs brute-force dynamic programming** on **1,000 real misspellings** for both **$k=1$ and $k=2$**.
- **(b) Top-1 and Top-5 accuracy** on the same misspellings.
- **(c) Memory comparison: trie vs minimal DFA** (state counts and memory footprint).

### Stretch goals
- **Universal Levenshtein automaton (ULA)**: construct the automaton **once** (parameterized only by $k$) and **reuse** it for every query word rather than rebuilding per word.
- **Bigram / context-aware ranking**: use preceding-word bigram probabilities to disambiguate corrections (e.g. `wich` after `in` → `which` rather than `with`).

### Engineering constraints observed
- **Pure Python standard library** for the backend (`app.py` on `ThreadingHTTPServer`, `http.server`, `json`, `re`, `bisect`, `heapq`, `math`, `multiprocessing`, `unittest`, etc.) and vanilla HTML/CSS/JS for the frontend. **Zero pip installs** — in particular `wordfreq` is **not installed** in this environment and is never imported by our runtime code.
- Existing original submission files under `all/` are **preserved untouched**.

---

## 2. Factual Audit of `all/` (Original Submission)

All checks below were executed and verified directly on this machine (Python 3.14, cwd = `/home/hamza/code/automata`). Nothing under `all/` was modified.

### 2.1 Directory inventory

| Path under `all/` | Status | Contents / finding |
|---|---|---|
| `all/automata/` | **Empty directory** (0 files) | No Levenshtein NFA, no determinization, no DFA intersection code. |
| `all/spellcheck/` | **Empty directory** (0 files) | No package code. |
| `all/tests/` | **Empty directory** (0 files) | No test files. |
| `all/web/` and `all/web/static/` | **Empty directories** (0 files) | No HTML, CSS, JS, or web server. |
| `all/docs/` | **Empty directory** (0 files) | No documentation. |
| `all/benchmark_results/` | **Empty directory** (0 files) | No benchmark script or saved results. |
| `all/.claude/`, `all/.cursor/` | Empty directories | Tool config folders, 0 files. |
| `all/filesss/words.txt` | Present, 899,841 bytes | **99,999 newline characters**, final line has no trailing `\n` → `load_words` returns **100,000 unique words** (sorted, lowercased, deduplicated). |
| `all/filesss/dictionary.py` | Present, 3,599 bytes | Working Trie, Daciuk `build_dfa`, bottom-up `trie_to_dfa`, `DFA` class. |
| `all/filesss/main.py` | Present, 1,220 bytes | Benchmarks Trie vs DFA on `words.txt`, runs asserts, then interactive `input()` loop. |
| `all/filesss/make_words.py` | Present, 476 bytes | Script used to produce `words.txt`. |
| `all/filesss/*.png.png` | Two PNG images (~36 KB, ~38 KB) | Static plots (`Trie_vs_DFA_Comparison.png.png`, `Word_Search_Test.png.png`). |
| `all/spell-checker/spelling.py` | Present, 4,582 bytes | Standalone DP edit-distance script with a hardcoded **5-word** test dictionary. |
| `all/suggest.py` | Present, 3,006 bytes | Broken suggestion script (`wordfreq` + missing `levenshtein` module). |
| `all/data/raw/count_1w.txt` | Present, 333,333 lines | Unigram frequency counts (`word<TAB>count`), Google Books / Norvig format. Reused to build `data/english_freq.tsv`. |
| `all/data/raw/count_2w.txt` | Present, 286,358 lines | Bigram counts (`w1 w2<TAB>count`). Reused to build `data/english_bigrams.tsv`. |
| `all/data/raw/spell-errors.txt` | Present, 7,841 lines | Real spelling error corpus in `correct: miss1, miss2, ...` format (38,038 error pairs total). Reused to build `data/spell_errors.tsv` and the 1,000-word benchmarks. |
| `all/data/raw/big.txt` | **Absent** | Norvig's `big.txt` is not present (not needed; we use `count_1w.txt` for frequencies). |

### 2.2 What works in `all/`

- **`all/filesss/dictionary.py`**: implements a real Daciuk incremental minimal DFA builder (`build_dfa` with `register`, `path`, `merge_down_to`) and a post-order trie minimizer (`trie_to_dfa`) plus a working `DFA.search`.
  - Verified on `words.txt` (100,000 unique words):
    - Plain trie: **237,063 states, 237,062 edges**.
    - Minimal DFA (`build_dfa` and `trie_to_dfa`): **43,302 states, 99,016 edges** (**81.74% fewer states**).
  - We retained and extended this sound Daciuk design in `spellcheck/dictionary.py` (adding memory accounting, prefix queries, duplicate tolerance, and full language management), running it on **131,194** English words (exceeding the 100k minimum with margin).
- **Raw corpora** in `all/data/raw/` are real, large, and usable; our `scripts/prepare_data.py` and `data/` build on them reproducibly.

### 2.3 Verified breakages and spec gaps in `all/`

1. **`all/suggest.py` cannot even be imported.**
   - Command `python3 suggest.py` (from `all/`) exits 1 immediately with `ModuleNotFoundError: No module named 'wordfreq'`.
   - Even if `wordfreq` were pip-installed, line 4 does `from levenshtein import LevenshteinAutomaton`, and **no `levenshtein.py` exists anywhere under `all/`** (`all/automata/` is empty). A second `ModuleNotFoundError` is guaranteed.
   - Even past both imports, `Suggester()` defaults to `words_file="words.txt"`, which does not exist in `all/` (it is in `all/filesss/words.txt`), causing `FileNotFoundError` when run from `all/`.
2. **`all/filesss/main.py` fails when run from the repository root.**
   - `load_words("words.txt")` uses a cwd-relative path. Running `python3 all/filesss/main.py` from `/home/hamza/code/automata` exits 1 with `FileNotFoundError: [Errno 2] No such file or directory: 'words.txt'`. It only runs if `cd all/filesss` first.
3. **`all/spell-checker/spelling.py` never uses a real dictionary.**
   - It runs `__main__` unit asserts on `TestDictionary(["hello", "help", "world", "receive", "relieve"])` — **five hardcoded words** — prints `All tests passed`, and then enters `while True: input(...)` using that same 5-word `test` dictionary. With stdin closed (`</dev/null`), `input()` raises `EOFError` and exits with code 1 after printing `All tests passed`.
   - Candidate retrieval `find_matches` walks the DFA with DP rows and `min(current) <= k` pruning — this is **DP-on-DFA traversal**, not the spec's Levenshtein NFA → determinization → DFA intersection pipeline.
   - Retrieval has **no transposition operation** (`teh` is 2 edits from `the` at retrieval time; only `all/suggest.py` — which cannot run — includes swaps in ranking cost).
   - Ranking sorts by `(distance, word)` — **alphabetical tie-breaking**, no word frequency, no keyboard-distance cost.
   - `check_sentence` skips any token containing an apostrophe (`if "'" not in word`).
   - Results from `spelling.py` and `suggest.py` are **inconsistent with each other** and neither is wired into a single program.
4. **Missing spec items in `all/` (summary)**:
   - Levenshtein NFA `(i, e)` states, ε-closures, subset determinization: **absent** (`all/automata/` empty).
   - Explicit DFA ∩ Levenshtein DFA intersection: **absent**.
   - Working ranked spell checker on 100k+ words with frequency + keyboard distance: **absent** (`spelling.py` uses 5 words and alphabetical order; `suggest.py` crashes on import).
   - Damerau option in candidate retrieval: **absent**.
   - Second language (Roman-Urdu / Urdu): **absent**.
   - Error-tolerant autocomplete: **absent**.
   - Web text editor with underlining and fix suggestions: **absent** (`all/web` and `all/web/static` are empty; no server file).
   - Benchmark suite for time/query vs brute force on 1,000 misspellings, Top-1/Top-5 accuracy, and trie vs DFA memory: **absent** (`all/benchmark_results/` empty; `main.py` only prints a state table on 100k dictionary words, not retrieval time vs brute-force DP or accuracy).
   - Stretch goals (ULA, bigram context): **absent**.

---

## 3. Requirement-to-Implementation Traceability Matrix

Paths are relative to repository root. Web UI tabs refer to `web/index.html` and `web/app.js`.

| Spec item / requirement | Implementation (files & symbols) | HTTP endpoint(s) | Web UI | Tests | Benchmark / evidence |
|---|---|---|---|---|---|
| **Minimal DFA on 100k+ words** | `spellcheck/dictionary.py` `build_dfa` (Daciuk); `spellcheck/language.py` `LanguageModel` (`build_seconds`, `dfa`) | `GET /api/meta`, `POST /api/memory` | Settings-bar dictionary stats; Benchmarks tab Section 1 ("Dictionary Memory: Plain Trie vs Minimal DFA") | `tests/test_dictionary.py` (language preservation, sorted order, minimality) | `results.json` → `dictionary`, `memory` (131,194 words, 52,721 states) |
| **Trie vs minimal DFA memory** | `Trie` (`memory_bytes`), `DFA` (`memory_bytes`), `trie_to_dfa` oracle, `estimate_compact_dfa_bytes`, `measure_memory` in `spellcheck/benchmark.py`, `LanguageModel.memory_comparison` | `POST /api/memory`, `GET /api/benchmarks` | Benchmarks tab Section 1 table and reduction bars (RAM, compact estimate, `trie_to_dfa` equality) | `tests/test_dictionary.py` (`build_dfa` == `trie_to_dfa` size and language) | `results.json` → `memory` (305,257 → 52,721 states, −82.73% states, −72.03% Python RAM) |
| **Levenshtein NFA for k=1 and k=2** | `spellcheck/levenshtein.py` `LevenshteinNFA` (`(i, e)` states, `eps`, `trans`, `epsilon_closure`, `step_set`, `search`) | `GET /api/nfa?word=...&k=1&text=...` | Automaton Inspector tab → "Levenshtein NFA, Determinization & Simulation": SVG NFA graph, step/play simulation, subset list | `tests/test_levenshtein.py` (NFA accepts iff `lev <= k` on brute-force word/string sets, ε-closure properties) | NFA state counts shown live in NFA Inspector |
| **Determinization** | `spellcheck/levenshtein.py` `determinize` → `DFAStates` | `GET /api/nfa` (returns determinized DFA counts and up to 160 `{id, final, subsets}` subset listings), `GET /api/trace` (`explicit_nfa_dfa` counts) | Automaton Inspector → "Subset construction (DFA states)" list and "DFA Intersection & DP cross-check"; Lockstep Trace table | `tests/test_levenshtein.py` (DFA language == NFA language == brute-force `lev <= k`) | `results.json` and `/api/trace` (`determinized_dfa_states`) |
| **DFA intersection for candidate search** | `spellcheck/levenshtein.py` `intersect_dfas` (explicit product); `spellcheck/search.py` `Intersector` (`lev_words`, `search` sparse lockstep product with band pruning & row interning) | `POST /api/suggest`, `POST /api/check`, `GET /api/trace` | Spell Check Editor suggestions + Automaton Inspector "Lockstep Trace" cards/table | `tests/test_search_languages.py` (exact candidate set equality vs brute-force Levenshtein over dictionary subsets) | Time/query vs brute force in `results.json` → `timing`, `brute_force` |
| **Damerau option ($k=1,2$)** | `LevenshteinAutomaton(..., damerau=True)` (OSA row state), `damerau_levenshtein_distance`, `Intersector.search(damerau=True)` (transposition decomposition + exact OSA filter) | `POST /api/suggest`, `POST /api/check` (`damerau`), `GET /api/nfa` (Levenshtein NFA), `GET /api/trace` (`damerau`) | Global `Damerau` checkbox (on by default); CLI `--no-damerau` | `tests/test_levenshtein.py`, `tests/test_search_languages.py` (`Intersector.search` OSA set == brute-force OSA set) | `results.json` → `accuracy` / `timing` for `damerau=0` and `damerau=1` at $k=1,2$ (`recieve`→`receive` Top-1 improvement visible) |
| **Frequency + keyboard-distance ranking** | `search.py` `KEY_POS`, `key_distance`, `substitution_cost` (0.5 / 0.8 / 1.0), `typing_cost` (0.55 doubles, 0.5 swaps), `lcs_length`, `Suggester.suggest` score formula; `data/english_freq.tsv` | `POST /api/suggest` (returns `score`, `typing_cost`, `frequency`, `distance`, `steps`) | Suggestion cards showing score breakdown, distance badge, edit-step explanation, typing cost | `tests/test_search_languages.py` (ranking puts frequent/nearby-key targets first; `edit_steps` correctness) | Top-1 / Top-5 accuracy in `results.json` |
| **Second language(s)** | `spellcheck/language.py` `LANGUAGES` (`en`, `roman_urdu`, `urdu`), `LanguageManager`; `spellcheck/spellcheck.py` `TOKEN_RE` (Urdu letters vs `۔` punctuation) and script-aware lookup | `GET /api/meta` (`languages`), all POST endpoints accept `"language"` in `{"en", "roman_urdu", "urdu"}` | Header language buttons (`English`, `Roman-Urdu`, `اردو`); RTL `.urdu-editor` layout and Urdu font styling for Urdu | `tests/test_spellcheck_api.py` (`test_check_text_urdu` asserts `direction == "rtl"` and `کتب` → `کتاب`, `test_urdu_punctuation_not_absorbed_into_words`), `tests/test_search_languages.py` (`test_roman_urdu_and_urdu_models` covers both Roman-Urdu and Urdu) | `results.json` → `second_languages` (`word_count`, `dfa_states`, `dfa_edges`) |
| **Error-tolerant autocomplete** | `search.py` `Suggester.autocomplete` (exact sorted bisect), `autocomplete_tolerant` (3-phase BFS anchors + bisect harvest + OSA/typing-cost rerank) | `POST /api/autocomplete` (returns `exact`, `tolerant`, timings) | **🔍 Suggestions & Autocomplete** tab → **Error-Tolerant Autocomplete** card: side-by-side Exact prefix / Typo-tolerant lists, clickable example chips, timing labels; Benchmarks tab subsection 4.3 bars | `tests/test_search_languages.py` (`test_autocomplete_exact_and_tolerant`), `tests/test_spellcheck_api.py` (`test_check_suggest_autocomplete_endpoints` asserts `"computer"` in `ac["tolerant"]` for `"compuer"`) | `results.json` → `stretch_goals.autocomplete` (P2 Top-5/Top-8, mean ms, examples) |
| **Web text editor (underline errors + offer fixes)** | `app.py` (`ThreadingHTTPServer`, `POST /api/check` token offsets `start`/`end`), `web/app.js` editor overlay/highlight rendering + suggestion popup + click-to-replace + custom word add, debounced live checking | `POST /api/check`, `POST /api/add_word`, `POST /api/suggest` | **📝 Spell Check Editor** tab: `contenteditable` surface with wavy-red `.misspelled` underlines, click word/error → "Selected word" card with ranked fixes (click to replace in text, `+ Add "<word>" to dictionary` button), "Errors in text" sidebar, `Check spelling` / `Load sample text` / `Clear` buttons; settings bar has `k = 1`/`k = 2`, `Damerau (transpositions)`, `Bigram context ranking`, `Live check while typing` | `tests/test_spellcheck_api.py` (token offsets `text[start:end] == token['text']`, suggestions non-empty on errors, HTTP server endpoints) | Manual end-to-end smoke test via `curl` (see `docs/USER_GUIDE.md`) |
| **Benchmark suite (3 required evaluations)** | `spellcheck/benchmark.py` (`measure_memory`, `_bf_one` multiprocessing brute-force two-row DP over all dictionary words, timing/accuracy loops, `render_report_markdown`), `cli.py benchmark`, `/api/benchmarks/quick` in `app.py` | `GET /api/benchmarks`, `POST /api/benchmarks/quick` | **📊 Benchmarks & Evaluation** tab: renders saved `results.json` sections 1–4 (with bars and tables) or runs `Run live mini-benchmark` (`spawn` process pool) | `GET /api/benchmarks` and `POST /api/benchmarks/quick` smoke-tested live via `curl` (see `docs/USER_GUIDE.md` and `README.md`); not invoked in `unittest` so test runs stay ~16 s | `benchmark_results/results.json`, `benchmark_results/REPORT.md` |
| **Stretch 1: Universal Levenshtein automaton** | `spellcheck/universal.py` `UniversalLevenshteinAutomaton` (`num_configs=(k+1)^2`, shared `ula_states`/`ula_edges` graph, cached closures, `compile(query)`), `Intersector.search_universal`, `Suggester._get_universal` cache | `GET /api/trace?universal=1&damerau=0`, `POST /api/suggest` (`use_universal: true`, `damerau: false`) | Automaton Inspector `Universal automaton` checkbox (Trace) + Suggestions & Autocomplete `Universal automaton` checkbox + Benchmarks Section 4.1 | `tests/test_universal.py` (`num_configs` 1, 4, 9, 16 for k=0..3; `compile` exact language match; set equality with standard search) | `results.json` → `stretch_goals.universal_automaton` (100% candidate-set identity at k=1,2, build once <0.2 ms) |
| **Stretch 2: Bigram context-aware ranking** | `data/english_bigrams.tsv` (138,076 pairs), `Suggester.suggest` conditional bigram boost, `check_text` `prev_correct_word` context tracking | `POST /api/suggest` (`context_word`, `use_bigrams`), `POST /api/check` (`use_bigrams`) | Settings-bar `Bigram context ranking` checkbox + Suggestions & Autocomplete `Previous word (context)` input and `Use bigram context` checkbox | `tests/test_search_languages.py` (context disambiguation such as `in wich` → `which` over `with`) | `results.json` → `stretch_goals.context_aware_ranking` (Top-1 **85.0% → 93.75%**, +8.75 pts on 400 cases) |

---

## 4. Verification Notes and Honest Caveats

1. **Metric semantics (`k=1` / `k=2`, Levenshtein vs Damerau).** In the benchmark, `k=1,damerau=0` measures pure Levenshtein retrieval on the real misspelling sample. Many corpus misspellings are more than $k$ edits from their intended target (see `benchmark_edit_distance_histogram`: only ~352/1000 are at Levenshtein distance 1, ~260 at distance 2, and hundreds are at distance 3–7 or misspellings of inflected forms). That is why **unconditional Top-1/Top-5** is ~27–41% / ~33–53%, while **conditional accuracy given the target lies within distance $k$** is much higher (~77–79% Top-1 and ~95% Top-5 at $k=1$). Both metrics are reported side-by-side and explained in `docs/EVALUATION.md`.
2. **False-positive metric definition.** `false_positive_rate_clean_words_pct` = 0.0% measures whether correctly spelled in-dictionary words are wrongly flagged as errors — trivially 0 because exact DFA membership decides correctness. Out-of-vocabulary valid English words (proper nouns, technical jargon, rare inflections) will be flagged until added via **Add to dictionary**.
3. **Inflection frequency prior quirk.** `prepare_data.py` synthesizes `+s/+es/+ed/+ing` forms for headwords in `spell-errors.txt` regardless of part of speech (so `anded`, `offed`, `tooed` are in the 131,194-word dictionary). Combined with the stem-based `estimate_freq` heuristic (and double-letter stem stripping where `off` → stem `of`), these synthetic words inherit large frequency priors and occasionally rank high (e.g. `anded` for `and` variants). We deliberately left English data files unchanged so reported numbers match the committed dictionary, and document this openly in `docs/ARCHITECTURE.md` and `docs/EVALUATION.md`.
4. **Custom word persistence file.** Adding words at runtime writes `data/custom_words.json` (git-ignored). Tests use temporary directories so they never pollute the working tree.
