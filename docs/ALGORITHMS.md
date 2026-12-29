# Algorithms and Automata Theory

This document specifies the exact algorithms implemented in `spellcheck/`, their mathematical invariants, complexity, and the design trade-offs behind the measured numbers. Every formula and constant below matches the source code.

Source map:

| File | Responsibility |
|---|---|
| `spellcheck/dictionary.py` | Trie, Daciuk incremental minimal DFA (`build_dfa`), bottom-up trie minimization (`trie_to_dfa`), memory accounting |
| `spellcheck/levenshtein.py` | Edit-distance DP + traceback, OSA Damerau-Levenshtein DP, `LevenshteinNFA`, `determinize`, `intersect_dfas`, row-based `LevenshteinAutomaton` |
| `spellcheck/universal.py` | Universal Levenshtein Automaton (ULA): bitmask configurations, shared universal ε-closure graph, `compile(query)` |
| `spellcheck/search.py` | Lockstep `Intersector` (`lev_words`, `search`, `search_universal`), keyboard-aware `typing_cost`, `Suggester` scoring, exact and typo-tolerant autocomplete, `trace_search` |
| `spellcheck/spellcheck.py` | Unicode-aware tokenizer (Latin + Urdu/Arabic script with Urdu punctuation exclusion), full-text spell checking with bigram context |

---

## 1. Problem Statement and Distance Models

Given:
- a finite dictionary $D \subset \Sigma^*$ (English $|D| = 131{,}194$, Roman-Urdu $6{,}185$, Urdu $9{,}807$),
- a query word $w \in \Sigma^*$ of length $n$,
- an edit budget $k \in \{1, 2\}$ (APIs clamp $k$ to $[1, 2]$),

we want:
1. **Exact membership**: is $w \in D$?
2. **Candidate retrieval**: $C_k(w) = \{ x \in D : \mathrm{dist}(w, x) \le k \}$, without scanning all of $D$ with dynamic programming.
3. **Ranking**: an ordered list of the best corrections $x \in C_k(w)$ using frequency, keyboard-aware typing cost, edit steps, and optional bigram context.

### 1.1 Levenshtein distance

$$\mathrm{lev}(a, b) = \min
\begin{cases}
\mathrm{lev}(a_{1:i-1}, b_{1:j-1}) & \text{if } a_i = b_j \text{ (cost } 0 \text{)} \\
\mathrm{lev}(a_{1:i-1}, b_{1:j}) + 1 & \text{(deletion of } a_i \text{)} \\
\mathrm{lev}(a_{1:i}, b_{1:j-1}) + 1 & \text{(insertion of } b_j \text{)} \\
\mathrm{lev}(a_{1:i-1}, b_{1:j-1}) + 1 & \text{(substitution)}
\end{cases}$$

with $\mathrm{lev}(a_{1:i}, \varepsilon) = i$ and $\mathrm{lev}(\varepsilon, b_{1:j}) = j$. Because insertion and deletion have equal unit cost, Levenshtein distance is symmetric: $\mathrm{lev}(w, x) = \mathrm{lev}(x, w)$.

### 1.2 Damerau-Levenshtein (Optimal String Alignment, OSA)

Adjacent transposition (`teh` ↔ `the`) is a single typing mistake, not two. We use **restricted Damerau-Levenshtein**, i.e. **optimal string alignment (OSA)** (`damerau_levenshtein_distance`, `levenshtein.py:67`):

$$D[i, j] = \min\Big( D[i-1, j] + 1,\; D[i, j-1] + 1,\; D[i-1, j-1] + (a_i \ne b_j) \Big)$$

plus, whenever $i > 1$, $j > 1$, $a_i = b_{j-1}$, and $a_{i-1} = b_j$:

$$D[i, j] \leftarrow \min\big(D[i, j],\; D[i-2, j-2] + 1\big).$$

**Why OSA and not unrestricted Damerau-Levenshtein?** OSA forbids editing any substring more than once, which is exactly what the row-automaton state `(row, prev_row, prev_ch)` and adjacent-pair decomposition require. Unrestricted Damerau-Levenshtein (e.g., `CA` → `ABC` in distance 2) allows overlapping edits and needs full matrix lookback; OSA differs from true DL only on pathological multiple-swap cases and is the standard model in spell checkers.

---

## 2. Minimal Acyclic Dictionary DFA (`dictionary.py`)

### 2.1 Trie baseline

`Trie` stores `Node` objects with `__slots__ = ("next", "final")` (`next: dict[str, Node]`, `final: bool`).
- Insertion and membership take $O(m)$ character steps ($m = |w|$).
- Every prefix path is a distinct node: shared suffixes (`-ing`, `-tion`, `-ed`) are **not** shared. For the 131,194-word English dictionary this produces **305,257 states / 305,256 edges**.

### 2.2 Right-language equivalence and minimality

For an acyclic DFA accepting a finite language $L$, each state $q$ defines its **right language** (residual) $L_q = \{ z \in \Sigma^* : \text{reading } z \text{ from } q \text{ ends in an accepting state} \}$.
Two states are **equivalent** iff $L_{q_1} = L_{q_2}$. Merging every equivalence class into one state yields the unique minimal DFA (up to isomorphism) by the Myhill–Nerode theorem specialized to acyclic automata. Because an acyclic DFA has no cycles, right-language equivalence has an exact inductive characterization: two nodes represent the same right language **if and only if** they have the same `final` flag and, for every character $c$, their $c$-transitions lead to nodes with identical right languages (both missing counts as identical). Once children are canonicalized so each equivalence class has a single representative, `id(child)` is a unique identifier of the child's right language, so `signature(node) = (node.final, tuple(sorted((c, id(n)))))` is an exact hash-consing key.

### 2.3 Bottom-up minimization: `trie_to_dfa`

```text
merge(node):
    for ch, child in node.next.items():
        node.next[ch] = merge(child)          # recurse first (post-order)
    sig = (node.final, tuple(sorted((c, id(n)) for c, n in node.next.items())))
    return register.setdefault(sig, node)     # canonical node per signature
```

After children are canonicalized, `id(child)` identifies the child's equivalence class, so `sig` is an exact hash-consing key for right languages. Running time $O(\text{trie states} \cdot \log(\text{fanout}))$, memory $O(\text{trie states})$ because the full trie must exist first. Used as an independent oracle in tests and benchmarks to prove `build_dfa` produces the true minimum state count.

### 2.4 Daciuk's incremental minimal DFA construction: `build_dfa`

Implemented in `spellcheck/dictionary.py:158` (also present in the original `all/filesss/dictionary.py`, which we audited).

**Input requirement:** `sorted_words` must be non-decreasing lexicographically; duplicates are skipped (`word == previous: continue`), unsorted input raises `ValueError`.

**State kept:**
- `root` — DFA root under construction;
- `path` — stack of `(parent, ch, child)` triples along the branch of `previous` not yet minimized;
- `previous` — previously inserted word;
- `register: dict[signature, Node]` — hash table of all minimized states seen so far.

