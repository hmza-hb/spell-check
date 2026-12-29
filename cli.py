#!/usr/bin/env python3
"""Command-line interface for the Levenshtein Automata spell checker.

Examples
--------
python3 cli.py check "Ths is a smple sentnce with mistaks"
python3 cli.py check --file essay.txt --language en --k 2
python3 cli.py suggest recieve --k 2
python3 cli.py complete compuer --limit 8
python3 cli.py add hamza --language en
python3 cli.py stats --memory
python3 cli.py nfa cat --k 1 --text cats
python3 cli.py benchmark --processes 7
python3 cli.py test
python3 cli.py serve --port 8000
"""

from __future__ import annotations

import argparse
import json
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from spellcheck.language import LANGUAGES, LanguageManager  # noqa: E402
from spellcheck.levenshtein import (  # noqa: E402
    LevenshteinNFA,
    determinize,
    levenshtein_distance,
    damerau_levenshtein_distance,
)
from spellcheck.spellcheck import check_text  # noqa: E402

DATA_DIR = ROOT / "data"


def _manager() -> LanguageManager:
    return LanguageManager(DATA_DIR)


def _lm_for(args, mgr: LanguageManager):
    code = getattr(args, "language", "en") or "en"
    if code not in LANGUAGES:
        print(f"Unknown language {code!r}; choose from {', '.join(LANGUAGES)}", file=sys.stderr)
        sys.exit(2)
    return mgr.get(code)


def cmd_serve(args) -> int:
    from app import create_server

    httpd = create_server(args.host, args.port, preload=not args.no_preload)
    print(f"Web UI running at http://localhost:{args.port}/ (press Ctrl+C to stop)", flush=True)
    try:
        httpd.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down.")
    finally:
        httpd.server_close()
    return 0


def cmd_check(args) -> int:
    if args.file:
        text = Path(args.file).read_text(encoding="utf-8")
    elif args.text:
        text = " ".join(args.text)
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        print("Provide TEXT arguments, --file PATH, or pipe text on stdin.", file=sys.stderr)
        return 2

    mgr = _manager()
    res = check_text(
        text,
        mgr,
        language=args.language,
        k=args.k,
        damerau=not args.no_damerau,
        use_bigrams=args.bigrams,
        limit=args.limit,
    )
    if args.json:
        print(json.dumps(res, ensure_ascii=False, indent=2))
        return 0

    print(f"Language: {res['language']} | k={res['k']} | Damerau={res['damerau']} | bigrams={res['use_bigrams']}")
    print(f"Words: {res['word_count']} | Errors: {res['error_count']} | Lookup time: {res['check_time_ms']} ms")
    print("-" * 72)
    for tok in res["tokens"]:
        if tok["kind"] not in ("latin", "urdu"):
            continue
        if tok["correct"]:
            print(f"  OK   {tok['text']}")
        else:
            sugs = tok["suggestions"]
            print(f"  ERR  {tok['text']}  (chars {tok['start']}..{tok['end']}, {tok['time_ms']} ms)")
            for i, s in enumerate(sugs, 1):
                steps = "; ".join(s["steps"]) if s["steps"] else "—"
                print(
                    f"         {i}. {s['word']:<22} d={s['distance']}  score={s['score']:<8.2f} "
                    f"freq={int(s['frequency'])}  [{steps}]"
                )
            if not sugs:
                print("         (no candidates within edit distance limit)")
    return 1 if res["error_count"] and args.strict else 0


def cmd_suggest(args) -> int:
    mgr = _manager()
    lm = _lm_for(args, mgr)
    res = lm.suggest(
        args.word,
        k=args.k,
        limit=args.limit,
        damerau=not args.no_damerau,
        context_word=args.context,
        use_bigrams=args.bigrams,
        use_universal=args.universal,
        explain=True,
        include_correct=args.include_correct,
    )
    if args.json:
        print(json.dumps([s.__dict__ for s in res], ensure_ascii=False, indent=2))
        return 0
    correct = lm.is_correct(args.word)
    print(f"Word: {args.word!r} | language={lm.code} | is_correct={correct} | k={args.k} | Damerau={not args.no_damerau}")
    if correct and not res:
        print("Word is correctly spelled (already in dictionary).")
    if not res:
        print("No suggestions found.")
        return 0
    for i, s in enumerate(res, 1):
        steps = " -> ".join(s.steps) if s.steps else ""
        print(
            f"{i:>2}. {s.word:<24} distance={s.distance}  score={s.score:<8.3f} "
            f"freq={int(s.frequency):<10} typing_cost={s.typing_cost}"
        )
        if steps:
            print(f"      edits: {steps}")
    return 0


