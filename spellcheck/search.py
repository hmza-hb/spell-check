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
    ):
        self.dfa = dfa
        self.freq: Dict[str, float] = freq or {}
        self.bigrams: Dict[Tuple[str, str], float] = bigrams or {}
        self.alphabet = tuple(sorted(set(alphabet or self.dfa.alphabet())))
        self.intersector = Intersector(dfa)
        # Universal Levenshtein automata built once per k and reused for every word.
        self._universal: Dict[int, UniversalLevenshteinAutomaton] = {}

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
    def autocomplete(self, prefix: str, limit: int = 8) -> List[str]:
        prefix = prefix.lower()
        if not prefix:
            return []
        state = self.dfa.contains_prefix(prefix)
        if state is None:
            return []
        found: List[str] = []
        stack: List[Tuple[int, str]] = [(state, prefix)]
        budget = 20_000
        steps = 0
        while stack and steps < budget and len(found) < 3000:
            steps += 1
            st, word = stack.pop()
            if self.dfa.is_final(st):
                found.append(word)
            if len(word) - len(prefix) < 14:
                for ch, nxt in self.dfa.edges(st):
                    stack.append((nxt, word + ch))
        found.sort(key=lambda w: (-self.log_freq(w), len(w), w))
        return found[:limit]

    def autocomplete_tolerant(
        self, prefix: str, limit: int = 8, damerau: bool = True, k: Optional[int] = None
    ) -> List[str]:
        """Autocomplete that tolerates typos in the typed prefix.

        Walks the DFA in lockstep with a Levenshtein automaton built on the typed
        prefix `p`. Whenever the consumed candidate prefix `u` is within edit
        distance `k` of `p[:j]` for some `j` near `|p|` (and `|u|` is close to
        `j`), all dictionary completions beneath that DFA state are prefix
        completions of a near-match of `p` and are collected together.
        """
        prefix = prefix.lower()
        if not prefix:
            return []
        m = len(prefix)
        if k is None:
            k = 1 if m <= 6 else 2
        k = max(1, k)
        automaton = LevenshteinAutomaton(prefix, k=k, damerau=damerau)
        start = automaton.start()
        import heapq

        scored: Dict[str, Tuple[int, int, float]] = {}

        def priority(lrow: Tuple[int, ...], wlen: int) -> Tuple[int, int]:
            lo = max(1, m - k)
            bd = m + k
            for j in range(lo, m + 1):
                if lrow[j] < bd:
                    bd = lrow[j]
            return (bd, min(bd, min(lrow)))

        pq: List[Tuple[int, int, str, int, object, str]] = [(0, 0, "", self.dfa.start, start, "")]
        # entries: (d_est, len(word), tie, dfa_state, lev_state, word)
        counter = 0
        budget = 12_000
        steps = 0
        lo_j = max(1, m - k)
        while pq and steps < budget:
            steps += 1
            _, _, _, state, lev_state, word = heapq.heappop(pq)
            row = lev_state.row
            best_key = None
            for j in range(lo_j, m + 1):
                d = row[j]
                off = abs(len(word) - j)
                if d <= k and off <= k + 1:
                    key = (d, off)
                    if best_key is None or key < best_key:
                        best_key = key

            if best_key is not None:
                self._collect_from(state, word, best_key[0], best_key[1], scored, max_words=1500)

            if len(word) < m + k and min(row) <= k:
                for ch, nxt in self.dfa.edges(state):
                    nstate = automaton.step(lev_state, ch)
                    if min(nstate.row) <= k:
                        nrow = nstate.row
                        # priority: minimum alignment distance among prefix positions
                        dmin = min(nrow)
                        counter += 1
                        heapq.heappush(pq, (dmin, len(word) + 1, counter, nxt, nstate, word + ch))

        ranked = sorted(
            scored.items(),
            key=lambda kv: (kv[1][0], kv[1][1], -kv[1][2], len(kv[0]), kv[0]),
        )
        return [w for w, _ in ranked[:limit]]

    def _collect_from(
        self,
        state: int,
        prefix: str,
        dist: int,
        off: int,
        out: Dict[str, Tuple[int, int, float]],
        max_words: int = 2000,
    ) -> None:
        stack = [(state, prefix)]
        collected = 0
        nodes = 0
        while stack and collected < max_words and nodes < 30_000:
            st, w = stack.pop()
            nodes += 1
            if self.dfa.is_final(st):
                lf = self.log_freq(w)
                prev = out.get(w)
                if prev is None or (dist, off, -lf) < (prev[0], prev[1], -prev[2]):
                    out[w] = (dist, off, lf)
                collected += 1
            for ch, nxt in self.dfa.edges(st):
                if len(w) - len(prefix) < 16:
                    stack.append((nxt, w + ch))
