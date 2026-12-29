from wordfreq import top_n_list

LIMIT = 100_000

with open("words_alpha.txt", encoding="utf-8") as f:
    valid = set(f.read().split())

words = []
for w in top_n_list("en", 400_000):
    if len(w) == 1 and w not in ("a", "i"):
        continue
    if w in valid:
        words.append(w)
    if len(words) == LIMIT:
        break

words.sort()
with open("words.txt", "w", encoding="utf-8") as f:
    f.write("\n".join(words))
print("Saved", len(words), "words to words.txt")