```text
merge_down_to(length):
    while len(path) > length:
        (parent, ch, child) = path.pop()
        parent.next[ch] = register.setdefault(signature(child), child)

for word in sorted_words:
    common = length of longest common prefix of word and previous
    merge_down_to(common)                      # (1) minimize suffix of previous below common prefix
    node = path[-1].child if path else root
    for ch in word[common:]:                   # (2) append new branch nodes (not yet minimized)
        child = Node(); node.next[ch] = child
        path.append((node, ch, child)); node = child
    node.final = True
    previous = word
merge_down_to(0)                               # (3) flush remaining suffix branches
```

**Key invariant:** whenever `merge_down_to(common)` runs, every node below depth `common` belongs only to words `<= previous < word`, so no future word can extend or modify their right languages. Minimizing them immediately is therefore safe. Nodes above `common` stay on `path` because future words sharing that prefix may still change their outgoing edges.

**Why it matters:** `build_dfa` **never materializes the 305,257-state trie**. Peak live trie nodes are bounded by the longest word length plus the minimized register (the 52,721 final DFA states). Expected running time is $O(\sum_{w \in D} |w|)$ (total character count, ~1.0 s in Python for 131,194 words), versus building a 305,257-node trie (~0.5 s) and then running a second full post-order pass over all 305,257 nodes.

### 2.5 Measured dictionary automaton sizes

| Language | Words | Plain trie states / edges | Minimal DFA states / edges (`build_dfa`) | `trie_to_dfa` states | State reduction | Python object RAM reduction |
|---|---:|---:|---:|---:|---:|---:|
| English (`en`) | 131,194 | 305,257 / 305,256 | **52,721 / 124,940** | 52,721 | **82.73%** | **72.03%** (69.33 MB → 19.39 MB) |

Exact Roman-Urdu and Urdu word counts, DFA states, and edges are recorded in `benchmark_results/results.json` (`second_languages`) and tabulated in `README.md` and `docs/ARCHITECTURE.md` (see `cli.py stats --memory` for per-language RAM reductions). The English row is measured in every run by `measure_memory` and cross-checked with `trie_to_dfa` (`both_methods_produce_same_minimal_state_count: true`).

**Memory accounting (`memory_bytes`)** sums `sys.getsizeof` over unique nodes (tracked by `id`) and their `dict`s for `Trie`, and over `delta` (list of dicts), `finals` (set), and keys/values for `DFA`. A separate compact serialized estimate uses the standard formula `5 * num_states + 8 * num_edges` bytes (4-byte edge-table offset + 1-byte final flag per state; 4-byte codepoint/char + 4-byte target id per edge).

---

## 3. Explicit Levenshtein NFA, Determinization, and DFA Intersection (`levenshtein.py`)

This is the classical construction required by the specification ("Levenshtein NFA for k=1 and k=2 + determinization + DFA intersection").

### 3.1 Levenshtein NFA (`LevenshteinNFA`, `levenshtein.py:147`)

For a fixed target word $w$ of length $n$ and budget $k$:

- **State set** $Q = \{ (i, e) : 0 \le i \le n,\; 0 \le e \le k \}$, where $i$ is how many characters of $w$ have been consumed and $e$ is how many edits have been spent. Total states: $(n+1)(k+1)$ (e.g., 8 states for `"cat"`, $k=1$; 18 states for $n=5, k=2$).
- **Start state**: $(0, 0)$.
- **Accepting states**: $\{ (n, e) : 0 \le e \le k \}$.
- **Transitions** (`_build`, `levenshtein.py:175`):
  - **Deletion** ($\varepsilon$-move, consumes pattern character $w[i]$, consumes no input): for $i < n$ and $e < k$:
    $$(i, e) \xrightarrow{\varepsilon} (i+1, e+1)$$
  - **Insertion** (consumes input character $c$, does not advance pattern cursor): for $e < k$:
    $$(i, e) \xrightarrow{c} (i, e+1)$$
  - **Match / substitution** (consumes both): for $i < n$, with $\mathrm{cost} = 0$ if $c = w[i]$ else $1$, and $e + \mathrm{cost} \le k$:
    $$(i, e) \xrightarrow{c} (i+1, e+\mathrm{cost})$$

**Theorem (NFA correctness).** $L(\mathrm{NFA}(w, k)) = \{ x \in \Sigma^* : \mathrm{lev}(w, x) \le k \}$.
*Proof sketch.* A path from $(0,0)$ to $(n,e)$ spells an alignment between $x$ and $w$: each character of $x$ is consumed either on an insertion move (cost 1, $i$ unchanged), a match ($c = w[i]$, cost 0, $i \mathrel{+}= 1$), or a substitution ($c \ne w[i]$, cost 1, $i \mathrel{+}= 1$), and remaining pattern characters are deleted via $\varepsilon$-moves (cost 1 each). Total cost is the alignment cost $\le e \le k$. Conversely, an optimal edit script of cost $d = \mathrm{lev}(w, x) \le k$ maps bijectively to such a path ending at $(n, d) \in \text{accepts}$. $\blacksquare$

**Simulation** (used in the NFA inspector and tests): `start_closure()` computes $\varepsilon\text{-closure}(\{(0,0)\})$, `step_set(S, ch)` takes the union of non-$\varepsilon$ transitions from states in $S$ on `ch` followed by `epsilon_closure`, and `is_accepting(S)` checks $S \cap \text{accepts} \ne \emptyset$. Note `step_set` lowercases `ch` (`ch = ch.lower()`), matching Latin case-folding.

### 3.2 Subset determinization: `determinize(nfa, alphabet)` (`levenshtein.py:252`)

Standard subset construction with BFS:
- State key: `frozenset` of NFA `(i, e)` pairs (already $\varepsilon$-closed).
- Start: `nfa.start_closure()` (which contains $(0,0), (1,1), \dots, (k,k)$).
- For each subset $S$ and each `ch` in `alphabet`: compute `step_set(S, ch)`; skip empty sets (partial DFA — missing transition = implicit dead state); intern new frozensets into integer IDs; mark `cid` accepting iff `nfa.is_accepting(S)`.

Output is `DFAStates(delta: dict[(int, str), int], start: int, accepts: set[int])` with helpers `step`, `accepts_word(word)`, `size() -> (num_states, num_transitions)`, and `transitions_from(state)`.

For a query of length $n$ and budget $k$, the reachable subset count is modest (measured average on benchmark misspellings: **28.9 DFA states for k=1**, **91.4 DFA states for k=2**), which is why the web NFA inspector can render the full explicit automaton graph.

### 3.3 Explicit product intersection: `intersect_dfas(a, b, alphabet)` (`levenshtein.py:277`)

Constructs the product DFA over pairs `(sa, sb)` reachable from `(a.start, b.start)` by BFS:
$$\delta((s_a, s_b), c) = (\delta_a(s_a, c), \delta_b(s_b, c)) \quad \text{(skip if either side is } \texttt{None}\text{)}$$
$$\text{accepts} = \{ (s_a, s_b) : s_a \in a.\mathrm{accepts} \land s_b \in b.\mathrm{accepts} \}$$

`intersect_dfas` operates on two `DFAStates` over a finite explicit alphabet (used in tests and in demonstrating product construction). Building the full Cartesian product of the 131,194-word dictionary DFA with every word's Levenshtein DFA up front would be wasteful; production candidate retrieval instead performs **on-the-fly lockstep intersection** (Section 5), which is the same product automaton explored lazily along only the dictionary's existing edges, pruning branches that cannot accept.

