"""Dictionary automata: plain Trie and minimal acyclic DFA.

The minimal DFA is constructed incrementally using **Daciuk's algorithm**
for sorted input words, which produces the minimal acyclic deterministic
finite automaton recognizing the exact set of dictionary words.
We also support converting an already-built trie into a minimal DFA via
bottom-up signature merging (`trie_to_dfa`), and compare their sizes and
memory footprints for the required memory evaluation.
"""

from __future__ import annotations

import sys
from typing import Dict, Iterable, List, Optional, Tuple


def load_words(filename: str) -> List[str]:
    with open(filename, encoding="utf-8") as f:
        words = {line.strip().lower() for line in f if line.strip()}
    return sorted(words)


class Node:
    __slots__ = ("next", "final")

    def __init__(self) -> None:
        self.next: Dict[str, "Node"] = {}
        self.final: bool = False


class Trie:
    def __init__(self, words: Iterable[str] = ()):
        self.root = Node()
        for w in words:
            self.insert(w)

    def insert(self, word: str) -> None:
        if not word:
            return
        node = self.root
        for ch in word:
            nxt = node.next.get(ch)
            if nxt is None:
                nxt = Node()
                node.next[ch] = nxt
            node = nxt
        node.final = True

    def search(self, word: str) -> bool:
        node = self.root
        for ch in word:
            node = node.next.get(ch)
            if node is None:
                return False
        return node.final

    def size(self) -> Tuple[int, int]:
        return count_nodes_edges(self.root)

    def memory_bytes(self) -> int:
        """Approximate in-memory footprint of Python Node objects and dicts."""
        total = sys.getsizeof(self)
        seen = {id(self.root)}
        stack = [self.root]
        while stack:
            node = stack.pop()
            total += sys.getsizeof(node)
            total += sys.getsizeof(node.next)
            for ch, child in node.next.items():
                total += sys.getsizeof(ch)
                cid = id(child)
                if cid not in seen:
                    seen.add(cid)
                    stack.append(child)
        return total


class DFA:
    """Deterministic finite automaton with integer-indexed states."""

    def __init__(self, root: Node):
        self.delta: List[Dict[str, int]] = []
        self.finals: set[int] = set()
        self.start: int = 0
        number: Dict[int, int] = {id(root): 0}
        order: List[Node] = [root]
        for node in order:
            row: Dict[str, int] = {}
            for ch, child in node.next.items():
                nid = id(child)
                if nid not in number:
                    number[nid] = len(order)
                    order.append(child)
                row[ch] = number[nid]
            if node.final:
                self.finals.add(len(self.delta))
            self.delta.append(row)

    def step(self, state: int, ch: str) -> Optional[int]:
        return self.delta[state].get(ch)

    def is_final(self, state: int) -> bool:
        return state in self.finals

    def edges(self, state: int):
        return self.delta[state].items()

    def search(self, word: str) -> bool:
        state = self.start
        for ch in word:
            state = self.step(state, ch)
            if state is None:
                return False
        return self.is_final(state)

    def alphabet(self) -> List[str]:
        return sorted({ch for row in self.delta for ch in row})

    def size(self) -> Tuple[int, int]:
        return len(self.delta), sum(len(row) for row in self.delta)

    def contains_prefix(self, prefix: str) -> Optional[int]:
        state = self.start
        for ch in prefix:
            state = self.step(state, ch)
            if state is None:
                return None
        return state

    def memory_bytes(self) -> int:
        total = sys.getsizeof(self) + sys.getsizeof(self.delta) + sys.getsizeof(self.finals)
        total += sys.getsizeof(self.start)
        for row in self.delta:
            total += sys.getsizeof(row)
            for k, v in row.items():
                total += sys.getsizeof(k) + sys.getsizeof(v)
        for f in self.finals:
            total += sys.getsizeof(f)
        return total


def signature(node: Node):
    return (node.final, tuple(sorted((c, id(n)) for c, n in node.next.items())))


def trie_to_dfa(trie: Trie) -> DFA:
    """Minimize a trie into a minimal DFA by merging equivalent right-languages."""
    register: Dict[tuple, Node] = {}

    def merge(node: Node) -> Node:
        for ch, child in list(node.next.items()):
            node.next[ch] = merge(child)
        return register.setdefault(signature(node), node)

    return DFA(merge(trie.root))


def build_dfa(sorted_words: Iterable[str]) -> DFA:
    """Daciuk's incremental minimal DFA construction.

    `sorted_words` must be sorted lexicographically (duplicates are skipped).
    Complexity: O(sum of word lengths) expected time, independent of the
    full trie size, because minimization happens during insertion.
    """
    root = Node()
    register: Dict[tuple, Node] = {}
    path: List[Tuple[Node, str, Node]] = []
    previous = ""

    def merge_down_to(length: int) -> None:
        while len(path) > length:
            parent, ch, child = path.pop()
            parent.next[ch] = register.setdefault(signature(child), child)

    for word in sorted_words:
        if not word:
            continue
        if word < previous:
            raise ValueError(f"words must be sorted: {word!r} < {previous!r}")
        if word == previous:
            continue
        common = 0
        limit = min(len(word), len(previous))
        while common < limit and word[common] == previous[common]:
            common += 1

        merge_down_to(common)
        node = path[-1][2] if path else root
        for ch in word[common:]:
            child = Node()
            node.next[ch] = child
            path.append((node, ch, child))
            node = child
        node.final = True
        previous = word

    merge_down_to(0)
    return DFA(root)


def count_nodes_edges(root: Node) -> Tuple[int, int]:
    seen = {id(root)}
    stack = [root]
    edges = 0
    while stack:
        node = stack.pop()
        edges += len(node.next)
        for child in node.next.values():
            cid = id(child)
            if cid not in seen:
                seen.add(cid)
                stack.append(child)
    return len(seen), edges


def estimate_compact_dfa_bytes(state_count: int, edge_count: int) -> int:
    """Estimated size of a compact array-based automaton.

    A state stores an offset into an edge table (4 bytes) and final flag (1 byte);
    each transition stores char (2 bytes UTF-16 or 4 bytes codepoint) and
    target state id (4 bytes). Standard estimate used in dictionary-DFA papers.
    """
    return state_count * 5 + edge_count * 8
