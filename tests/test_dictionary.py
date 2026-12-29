import unittest

from tests.helpers import ROOT, shared_manager  # noqa: F401
from spellcheck.dictionary import (
    DFA,
    Trie,
    build_dfa,
    estimate_compact_dfa_bytes,
    trie_to_dfa,
)


def enumerate_words(dfa: DFA, max_len: int = 8):
    out = set()
    stack = [(dfa.start, "")]
    while stack:
        st, w = stack.pop()
        if dfa.is_final(st):
            out.add(w)
        if len(w) < max_len:
            for ch, nxt in dfa.edges(st):
                stack.append((nxt, w + ch))
    return out


class TestDictionaryAutomata(unittest.TestCase):
    def test_trie_and_dfa_recognize_same_language(self):
        words = ["a", "ab", "abc", "abd", "b", "ba", "bat", "cat", "do", "dog", "does"]
        trie = Trie(words)
        dfa_daciuk = build_dfa(sorted(words))
        dfa_merged = trie_to_dfa(trie)

        for w in words + ["", "c", "ac", "abcd", "dogg", "z"]:
            self.assertEqual(trie.search(w), dfa_daciuk.search(w), w)
            self.assertEqual(trie.search(w), dfa_merged.search(w), w)

        expected = {w for w in words if len(w) <= 6}
        self.assertEqual(enumerate_words(dfa_daciuk, max_len=6), expected)
        self.assertEqual(dfa_daciuk.size(), dfa_merged.size())

    def test_minimal_dfa_state_counts_known_cases(self):
        # {"a", "b"} -> start + single shared final state = 2 states
        d1 = build_dfa(["a", "b"])
        self.assertEqual(d1.size()[0], 2)

        # {"ab", "ac"} -> start -(a)-> s1 -(b or c)-> final = 3 states
        d2 = build_dfa(["ab", "ac"])
        self.assertEqual(d2.size()[0], 3)
        self.assertTrue(d2.search("ab") and d2.search("ac") and not d2.search("ad"))

        # {"a", "ab", "abc"} -> chain of 4 states (prefix words have different right languages)
        d3 = build_dfa(["a", "ab", "abc"])
        self.assertEqual(d3.size()[0], 4)

    def test_daciuk_matches_bottom_up_minimization_random_sets(self):
        import random

        rng = random.Random(7)
        for trial in range(10):
            vocab = {"".join(rng.choice("abcd") for _ in range(rng.randint(1, 7))) for _ in range(300)}
            words = sorted(vocab)
            trie = Trie(words)
            d_trie = trie_to_dfa(trie)
            d_dac = build_dfa(words)
            self.assertEqual(d_trie.size(), d_dac.size(), f"trial {trial}")

    def test_unsorted_input_rejected_and_duplicates_ignored(self):
        with self.assertRaises(ValueError):
            build_dfa(["banana", "apple"])
        d = build_dfa(["cat", "cat", "dog", "dog"])
        self.assertTrue(d.search("cat") and d.search("dog"))

    def test_prefix_navigation(self):
        d = build_dfa(["apple", "apply", "banana"])
        st = d.contains_prefix("app")
        self.assertIsNotNone(st)
        self.assertIsNone(d.contains_prefix("appz"))
        self.assertIsNone(d.contains_prefix("bananaz"))
        self.assertEqual(d.contains_prefix(""), d.start)

    def test_compact_memory_estimate_formula(self):
        # states * 5 + edges * 8
        self.assertEqual(estimate_compact_dfa_bytes(100, 200), 100 * 5 + 200 * 8)

    def test_real_dictionary_minimization_reduces_memory(self):
        lm = shared_manager().get("en")
        mem = lm.memory_comparison()
        self.assertGreaterEqual(mem["word_count"], 100_000, "Spec requires 100,000+ word dictionary")
        self.assertLess(mem["minimal_dfa"]["states"], mem["trie"]["states"])
        self.assertLess(mem["minimal_dfa"]["memory_bytes"], mem["trie"]["memory_bytes"])
        self.assertGreater(mem["state_reduction_pct"], 50.0)
        self.assertEqual(mem["trie_to_dfa_states"], mem["minimal_dfa"]["states"])


if __name__ == "__main__":
    unittest.main()