### 3.4 ULA determinization note

`LevenshteinNFA` models pure Levenshtein distance. For the Damerau option, candidate retrieval uses the OSA row automaton and exact OSA filter (Sections 5 and 6); the ULA (Section 7) likewise models Levenshtein distance, so ULA-based retrieval is exposed for non-Damerau search (`use_universal=True` with `damerau=False`) and tested for exact set equality with standard Levenshtein retrieval.

---

## 4. Fast Row-Based Levenshtein Automaton (`levenshtein.py:309–389`)

For high-throughput search we use the deterministic **row-based Levenshtein automaton** (Schulz & Mihov, 2002).

### 4.1 Row state representation

For fixed pattern $q = w$ of length $n$ and a prefix $x$ of the input string read so far, the DP column values after processing all of $x$ are:
$$\mathrm{row}[j] = \mathrm{ed}(x, w[:j]) \quad \text{for } j = 0, 1, \dots, n.$$
- Start state: `row[j] = min(j, cap)` where `cap = k + 1` (`RowState(row=(0,1,...,cap), prev_row=None, prev_ch="")` or plain tuple `(0, 1, ..., n)` in unbounded exact scans).
- Transition on input character `c` computes the next DP row from `prev` in $O(n)$ time:
  $$\mathrm{cur}[0] = \mathrm{prev}[0] + 1$$
  $$\mathrm{cur}[j] = \min\big(\mathrm{cur}[j-1] + 1,\; \mathrm{prev}[j] + 1,\; \mathrm{prev}[j-1] + [c \ne w[j-1]]\big).$$
- `is_match(state)`: `state.row[n] <= k`. `can_match(state)`: `min(state.row) <= k`.

**Why `RowState` carries `(row, prev_row, prev_ch)`:** when `damerau=True`, the OSA row transition needs the row **two input positions back** (`prev_row[i-2] + 1`) and the previous input character (`prev_ch == w[i-1]`). For pure Levenshtein, `prev_row` and `prev_ch` are ignored.

### 4.2 Two exactness lemmas used throughout the code

**Lemma 1 (Saturation cap at $k+1$ is lossless for budget-$k$ queries).**
In the row recurrence every term is of the form $\text{cell} + c$ with $c \in \{0, 1\} \ge 0$, and they are combined with $\min$. Define $\mathrm{cap}_{k+1}(v) = \min(v, k+1)$. For $c \ge 0$, $\mathrm{cap}_{k+1}(a) + c \le k \iff a + c \le k$. Therefore replacing every entry $> k$ by $k+1$ preserves:
- whether any entry is $\le k$,
- which entries are $\le k$, and
- the exact numerical value of every entry that is $\le k$.

Consequently, whenever `lev_words` records a match at `row[n] <= k`, that number **is the exact Levenshtein distance** $\mathrm{lev}(w, x)$ (never a saturated value). It also keeps `row[0] = min(|x|, k+1)` bounded.

**Lemma 2 (Band-pruning necessary condition).**
Let `row` be the DP row after reading prefix $x$ of length $L$. For any continuation $y$, if $\mathrm{ed}(x \cdot y, w) \le k$, then:
1. There exists $j^* \in \{0, \dots, n\}$ with `row[j*]` $\le k$, and
2. That $j^*$ satisfies $j^* \in [L - k, L + k]$.

*Proof.* Follow an optimal Levenshtein alignment path $\pi$ from $(0,0)$ to $(n, |x| + |y|)$ in the DP grid (rows indexed by pattern position $j$, columns by input position). Cut $\pi$ at the vertical line of input position $L$ (the boundary between $x$ and $y$), where the path is at pattern row $j^*$. By optimal substructure of shortest paths in the edit grid, the prefix of $\pi$ up to that cut has length $\mathrm{ed}(x, w[:j^*])$ and the suffix has length $\mathrm{ed}(y, w[j^*:])$. Since total length $\le k$ and both parts are $\ge 0$, we have $\mathrm{row}[j^*] = \mathrm{ed}(x, w[:j^*]) \le k$.
For the window bound, each step along a path changes pattern row and input column each by at most $1$ per unit cost, and more directly $\mathrm{ed}(x, w[:j^*]) \ge \big||x| - |w[:j^*]|\big| = |L - j^*|$ (edit distance is bounded below by length difference). Since $\mathrm{ed}(x, w[:j^*]) \le k$, we get $|L - j^*| \le k$, i.e. $L - k \le j^* \le L + k$. $\blacksquare$

**Corollary (Safe pruning rules).**
- If $\min_j \mathrm{row}[j] > k$, no extension of $x$ can match $w$ within $k$ edits — pruning is exact.
- At current depth $L$, a descendant match of length $j$ requires $j \in [L-k, L+k]$ and $\mathrm{row}[j] \le k$, so it suffices to check $\min(\mathrm{row}[\max(0,L-k):\min(n,L+k)+1]) \le k$. This tighter window check is used in Phase 1 of typo-tolerant autocomplete.
- Depth bound: any match $x$ has $|n - |x|| \le \mathrm{ed}(w, x) \le k$, hence $|x| \le n + k$ and $|x| \ge n - k$. `lev_words` uses `max_d = n + k` and stops expanding paths at `len(path) >= max_d`.

---

## 5. Lockstep DFA ∩ Levenshtein Search (`search.py`)

### 5.1 `Intersector` preprocessing

`Intersector.__init__` converts the dictionary `DFA` into flat integer-indexed arrays for cache-friendly traversal:
- `isf[state]` boolean finality array,
- `chars` sorted alphabet of characters actually used in the dictionary DFA, `c2i` char→index map,
- `out_edges[state]` = list of `(char_index, next_dfa_state)` pairs.

These arrays are built once per `LanguageModel` and reused for all queries.

### 5.2 `lev_words(word, k)` — exact Levenshtein retrieval

`Intersector.lev_words` (`search.py:138`) explores the **sparse on-the-fly product** of the dictionary DFA and the row Levenshtein automaton:

1. **Row interning:** unique row tuples are assigned integer IDs via `lev_ids: dict[tuple, int]` and stored in `lev_rows`. Only one `row` object exists per distinct distance vector.
2. **Per-row transition cache:** `lev_trans[lid]` maps `char_index` → `next_row_id` (or `-1` for a dead transition whose `min(nrow) > k`). Once `(lid, char)` is computed, every future visit to that row ID on that character is a dictionary lookup — zero DP recomputation. This is exact memoization of the deterministic row automaton because `step_row` depends **only** on `(row_tuple, ch)`, never on DFA state or path.
3. **Band-pruned DFS:** stack holds `(ds, lid, path)`. A state is skipped if `lev_min[lid] > k` (Lemma 2) or `len(path) >= max_d`. Each outgoing DFA edge computes or reuses `nl = lev_trans[lid][ci]`, skips `nl == -1`, records `path + ch` into `out` with `d = row[n]` if `isf[ds_n]` and `d <= k`, and pushes `(ds_n, nl, path + ch)` if within depth and band bounds.

