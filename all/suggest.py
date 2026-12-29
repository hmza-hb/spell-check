from wordfreq import zipf_frequency

from dictionary import build_dfa, load_words
from levenshtein import LevenshteinAutomaton

KEY_POS = {ch: (col + shift, r)
           for r, (keys, shift) in enumerate(
               [("qwertyuiop", 0), ("asdfghjkl", 0.25), ("zxcvbnm", 0.75)])
           for col, ch in enumerate(keys)}


def substitution_cost(a, b):
    if a == b:
        return 0.0
    if a in KEY_POS and b in KEY_POS:
        (x1, y1), (x2, y2) = KEY_POS[a], KEY_POS[b]
        if (x1 - x2) ** 2 + (y1 - y2) ** 2 <= 1.6:  # neighbouring keys
            return 0.6
    return 1.0


def typing_cost(typed, word):
    """Edit distance where likely typing mistakes are cheaper."""
    d = [[0.0] * (len(word) + 1) for _ in range(len(typed) + 1)]
    for i in range(len(typed) + 1):
        d[i][0] = i
    for j in range(len(word) + 1):
        d[0][j] = j
    for i in range(1, len(typed) + 1):
        for j in range(1, len(word) + 1):
            double_typed = i > 1 and typed[i - 1] == typed[i - 2]
            double_missed = j > 1 and word[j - 1] == word[j - 2]
            d[i][j] = min(
                d[i - 1][j] + (0.6 if double_typed else 1.0),
                d[i][j - 1] + (0.6 if double_missed else 1.0),
                d[i - 1][j - 1] + substitution_cost(typed[i - 1], word[j - 1]),
            )
            if (i > 1 and j > 1 and typed[i - 1] == word[j - 2]
                    and typed[i - 2] == word[j - 1]):  # swapped letters
                d[i][j] = min(d[i][j], d[i - 2][j - 2] + 0.6)
    return d[-1][-1]


class Suggester:
    def __init__(self, words_file="words.txt"):
        self.dfa = build_dfa(load_words(words_file))

    def is_correct(self, word):
        return self.dfa.search(word.lower())

    def candidates(self, word, k):
        """Walk the DFA and the Levenshtein automaton together."""
        automaton = LevenshteinAutomaton(word, k)
        stack = [(self.dfa.start, automaton.start(), "")]
        while stack:
            state, row, prefix = stack.pop()
            if self.dfa.is_final(state) and automaton.distance(row) <= k:
                yield prefix, automaton.distance(row)
            for ch, nxt in self.dfa.edges(state):
                new_row = automaton.step(row, ch)
                if automaton.can_match(new_row):
                    stack.append((nxt, new_row, prefix + ch))

    def suggest(self, word, k=2, limit=5):
        word = word.lower()
        if not word or self.is_correct(word):
            return []

        def score(candidate):
            return (zipf_frequency(candidate, "en")
                    - 2.5 * typing_cost(word, candidate))

        found = [w for w, _ in self.candidates(word, k)]
        return sorted(found, key=lambda w: (-score(w), w))[:limit]


if __name__ == "__main__":
    s = Suggester()
    while True:
        w = input("\nType a word (Enter to quit): ").strip()
        if not w:
            break
        print("Correct" if s.is_correct(w) else s.suggest(w) or "No suggestions")