def cmd_complete(args) -> int:
    mgr = _manager()
    lm = _lm_for(args, mgr)
    exact = lm.autocomplete(args.prefix, limit=args.limit, tolerant=False, damerau=not args.no_damerau)
    tol = lm.autocomplete(args.prefix, limit=args.limit, tolerant=True, damerau=not args.no_damerau)
    if args.json:
        print(json.dumps({"exact": exact, "tolerant": tol}, ensure_ascii=False, indent=2))
        return 0
    print(f"Prefix: {args.prefix!r} (language={lm.code})")
    print(f"  Exact completions      ({len(exact)}): {', '.join(exact) or '—'}")
    print(f"  Typo-tolerant (k tol.) ({len(tol)}): {', '.join(tol) or '—'}")
    return 0


def cmd_add(args) -> int:
    mgr = _manager()
    ok = mgr.add_custom_word(args.language, args.word)
    if not ok:
        print("Failed to add word (empty or contains whitespace).", file=sys.stderr)
        return 1
    print(f"Added {args.word!r} to {args.language} custom dictionary and persisted to data/custom_words.json.")
    return 0


def cmd_stats(args) -> int:
    mgr = _manager()
    codes = [args.language] if args.language else list(LANGUAGES.keys())
    for code in codes:
        lm = mgr.get(code)
        st = lm.stats()
        print(f"[{code}] {lm.info['name']} ({lm.info['native_name']})")
        for k, v in st.items():
            print(f"  {k:<20}: {v:,}")
        print(f"  {'build_seconds':<20}: {lm.build_seconds:.3f}")
        if args.memory:
            mem = lm.memory_comparison()
            print(f"  Trie states/edges   : {mem['trie']['states']:,} / {mem['trie']['edges']:,} "
                  f"({mem['trie']['memory_bytes'] / (1024*1024):.2f} MB)")
            print(f"  DFA states/edges    : {mem['minimal_dfa']['states']:,} / {mem['minimal_dfa']['edges']:,} "
                  f"({mem['minimal_dfa']['memory_bytes'] / (1024*1024):.2f} MB)")
            print(f"  Reduction           : {mem['state_reduction_pct']}% states, {mem['memory_reduction_pct']}% RAM")
        print()
    return 0


def cmd_nfa(args) -> int:
    lm = _lm_for(args, _manager())
    alpha = sorted(set(lm.info["default_alphabet"]) | set(args.word))
    nfa = LevenshteinNFA(args.word, k=args.k, alphabet=alpha)
    dfa = determinize(nfa, alphabet=alpha)
    info = {
        "word": args.word,
        "k": args.k,
        "nfa_states": len(nfa.states),
        "nfa_char_transitions": sum(len(v) for v in nfa.trans.values()),
        "nfa_epsilon_transitions": sum(len(v) for v in nfa.eps.values()),
        "determinized_dfa_states": dfa.size()[0],
        "determinized_dfa_transitions": dfa.size()[1],
        "nfa_accepts_test": nfa.search(args.text) if args.text is not None else None,
        "dfa_accepts_test": dfa.accepts_word(args.text) if args.text is not None else None,
        "levenshtein_distance": levenshtein_distance(args.word, args.text) if args.text is not None else None,
        "damerau_distance": damerau_levenshtein_distance(args.word, args.text) if args.text is not None else None,
    }
    print(json.dumps(info, ensure_ascii=False, indent=2))
    return 0


def cmd_benchmark(args) -> int:
    from spellcheck.benchmark import run_benchmarks

    run_benchmarks(
        skip_bruteforce=args.skip_bruteforce,
        brute_limit=args.brute_limit,
        processes=args.processes,
    )
    return 0


