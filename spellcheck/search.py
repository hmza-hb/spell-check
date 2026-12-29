"""Search and ranking: intersection of Levenshtein automaton and dictionary DFA.

For a typed word `w` and max edit distance `k`:
  - Standard mode runs a lockstep DFS over the dictionary DFA and the compact
    row-based Levenshtein automaton (or universal Levenshtein automaton).
  - Damerau mode uses exact OSA (optimal string alignment) decomposition:
    every string at OSA distance <= k from `w` is obtained by 0, 1, or 2 disjoint
    adjacent transpositions on `w` plus Levenshtein edits within the remaining
    budget. This keeps the fast Levenshtein-automaton lockstep walk for Damerau
    too (and is exhaustively verified against OSA dynamic programming in tests).

Ranking combines:
  - word frequency prior (log-scale),
  - weighted typing error cost (QWERTY keyboard distance, adjacent transpositions,
    doubled-letter slips),
  - edit distance and length difference,
  - longest common subsequence similarity,
  - optional bigram context boost from the preceding word (stretch goal).
"""

from __future__ import annotations

import bisect
import heapq
import math
from dataclasses import dataclass, field
from typing import Dict, Iterable, List, Optional, Set, Tuple

from .dictionary import DFA
from .levenshtein import (
    LevenshteinAutomaton,
    edit_steps,
    damerau_levenshtein_distance,
    levenshtein_distance,
)
from .universal import UniversalLevenshteinAutomaton

# QWERTY physical layout positions (column + stagger offset, row).
KEY_POS: Dict[str, Tuple[float, float]] = {
    ch: (col + shift, row)
    for row, (keys, shift) in enumerate(
        [("qwertyuiop", 0.0), ("asdfghjkl", 0.25), ("zxcvbnm", 0.75)]
    )
    for col, ch in enumerate(keys)
}


def key_distance(a: str, b: str) -> float:
    pa, pb = KEY_POS.get(a), KEY_POS.get(b)
    if pa is None or pb is None:
        return 3.0
    dx = pa[0] - pb[0]
    dy = pa[1] - pb[1]
    return math.sqrt(dx * dx + dy * dy)


def substitution_cost(a: str, b: str) -> float:
    if a == b:
        return 0.0
    kd = key_distance(a, b)
    if kd <= 1.15:
        return 0.5  # direct keyboard neighbour
    if kd <= 2.1:
        return 0.8  # close key
    return 1.0


def typing_cost(typed: str, word: str) -> float:
    """Weighted edit cost reflecting real typing mistakes."""
    n, m = len(typed), len(word)
    d = [[0.0] * (m + 1) for _ in range(n + 1)]
    for i in range(n + 1):
        d[i][0] = float(i)
    for j in range(m + 1):
        d[0][j] = float(j)
    for i in range(1, n + 1):
        for j in range(1, m + 1):
            del_cost = 0.55 if (i > 1 and typed[i - 1] == typed[i - 2]) else 1.0
            ins_cost = 0.55 if (j > 1 and word[j - 1] == word[j - 2]) else 1.0
            sub_c = substitution_cost(typed[i - 1], word[j - 1])
            val = min(
                d[i - 1][j] + del_cost,
                d[i][j - 1] + ins_cost,
                d[i - 1][j - 1] + sub_c,
            )
            if i > 1 and j > 1 and typed[i - 1] == word[j - 2] and typed[i - 2] == word[j - 1]:
                val = min(val, d[i - 2][j - 2] + 0.5)
            d[i][j] = val
    return d[n][m]


def lcs_length(a: str, b: str) -> int:
    """Longest common subsequence length (bounded small strings)."""
    if len(a) > len(b):
        a, b = b, a
    prev = [0] * (len(a) + 1)
    for cb in b:
        cur = [0]
        for i, ca in enumerate(a, 1):
            cur.append(prev[i - 1] + 1 if ca == cb else max(cur[-1], prev[i]))
        prev = cur
    return prev[-1]


