import itertools
import random
import unittest

from tests.helpers import ROOT  # noqa: F401
from spellcheck.levenshtein import levenshtein_distance
from spellcheck.universal import UniversalLevenshteinAutomaton


class TestUniversalLevenshteinAutomaton(unittest.TestCase):
    def test_num_configs_formula(self):
        # Count of pairs (o, e) with -k <= o <= k and |o| <= e <= k.
        for k, expected in ((0, 1), (1, 4), (2, 9), (3, 16)):
            ula = UniversalLevenshteinAutomaton(k=k, alphabet="ab")
            self.assertEqual(ula.num_configs, expected)

    def test_compiled_query_matches_dp_exhaustively(self):
        alpha = ["a", "b"]
        candidates = [""]
        for n in range(1, 7):
            candidates.extend("".join(t) for t in itertools.product("ab", repeat=n))

        for k in (1, 2):
            # Build ONCE, reuse for many different queries.
            ula = UniversalLevenshteinAutomaton(k=k, alphabet=alpha)
            for query in ["", "a", "ab", "bab", "aabb"]:
                compiled = ula.compile(query)
                for cand in candidates:
                    expected = levenshtein_distance(query, cand) <= k
                    self.assertEqual(
                        compiled.accepts_word(cand),
                        expected,
                        f"k={k} query={query!r} cand={cand!r}",
                    )

    def test_ula_matches_dp_on_english_sized_strings(self):
        rng = random.Random(123)
        alpha = list("abcdefghij")
        ula = UniversalLevenshteinAutomaton(k=2, alphabet=alpha)
        for _ in range(20):
            q = "".join(rng.choice(alpha) for _ in range(rng.randint(3, 8)))
            comp = ula.compile(q)
            for _ in range(60):
                c = "".join(rng.choice(alpha) for _ in range(rng.randint(2, 9)))
                self.assertEqual(comp.accepts_word(c), levenshtein_distance(q, c) <= 2)


if __name__ == "__main__":
    unittest.main()
