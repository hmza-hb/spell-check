import time
from dictionary import Trie, build_dfa, load_words, trie_to_dfa

words = load_words("words.txt")
print("Words loaded:", len(words))

t = time.perf_counter()
trie = Trie(words)
trie_time = time.perf_counter() - t
trie_states, trie_edges = trie.size()

t = time.perf_counter()
dfa = build_dfa(words)
dfa_time = time.perf_counter() - t
dfa_states, dfa_edges = dfa.size()

print(f"\n{'':14}{'States':>10}{'Transitions':>14}{'Build time':>12}")
print(f"{'Trie':14}{trie_states:>10}{trie_edges:>14}{trie_time:>11.2f}s")
print(f"{'Minimal DFA':14}{dfa_states:>10}{dfa_edges:>14}{dfa_time:>11.2f}s")
print(f"The DFA has {100 * (1 - dfa_states / trie_states):.1f}% fewer states")

assert all(trie.search(w) and dfa.search(w) for w in words)
word_set = set(words)
wrong = [x for w in words for x in (w + "q", w[:-1], w[::-1]) if x not in word_set]
assert not any(trie.search(x) or dfa.search(x) for x in wrong)
assert trie_to_dfa(trie).size() == dfa.size()
print(f"All tests passed ({len(words)} real words, {len(wrong)} wrong words)")

while True:
    word = input("\nType a word (or just press Enter to quit): ").strip().lower()
    if not word:
        break
    print("FOUND" if dfa.search(word) else "NOT FOUND")
