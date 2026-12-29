"""Stretch goal: Universal Levenshtein Automaton (built once, reused for every word).

Standard Levenshtein automata (including `LevenshteinNFA`) are constructed for
a specific query word `w`. A **Universal Levenshtein Automaton** is built only
once for a given maximum distance `k` and alphabet `Sigma`; the same compiled
automaton is then reused for *every* query word to produce (or simulate) the
query-specific Levenshtein automaton.

Model
-----
A universal configuration is `(o, e)` where:
  - `o = i - L` is the offset between query index `i` and number of consumed
    candidate characters `L`. Any configuration with edit cost `e` satisfies
    `|o| <= e <= k` and `-k <= o <= k`.
  - `e` is the number of edit operations used so far.

Transitions in the universal graph (independent of `w`!):
  - Insertion (consume candidate char, keep query index): `(o, e) -> (o-1, e+1)`
  - Match (when input char equals `w[i]`): `(o, e) -> (o, e)`
  - Substitution (when input char != `w[i]`): `(o, e) -> (o, e+1)`
  - Deletion / epsilon (consume query char without input): `(o, e) --eps--> (o+1, e+1)`

Configurations are encoded as **bits** in an integer bitmask. The universal
transition targets and epsilon closures are computed once in `__init__` and
cached. `compile(query)` specializes this single universal graph to the query
word `w` by subset construction, returning an explicit deterministic
`DFAStates` that accepts exactly `{ s : ed(s, w) <= k }`.
"""

from __future__ import annotations

from collections import deque
from typing import Dict, FrozenSet, Iterable, List, Tuple

from .levenshtein import DEFAULT_ALPHABET, DFAStates


