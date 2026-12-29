import json
import threading
import unittest
import urllib.request
from pathlib import Path

from tests.helpers import cleanup_dir, make_isolated_data_dir

from app import create_server
from spellcheck.language import LanguageManager
from spellcheck.spellcheck import check_text, tokenize


class TestTokenizerAndTextChecking(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.mgr = LanguageManager(Path(__file__).resolve().parent.parent / "data")

    def test_tokenize_offsets_exact(self):
        text = "Hello, world! Don't 123 عدد کتاب."
        toks = tokenize(text)
        for t in toks:
            self.assertEqual(text[t["start"]:t["end"]], t["text"])
        kinds = {t["text"]: t["kind"] for t in toks}
        self.assertEqual(kinds["Hello"], "latin")
        self.assertEqual(kinds["Don't"], "latin")
        self.assertEqual(kinds["123"], "number")
        self.assertEqual(kinds["عدد"], "urdu")
        self.assertEqual(kinds["کتاب"], "urdu")

    def test_check_text_flags_misspellings_and_preserves_offsets(self):
        text = "I want to recieve teh letter. Numbers 42 and world's are fine."
        res = check_text(text, self.mgr, language="en", k=2, damerau=True)
        self.assertGreaterEqual(res["error_count"], 2)
        flagged = {t["text"]: t for t in res["tokens"] if not t["correct"]}
        self.assertIn("recieve", flagged)
        self.assertIn("teh", flagged)
        for t in res["tokens"]:
            self.assertEqual(text[t["start"]:t["end"]], t["text"])
        self.assertTrue(flagged["recieve"]["suggestions"])
        self.assertEqual(flagged["recieve"]["suggestions"][0]["word"], "receive")

    def test_check_text_urdu(self):
        text = "میں کتاب پڑھتا ہوں۔ کتب"
        res = check_text(text, self.mgr, language="urdu", k=1)
        self.assertEqual(res["direction"], "rtl")
        self.assertEqual(res["error_count"], 1)
        err = [t for t in res["tokens"] if not t["correct"]][0]
        self.assertEqual(err["text"], "کتب")
        self.assertEqual(err["suggestions"][0]["word"], "کتاب")

    def test_urdu_punctuation_not_absorbed_into_words(self):
        text = "کتاب، قلم۔"
        toks = tokenize(text)
        self.assertEqual([t["text"] for t in toks], ["کتاب", "،", "قلم", "۔"])
        self.assertEqual([t["kind"] for t in toks], ["urdu", "punct", "urdu", "punct"])
        res = check_text(text, self.mgr, language="urdu", k=1)
        self.assertEqual(res["error_count"], 0)


class TestHttpApi(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = make_isolated_data_dir()
        cls.httpd = create_server(host="127.0.0.1", port=0, data_dir=cls.tmp, preload=False)
        cls.port = cls.httpd.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.httpd.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()
        cls.thread.join(timeout=5)
        cleanup_dir(cls.tmp)

    def _get(self, path):
        with urllib.request.urlopen(self.base + path, timeout=20) as resp:
            return resp.status, resp.headers.get("Content-Type", ""), resp.read()

    def _post(self, path, body):
        req = urllib.request.Request(
            self.base + path,
            data=json.dumps(body).encode("utf-8"),
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_static_files_served(self):
        st, ct, body = self._get("/")
        self.assertEqual(st, 200)
        self.assertIn("text/html", ct)
        self.assertIn("Levenshtein", body.decode("utf-8"))
        st_css, _, _ = self._get("/style.css")
        self.assertEqual(st_css, 200)
        st_js, _, _ = self._get("/app.js")
        self.assertEqual(st_js, 200)

    def test_health_and_meta(self):
        st, data = self._get_json("/api/health")
        self.assertEqual(st, 200)
        self.assertEqual(data["status"], "ok")
        _, meta = self._get_json("/api/meta")
        codes = {l["code"] for l in meta["languages"]}
        self.assertEqual(codes, {"en", "roman_urdu", "urdu"})
        for l in meta["languages"]:
            self.assertGreater(l["stats"]["word_count"], 1000)

    def _get_json(self, path):
        st, _, body = self._get(path)
        return st, json.loads(body.decode("utf-8"))

    def test_check_suggest_autocomplete_endpoints(self):
        st, chk = self._post("/api/check", {"text": "I recieve teh email.", "language": "en", "k": 2})
        self.assertEqual(st, 200)
        self.assertEqual(chk["error_count"], 2)
        for tok in chk["tokens"]:
            self.assertEqual("I recieve teh email."[tok["start"]:tok["end"]], tok["text"])

        _, sug = self._post("/api/suggest", {"word": "recieve", "language": "en", "k": 2, "limit": 5})
        self.assertFalse(sug["is_correct"])
        self.assertEqual(sug["suggestions"][0]["word"], "receive")
        self.assertIn("engine", sug)

        _, ac = self._post("/api/autocomplete", {"prefix": "compuer", "language": "en", "limit": 8})
        self.assertIn("computer", ac["tolerant"])

    def test_nfa_and_trace_endpoints(self):
        _, nfa = self._get_json("/api/nfa?word=cat&k=1&text=cats")
        self.assertTrue(nfa["nfa_accepts_text"])
        self.assertTrue(nfa["determinized_dfa"]["accepts_text"])
        self.assertTrue(nfa["product_intersection"]["accepts_text"])
        self.assertEqual(nfa["dp"]["levenshtein_distance"], 1)
        self.assertGreater(nfa["nfa"]["state_count"], 0)
        self.assertEqual(len(nfa["simulation"]), len("cats") + 1)

        _, tr = self._get_json("/api/trace?word=recieve&k=2&damerau=1")
        self.assertGreater(tr["candidate_count"], 0)
        self.assertLess(tr["visited_dfa_states"], tr["dictionary_total_states"])
        self.assertEqual(tr["suggestions"][0]["word"], "receive")

    def test_add_word_persists_in_isolated_server_state(self):
        unique = "zxqwcustomtest"
        _, res = self._post("/api/add_word", {"word": unique, "language": "en"})
        self.assertTrue(res["ok"])
        self.assertTrue(res["is_correct"])
        _, chk = self._post("/api/check", {"text": f"this is {unique}", "language": "en", "k": 1})
        self.assertEqual(chk["error_count"], 0)


if __name__ == "__main__":
    unittest.main()
