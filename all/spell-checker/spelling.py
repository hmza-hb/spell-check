import re
import time

def build_table(typed, target):
    table = [[0] * (len(target) + 1) for row in range(len(typed) + 1)]
    for i in range(len(typed) + 1):
        table[i][0] = i
    for j in range(len(target) + 1):
        table[0][j] = j
    for i in range(1, len(typed) + 1):
        for j in range(1, len(target) + 1):
            cost = 0 if typed[i - 1] == target[j - 1] else 1
            table[i][j] = min(
                table[i - 1][j] + 1,
                table[i][j - 1] + 1,
                table[i - 1][j - 1] + cost,
            )
    return table

def levenshtein(typed, target):
    return build_table(typed, target)[len(typed)][len(target)]

def edit_steps(typed, target):
    table = build_table(typed, target)
    i = len(typed)
    j = len(target)
    steps = []
    while i > 0 or j > 0:
        same = i > 0 and j > 0 and typed[i - 1] == target[j - 1]
        if same and table[i][j] == table[i - 1][j - 1]:
            i -= 1
            j -= 1
        elif i > 0 and j > 0 and table[i][j] == table[i - 1][j - 1] + 1:
            steps.append(f"replace {typed[i - 1]} with {target[j - 1]}")
            i -= 1
            j -= 1
        elif i > 0 and table[i][j] == table[i - 1][j] + 1:
            steps.append(f"delete {typed[i - 1]}")
            i -= 1
        else:
            steps.append(f"insert {target[j - 1]}")
            j -= 1
    steps.reverse()
    return steps

def find_matches(dfa, word, k):
    if k not in (1, 2):
        raise ValueError("k must be 1 or 2")
    word = word.lower()
    matches = []

    def walk(state, prefix, previous):
        for letter, child in dfa.edges(state):
            current = [previous[0] + 1]
            for i in range(1, len(word) + 1):
                cost = 0 if word[i - 1] == letter else 1
                current.append(min(
                    current[i - 1] + 1,
                    previous[i] + 1,
                    previous[i - 1] + cost,
                ))
            candidate = prefix + letter
            if dfa.is_final(child) and current[-1] <= k:
                matches.append({"word": candidate, "distance": current[-1]})
            if min(current) <= k:
                walk(child, candidate, current)

    walk(dfa.start, "", list(range(len(word) + 1)))
    matches.sort(key=lambda item: (item["distance"], item["word"]))
    return matches

def check_sentence(dfa, sentence, k=2):
    mistakes = []
    for found in re.finditer(r"[A-Za-z]+(?:'[A-Za-z]+)?", sentence):
        word = found.group()
        if "'" not in word and not dfa.search(word.lower()):
            mistakes.append({
                "word": word,
                "start": found.start(),
                "end": found.end(),
                "matches": find_matches(dfa, word, k),
            })
    return mistakes

class TestDictionary:
    """Small word list so this file can run on its own."""

    def __init__(self, words):
        self.words = set(words)
        self.start = ""

    def edges(self, prefix):
        letters = {w[len(prefix)] for w in self.words
                   if len(w) > len(prefix) and w.startswith(prefix)}
        return [(ch, prefix + ch) for ch in sorted(letters)]

    def is_final(self, prefix):
        return prefix in self.words

    def search(self, word):
        return word in self.words

if __name__ == "__main__":
    assert levenshtein("kitten", "sitting") == 3
    assert edit_steps("helo", "hello") == ["insert l"]
    assert edit_steps("helllo", "hello") == ["delete l"]
    assert edit_steps("hallo", "hello") == ["replace a with e"]

    test = TestDictionary(["hello", "help", "world", "receive", "relieve"])
    assert [m["word"] for m in find_matches(test, "helo", 1)] == ["hello", "help"]
    assert [m["word"] for m in find_matches(test, "recieve", 1)] == ["relieve"]
    assert [m["word"] for m in find_matches(test, "recieve", 2)] == ["relieve", "receive"]
    assert check_sentence(test, "Hello wrold", 2)[0]["word"] == "wrold"
    print("All tests passed")

    while True:
        word = input("\nType a word (or press Enter to quit): ").strip().lower()
        if not word:
            break
        if test.search(word):
            print("Correct spelling")
            continue
        for k in (1, 2):
            print(f"K={k}")
            for match in find_matches(test, word, k):
                steps = ", ".join(edit_steps(word, match["word"]))
                print(f"  {match['word']} ({steps})")