class UniversalLevenshteinAutomaton:
    """Universal Levenshtein automaton parameterized only by `k` and `alphabet`."""

    def __init__(self, k: int = 2, alphabet: Iterable[str] = DEFAULT_ALPHABET):
        if k < 0:
            raise ValueError("k must be >= 0")
        self.k = k
        self.alphabet = tuple(sorted(set(c for c in alphabet)))

        # Enumerate valid universal configurations (offset, errors).
        self.configs: List[Tuple[int, int]] = []
        for o in range(-k, k + 1):
            for e in range(abs(o), k + 1):
                self.configs.append((o, e))
        self.index_of: Dict[Tuple[int, int], int] = {
            c: b for b, c in enumerate(self.configs)
        }
        ncfg = len(self.configs)
        self.num_configs = ncfg

        # Precompute universal transition bitmasks once (independent of word).
        self.eps_target: List[int] = [0] * ncfg
        self.insert_target: List[int] = [0] * ncfg
        self.match_target: List[int] = [0] * ncfg
        self.sub_target: List[int] = [0] * ncfg
        self.offset_of_bit: List[int] = [0] * ncfg

        for b, (o, e) in enumerate(self.configs):
            bit = 1 << b
            self.offset_of_bit[b] = o
            # Match: offset stays o, cost stays e
            self.match_target[b] = bit
            if e + 1 <= k:
                # Substitution: offset stays o, cost +1
                if (o, e + 1) in self.index_of:
                    self.sub_target[b] = 1 << self.index_of[(o, e + 1)]
                # Insertion: offset o-1, cost +1
                if (o - 1, e + 1) in self.index_of:
                    self.insert_target[b] = 1 << self.index_of[(o - 1, e + 1)]
                # Deletion (epsilon): offset o+1, cost +1
                if (o + 1, e + 1) in self.index_of:
                    self.eps_target[b] = 1 << self.index_of[(o + 1, e + 1)]

        # Caches shared and reused for every query word.
        self._closure_cache: Dict[int, int] = {0: 0}
        self._bits_cache: Dict[int, Tuple[int, ...]] = {0: ()}
        self._window_cache: Dict[Tuple[int, int], int] = {}

        # Precompute universal epsilon-closure transition graph (ULA graph) once.
        self.ula_states, self.ula_edges = self._build_universal_graph()

    # ------------------------------------------------------------------
    # Universal graph (built once)
    # ------------------------------------------------------------------
    def _closure_raw(self, mask: int) -> int:
        """Epsilon closure using ONLY universal epsilon rules."""
        out = mask
        stack = list(self._bits_of(mask))
        while stack:
            b = stack.pop()
            nxt = self.eps_target[b]
            new = nxt & ~out
            if new:
                out |= new
                stack.extend(self._bits_of(new))
        return out

    def _bits_of(self, mask: int) -> Tuple[int, ...]:
        cached = self._bits_cache.get(mask)
        if cached is not None:
            return cached
        bits = tuple(b for b in range(self.num_configs) if (mask >> b) & 1)
        if len(self._bits_cache) < 500_000:
            self._bits_cache[mask] = bits
        return bits

    def closure(self, mask: int, valid: int) -> int:
        """Epsilon closure (pure, query-independent cache) restricted to `valid`."""
        closed = self._closure_cache.get(mask)
        if closed is None:
            closed = self._closure_raw(mask)
            if len(self._closure_cache) < 500_000:
                self._closure_cache[mask] = closed
        return closed & valid

    def valid_mask(self, L: int, n: int) -> int:
        """Bitmask of configurations (o, e) with 0 <= L + o <= n."""
        # Cache key: relative distances from boundaries (only k matters far away).
        lc = min(L, self.k + 1)
        rc = min(n - L, self.k + 1)
        key = (lc, rc)
        cached = self._window_cache.get(key)
        if cached is not None:
            return cached
        mask = 0
        for b, (o, _) in enumerate(self.configs):
            if 0 <= L + o <= n:
                mask |= 1 << b
        self._window_cache[key] = mask
        return mask

    def _build_universal_graph(self):
        """Enumerate reachable closed universal states and abstract edges once."""
        start = self._closure_raw(1 << self.index_of[(0, 0)])
        state_list: List[int] = [start]
        state_id = {start: 0}
        queue = deque([start])
        clean_edges: List[Tuple[int, int, str]] = []

        while queue:
            m = queue.popleft()
            sid = state_id[m]
            ins_mask = 0
            sub_mask = 0
            match_mask = m  # match keeps every config where it's applicable
            for b in self._bits_of(m):
                ins_mask |= self.insert_target[b]
                sub_mask |= self.sub_target[b]
            for kind, raw in (
                ("insert", ins_mask),
                ("substitute", sub_mask),
                ("match", match_mask),
            ):
                cm = self._closure_raw(raw)
                if cm:
                    if cm not in state_id:
                        state_id[cm] = len(state_list)
                        state_list.append(cm)
                        queue.append(cm)
                    clean_edges.append((sid, state_id[cm], kind))
        return state_list, clean_edges

    # ------------------------------------------------------------------
    # Specialization to a query word (reusing the prebuilt universal graph)
    # ------------------------------------------------------------------
    def compile(self, query: str) -> DFAStates:
        """Compile a query word `query` into its exact Levenshtein DFA over `alphabet`.

        Uses subset construction on the shared universal graph; all epsilon
        closures and transition target masks come from precomputed tables.
        """
        q = query
        n = len(q)
        k = self.k
        alpha = self.alphabet

        start_mask = self.closure(1 << self.index_of[(0, 0)], self.valid_mask(0, n))
        # DFA state key is (L, mask). L is bounded by 0..n (+k for pruning? L can
        # reach at most n + k for accepting paths, but non-accepting states with
        # L > n + k never accept and have no transitions to accepting states;
        # to be safe we allow L up to n + k).
        start_key = (0, start_mask)
        state_map: Dict[Tuple[int, int], int] = {start_key: 0}
        queue = deque([start_key])
        delta: Dict[Tuple[int, str], int] = {}
        accepts: set[int] = set()

        while queue:
            key = queue.popleft()
            L, mask = key
            cid = state_map[key]
            valid = self.valid_mask(L, n)
            mask &= valid
            # Accepting iff query index i = n is in mask with e <= k
            if L + k >= n and L - k <= n:
                off_to_end = n - L
                if -k <= off_to_end <= k and (off_to_end, k) in self.index_of:
                    # any e <= k at offset (n - L)
                    for e in range(abs(off_to_end), k + 1):
                        if (off_to_end, e) in self.index_of and (mask & (1 << self.index_of[(off_to_end, e)])):
                            accepts.add(cid)
                            break

            if not mask:
                continue

            # Pre-group configs in this mask by their query character q[L + o]
            # Only configs with valid query position L+o < n can match/substitute.
            entries: List[Tuple[int, str | None]] = []
            for b in self._bits_of(mask):
                o = self.offset_of_bit[b]
                idx = L + o
                ch_in_q = q[idx] if 0 <= idx < n else None
                entries.append((b, ch_in_q))

            for c in alpha:
                raw = 0
                for b, qc in entries:
                    raw |= self.insert_target[b]
                    if qc is not None and qc == c:
                        raw |= self.match_target[b]
                    else:
                        raw |= self.sub_target[b]
                L_next = L + 1
                vmask = self.valid_mask(L_next, n)
                nmask = self.closure(raw, vmask) & vmask
                if not nmask:
                    continue
                nkey = (L_next, nmask)
                if nkey not in state_map:
                    state_map[nkey] = len(state_map)
                    queue.append(nkey)
                delta[(cid, c)] = state_map[nkey]

        return DFAStates(delta=delta, start=0, accepts=accepts)

    def search(self, query: str, candidate: str) -> bool:
        dfa = self.compile(query)
        return dfa.accepts_word(candidate)