**Why there is no global `visited[(ds, lid)]` set in `lev_words`:** in a **minimal DFA**, suffix states are shared by many different prefixes. Reaching `(ds, lid)` via two different strings $p_1, p_2$ must emit **both** $p_1 \cdot s$ and $p_2 \cdot s$ if they are words — deduplicating by `(ds, lid)` would drop valid dictionary words. Termination is instead guaranteed by three facts: the dictionary DFA is **acyclic**, `len(path)` is bounded by `max_d = n + k`, and band pruning kills dead branches immediately.

**Complexity.** Let $V_{\mathrm{live}}$ be the number of live `(ds, lid, path)` configurations under the band and length bounds. Time is $O(V_{\mathrm{live}} \cdot \mathrm{fanout} \cdot m)$ for uncached steps and $O(V_{\mathrm{live}} \cdot \mathrm{fanout})$ for cached ones, where $m = n + 1$ is row length. Crucially $V_{\mathrm{live}} \ll |D| \cdot \bar{\ell}$ (the brute-force DP work of $|D|$ full DP matrices): empirically retrieval visits a tiny fraction of the 52,721 DFA states and runs in **~1.3 ms/query at k=1** and **~6–7 ms/query at k=2** (Damerau off), compared with **480.06 seconds of parallel wall time on 7 worker processes (2,806.28 s = ~46.8 minutes total CPU time, i.e. 2,806.277 ms single-core CPU per query)** for brute-force DP over 1,000 queries × 131,194 words. Exact ratios are in `docs/EVALUATION.md`.

### 5.3 Damerau option: `Intersector.search(word, k, damerau=True)` (`search.py:223`)

Row-based Levenshtein `lev_words` handles insertions, deletions, and substitutions. For `damerau=True` and $k \in \{1, 2\}$ we extend it to **exact OSA candidate retrieval** via disjoint transposition decomposition:

1. Compute base Levenshtein candidates `out = dict(self.lev_words(word, k))` (`used = 0` transpositions).
2. Generate `_transposed_variants(word, k)` (`search.py:199`): all strings `wt` obtained by applying:
   - `used = 1` adjacent transposition at position `i` (`word[i] != word[i+1]`): $(w_0 \dots w_{i+1} w_i \dots)$, costing budget `used = 1`;
   - `used = 2` disjoint adjacent transpositions at `i` and `j` with `j >= i + 2` (only when `k >= 2`, both pairs distinct characters): budget `used = 2`.
3. For each `(wt, used)`:
   - If remaining budget `budget = k - used == 0`: test exact DFA membership `self.dfa.search(wt)` (a transposition-only match).
   - Else run `self.lev_words(wt, budget)` to find all dictionary words within Levenshtein distance `k - used` of `wt`.
4. **Exact OSA filter and exact distances:** for every collected candidate `cand`, compute exact `d = damerau_levenshtein_distance(word, cand)` and retain `cand` iff `d <= k`, returning `{cand: d}`.

**Theorem (Exactness for $k \le 2$).** For $k \in \{0, 1, 2\}$, the returned dictionary `{cand: d}` equals $\{ x \in D : \mathrm{OSA}(w, x) \le k \}$ with exact OSA distances.
*Proof sketch.* In an optimal OSA script of cost $\le k$, no substring is edited twice, so any transpositions in that script act on pairwise non-adjacent (non-overlapping) adjacent pairs — hence `used` disjoint adjacent transpositions at positions `j >= i + 2` — and the remaining $\le k - \mathrm{used}$ operations are pure insertions, deletions, or substitutions. Since total cost $\le 2$, there can be at most 2 transpositions (`used` $\le 2$). Every optimal script therefore appears among the enumerated `wt` variants with residual Levenshtein budget `k - used`, so `lev_words(wt, k - used)` finds `x` (or `budget == 0` membership check finds `x` directly). Step 4 then removes any false positives introduced by combining a transposition variant with an alignment that OSA would price differently, and recomputes the exact OSA distance. $\blacksquare$

This exact set equality against brute-force OSA over dictionary subsets is asserted in `tests/` (`Intersector.search` vs brute force). For general `k > 2` the decomposition enumerates up to 2 transpositions (covering all k=1,2 API queries) and still applies the exact OSA filter.

### 5.4 `search_universal(word, k, ula)` (`search.py:246`)

Compiles `ud = ula.compile(word)` into a `DFAStates` and walks `(ds, us, path)` pairs along dictionary edges `out_edges[ds]` following `delta.get((us, ch))`. A candidate `path` is emitted whenever `isf[ds]` and `us in accepts`, with exact distance recomputed via `levenshtein_distance(word, path)`. Because `ud` recognizes exactly $\{x : \mathrm{lev}(w, x) \le k\}$, candidate sets are **identical** to `lev_words` (measured 100.0% set agreement at $k=1$ and $k=2$).

---

## 6. Human-Readable Edit Explanations (`edit_steps`)

`edit_steps(typed, target, damerau=True)` builds the DP table (OSA when `damerau=True`) and backtracks from `(len(typed), len(target))`:
- diagonal with equal characters → silent match;
- diagonal substitution → `"replace 'a' with 'e'"`;
- upward step (`i-1, j`) → `"delete 'x'"`;
- leftward step (`i, j-1`) → `"insert 'y'"`;
- diagonal-2 OSA transposition (`i-2, j-2`) → `"swap 'ie' -> 'ei'"`.

These strings are attached to `Suggestion.steps` whenever `explain=True` and appear in the web UI under each correction, in CLI output, and in `/api/suggest` and `/api/check` JSON responses.

**Performance note on `explain`:** in `Suggester.suggest` (`search.py:389`) `edit_steps(w, cand, damerau=damerau)` is evaluated inside the candidate loop for **every** retrieved candidate before sorting and slicing `[:limit]`. The benchmark's timing/accuracy loops deliberately pass `explain=False` (`benchmark.py:266`) so measured `suggest` times exclude backtrace DP tables; interactive HTTP endpoints (`/api/suggest`, `/api/check`, UI) pass `explain=True` and therefore do extra backtrace work proportional to candidate count (only visible when inspecting `query_time_ms` / `time_ms` vs benchmark `suggest` means).

---

## 7. Universal Levenshtein Automaton (Stretch Goal 1) (`universal.py`)

Standard Levenshtein automata are built **per query word**. A **universal Levenshtein automaton (ULA)** is built **once per $k$ and alphabet**, independent of the query word, and then *specialized* to a query by substituting characters of $q$.

### 7.1 Universal configurations

A configuration is a pair $(o, e)$:
- $o \in \{-k, \dots, k\}$ is the **offset** between the query cursor $i$ and the number of candidate characters consumed $L$: $i = L + o$.
- $e \in \{|o|, \dots, k\}$ is the **edit budget used so far** (necessarily $e \ge |o|$, because moving $o$ positions away from the diagonal $i = L$ requires at least $|o|$ insertions or deletions).

Number of configurations:
$$|C_k| = \sum_{o=-k}^{k} (k - |o| + 1) = (k + 1)^2.$$
So `num_configs` = **4** for $k=1$ (`(0,0), (0,1), (-1,1), (1,1)`), **9** for $k=2$, **16** for $k=3$ (asserted in `tests/test_universal.py`).

### 7.2 Bitmask transition tables