def _step_row(prev: Tuple[int, ...], w: str, ch: str, cap: int) -> Tuple[int, ...]:
    n = len(w)
    v0 = prev[0] + 1
    cur = [v0 if v0 < cap else cap]
    for i in range(1, n + 1):
        a = cur[i - 1] + 1
        b = prev[i] + 1
        p = prev[i - 1]
        c = p if w[i - 1] == ch else p + 1
        v = a if a < b else b
        if c < v:
            v = c
        cur.append(v if v < cap else cap)
    return tuple(cur)


class Intersector:
    """Lockstep intersection of a dictionary DFA and Levenshtein automata.

    Precomputes integer-coded DFA adjacency once; reuses lazy Levenshtein row
    transitions per query. Traverses only DFA branches that can still lead to a
    word within distance `k` (no brute-force scan of the dictionary).
    """

    def __init__(self, dfa: DFA):
        self.dfa = dfa
        self.isf = [False] * len(dfa.delta)
        for f in dfa.finals:
            self.isf[f] = True
        self.chars = sorted({ch for row in dfa.delta for ch in row})
        self.c2i = {ch: i for i, ch in enumerate(self.chars)}
        self.out_edges = [[(self.c2i[ch], st) for ch, st in row.items()] for row in dfa.delta]

    def lev_words(self, word: str, k: int) -> Dict[str, int]:
        """All dictionary words within Levenshtein distance `k` of `word`."""
        w = word
        n = len(w)
        cap = k + 1
        max_d = n + k
        chars = self.chars
        out_edges = self.out_edges
        isf = self.isf

        init_row = tuple(i if i < cap else cap for i in range(n + 1))
        lev_rows = [init_row]
        lev_ids = {init_row: 0}
        lev_min = [min(init_row)]
        lev_end = [init_row[n]]
        lev_trans: List[Dict[int, int]] = [{}]

        stack = [(0, 0, "")]
        out: Dict[str, int] = {}
        if isf[0] and init_row[n] <= k and w == "":
            out[""] = init_row[n]

        while stack:
            ds, lid, path = stack.pop()
            if lev_min[lid] > k or len(path) >= max_d:
                continue
            lt = lev_trans[lid]
            lrow = lev_rows[lid]
            plen = len(path)
            for ci, ds_n in out_edges[ds]:
                nl = lt.get(ci)
                if nl is None:
                    if ci in lt:
                        continue
                    nrow = _step_row(lrow, w, chars[ci], cap)
                    mn = min(nrow)
                    if mn > k:
                        lt[ci] = -1
                        continue
                    nl = lev_ids.get(nrow)
                    if nl is None:
                        nl = len(lev_rows)
                        lev_ids[nrow] = nl
                        lev_rows.append(nrow)
                        lev_min.append(mn)
                        lev_end.append(nrow[n])
                        lev_trans.append({})
                    lt[ci] = nl
                if nl < 0:
                    continue
                npath = path + chars[ci]
                if isf[ds_n] and lev_end[nl] <= k:
                    d = lev_end[nl]
                    prev = out.get(npath)
                    if prev is None or d < prev:
                        out[npath] = d
                if plen + 1 < max_d and lev_min[nl] <= k:
                    stack.append((ds_n, nl, npath))
        return out

    @staticmethod
    def _transposed_variants(word: str, k: int) -> List[Tuple[str, int]]:
        """Generate words obtained by 1 or 2 disjoint adjacent transpositions.

        Returns (swapped_word, used_transposition_budget) pairs.
        """
        n = len(word)
        out: List[Tuple[str, int]] = []
        if k < 1:
            return out
        for i in range(n - 1):
            if word[i] != word[i + 1]:
                wt = word[:i] + word[i + 1] + word[i] + word[i + 2:]
                out.append((wt, 1))
        if k >= 2:
            for i in range(n - 1):
                if word[i] == word[i + 1]:
                    continue
                wi = word[:i] + word[i + 1] + word[i] + word[i + 2:]
                for j in range(i + 2, n - 1):
                    if word[j] != word[j + 1]:
                        wt = wi[:j] + wi[j + 1] + wi[j] + wi[j + 2:]
                        out.append((wt, 2))
        return out

    def search(self, word: str, k: int, damerau: bool = False) -> Dict[str, int]:
        """Exact set of dictionary words within Levenshtein / OSA Damerau distance `k`."""
        word = word.lower()
        out = dict(self.lev_words(word, k))
        if damerau and k >= 1:
            for wt, used in self._transposed_variants(word, k):
                budget = k - used
                if budget == 0:
                    if self.dfa.search(wt) and wt not in out:
                        out[wt] = 1 if used == 1 else 2
                else:
                    for cand, d in self.lev_words(wt, budget).items():
                        if cand not in out:
                            out[cand] = min(d + used, k) if used == 1 else min(d + 2, k)
            # Recompute exact OSA distance for reporting (only for candidate words).
            exact: Dict[str, int] = {}
            for cand in out:
                d = damerau_levenshtein_distance(word, cand)
                if d <= k:
                    exact[cand] = d
            return exact
        return out

    def search_universal(self, word: str, k: int, ula: UniversalLevenshteinAutomaton) -> Dict[str, int]:
        """Intersect the dictionary DFA with a universal Levenshtein automaton compiled for `word`."""
        word = word.lower()
        ud = ula.compile(word)
        delta = ud.delta
        accepts = ud.accepts
        isf = self.isf
        out_edges = self.out_edges
        out: Dict[str, int] = {}
        chars = self.chars
        stack = [(0, ud.start, "")]
        while stack:
            ds, us, path = stack.pop()
            if isf[ds] and us in accepts:
                out[path] = levenshtein_distance(word, path)
            if len(path) >= len(word) + k:
                continue
            for ci, ds_n in out_edges[ds]:
                ch = chars[ci]
                u_nxt = delta.get((us, ch))
                if u_nxt is not None:
                    stack.append((ds_n, u_nxt, path + ch))
        return out