def cmd_test(args) -> int:
    suite = unittest.defaultTestLoader.discover(str(ROOT / "tests"), pattern="test*.py")
    runner = unittest.TextTestRunner(verbosity=2 if args.verbose else 1)
    result = runner.run(suite)
    return 0 if result.wasSuccessful() else 1


def build_parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(
        prog="cli.py",
        description="Levenshtein Automata spell checker, autocomplete and benchmarks",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog=__doc__,
    )
    sub = p.add_subparsers(dest="cmd", required=True)

    sp = sub.add_parser("serve", help="Start the web application server")
    sp.add_argument("--host", default="0.0.0.0")
    sp.add_argument("--port", type=int, default=8000)
    sp.add_argument("--no-preload", action="store_true")
    sp.set_defaults(func=cmd_serve)

    sp = sub.add_parser("check", help="Spell-check a sentence or file")
    sp.add_argument("text", nargs="*", help="Text to check (or omit and pipe via stdin)")
    sp.add_argument("--file", "-f", help="Path to a UTF-8 text file to check")
    sp.add_argument("--language", "-l", default="en", choices=list(LANGUAGES))
    sp.add_argument("--k", type=int, default=2, choices=[1, 2])
    sp.add_argument("--no-damerau", action="store_true")
    sp.add_argument("--bigrams", action="store_true", help="Enable bigram context-aware ranking")
    sp.add_argument("--limit", type=int, default=5)
    sp.add_argument("--json", action="store_true")
    sp.add_argument("--strict", action="store_true", help="Exit code 1 if spelling errors are found")
    sp.set_defaults(func=cmd_check)

    sp = sub.add_parser("suggest", help="Rank spelling corrections for one word")
    sp.add_argument("word")
    sp.add_argument("--language", "-l", default="en", choices=list(LANGUAGES))
    sp.add_argument("--k", type=int, default=2, choices=[1, 2])
    sp.add_argument("--limit", type=int, default=5)
    sp.add_argument("--no-damerau", action="store_true")
    sp.add_argument("--context", default=None, help="Preceding word for context ranking")
    sp.add_argument("--bigrams", action="store_true")
    sp.add_argument("--universal", action="store_true", help="Use universal Levenshtein automaton (requires non-Damerau)")
    sp.add_argument("--include-correct", action="store_true", help="Rank neighbours even if word is already in the dictionary")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_suggest)

    sp = sub.add_parser("complete", help="Exact and typo-tolerant autocomplete for a prefix")
    sp.add_argument("prefix")
    sp.add_argument("--language", "-l", default="en", choices=list(LANGUAGES))
    sp.add_argument("--limit", type=int, default=8)
    sp.add_argument("--no-damerau", action="store_true")
    sp.add_argument("--json", action="store_true")
    sp.set_defaults(func=cmd_complete)

    sp = sub.add_parser("add", help="Add a word to the persistent custom dictionary")
    sp.add_argument("word")
    sp.add_argument("--language", "-l", default="en", choices=list(LANGUAGES))
    sp.set_defaults(func=cmd_add)

    sp = sub.add_parser("stats", help="Show dictionary and minimal DFA statistics")
    sp.add_argument("--language", "-l", default=None, choices=list(LANGUAGES))
    sp.add_argument("--memory", action="store_true", help="Build plain trie and compare memory with DFA")
    sp.set_defaults(func=cmd_stats)

    sp = sub.add_parser("nfa", help="Build Levenshtein NFA and determinize to DFA")
    sp.add_argument("word")
    sp.add_argument("--k", type=int, default=1)
    sp.add_argument("--text", default=None, help="Test string to simulate through NFA and DFA")
    sp.add_argument("--language", "-l", default="en", choices=list(LANGUAGES))
    sp.set_defaults(func=cmd_nfa)

    sp = sub.add_parser("benchmark", help="Run full evaluation suite")
    sp.add_argument("--skip-bruteforce", action="store_true")
    sp.add_argument("--brute-limit", type=int, default=1000)
    sp.add_argument("--processes", type=int, default=7)
    sp.set_defaults(func=cmd_benchmark)

    sp = sub.add_parser("test", help="Run unit and integration test suite")
    sp.add_argument("-v", "--verbose", action="store_true")
    sp.set_defaults(func=cmd_test)

    return p


def main(argv=None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    sys.exit(main())