Configurations are indexed $0 \dots (k+1)^2 - 1$ and represented as **bitmasks** (Python arbitrary-precision integers). For each configuration $b = (o, e)$, precomputed single-bit target masks are (`universal.py:62–76`):
- `match_target[b]` = $1 \ll b$ — matching $q[L+o]$ with input character $c$ keeps offset $o$ and edits $e$.
- `sub_target[b]` = bit for $(o, e+1)$ — substitution consumes input ($L \mathrel{+}= 1$) and query ($i \mathrel{+}= 1$), so $o = i - L$ is unchanged and cost increases by 1.
- `insert_target[b]` = bit for $(o - 1, e + 1)$ — insertion into query consumes input ($L \mathrel{+}= 1$) without advancing query cursor, so $o$ decreases by 1.
- `eps_target[b]` = bit for $(o + 1, e + 1)$ — deletion from query advances query cursor ($i \mathrel{+}= 1$) without consuming input, so $o$ increases by 1 ($\varepsilon$-move).

### 7.3 Shared ε-closure and abstract universal graph

- `_closure_raw(mask)` computes the ε-closure of a bitmask purely via `eps_target` (stack over set bits, `out |= eps_target[b]`), cached in `_closure_cache` **shared across all queries**.
- `valid_mask(L, n)` returns the bitmask of configurations whose implied query position $i = L + o$ satisfies $0 \le L + o \le n$. Cached by the boundary-clamped key `(min(L, k+1), min(n-L, k+1))` (far from the ends all windows have identical relative validity).
- `_build_universal_graph()` performs BFS over closed bitmasks starting from $\mathrm{closure}(\{(0,0)\})$, using three word-independent edge kinds (`insert`, `substitute`, `match`), taking `_closure_raw` of the union of target masks. This produces the small abstract universal graph measured in benchmarks:
  - $k=1$: **3 abstract states, 5 abstract edges**, `num_configs = 4`, built in **< 0.2 ms**.
  - $k=2$: **6 abstract states, 12 abstract edges**, `num_configs = 9`, built in **< 0.2 ms**.

### 7.4 Specializing to a query: `compile(query)` (`universal.py:173`)

`compile(q)` runs subset construction over DFA states keyed by `(L, mask)` where `L` is candidate position and `mask` is an $\varepsilon$-closed bitmask restricted by `valid_mask(L, n)`:

1. Start: `start_mask = self.closure(1 << index_of[(0, 0)], self.valid_mask(0, n))`, key `(0, start_mask)`.
2. For each live `(L, mask)`:
   - **Acceptance:** if offset $o = n - L \in [-k, k]$, state accepts iff any bit $(o, e)$ is present for $|o| \le e \le k$. (Intuition: after reading $L$ candidate characters, we are at query position $L + o$; to be at end-of-query $n$ with $\le k$ errors we need $L + o = n$, i.e. $o = n - L$.)
   - For each input character $c$ in `alphabet`:
     - For each config bit $b$ in `mask` with offset `o`: set `qc = q[L + o]` if `0 <= L + o < n` else `None`.
     - Union `insert_target[b]` for all bits (insertion is possible regardless of `c`).
     - If `qc is not None and qc == c`: union `match_target[b]`; else: union `sub_target[b]`.
     - Compute `nmask = closure(raw, valid_mask(L+1, n)) & valid_mask(L+1, n)`. Skip if `nmask == 0` (dead — no surviving edit budget).
     - Intern `(L+1, nmask)` and record `delta[(cid, c)] = next_id`.

**Key efficiency point:** `compile` never runs an NFA graph traversal per character for ε-closure — closures are O(1) dictionary cache hits on integer bitmasks, and match-vs-substitution dispatch uses precomputed target masks. `compile` outputs the exact Levenshtein DFA for `query`, so `ula.compile(q).accepts_word(s)` is tested against brute-force `levenshtein_distance(q, s) <= k` across many random strings in `tests/test_universal.py`.

**Honest performance note.** Building the ULA once is essentially free and reusing it avoids per-query NFA construction and cold ε-closure computation. The benchmark's two timing columns (`benchmark.py:364–395`) measure **different scopes**, which we disclose explicitly:
- `ula_compile_and_intersect_mean_ms` times `sug.candidates(w, k, damerau=False, use_universal=True)` — i.e. `ula.compile(w)` **plus** `Intersector.search_universal` (full sparse intersection with the dictionary DFA), averaged over 200 queries. ULA construction itself is timed separately outside the loop (`universal_built_once_ms`).
- `per_word_nfa_determinize_mean_ms` times only `determinize(LevenshteinNFA(w, ...))` — per-word NFA construction + subset determinization **without intersecting against the dictionary** — averaged over the first 50 benchmark queries (alongside `per_word_nfa_determinize_avg_states`).

They are therefore **not** an apples-to-apples end-to-end query race (the ULA column includes dictionary intersection and runs over 200 queries vs 50 for determinization). What the ULA benchmark *does* establish rigorously is:
1. **Reuse and exactness:** one tiny precomputed graph ($3$ states / $5$ edges at $k=1$; $6$ states / $12$ edges at $k=2$; 4 and 9 configurations) and its shared ε-closure caches are built once in well under a millisecond and reused for all queries, producing **100.0% identical candidate sets** to standard Levenshtein retrieval on all 200 tested queries at both $k=1$ and $k=2$.
2. **Cost of compiling without band pruning:** `compile` materializes explicit transitions for every alphabet character on every reachable `(L, mask)` subset (many edges lead straight back to dead/pruned sets only at the next step), and `search_universal` walks the compiled DFA up to length `n + k` without Levenshtein row band-min pruning. That is why ULA end-to-end retrieval (measured **1.891 ms** at k=1 and **12.013 ms** at k=2 in `results.json` run of `2026-12-29 21:12:33`) is slower than our interned-row `lev_words` (measured **1.152 ms** at k=1 and **7.264 ms** at k=2 in the same run), especially at $k=2$.

For production spelling suggestions, interned row stepping (`lev_words`) is therefore the default; ULA is fully implemented, benchmarked, selectable in the API/UI (`use_universal=True` with `damerau=False`), and verified for 100% candidate-set equality.

---

## 8. Ranking: Frequency, Keyboard Distance, Edit Steps, and Bigrams (`search.py`)

### 8.1 QWERTY keyboard geometry (`KEY_POS`, `key_distance`, `substitution_cost`)

Physical QWERTY positions with row stagger (`search.py:33–55`):
- Row 0 `"qwertyuiop"` at $x = \text{col} + 0.0$, $y = 0$;
- Row 1 `"asdfghjkl"` at $x = \text{col} + 0.25$, $y = 1$;
- Row 2 `"zxcvbnm"` at $x = \text{col} + 0.75$, $y = 2$.

Euclidean key distance `kd = sqrt((x1-x2)^2 + (y1-y2)^2)` (`3.0` fallback for non-QWERTY characters). Substitution typing cost:
$$c_{\mathrm{sub}}(a, b) = \begin{cases}
0.0 & a = b \\
0.5 & \mathrm{kd}(a, b) \le 1.15 \quad \text{(direct neighbour: e.g., } e \leftrightarrow r, \; i \leftrightarrow o\text{)} \\
0.8 & \mathrm{kd}(a, b) \le 2.1 \quad \text{(close key)} \\
1.0 & \text{otherwise}
\end{cases}$$

### 8.2 Weighted typing cost (`typing_cost`, `search.py:68`)