@dataclass
class Suggestion:
    word: str
    distance: int
    score: float
    steps: List[str] = field(default_factory=list)
    frequency: float = 0.0
    typing_cost: float = 0.0


class Suggester:
    def __init__(
        self,
        dfa: DFA,
        freq: Optional[Dict[str, float]] = None,
        bigrams: Optional[Dict[Tuple[str, str], float]] = None,
        alphabet: Optional[Iterable[str]] = None,
        word_count: Optional[int] = None,
        avg_word_len: Optional[float] = None,
    ):
        self.dfa = dfa
        self.freq: Dict[str, float] = freq or {}
        self.word_count: int = int(word_count) if word_count is not None else len(self.freq)
        if avg_word_len is not None:
            self.avg_word_len: float = float(avg_word_len)
        elif self.freq:
            self.avg_word_len = sum(len(k) for k in self.freq) / len(self.freq)
        else:
            self.avg_word_len = 0.0
        self.bigrams: Dict[Tuple[str, str], float] = bigrams or {}
        self.alphabet = tuple(sorted(set(alphabet or self.dfa.alphabet())))
        self.intersector = Intersector(dfa)
        # Universal Levenshtein automata built once per k and reused for every word.
        self._universal: Dict[int, UniversalLevenshteinAutomaton] = {}
        # Lazily built lexicographically sorted word list for O(log N) prefix lookup.
        self._ac_words: Optional[List[str]] = None
        self._ac_neg_lf: List[float] = []
        self._ac_lens: List[int] = []

    def is_correct(self, word: str) -> bool:
        return self.dfa.search(word.lower())

    def log_freq(self, word: str) -> float:
        w = self.freq.get(word, 0.0)
        if w > 0:
            return math.log10(w)
        return 3.18  # prior ~1500 occurrences for user-added / rare words

    def _get_universal(self, k: int) -> UniversalLevenshteinAutomaton:
        u = self._universal.get(k)
        if u is None:
            # Ensure universal alphabet covers all characters used in DFA/query
            alpha = sorted(set(self.alphabet) | set(self.dfa.alphabet()))
            u = UniversalLevenshteinAutomaton(k=k, alphabet=alpha)
            self._universal[k] = u
        return u

    def candidates(
        self,
        word: str,
        k: int = 2,
        damerau: bool = False,
        use_universal: bool = False,
    ) -> List[Tuple[str, int]]:
        """All dictionary words within edit distance `k` of `word`, via automaton intersection."""
        w = word.lower()
        if use_universal and not damerau:
            ula = self._get_universal(k)
            res = self.intersector.search_universal(w, k, ula)
            return sorted(res.items(), key=lambda kv: (kv[1], kv[0]))
        res = self.intersector.search(w, k, damerau=damerau)
        return sorted(res.items(), key=lambda kv: (kv[1], kv[0]))

    def suggest(
        self,
        word: str,
        k: int = 2,
        limit: int = 5,
        damerau: bool = True,
        context_word: Optional[str] = None,
        use_bigrams: bool = False,
        use_universal: bool = False,
        explain: bool = False,
        include_correct: bool = False,
    ) -> List[Suggestion]:
        w = word.lower()
        if not w:
            return []
        if self.is_correct(w) and not include_correct:
            return []

        effective_k = min(k, 1) if len(w) <= 2 else k

        if use_universal and not damerau:
            raw = dict(self.candidates(w, k=effective_k, damerau=False, use_universal=True))
        else:
            raw = self.intersector.search(w, effective_k, damerau=damerau)
        # For very short words where k=2 was restricted to k=1, widen if nothing found.
        if not raw and effective_k < k and len(w) >= 2:
            raw = self.intersector.search(w, k, damerau=damerau)

        prev_log_freq = math.log10(max(self.freq.get(context_word or "", 0.0), 1.0)) if context_word else 0.0

        suggestions: List[Suggestion] = []
        for cand, dist in raw.items():
            lf = self.log_freq(cand)
            tc = typing_cost(w, cand)
            lcs = lcs_length(w, cand)
            score = lf - 2.0 * tc - 1.0 * dist + 0.4 * lcs - 0.15 * abs(len(cand) - len(w))
            if use_bigrams and context_word:
                bg = self.bigrams.get((context_word.lower(), cand), 0.0)
                if bg > 0 and prev_log_freq > 0:
                    # Conditional probability P(cand | context_word) in log10.
                    cond_log = math.log10(bg) - prev_log_freq
                    # Map plausible bigrams (cond_log in [-6, -0.5]) to a positive boost
                    boost = max(-3.0, min(6.0, (cond_log + 4.5) * 1.6))
                    score += boost
            suggestions.append(
                Suggestion(
                    word=cand,
                    distance=dist,
                    score=round(score, 4),
                    steps=edit_steps(w, cand, damerau=damerau) if explain else [],
                    frequency=self.freq.get(cand, 0.0),
                    typing_cost=round(tc, 3),
                )
            )

        suggestions.sort(key=lambda s: (-s.score, s.distance, s.word))
        return suggestions[:limit]

    # ------------------------------------------------------------------
    # Autocomplete (exact prefix + typo-tolerant prefix)
    # ------------------------------------------------------------------
    def autocomplete(
        self, prefix: str, limit: int = 8, tolerant: bool = False, damerau: bool = True
    ) -> List[str]:
        if tolerant:
            return self.autocomplete_tolerant(prefix, limit=limit, damerau=damerau)
        prefix = prefix.lower()
        if not prefix:
            return []
        words = self._sorted_dfa_words()
        lo = bisect.bisect_left(words, prefix)
        hi = bisect.bisect_left(words, prefix + "\U0010ffff", lo)
        if lo >= hi:
            return []
        neg_lf = self._ac_neg_lf
        lens = self._ac_lens
        # Exact, untruncated top-`limit` by (-log_freq, length, word) over every
        # dictionary word starting with `prefix` (O(log N + K log limit)).
        best = heapq.nsmallest(limit, range(lo, hi), key=lambda i: (neg_lf[i], lens[i], words[i]))
        return [words[i] for i in best]

    def _sorted_dfa_words(self) -> List[str]:
        """Return all accepted dictionary words in lexicographic order (cached).

        Also caches parallel arrays of ``-log_freq(w)`` and ``len(w)`` so exact
        autocomplete only needs O(1) array lookups per candidate.
        """
        if self._ac_words is None:
            out: List[str] = []
            stack: List[Tuple[int, str]] = [(self.dfa.start, "")]
            is_final = self.dfa.is_final
            edges = self.dfa.edges
            while stack:
                st, w = stack.pop()
                if is_final(st):
                    out.append(w)
                for ch, nxt in edges(st):
                    stack.append((nxt, w + ch))
            self._ac_words = sorted(set(out))
            self._ac_neg_lf = [-self.log_freq(w) for w in self._ac_words]
            self._ac_lens = [len(w) for w in self._ac_words]
        return self._ac_words

    def autocomplete_tolerant(
        self, prefix: str, limit: int = 8, damerau: bool = True, k: Optional[int] = None
    ) -> List[str]:
        """Autocomplete that tolerates typos in the typed prefix `p`.

        Three phases:
          1. Lockstep BFS of the dictionary DFA with a Levenshtein row automaton
             over the FULL typed prefix `p`, collecting anchor prefixes `u`
             (length `|u|` in `[m-k, m+k]`) with `ed(p, u) <= k`. Intermediate
             layers prune on `min(row[j]) <= k` for `j` in `[L-k, L+k]`, an exact
             necessary condition for `u` to extend to a match of `p`. When
             `k >= 2` standard Levenshtein rows are used for speed (budget 2
             absorbs single transpositions); for `k == 1` with `damerau=True`
             OSA rows keep adjacent transpositions at distance 1.
          2. Harvest top-frequency completions of each anchor `u` directly from
             a sorted word list via binary search (`bisect`), avoiding repeated
             traversal of merged minimal-DFA states.
          3. Rescore candidates by exact prefix edit distance
             (`min_{j in [m-k, m+k]} ed(p, w[:j])`, OSA when `damerau=True`) and
             rank by a frequency prior minus edit, QWERTY typing-cost, offset,
             and excess-length penalties.
        """
        prefix = prefix.lower()
        if not prefix:
            return []
        m = len(prefix)
        if k is None:
            k = 2 if m >= 5 else 1
        k = max(1, k)
        cap = k + 1
        wchars = list(prefix)
        use_osa_bfs = bool(damerau and k == 1)

        # Phase 1: inline row stepping over plain tuples (avoids RowState churn).
        cache: Dict[object, object] = {}

        if use_osa_bfs:
            start_ls: object = (tuple(min(i, cap) for i in range(m + 1)), None, "")

            def step_ls(ls, ch):
                key = (ls, ch)
                out = cache.get(key)
                if out is not None:
                    return out
                prev, prev_row, prev_ch = ls
                cur = [min(prev[0] + 1, cap)]
                ap = cur.append
                for i in range(1, m + 1):
                    a = cur[i - 1] + 1
                    b = prev[i] + 1
                    p = prev[i - 1]
                    c = p if wchars[i - 1] == ch else p + 1
                    v = a if a < b else b
                    if c < v:
                        v = c
                    if (
                        prev_row is not None
                        and i > 1
                        and ch == wchars[i - 2]
                        and prev_ch == wchars[i - 1]
                    ):
                        t = prev_row[i - 2] + 1
                        if t < v:
                            v = t
                    ap(v if v <= cap else cap)
                out = (tuple(cur), prev, ch)
                cache[key] = out
                return out

            def row_of(ls):
                return ls[0]

        else:
            start_ls = tuple(min(i, cap) for i in range(m + 1))

            def step_ls(ls, ch):
                key = (ls, ch)
                out = cache.get(key)
                if out is not None:
                    return out
                cur = [min(ls[0] + 1, cap)]
                ap = cur.append
                for i in range(1, m + 1):
                    a = cur[i - 1] + 1
                    b = ls[i] + 1
                    p = ls[i - 1]
                    c = p if wchars[i - 1] == ch else p + 1
                    v = a if a < b else b
                    if c < v:
                        v = c
                    ap(v if v <= cap else cap)
                out = tuple(cur)
                cache[key] = out
                return out

            def row_of(ls):
                return ls

        cur = [(self.dfa.start, start_ls, "")]
        seen = {(self.dfa.start, start_ls)}
        anchors: List[Tuple[str, int]] = []
        max_l = m + k
        edges = self.dfa.edges

        for length in range(0, max_l + 1):
            nxt: List[Tuple[int, object, str]] = []
            jlo = length - k if length - k > 0 else 0
            jhi = min(m, length + k) + 1
            a = max(0, length + 1 - k)
            b = min(m, length + 1 + k) + 1
            for ds, ls, u in cur:
                row = row_of(ls)
                if row[m] <= k:
                    anchors.append((u, row[m]))
                if length < max_l and min(row[jlo:jhi]) <= k:
                    for ch, nxt_ds in edges(ds):
                        nls = step_ls(ls, ch)
                        nrow = row_of(nls)
                        if min(nrow[a:b]) <= k:
                            nkey = (nxt_ds, nls)
                            if nkey not in seen:
                                seen.add(nkey)
                                nxt.append((nxt_ds, nls, u + ch))
            cur = nxt
            if not cur:
                break

        # Phase 2: bounded harvest of completions under each anchor prefix.
        words_sorted = self._sorted_dfa_words()
        fget = self.freq.get
        max_pool = 40
        max_wlen = m + k + 5
        anchors.sort(key=lambda x: (x[1], abs(len(x[0]) - m)))
        cands = set()
        for u, _d_u in anchors[:80]:
            lo = bisect.bisect_left(words_sorted, u)
            hi = bisect.bisect_left(words_sorted, u + "\U0010ffff", lo)
            pool = [x for x in words_sorted[lo:hi] if len(x) <= max_wlen]
            if len(pool) > max_pool:
                cands.update(heapq.nlargest(max_pool, pool, key=lambda x: fget(x, 0.0) or 0.0))
            else:
                cands.update(pool)

        # Phase 3: exact prefix distance + keyboard-aware reranking of shortlist.
        automaton = LevenshteinAutomaton(prefix, k=k, damerau=damerau)
        astart = automaton.start()
        astep = automaton.step
        lo_j = max(1, m - k)
        hi_j = m + k
        logf = self.log_freq
        rough: List[Tuple[float, str, int, int, str]] = []
        for cand in cands:
            ls = astart
            lim = len(cand) if len(cand) < hi_j else hi_j
            best_d = cap
            best_off = m
            best_slice = cand[:min(lim, m)]
            for i in range(1, lim + 1):
                ls = astep(ls, cand[i - 1])
                if i >= lo_j:
                    d = ls.row[m]
                    if d < best_d or (d == best_d and abs(i - m) < best_off):
                        best_d = d
                        best_off = abs(i - m)
                        best_slice = cand[:i]
            if best_d <= k:
                rscore = logf(cand) - 5.0 * best_d - 0.3 * best_off - 0.4 * max(0, len(cand) - m)
                rough.append((-rscore, cand, best_d, best_off, best_slice))

        rough.sort(key=lambda x: (x[0], x[1]))
        final: List[Tuple[float, int, str]] = []
        for _, cand, d, off, sl in rough[: max(limit * 4, 24)]:
            tc = typing_cost(prefix, sl)
            score = logf(cand) - 5.0 * d - 1.0 * tc - 0.3 * off - 0.4 * max(0, len(cand) - m)
            final.append((-score, d, cand))
        final.sort()
        return [c for _, _, c in final[:limit]]

    def trace_search(
        self,
        word: str,
        k: int = 2,
        damerau: bool = False,
        use_universal: bool = False,
        limit: int = 8,
        context_word: Optional[str] = None,
        use_bigrams: bool = False,
    ) -> Dict:
        """Run a search and return instrumentation statistics for the UI inspector.

        Measures how many dictionary-DFA states and transitions the lockstep
        automaton walk actually visits compared with a full brute-force scan of
        all accepting words in the dictionary DFA.
        """
        import time

        w = word.lower()
        t0 = time.perf_counter()
        if use_universal and not damerau:
            ula = self._get_universal(k)
            ud = ula.compile(w)
            out: Dict[str, int] = {}
            isf = self.intersector.isf
            out_edges = self.intersector.out_edges
            delta = ud.delta
            accepts = ud.accepts
            visited_pairs = set()
            visited_dfa = set()
            transitions = 0
            pruned_by_lev = 0
            stack = [(0, ud.start, "")]
            while stack:
                ds, us, path = stack.pop()
                visited_pairs.add((ds, us))
                visited_dfa.add(ds)
                if isf[ds] and us in accepts:
                    d = levenshtein_distance(w, path)
                    prev = out.get(path)
                    if prev is None or d < prev:
                        out[path] = d
                if len(path) >= len(w) + k:
                    continue
                for ci, ds_n in out_edges[ds]:
                    ch = self.intersector.chars[ci]
                    transitions += 1
                    u_nxt = delta.get((us, ch))
                    if u_nxt is None:
                        pruned_by_lev += 1
                        continue
                    stack.append((ds_n, u_nxt, path + ch))
            lev_states_count = len({key[0] for key in ud.delta})
            lev_trans_count = len(ud.delta)
            retrieval_ms = (time.perf_counter() - t0) * 1000.0
        else:
            inter = self.intersector
            n = len(w)
            cap = k + 1
            max_d = n + k
            # Time pure candidate retrieval cleanly (without the instrumentation pass).
            tr0 = time.perf_counter()
            out = dict(inter.search(w, k, damerau=damerau))
            retrieval_ms = (time.perf_counter() - tr0) * 1000.0

            # Separate instrumented Levenshtein pass to count explored DFA/row pairs.
            lev_rows = [tuple(min(i, cap) for i in range(n + 1))]
            lev_ids = {lev_rows[0]: 0}
            lev_trans: List[Dict[int, int]] = [{}]
            chars = inter.chars
            out_edges = inter.out_edges
            visited_pairs = set()
            visited_dfa = set()
            transitions = 0
            pruned_by_lev = 0
            stack2 = [(0, 0, 0)]
            while stack2:
                ds, lid, depth = stack2.pop()
                visited_dfa.add(ds)
                if min(lev_rows[lid]) > k or depth >= max_d:
                    continue
                lt = lev_trans[lid]
                lrow = lev_rows[lid]
                for ci, ds_n in out_edges[ds]:
                    transitions += 1
                    nl = lt.get(ci)
                    if nl is None:
                        nrow = _step_row(lrow, w, chars[ci], cap)
                        if min(nrow) > k:
                            lt[ci] = -1
                            pruned_by_lev += 1
                            continue
                        nl = lev_ids.get(nrow)
                        if nl is None:
                            nl = len(lev_rows)
                            lev_ids[nrow] = nl
                            lev_rows.append(nrow)
                            lev_trans.append({})
                        lt[ci] = nl
                    if nl < 0:
                        pruned_by_lev += 1
                        continue
                    visited_pairs.add((ds_n, nl))
                    if depth + 1 < max_d:
                        stack2.append((ds_n, nl, depth + 1))
            lev_states_count = len(lev_rows)
            lev_trans_count = sum(len(t) for t in lev_trans)

        t1 = time.perf_counter()
        ranked = self.suggest(
            w,
            k=k,
            limit=limit,
            damerau=damerau,
            use_universal=use_universal,
            context_word=context_word,
            use_bigrams=use_bigrams,
            explain=True,
        )
        suggest_ms = (time.perf_counter() - t1) * 1000.0

        total_dict_words = self.word_count or len(self.dfa.finals)
        avg_word_len = self.avg_word_len or 7.5
        # Estimated full-table DP cells over all dictionary words: (len(w)+1) rows x (avg_word_len+1) cols.
        est_bf_transitions = int(total_dict_words * (avg_word_len + 1) * (len(w) + 1))

        return {
            "word": w,
            "k": k,
            "damerau": damerau,
            "use_universal": use_universal,
            "candidate_count": len(out),
            "candidates_sample": sorted(out.items(), key=lambda kv: (kv[1], kv[0]))[:25],
            "suggestions": [
                {
                    "word": s.word,
                    "distance": s.distance,
                    "score": s.score,
                    "frequency": s.frequency,
                    "typing_cost": s.typing_cost,
                    "steps": s.steps,
                }
                for s in ranked
            ],
            "retrieval_ms": round(retrieval_ms, 3),
            "suggest_ms": round(suggest_ms, 3),
            "visited_dfa_states": len(visited_dfa),
            "visited_dfa_lev_pairs": len(visited_pairs),
            "lockstep_transitions_examined": transitions,
            "pruned_by_levenshtein": pruned_by_lev,
            "levenshtein_states_materialized": lev_states_count,
            "levenshtein_transitions_cached": lev_trans_count,
            "dictionary_total_states": len(self.dfa.delta),
            "dictionary_total_words": total_dict_words,
            "brute_force_estimated_char_comparisons": est_bf_transitions,
        }

