import random
import unittest

from tests.helpers import cleanup_dir, make_isolated_data_dir, shared_manager

from spellcheck.dictionary import build_dfa
from spellcheck.language import LanguageManager
from spellcheck.levenshtein import damerau_levenshtein_distance, levenshtein_distance
from spellcheck.search import Intersector, substitution_cost, typing_cost


class TestIntersectorExactness(unittest.TestCase):
    def test_lockstep_candidates_equal_bruteforce_dp(self):
        lm = shared_manager().get("en")
        rng = random.Random(42)
        subset = sorted(set(rng.sample(lm.words, 3000)) | {"the", "cat", "cats", "bat", "tea", "eat"})
        dfa = build_dfa(subset)
        inter = Intersector(dfa)

        queries = ["the", "teh", "cat", "cta", "bat", "recieve", "abcdef"]
        queries += rng.sample(subset[:400], 8)
        for q in queries:
            for k in (1, 2):
                bf_lev = {w for w in subset if levenshtein_distance(q, w) <= k}
                got_lev = set(inter.lev_words(q, k))
                self.assertEqual(got_lev, bf_lev, f"Levenshtein mismatch q={q} k={k}: extra={got_lev - bf_lev}, missing={bf_lev - got_lev}")

                bf_dam = {w for w in subset if damerau_levenshtein_distance(q, w) <= k}
                got_dam = set(inter.search(q, k, damerau=True))
                self.assertEqual(got_dam, bf_dam, f"Damerau mismatch q={q} k={k}: extra={got_dam - bf_dam}, missing={bf_dam - got_dam}")


class TestSuggesterRankingAndAutocomplete(unittest.TestCase):
    def setUp(self):
        self.lm = shared_manager().get("en")
        self.sug = self.lm.suggester

    def test_typical_corrections_top1(self):
        for typo, expected in [("recieve", "receive"), ("teh", "the"), ("adress", "address")]:
            res = self.sug.suggest(typo, k=2, limit=5, damerau=True)
            words = [s.word for s in res]
            self.assertIn(expected, words)
            self.assertEqual(words[0], expected, f"{typo}: got {words}")

    def test_correct_word_returns_no_suggestions_by_default(self):
        self.assertEqual(self.sug.suggest("computer", k=2, limit=5), [])
        self.assertTrue(self.lm.is_correct("computer"))
        self.assertFalse(self.lm.is_correct("compuer"))
        # Opt-in neighbour ranking for in-dictionary words via include_correct.
        self.assertEqual(self.lm.suggest("computer", k=1, limit=5), [])
        inc = [s.word for s in self.lm.suggest("computer", k=1, limit=5, include_correct=True)]
        self.assertIn("computer", inc)

    def test_damerau_transposition_vs_pure_levenshtein(self):
        # 'teh' -> 'the' is 1 transposition; pure Levenshtein needs 2 edits.
        dam = dict(self.sug.candidates("teh", k=1, damerau=True))
        pure = dict(self.sug.candidates("teh", k=1, damerau=False))
        self.assertIn("the", dam)
        self.assertEqual(dam["the"], 1)
        self.assertNotIn("the", pure)

    def test_keyboard_distance_costs(self):
        # Adjacent keys on QWERTY cheaper to confuse than distant keys.
        self.assertLess(substitution_cost("a", "s"), substitution_cost("a", "p"))
        # Adjacent transposition cheaper than two substitutions.
        self.assertLess(typing_cost("teh", "the"), typing_cost("teh", "tac"))
        # Dropping a doubled letter cheaper than random substitution.
        self.assertLess(typing_cost("helloo", "hello"), typing_cost("hxllo", "hello"))

    def test_universal_automaton_candidates_match_standard(self):
        for q in ["recieve", "compuer", "kowledge", "teh"]:
            for k in (1, 2):
                std = set(self.sug.candidates(q, k=k, damerau=False, use_universal=False))
                uni = set(self.sug.candidates(q, k=k, damerau=False, use_universal=True))
                self.assertEqual(std, uni, f"ULA vs standard mismatch for {q} k={k}")

    def test_bigram_context_changes_top1(self):
        base_arge = [s.word for s in self.sug.suggest("arge", k=2, damerau=True, limit=3, use_bigrams=False)]
        ctx_arge = [s.word for s in self.sug.suggest("arge", k=2, damerau=True, limit=3, context_word="a", use_bigrams=True)]
        self.assertEqual(base_arge[0], "are")
        self.assertEqual(ctx_arge[0], "large")

        base_x = [s.word for s in self.sug.suggest("xample", k=2, damerau=True, limit=3, use_bigrams=False)]
        ctx_x = [s.word for s in self.sug.suggest("xample", k=2, damerau=True, limit=3, context_word="for", use_bigrams=True)]
        self.assertEqual(base_x[0], "sample")
        self.assertEqual(ctx_x[0], "example")

    def test_autocomplete_exact_and_tolerant(self):
        exact = self.sug.autocomplete("comp", limit=8)
        self.assertTrue(exact)
        self.assertTrue(all(w.startswith("comp") for w in exact))

        plain_on_typo = self.sug.autocomplete("compuer", limit=8)
        tol_on_typo = self.sug.autocomplete("compuer", limit=8, tolerant=True)
        self.assertNotIn("computer", plain_on_typo)
        self.assertIn("computer", tol_on_typo)


class TestSecondLanguagesAndCustomWords(unittest.TestCase):
    def test_roman_urdu_and_urdu_models(self):
        mgr = shared_manager()
        ru = mgr.get("roman_urdu")
        ur = mgr.get("urdu")

        self.assertTrue(ru.is_correct("kitab"))
        self.assertTrue(ru.is_correct("dost"))
        self.assertFalse(ru.is_correct("ktab"))
        self.assertEqual(ru.suggest("ktab", k=1, limit=3)[0].word, "kitab")

        self.assertTrue(ur.is_correct("کتاب"))
        self.assertTrue(ur.is_correct("دوست"))
        self.assertFalse(ur.is_correct("کتب"))
        self.assertEqual(ur.suggest("کتب", k=1, limit=3)[0].word, "کتاب")

    def test_custom_words_persist_to_disk_without_touching_real_data(self):
        tmp = make_isolated_data_dir()
        try:
            mgr1 = LanguageManager(tmp)
            self.assertFalse(mgr1.get("en").is_correct("hamzaword"))
            ok = mgr1.add_custom_word("en", "HamzaWord")
            self.assertTrue(ok)
            self.assertTrue(mgr1.get("en").is_correct("hamzaword"))
            self.assertTrue((tmp / "custom_words.json").exists())

            # A brand new manager instance must reload the custom word from disk.
            mgr2 = LanguageManager(tmp)
            self.assertTrue(mgr2.get("en").is_correct("hamzaword"))
            # Custom words also participate in autocomplete and suggestions
            self.assertIn("hamzaword", mgr2.get("en").autocomplete("hamzawo", limit=5))
        finally:
            cleanup_dir(tmp)


if __name__ == "__main__":
    unittest.main()