Full $O(nm)$ weighted OSA-style DP over `(typed, word)`:
- Deletion `typed[i-1]`: cost **0.55** if `i > 1` and `typed[i-1] == typed[i-2]` (one character of a doubled keypress dropped, e.g., `helllo` → `hello`), else **1.0**.
- Insertion of `word[j-1]`: cost **0.55** if `j > 1` and `word[j-1] == word[j-2]` (missing one of a doubled letter in the target, e.g., `adress` → `address`), else **1.0**.
- Substitution: `substitution_cost(typed[i-1], word[j-1])` above.
- Adjacent transposition: `d[i-2][j-2] + 0.5` when `typed[i-1] == word[j-2]` and `typed[i-2] == word[j-1]` (`teh` → `the`).

This models *how a human mistyped the word*, whereas `dist` (integer edit distance) measures formal metric distance. Both are used in ranking.

### 8.3 `Suggester.suggest` formula (`search.py:335`)

1. Normalize `w` (lowercase for Latin; case-sensitive script for Urdu). Return `[]` if `w` is empty or `is_correct(w)` (unless `include_correct=True`).
2. Effective budget: `effective_k = min(k, 1)` if `len(w) <= 2` else `k` — for 1–2 letter strings, `k=2` floods the candidate set with hundreds of short words; if `raw` is empty and `len(w) >= 2`, retry with full `k` (`if not raw and effective_k < k and len(w) >= 2`).
3. Retrieve `raw` via `intersector.search(w, effective_k, damerau=damerau)` (or `search_universal` if `use_universal=True and not damerau`).
4. For each candidate `cand` with exact distance `dist`:
   - `lf = log_freq(cand)` (`Suggester.log_freq`, `search.py:306`): `math.log10(freq[cand])` if `freq[cand] > 0` else `3.18` (prior $\approx 10^{3.18} \approx 1514$ occurrences).
     How `freq` is populated per language (`language.py` `load_freq`):
     - **English** (`english_freq.tsv`): Google Books unigram counts for base words, and heuristic stem-derived counts from `estimate_freq` for synthesized inflections (documented in `docs/ARCHITECTURE.md` §2 and `docs/EVALUATION.md` §6).
     - **Roman-Urdu** (`roman_urdu_freq.tsv`): heuristic prior **50,000** for base-list words and **3,000** for synthesized inflections (`scripts/prepare_data.py:420–427`). Every Roman-Urdu dictionary word has an explicit entry, so `log10(freq)` is either $\log_{10} 50000 \approx 4.70$ or $\log_{10} 3000 \approx 3.48$. When a short base word and a longer base word tie in frequency, the autocomplete length penalty `-0.4 * max(0, len(cand) - m)` prefers the shorter one (e.g., `kab` before `kitab` for tolerant prefix `ktab` when both have equal `d` and similar `off`).
     - **Urdu** (`freq_file = None`): no corpus frequency file exists, so `load_freq` uses `default_prior = 20000.0` and assigns `freq[w] = 20000.0 / max(1, len(w) - 3)` to every word. This inverse-length prior gives shorter words higher `log_freq` (a 3–4 letter word gets `freq = 20,000` or `10,000`, an 8-letter word gets `4,000`), which favors short candidates unless edit distance or typing cost separates them. Words present in `words` but absent from a non-empty TSV would receive `1500.0 / max(1, len(w) - 3)` instead.
   - `tc = typing_cost(w, cand)`.
   - `lcs = lcs_length(w, cand)` (longest common subsequence length via two-row DP).
   - Base score:
     $$\mathrm{score}(c) = \mathrm{lf} - 2.0 \cdot \mathrm{tc} - 1.0 \cdot \mathrm{dist} + 0.4 \cdot \mathrm{lcs} - 0.15 \cdot \big| |c| - |w| \big|.$$
5. Optional **bigram context boost** (Stretch Goal 2) when `use_bigrams=True` and `context_word` is given (`search.py:363–370`):
   - `bg = bigrams.get((context_word.lower(), cand), 0.0)`, `prev_log_freq = log10(max(freq[context_word], 1))`.
   - If `bg > 0` and `prev_log_freq > 0`:
     $$\mathrm{cond\_log} = \log_{10}(\mathrm{bg}) - \mathrm{prev\_log\_freq} \quad (\approx \log_{10} P(\text{cand} \mid \text{context}))$$
     $$\mathrm{boost} = \max(-3.0,\; \min(6.0,\; (\mathrm{cond\_log} + 4.5) \times 1.6))$$
     added to `score`.
     Mapping interpretation: a bigram with conditional log-probability `cond_log = -4.5` gets boost `0`; a strong collocation (`cond_log ≈ -0.75`) gets `+6.0` (capped); an out-of-place but observed pair (`cond_log ≈ -6.4`) gets `-3.0` (floor). Candidates with no recorded bigram get `0` adjustment.
6. Sort by `(-score, distance, word)` and take `limit` (`score` rounded to 4 decimals in the returned `Suggestion`).

### 8.4 Custom words overlay (`language.py`)

User-added words (`add_word` / `/api/add_word`) are stored in a small separate `custom_dfa` built by `build_dfa(sorted(custom_set))` with a dedicated `custom_suggester` whose `freq` is `1e9` for every custom word (`log10(1e9) = 9` — strongly preferred). The base 131,194-word DFA is **never rebuilt** when a user adds a word.
- `is_correct` checks `base_dfa OR custom_dfa`.
- `suggest` merges base suggestions and `custom_suggester` suggestions by word (keeping first/base entry on collision, then sorting by `(-score, distance, word)`) — custom words therefore rank at the top.
- `autocomplete` merges `custom` results ahead of base results (`cout + out` order-preserving dedup).
- Persistence is atomic: `data/custom_words.tmp` (`custom_path.with_suffix(".tmp")`) written and renamed (`Path.replace`) to `data/custom_words.json` under `LanguageManager._lock`. Both `custom_words.json` and `custom_words.tmp` are listed in `.gitignore`.
- By default `suggest` returns `[]` early when `is_correct(norm)` is true (in either base or custom dictionary). Passing `include_correct=True` (supported on `LanguageModel.suggest`, `Suggester.suggest`, `POST /api/suggest`, and `cli.py suggest --include-correct`) bypasses this short-circuit on both suggesters so neighbours of an in-dictionary word can still be ranked.

### 8.5 How context enters full-text checking (`spellcheck.py`)

`check_text` maintains `prev_correct_word`, updated to the normalized form of every correctly spelled dictionary word (including `form[:-2]` for accepted `'s` possessives; numbers and punctuation are marked `correct: True` but do **not** overwrite `prev_correct_word`). For each misspelled token, it passes `ctx = prev_correct_word if use_bigrams else None` and `use_bigrams=use_bigrams` to `lm.suggest`. Bigram files exist only for English (`english_bigrams.tsv`); `/api/suggest` also guards `use_bigrams and lm.code == "en"`.

---

## 9. Autocomplete (`search.py`)

Two distinct modes are exposed side-by-side in `/api/autocomplete` (`exact` and `tolerant`), the **Error-Tolerant Autocomplete** card on the web **🔍 Suggestions & Autocomplete** tab, and `cli.py complete`.

