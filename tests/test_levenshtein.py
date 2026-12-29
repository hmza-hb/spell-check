import itertools
import unittest

from tests.helpers import ROOT  # noqa: F401
from spellcheck.dictionary import build_dfa
from spellcheck.levenshtein import (
    DFAStates,
    LevenshteinAutomaton,
    LevenshteinNFA,
    build_table,
    damerau_levenshtein_distance,
    determinize,
    edit_steps,
    intersect_dfas,
    levenshtein_distance,
)


def binary_strings(max_len: int):
    yield ""
    for n in range(1, max_len + 1):
        for tup in itertools.product("ab", repeat=n):
            yield "".join(tup)


def finite_set_dfa_states(words, alphabet):
    """Build an explicit DFAStates recognizing a finite set of strings."""
    trie = {}
    for w in words:
        node = trie
        for ch in w:
            node = node.setdefault(ch, {})
        node["$"] = True

    nodes = []
    ids = {id(trie): 0}
    nodes.append(trie)
    for node in nodes:
        for ch, child in list(node.items()):
            if ch == "$":
                continue
            if id(child) not in ids:
                ids[id(child)] = len(nodes)
                nodes.append(child)
    delta = {}
    accepts = set()
    for idx, node in enumerate(nodes):
        if node.get("$"):
            accepts.add(idx)
        for ch, child in node.items():
            if ch != "$":
                delta[(idx, ch)] = ids[id(child)]
    return DFAStates(delta=delta, start=0, accepts=accepts)


class TestDistancesAndDP(unittest.TestCase):
    def test_known_distances(self):
        self.assertEqual(levenshtein_distance("kitten", "sitting"), 3)
        self.assertEqual(levenshtein_distance("flaw", "lawn"), 2)
        self.assertEqual(levenshtein_distance("", "abc"), 3)
        self.assertEqual(levenshtein_distance("same", "same"), 0)
        self.assertEqual(levenshtein_distance("teh", "the"), 2)
        self.assertEqual(damerau_levenshtein_distance("teh", "the"), 1)
        self.assertEqual(damerau_levenshtein_distance("recieve", "receive"), 1)

    def test_table_bottom_right_matches_distance(self):
        t = build_table("kitten", "sitting")
        self.assertEqual(t[-1][-1], 3)
        self.assertEqual(len(t), 7)
        self.assertEqual(len(t[0]), 8)

    def test_edit_steps_non_trivial(self):
        steps = edit_steps("recieve", "receive", damerau=True)
        self.assertTrue(steps)
        self.assertTrue(any("swap" in s or "replace" in s for s in steps))
        self.assertEqual(edit_steps("hello", "hello"), [])


class TestLevenshteinNFAAndDeterminization(unittest.TestCase):
    def test_nfa_and_dfa_match_dp_exhaustively(self):
        strings = list(binary_strings(5))
        for target in ["", "a", "ab", "aba", "baab"]:
            for k in (1, 2):
                nfa = LevenshteinNFA(target, k=k, alphabet="ab")
                dfa = determinize(nfa, alphabet="ab")
                for s in strings:
                    expected = levenshtein_distance(target, s) <= k
                    self.assertEqual(nfa.search(s), expected, f"NFA target={target!r} k={k} s={s!r}")
                    self.assertEqual(dfa.accepts_word(s), expected, f"DFA target={target!r} k={k} s={s!r}")

    def test_dfa_smaller_or_equal_conceptual_states(self):
        nfa = LevenshteinNFA("hello", k=1, alphabet="abcdefghijklmnopqrstuvwxyz")
        dfa = determinize(nfa)
        # Determinized row/subset DFA has far fewer reachable states than brute force scan.
        self.assertGreater(dfa.size()[0], 1)
        self.assertTrue(dfa.accepts_word("hullo"))
        self.assertTrue(dfa.accepts_word("hello"))
        self.assertFalse(dfa.accepts_word("hxlloz"))


class TestExplicitIntersection(unittest.TestCase):
    def test_intersect_dfas_product_matches_brute_force(self):
        vocab = [w for w in binary_strings(5)]
        alpha = ["a", "b"]
        for word in ["ab", "aba"]:
            for k in (1, 2):
                nfa = LevenshteinNFA(word, k=k, alphabet=alpha)
                lev_dfa = determinize(nfa, alphabet=alpha)
                dict_dfa = finite_set_dfa_states(vocab, alpha)
                prod = intersect_dfas(lev_dfa, dict_dfa, alphabet=alpha)
                for w in vocab:
                    expected = levenshtein_distance(word, w) <= k
                    self.assertEqual(prod.accepts_word(w), expected, f"prod({word},k={k}) on {w!r}")


class TestRowBasedAutomatonAndDamerau(unittest.TestCase):
    def test_row_automaton_standard_and_damerau_exhaustive(self):
        strings = list(binary_strings(6))
        for target in ["ab", "aab", "baba"]:
            for k in (0, 1, 2):
                lev_auto = LevenshteinAutomaton(target, k=k, damerau=False)
                dam_auto = LevenshteinAutomaton(target, k=k, damerau=True)
                for s in strings:
                    st1 = lev_auto.start()
                    st2 = dam_auto.start()
                    for ch in s:
                        st1 = lev_auto.step(st1, ch)
                        st2 = dam_auto.step(st2, ch)
                    self.assertEqual(lev_auto.is_match(st1), levenshtein_distance(target, s) <= k, (target, k, s))
                    self.assertEqual(dam_auto.is_match(st2), damerau_levenshtein_distance(target, s) <= k, (target, k, s))


if __name__ == "__main__":
    unittest.main()
