"""Levenshtein automata, NFA -> DFA determinization, and DFA intersection.

This module implements three equivalent views of edit-distance automata:
  1. LevenshteinNFA: explicit NFA with states (i, e) and epsilon transitions
     for deletions. Supports subset-construction determinization to a DFA
     and product-automaton intersection with another DFA.
  2. LevenshteinAutomaton: fast, compact deterministic automaton whose states
     are DP rows clipped at k+1. Supports optional Damerau-Levenshtein
     (adjacent transposition) transitions. This is used for fast lockstep
     intersection with the dictionary DFA in search.py.
  3. Dynamic-programming edit distance (levenshtein_distance and
     damerau_levenshtein_distance) used for brute-force benchmark baselines,
     explanation of corrections, and testing.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from typing import Dict, FrozenSet, Iterable, List, Optional, Set, Tuple

DEFAULT_ALPHABET = "abcdefghijklmnopqrstuvwxyz0123456789'-"


# ---------------------------------------------------------------------------
# Plain dynamic programming (baseline + explanations)
# ---------------------------------------------------------------------------

def build_table(typed: str, target: str) -> List[List[int]]:
    table = [[0] * (len(target) + 1) for _ in range(len(typed) + 1)]
    for i in range(len(typed) + 1):
        table[i][0] = i
    for j in range(len(target) + 1):
        table[0][j] = j
    for i in range(1, len(typed) + 1):
        for j in range(1, len(target) + 1):
            cost = 0 if typed[i - 1] == target[j - 1] else 1
            table[i][j] = min(
                table[i - 1][j] + 1,
                table[i][j - 1] + 1,
                table[i - 1][j - 1] + cost,
            )
    return table


def levenshtein_distance(a: str, b: str) -> int:
    """Levenshtein edit distance using O(min(n,m)) memory DP."""
    if a == b:
        return 0
    if not a:
        return len(b)
    if not b:
        return len(a)
    if len(a) < len(b):
        # keep `b` as the inner loop for smaller buffer
        a, b = b, a
    prev = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        cur = [i]
        for j, cb in enumerate(b, 1):
            cost = 0 if ca == cb else 1
            cur.append(min(cur[j - 1] + 1, prev[j] + 1, prev[j - 1] + cost))
        prev = cur
    return prev[-1]


def damerau_levenshtein_distance(a: str, b: str) -> int:
    """Restricted Damerau-Levenshtein (optimal string alignment) distance.

    Adds adjacent transposition (e.g. 'teh' -> 'the') as a single edit.
    """
    la, lb = len(a), len(b)
    if a == b:
        return 0
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if a[i - 1] == b[j - 1] else 1
            v = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if i > 1 and j > 1 and a[i - 1] == b[j - 2] and a[i - 2] == b[j - 1]:
                v = min(v, d[i - 2][j - 2] + 1)
            d[i][j] = v
    return d[la][lb]


def edit_steps(typed: str, target: str, damerau: bool = True) -> List[str]:
    """Human-readable list of edits that transform `typed` into `target`."""
    la, lb = len(typed), len(target)
    # DP with transposition support
    d = [[0] * (lb + 1) for _ in range(la + 1)]
    for i in range(la + 1):
        d[i][0] = i
    for j in range(lb + 1):
        d[0][j] = j
    for i in range(1, la + 1):
        for j in range(1, lb + 1):
            cost = 0 if typed[i - 1] == target[j - 1] else 1
            d[i][j] = min(d[i - 1][j] + 1, d[i][j - 1] + 1, d[i - 1][j - 1] + cost)
            if damerau and i > 1 and j > 1 and typed[i - 1] == target[j - 2] and typed[i - 2] == target[j - 1]:
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 1)

    i, j = la, lb
    steps: List[str] = []
    while i > 0 or j > 0:
        if (
            damerau and i > 1 and j > 1
            and typed[i - 1] == target[j - 2] and typed[i - 2] == target[j - 1]
            and d[i][j] == d[i - 2][j - 2] + 1
            and d[i][j] <= d[i - 1][j - 1] + (0 if typed[i - 1] == target[j - 1] else 1)
        ):
            steps.append(f"swap '{typed[i - 2]}{typed[i - 1]}' -> '{target[j - 2]}{target[j - 1]}'")
            i -= 2
            j -= 2
            continue
        same = i > 0 and j > 0 and typed[i - 1] == target[j - 1]
        if same and d[i][j] == d[i - 1][j - 1]:
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and d[i][j] == d[i - 1][j - 1] + 1:
            steps.append(f"replace '{typed[i - 1]}' with '{target[j - 1]}'")
            i -= 1
            j -= 1
        elif i > 0 and d[i][j] == d[i - 1][j] + 1:
            steps.append(f"delete '{typed[i - 1]}'")
            i -= 1
        else:
            steps.append(f"insert '{target[j - 1]}'")
            j -= 1
    steps.reverse()
    return steps


# ---------------------------------------------------------------------------
# Explicit Levenshtein NFA, determinization, and DFA intersection
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class NFAState:
    i: int  # position in target word (0..n)
    e: int  # edits used so far (0..k)


class LevenshteinNFA:
    """Explicit NFA for edit distance <= k of a fixed target word.

    States are (i, e): `i` characters of target processed, `e` errors used.
    Start state: (0, 0). Final states: (n, e) for all e <= k.
    Transitions on character c from (i, e):
      - (i, e) -> (i, e+1)          (insertion of c in input, if e < k)
      - (i, e) -> (i+1, e+cost)     (match/substitute target[i], if i < n)
    Epsilon transition:
      - (i, e) -> (i+1, e+1)        (delete target[i], if i < n and e < k)
    """

    def __init__(self, word: str, k: int = 1, alphabet: Iterable[str] = DEFAULT_ALPHABET):
        if k < 0:
            raise ValueError("k must be >= 0")
        self.word = word
        self.k = k
        self.n = len(word)
        self.alphabet = tuple(sorted(set(alphabet)))
        self.states: Set[Tuple[int, int]] = {
            (i, e) for i in range(self.n + 1) for e in range(self.k + 1)
        }
        self.start: Tuple[int, int] = (0, 0)
        self.accepts: Set[Tuple[int, int]] = {(self.n, e) for e in range(self.k + 1)}
        self.trans: Dict[Tuple[Tuple[int, int], str], Set[Tuple[int, int]]] = {}
        self.eps: Dict[Tuple[int, int], Set[Tuple[int, int]]] = {}
        self._build()

    def _build(self):
        n, k, w = self.n, self.k, self.word
        for (i, e) in self.states:
            if i < n and e < k:
                self.eps.setdefault((i, e), set()).add((i + 1, e + 1))
            for c in self.alphabet:
                dests: Set[Tuple[int, int]] = set()
                if e < k:
                    dests.add((i, e + 1))
                if i < n:
                    cost = 0 if w[i] == c else 1
                    if e + cost <= k:
                        dests.add((i + 1, e + cost))
                if dests:
                    self.trans[((i, e), c)] = dests

    def epsilon_closure(self, states: Iterable[Tuple[int, int]]) -> FrozenSet[Tuple[int, int]]:
        out = set(states)
        stack = list(out)
        while stack:
            s = stack.pop()
            for t in self.eps.get(s, ()):
                if t not in out:
                    out.add(t)
                    stack.append(t)
        return frozenset(out)

    def start_closure(self) -> FrozenSet[Tuple[int, int]]:
        return self.epsilon_closure([self.start])

    def step_set(self, states: Iterable[Tuple[int, int]], ch: str) -> FrozenSet[Tuple[int, int]]:
        ch = ch.lower()
        raw: Set[Tuple[int, int]] = set()
        for st in states:
            raw |= self.trans.get((st, ch), set())
        return self.epsilon_closure(raw)

    def is_accepting(self, states: Iterable[Tuple[int, int]]) -> bool:
        return bool(set(states) & self.accepts)

    def search(self, text: str) -> bool:
        st = self.start_closure()
        for ch in text:
            st = self.step_set(st, ch)
            if not st:
                return False
        return self.is_accepting(st)


@dataclass
class DFAStates:
    """Explicit finite automaton with integer states (subset-construction output)."""
    delta: Dict[Tuple[int, str], int]
    start: int
    accepts: Set[int]

    def step(self, state: int, ch: str) -> Optional[int]:
        return self.delta.get((state, ch))

    def accepts_word(self, word: str) -> bool:
        s = self.start
        for ch in word:
            s = self.delta.get((s, ch))
            if s is None:
                return False
        return s in self.accepts

    def size(self) -> Tuple[int, int]:
        states = {self.start} | set(self.accepts) | {s for (s, _) in self.delta} | set(self.delta.values())
        return len(states), len(self.delta)

    def transitions_from(self, state: int):
        for (s, ch), dst in self.delta.items():
            if s == state:
                yield ch, dst


def determinize(nfa: LevenshteinNFA, alphabet: Optional[Iterable[str]] = None) -> DFAStates:
    """Subset construction turning a Levenshtein NFA into an equivalent DFA."""
    alpha = sorted(set(alphabet if alphabet is not None else nfa.alphabet))
    start = nfa.start_closure()
    mapping: Dict[FrozenSet[Tuple[int, int]], int] = {start: 0}
    queue = deque([start])
    delta: Dict[Tuple[int, str], int] = {}
    accepts: Set[int] = set()

    while queue:
        cur = queue.popleft()
        cid = mapping[cur]
        if nfa.is_accepting(cur):
            accepts.add(cid)
        for ch in alpha:
            nxt = nfa.step_set(cur, ch)
            if not nxt:
                continue
            if nxt not in mapping:
                mapping[nxt] = len(mapping)
                queue.append(nxt)
            delta[(cid, ch)] = mapping[nxt]
    return DFAStates(delta=delta, start=0, accepts=accepts)


def intersect_dfas(a: DFAStates, b: DFAStates, alphabet: Iterable[str]) -> DFAStates:
    """Product automaton for L(a) ∩ L(b)."""
    alpha = sorted(set(alphabet))
    start_pair = (a.start, b.start)
    mapping = {start_pair: 0}
    queue = deque([start_pair])
    delta: Dict[Tuple[int, str], int] = {}
    accepts: Set[int] = set()

    while queue:
        sa, sb = queue.popleft()
        cid = mapping[(sa, sb)]
        if sa in a.accepts and sb in b.accepts:
            accepts.add(cid)
        for ch in alpha:
            na = a.delta.get((sa, ch))
            nb = b.delta.get((sb, ch))
            if na is None or nb is None:
                continue
            pair = (na, nb)
            if pair not in mapping:
                mapping[pair] = len(mapping)
                queue.append(pair)
            delta[(cid, ch)] = mapping[pair]
    return DFAStates(delta=delta, start=0, accepts=accepts)


# ---------------------------------------------------------------------------
# Fast row-based deterministic Levenshtein automaton (with Damerau option)
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class RowState:
    row: Tuple[int, ...]
    prev_row: Optional[Tuple[int, ...]] = None
    prev_ch: str = ""


class LevenshteinAutomaton:
    """Compact deterministic Levenshtein automaton over query `word` and distance `k`.

    `step(state, ch)` consumes one character of a candidate string.
    `is_match(state)` checks whether the candidate string consumed so far is
    within edit distance k of `word`.
    `can_match(state)` checks whether any extension of the candidate string
    can still be within distance k (used for pruning the DFA walk).
    """

    def __init__(self, word: str, k: int = 2, damerau: bool = False):
        if k < 0:
            raise ValueError("k must be >= 0")
        self.word = word.lower()
        self.k = k
        self.damerau = damerau
        self.n = len(self.word)
        self._cache: Dict[object, object] = {}

    def start(self) -> RowState:
        row = tuple(min(i, self.k + 1) for i in range(self.n + 1))
        return RowState(row=row)

    def step(self, state: RowState, ch: str) -> RowState:
        key = (state, ch)
        cached = self._cache.get(key)
        if cached is not None:
            return cached  # type: ignore[return-value]
        out = self._step_damerau(state, ch) if self.damerau else self._step_standard(state, ch)
        if len(self._cache) < 200_000:
            self._cache[key] = out
        return out

    def _step_standard(self, state: RowState, ch: str) -> RowState:
        prev = state.row
        n, k, w = self.n, self.k, self.word
        cap = k + 1
        cur = [min(prev[0] + 1, cap)]
        for i in range(1, n + 1):
            cost = 0 if w[i - 1] == ch else 1
            v = min(cur[i - 1] + 1, prev[i] + 1, prev[i - 1] + cost)
            cur.append(v if v <= cap else cap)
        return RowState(row=tuple(cur))

    def _step_damerau(self, state: RowState, ch: str) -> RowState:
        prev = state.row
        n, k, w = self.n, self.k, self.word
        cap = k + 1
        prev_row = state.prev_row
        prev_ch = state.prev_ch
        cur = [min(prev[0] + 1, cap)]
        for i in range(1, n + 1):
            cost = 0 if w[i - 1] == ch else 1
            v = min(cur[i - 1] + 1, prev[i] + 1, prev[i - 1] + cost)
            if (
                i > 1 and prev_row is not None
                and ch == w[i - 2] and prev_ch == w[i - 1]
            ):
                # Transposition costs 1 edit (uses prev_row[i - 2])
                v = min(v, prev_row[i - 2] + 1)
            cur.append(v if v <= cap else cap)
        return RowState(row=tuple(cur), prev_row=prev, prev_ch=ch)

    def distance(self, state: RowState) -> int:
        return state.row[self.n]

    def is_match(self, state: RowState) -> bool:
        return state.row[self.n] <= self.k

    def can_match(self, state: RowState) -> bool:
        m = min(state.row) <= self.k
        if m or not self.damerau:
            return m
        # For OSA transpositions, the next row can depend on prev_row.
        return state.prev_row is not None and min(state.prev_row) <= self.k
