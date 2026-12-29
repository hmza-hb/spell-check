# Benchmark & Evaluation Report

Generated: `2026-12-29 21:12:33`

## 1. Dictionary Memory: Plain Trie vs Minimal DFA

Dictionary size: **131,194 words**.

| Structure | States | Transitions (edges) | Python object memory | Compact array estimate | Build time |
|---|---:|---:|---:|---:|---:|
| Plain Trie | 305,257 | 305,256 | 69.33 MB | 3875.3 KB | 0.47 s |
| Minimal DFA (Daciuk) | 52,721 | 124,940 | 19.39 MB | 1233.5 KB | 0.795 s |

- State reduction: **82.73%**; edge reduction: **59.07%**.
- Python memory reduction: **72.03%**; compact array estimate reduction: **68.17%**.
- Bottom-up minimization of the trie (`trie_to_dfa`) gives **52,721 states** (identical to Daciuk's minimal state count: `True`).

## 2. Time per Query: Automaton vs Brute-Force DP Edit Distance (1,000 Real Misspellings)

Full two-row DP Levenshtein distance from query to every dictionary word (length-difference bound |len(w)-len(q)|<=k is exact and skipped O(1)); computed once and thresholded for both k=1 and k=2.

- Brute-force DP single-core CPU time per query (averaged over 1,000 queries): **2806.277 ms/query** (2806.28 s total CPU, 480.06 s wall time on 7 worker processes).
- Brute-force wall time per query on 7 parallel workers: **480.058 ms/query**.

- Exactness check (k=1): automaton candidate set matches brute-force DP set on **1000/1000 (100.0%)** queries.
- Exactness check (k=2): automaton candidate set matches brute-force DP set on **1000/1000 (100.0%)** queries.

| Configuration | Brute-force DP CPU (ms/query) | Automaton retrieval (ms/query) | Speedup (retrieval) | End-to-end Top-5 suggest (ms/query) | Speedup (end-to-end) |
|---|---:|---:|---:|---:|---:|
| k=1,damerau=0 | 2806.277 | 1.1519 (median 1.0946) | 2436.2× | 1.2673 | 2214.3× |
| k=1,damerau=1 | 2806.277 | 1.2171 (median 1.1279) | 2305.8× | 1.3439 | 2088.2× |
| k=2,damerau=0 | 2806.277 | 7.2644 (median 6.4947) | 386.3× | 10.0693 | 278.7× |
| k=2,damerau=1 | 2806.277 | 16.7514 (median 14.9907) | 167.5× | 19.4053 | 144.6× |

## 3. Top-1 and Top-5 Accuracy on 1,000 Real Misspellings

Dataset: `data/benchmark_1000.tsv` — 1,000 real human misspellings sampled (seed 42) from Norvig's `spell-errors.txt` (`38,038` pairs, `35,457` non-dictionary pairs), restricted to misspellings that are **not themselves dictionary words** so every benchmark item is a genuine spelling error.

| Mode | Top-1 accuracy | Top-5 accuracy | Max possible (target within distance k) | Conditional Top-1 | Conditional Top-5 |
|---|---:|---:|---:|---:|---:|
| k=1,damerau=0 | 27.0% | 33.3% | 35.1% | 76.92% | 94.87% |
| k=1,damerau=1 | 30.1% | 36.5% | 38.3% | 78.59% | 95.3% |
| k=2,damerau=0 | 39.2% | 52.4% | 61.1% | 64.16% | 85.76% |
| k=2,damerau=1 | 40.6% | 53.0% | 62.0% | 65.48% | 85.48% |

### Why is overall Top-1/Top-5 below 100%?

Real misspellings in `spell-errors.txt` include severe phonetic attempts far beyond edit distance `k` (in this exact 1,000-pair sample: `risapatie` → `enthusiasm` at distance 10, `missterticnic` → `miscellaneous` at distance 10, `ecolinegly` → `acknowledging` at distance 10, and `flangunly` → `flagrancy` at distance 4). Edit distance of query to labeled target (pure Levenshtein):

| Edit distance bucket | Count (out of 1,000) |
|---|---:|
| 1 | 352 |
| 2 | 260 |
| 3 | 165 |
| 4 | 110 |
| 5 | 60 |
| 6 | 29 |
| 7–10 | 24 |

- **Conditional accuracy** (only on misspellings whose labeled target truly lies within edit distance `k`) is much higher than unconditional accuracy: conditional Top-5 is **94.87%** (`k=1`, Levenshtein), **95.3%** (`k=1`, Damerau), **85.76%** (`k=2`, Levenshtein), and **85.48%** (`k=2`, Damerau).
- **Ceiling vs histogram reconciliation:** the histogram above is pure Levenshtein distance to the labeled target. For `k=1`, 352 pairs have Levenshtein distance 1, but candidate recall ceiling is **35.1%** (351/1,000) because one pair (`sackfulls` → `sackfuls`, distance 1) has a labeled target `sackfuls` that is **not in the dictionary** (997/1,000 labeled targets are in the dictionary; the 3 missing ones are `sackfuls` for `sackfulls` and `flagrancy` for `flagd` and `flangunly`). For `k=2`, 352 + 260 = 612 pairs have Levenshtein distance ≤ 2 and 611/1,000 (61.1%) have an in-dictionary target within k. Damerau ceilings (38.3% and 62.0%) exceed pure-Levenshtein ceilings because adjacent transpositions cost 1 edit instead of 2.
- **False-positive rate (flagging known correct words as misspelled)** on 1,000 common in-dictionary words: **0.0%** — guaranteed 0% because exact DFA membership (`dfa.search`) decides `is_correct`, and these words were sampled from `count_1w.txt` filtered to `w in words`. Out-of-vocabulary valid English words not in the 131,194-word list (e.g. rare technical terms or proper nouns) are flagged until added via custom words; inflected forms (`+ed`/`+ing`/`+s`) are partially covered by synthesized inflections in `english_words.txt`.
- On the unfiltered 1,000-pair sample (which also includes real English words misused in context such as `then` labeled `thin`): k=1: Top-1 24.5%, Top-5 30.2%, k=2: Top-1 34.4%, Top-5 46.8%.

## 4. Stretch Goals Evaluation

### 4.1 Universal Levenshtein Automaton (built once, reused for every word)

| k | Universal graph states / edges | Built once (ms) | Queries reused | Candidate sets identical to standard automaton | ULA compile+intersect (ms/query) | Per-word NFA determinization (ms/word, avg states) |
|---|---|---:|---:|---:|---:|---:|
| k=1 | 3 / 5 | 0.107 | 200 | 100.0% | 1.891 | 1.317 (28.9 states) |
| k=2 | 6 / 12 | 0.084 | 200 | 100.0% | 12.013 | 8.834 (91.4 states) |

### 4.2 Context-Aware Ranking (Bigram Model)

Left context = real preceding word from Google Books bigrams; target word corrupted by one random deletion or adjacent transposition. (400 test cases)

| Setting | Top-1 accuracy | Top-5 accuracy |
|---|---:|---:|
| Without context | 85.0% | 100.0% |
| With bigram context | 93.75% | 100.0% |

**Top-1 improvement from context: +8.75 percentage points.**

Example corrections where bigram context changes the Top-1 suggestion:

- `in [wich]` → target `which`: without context Top-3 = ['with', 'which', 'wish'], with context Top-3 = ['which', 'with', 'such']
- `a [frind]` → target `friend`: without context Top-3 = ['find', 'friend', 'grind'], with context Top-3 = ['friend', 'find', 'grind']
- `in [oder]` → target `order`: without context Top-3 = ['over', 'order', 'older'], with context Top-3 = ['order', 'over', 'other']
- `all [knds]` → target `kinds`: without context Top-3 = ['kids', 'kinds', 'ends'], with context Top-3 = ['kinds', 'and', 'know']
- `a [coule]` → target `couple`: without context Top-3 = ['could', 'couple', 'coupe'], with context Top-3 = ['couple', 'could', 'double']
- `is [stll]` → target `still`: without context Top-3 = ['sell', 'still', 'stl'], with context Top-3 = ['still', 'all', 'well']

### 4.3 Autocomplete (Exact and Error-Tolerant)

Protocol: Protocol P2: 400 words (length 6–12) sampled with seed 123 from top 20,000 count_1w.txt unigrams present in the dictionary; clean prefix keeps all but at most the last 2 characters (len = min(len(w), max(5, len(w)-2))); exactly 1 uniformly random edit (substitution, deletion, insertion, or adjacent transposition) applied to that prefix; tolerance budget k = 1 if len(typed) < 5 else 2. (`400` test words).

| Test | Top-5 | Top-8 | Mean time (ms/query) |
|---|---:|---:|---:|
| Exact 3-character prefix (400 most common 5–12 letter words) | 95.0% | 97.75% | — |
| Clean protocol prefix (no typo reference) | 93.75% | 97.25% | — |
| Typo in typed prefix — plain `autocomplete` | — | 6.0% | 0.0068 |
| Typo in typed prefix — **typo-tolerant** `autocomplete_tolerant` | **80.0%** | **83.25%** | 17.3941 |

Why is typo-tolerant Top-8 lower than clean-prefix Top-8? Exact prefix lookup matches a deterministic string, so when there is no typo it cannot miss a word that extends that prefix. Once a character inside the typed prefix is corrupted, plain `autocomplete` searches for completions of a non-prefix (`computer` does not start with `compuer`) and almost never finds the target. Typo-tolerant search recovers most of that gap by anchoring on near-matches of the full typed string rather than exact prefixes, trading exactness for tolerance.

Sample typo-tolerant completions:

- `compuer` → `computer`, `computers`, `computered`, `computering`, `compter`
- `kowledge` → `knowledge`, `knowledged`, `knowledgeable`, `knowledgestorm`, `knowledges`
- `enviroment` → `environment`, `environmental`, `environments`, `environmented`, `environmenting`
- `programing` → `programing`, `programming`, `programista`, `pogroming`
- `architecure` → `architecture`, `architectured`, `architectures`, `architectsed`, `architectses`
- `recieve` → `receive`, `received`, `receiver`, `receives`, `receiveds`