### 9.1 Exact prefix autocomplete (`Suggester.autocomplete`, `search.py:396`)

- Lowercases Latin prefixes; returns `[]` on empty input.
- Lazily builds and caches `_sorted_dfa_words()` — the sorted list of **all distinct strings accepted by the minimal DFA** — plus parallel arrays `_ac_neg_lf[i] = -log_freq(w)` and `_ac_lens[i] = len(w)`.
- Binary searches (`bisect_left`) the exact prefix interval:
  $$[\, \mathrm{bisect\_left}(W, p),\; \mathrm{bisect\_left}(W, p + \texttt{"\textbackslash U0010ffff"}, lo) \,)$$
  (`U+10FFFF` is the maximum Unicode code point, so `p + "\U0010ffff"` is an upper bound on every string starting with `p` that is smaller than `p` appended with a higher code point — no real dictionary character exceeds `U+10FFFF`, so this captures the complete prefix range).
- Selects the exact top `limit` by `(-log_freq(w), len(w), w)` using `heapq.nsmallest(limit, range(lo, hi), key=...)` over integer indices (no string copying for sort keys).

**Why binary search instead of DFA subtree DFS?** Enumerating a subtree of a *minimal* DFA is awkward (shared suffix states make naive DFS emit duplicates unless tracked by path, and bounded-budget DFS can truncate important branches). We actually found and fixed this bug during development: an earlier LIFO DFS with a 20,000-step budget explored reverse-alphabetical branches and missed `"and"` for prefix `"a"`. Sorted-list binary search is **complete and exact**, runs in $O(\log N + K \log \mathrm{limit})$ after the one-time cached enumeration, and answers `"a"` in ~0.6–0.8 s cold (including the one-time list build) and **< 1 ms warm**, returning `["and", "a", "anded", ...]`.

### 9.2 Typo-tolerant autocomplete (`Suggester.autocomplete_tolerant`, `search.py:438`)

Goal: user types `compuer` (transposition inside a partial word) or `enviro` with a typo and wants completions of `computer` / `environment`, which **do not start with the typed prefix**.

Given prefix $p$ of length $m$ and tolerance $k$ (default: $k = 2$ if $m \ge 5$ else $k = 1$, minimum $k=1$):

**Phase 1 — Lockstep BFS for near-match anchor prefixes.**
- Run level-by-level BFS from `(dfa.start, start_ls, "")` for lengths $\ell = 0, 1, \dots, m + k$.
- **Row stepping:**
  - If `damerau and k == 1`: OSA row state `(row, prev_row, prev_ch)` (`use_osa_bfs = True`), so adjacent transpositions cost 1 inside the budget-1 BFS.
  - Otherwise: plain Levenshtein row tuple with cap `k+1` (budget $k=2$ absorbs a single transposition within 2 Levenshtein edits; for longer $m \ge 5$ this is a fast recall approximation, and Phase 3 applies exact OSA).
  - All `(ls, ch)` steps are memoized in a local `cache` dictionary (`cache[(ls, ch)]`), operating on plain Python tuples/lists with inline loops to avoid `RowState` dataclass allocation overhead.
- **Anchor collection:** whenever `row[m] <= k` at current path string `u` of length $\ell$, we have $\mathrm{ed}(p, u) = \mathrm{row}[m] \le k$, so `u` is an anchor. Note that $\mathrm{ed}(p, u) \ge |m - \ell|$ implies $|m - \ell| \le k$, i.e. $\ell \in [m-k, m+k]$ automatically holds for every collected anchor. Append `(u, row[m])` to `anchors`.
- **Pruning (exact by Lemma 2):** expand `(ds, ls, u)` at length `length` only if `length < m + k` and `min(row[jlo:jhi]) <= k` for `[jlo, jhi) = [max(0, length-k), min(m, length+k)+1]`. Each child `(nxt_ds, nls)` is kept only if `min(nrow[a:b]) <= k` for `[a, b) = [max(0, length+1-k), min(m, length+1+k)+1]`.
- **Bounded BFS dedup:** `seen` holds `(nxt_ds, nls)` pairs (DFA state + row state). Unlike full enumeration, here deduplication is **intentional and heuristic**: it keeps the BFS compact so that shared suffix automaton states aren't re-expanded exponentially, keeping one representative anchor `u` per `(dfa_state, ls)` pair. This trades exhaustive anchor coverage for bounded latency (honest recall/latency trade-off, reflected in P2 Top-8 < clean Top-8).

