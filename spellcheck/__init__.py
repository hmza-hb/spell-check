"""Spell Checker and Autocomplete with Levenshtein Automata.

A complete, pure-Python (standard library only) implementation featuring:
  - Minimal acyclic dictionary DFA via Daciuk's algorithm (100k+ words)
  - Explicit Levenshtein NFA for k=1, 2, subset-construction determinization,
    and DFA intersection
  - Fast row-based Levenshtein and Damerau-Levenshtein automata
  - Universal Levenshtein automaton built once per k and reused for all words
  - Frequency, QWERTY keyboard-distance, and bigram context-aware ranking
  - Error-tolerant autocomplete (English, Roman-Urdu, Urdu)
"""

__version__ = "1.0.0"

from .dictionary import DFA, Trie, build_dfa, load_words, trie_to_dfa
from .levenshtein import (
    LevenshteinAutomaton,
    LevenshteinNFA,
    damerau_levenshtein_distance,
    determinize,
    edit_steps,
    intersect_dfas,
    levenshtein_distance,
)
from .search import Suggester, Suggestion
from .universal import UniversalLevenshteinAutomaton

__all__ = [
    "DFA",
    "Trie",
    "build_dfa",
    "trie_to_dfa",
    "load_words",
    "LevenshteinNFA",
    "LevenshteinAutomaton",
    "determinize",
    "intersect_dfas",
    "levenshtein_distance",
    "damerau_levenshtein_distance",
    "edit_steps",
    "UniversalLevenshteinAutomaton",
    "Suggester",
    "Suggestion",
]