**Phase 2 — Bounded completion harvest via binary search.**
- Sort `anchors` by `(d_u, abs(len(u) - m))` (closest anchor distance first, then closest anchor length to `m`).
- Take the top **80** anchors. For each anchor string `u`, binary search `[u, u + "\U0010ffff")` in `_sorted_dfa_words()` — operating on **actual word strings**, never deduplicating by DFA state (which would lose words sharing suffix states in a minimal DFA).
- Keep words of length `len(x) <= m + k + 5` (completions shouldn't be absurdly long compared to what was typed).
- Keep at most `max_pool = 40` words per anchor, choosing by highest raw unigram `freq` (`heapq.nlargest(40, pool, key=fget)`), collecting into a global candidate set `cands`.
- Using string binary search on sorted words guarantees **exact prefix subtrees** (no minimal-DFA state-merging duplicates or omissions) and avoids DFS entirely.

**Phase 3 — Exact prefix distance + keyboard-aware rescoring.**
- Build `automaton = LevenshteinAutomaton(prefix, k=k, damerau=damerau)` once.
- For each `cand` in `cands`, feed characters `cand[0], cand[1], ...` into `astep` up to index `lim = min(len(cand), m + k)` and inspect `row[m]` (`ed(prefix, cand[:i])`) for every prefix length `i` in `[lo_j, lim]` with `lo_j = max(1, m - k)`:
  - Track `best_d = min_i row_i[m]`, tie-broken by smallest offset `best_off = |i - m|`; record `best_slice = cand[:i_best]`.
  - Keep `cand` only if `best_d <= k` (exact OSA/Levenshtein distance between typed prefix and some prefix of `cand` is within tolerance).
- **Rough ranking:** compute
  $$r_{\mathrm{rough}} = \mathrm{log\_freq}(c) - 5.0 \cdot d - 0.3 \cdot \mathrm{off} - 0.4 \cdot \max(0, |c| - m)$$
  and sort ascending by `(-r_rough, c)`. Take shortlist of size `max(limit * 4, 24)`.
- **Final rescoring with typing cost:** for each shortlisted candidate compute `tc = typing_cost(prefix, best_slice)` and:
  $$S(c) = \mathrm{log\_freq}(c) - 5.0 \cdot d - 1.0 \cdot \mathrm{tc} - 0.3 \cdot \mathrm{off} - 0.4 \cdot \max(0, |c| - m).$$
  Sort by `(−S(c), d, c)` and return the first `limit` words.

**Design rationale for weights:** the `-5.0 * d` term dominates frequency (`log_freq` spans roughly 2–11), ensuring a 0-edit or 1-edit prefix match beats a 2-edit match unless frequency is overwhelming; `typing_cost` breaks ties among 1-edit errors in favor of keyboard slips (`compuer` → `computer` via `0.5` transposition cost); `-0.4 * max(0, |c| - m)` gently prefers shorter completions over long derivatives (`computer` before `computerization`), which is why `compuer` → `computer` #1 and `enviroment` → `environment` #1.

`LanguageModel.autocomplete(..., tolerant=True)` calls `suggester.autocomplete_tolerant(norm, limit=limit*2, ...)` and merges custom-word completions first, returning `limit` results.

---

## 10. Tokenization and Second-Language Handling (`spellcheck.py`)

### 10.1 Token regex and kinds

`TOKEN_RE` (`spellcheck.py:15`) matches five alternatives in priority order:
1. `[A-Za-z]+(?:['-][A-Za-z]+)*` — Latin words with internal apostrophes or hyphens.
2. `[\u0621-\u065F\u0671-\u06D3]+` — Urdu/Arabic letters and combining marks (this range also spans U+0660–U+0669 Eastern Arabic-Indic digits).
3. `[0-9\u0660-\u0669]+` — runs of digits (ASCII digits are not in branch 2, so pure ASCII numbers match here).
4. `\s+` — whitespace runs.
5. `[^\w\s]` or `\w+` — single punctuation symbol or other word characters.

Classification into `kind` in `tokenize` (`spellcheck.py:23–36`) runs in this order:
- `tok.isspace()` → skipped (not emitted as a token; `m.start()`/`m.end()` still give exact original character offsets for editor underlining).
- `tok.isdigit()` → `kind = "number"`. Checked **first** because Python's `str.isdigit()` is True for `۰`–`۹` (U+06F0–U+06F9) and `٠`–`٩` (U+0660–U+0669), and U+0660–U+0669 also lie inside the branch-2 range `U+0621..U+06D3`.
- `any("\u0621" <= ch <= "\u06D3" for ch in tok)` → `kind = "urdu"`.
- `re.fullmatch(r"[A-Za-z]+(?:['-][A-Za-z]+)*", tok)` → `kind = "latin"`.
- `not tok.isalnum()` → `kind = "punct"`.
- Otherwise → `kind = "word"`.

In `check_text`, tokens with `kind` in `("number", "punct")` are always returned with `correct: True` and never looked up. Tokens with `kind` in `("latin", "urdu", "word")` are looked up in the active language's dictionary; `word_count` in the response counts tokens whose `kind` is `"latin"` or `"urdu"`.

**Crucial Urdu punctuation exclusion (bug we fixed and regression-tested):** Urdu sentence punctuation lives *inside* the Arabic Unicode block — `۔` (U+06D4 full stop), `،` (U+060C comma), `؟` (U+061F question mark), `؛` (U+061B semicolon) — and `\w` in Python matches them. Naive `[\u0600-\u06FF]+` swallows `۔` into the last word (`ہوں۔` becomes one misspelled token!). Our range `[\u0621-\u065F\u0671-\u06D3]` deliberately stops at `U+06D3` (excluding U+06D4), and starts above U+060C/U+061F (which fall in U+0600–U+061F), so `ہوں۔` tokenizes into `ہوں` (`urdu`, checked) + `۔` (`punct`, always `correct: True`, never underlined). Regression test: `test_urdu_punctuation_not_absorbed_into_words`.

### 10.2 Lookup normalization and possessives

- `_lookup_form(word, lm)`: `word.lower()` when `lm.info["script"] == "latin"`, unchanged for Urdu (Perso-Arabic script has no letter case).
- English possessives: if a Latin token ends with `"'s"` and `form[:-2]` is in the dictionary (e.g., `world's` → `world`), the token is marked correct.
- Numbers and punctuation are emitted with `correct: True`, `suggestions: []`, `time_ms: 0.0`.
- Only non-correct word tokens invoke `lm.suggest(...)`; `check_time_ms` sums only misspelled-token suggestion latencies (micro-benchmarked per token), while the HTTP response and frontend measure end-to-end request time.

---

## 11. Complexity Summary

Let $N$ = dictionary words ($131{,}194$), $S$ = minimal DFA states ($52{,}721$), $E$ = DFA edges ($124{,}940$), $L_{\max}$ = max word length, $m$ = query length, $k \in \{1,2\}$, $|\Sigma|$ = alphabet size.

| Operation | Time | Space | Notes |
|---|---|---|---|
| DFA membership `dfa.search(w)` | $O(m)$ | $O(1)$ | Exact, no false positives on in-vocabulary words |
| Daciuk `build_dfa` | $O(\sum \lvert w \rvert)$ expected | $O(S \cdot \bar{f} + L_{\max})$ | Never builds full trie; $S = 52{,}721$ |
| `trie_to_dfa` (oracle) | $O(\text{trie states})$ | $O(\text{trie states})$ | Builds 305,257 trie nodes first |
| `LevenshteinNFA` build | $O(n k \lvert\Sigma\rvert)$ | $O(n k \lvert\Sigma\rvert)$ | $(n+1)(k+1)$ states |
| `determinize` | $O(Q_{\mathrm{dfa}} \lvert\Sigma\rvert \cdot n k)$ worst | $O(Q_{\mathrm{dfa}} \cdot n k + \text{transitions})$ | $Q_{\mathrm{dfa}}$ = reachable $\varepsilon$-closed subsets (~29 at k=1, ~91 at k=2) |
| `intersect_dfas` (explicit DFAs) | $O(Q_{\mathrm{prod}} \cdot \lvert\Sigma\rvert)$ | $O(Q_{\mathrm{prod}} \cdot \lvert\Sigma\rvert)$ | Explores only reachable product pairs ($Q_{\mathrm{prod}} \le Q_a Q_b$) |
| ULA `__init__(k)` (once per k) | $O(\lvert C_k \rvert^2 \cdot k)$ closure BFS | $O((k+1)^2 \cdot \text{closures})$ | $< 0.2$ ms for k=1,2; reused for all queries |
| ULA `compile(q)` | $O(Q_{\mathrm{ula}} \lvert\Sigma\rvert \cdot (k+1)^2)$ | $O(Q_{\mathrm{ula}} \lvert\Sigma\rvert)$ | Bitmask closures are cached dict lookups |
| `Intersector.lev_words` | $O(V_{\mathrm{live}} \cdot \mathrm{fanout} \cdot m)$ | $O(\text{distinct rows} \cdot m)$ | Row-transition interning + `min(row) <= k` band pruning |
| `Intersector.search(damerau=True)` | $O(n^2)$ calls to `lev_words` at k=2, plus $O(\lvert C \rvert k^2)$ OSA filter | same | Disjoint transposition variants; exact OSA filter on candidates |
| `typing_cost` / `lcs_length` | $O(m \cdot \lvert c \rvert)$ per candidate | $O(m \cdot \lvert c \rvert)$ / $O(\min(m, \lvert c \rvert))$ | Run only on small candidate sets (tens to hundreds) |
| Exact autocomplete | $O(\log N_w + K \log \mathrm{limit})$ per query | $O(N_w \cdot \bar{\ell})$ cached once | $N_w = \lvert D \rvert$ sorted strings; complete prefix subtree |
| Typo-tolerant autocomplete | Phase 1 BFS + harvest + $O(\lvert C_{\mathrm{pool}} \rvert \cdot m^2)$ | bounded by anchors (≤80) and pool (≤40/anchor) | Bounded, sub-linear vs brute force; ~15–20 ms/query |
