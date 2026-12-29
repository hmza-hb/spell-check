def load_words(filename):
    with open(filename, encoding="utf-8") as f:
        return sorted({line.strip().lower() for line in f if line.strip()})


class Node:
    __slots__ = ("next", "final")

    def __init__(self):
        self.next = {}
        self.final = False


class Trie:
    def __init__(self, words=()):
        self.root = Node()
        for w in words:
            self.insert(w)

    def insert(self, word):
        node = self.root
        for ch in word:
            if ch not in node.next:
                node.next[ch] = Node()
            node = node.next[ch]
        node.final = True

    def search(self, word):
        node = self.root
        for ch in word:
            node = node.next.get(ch)
            if node is None:
                return False
        return node.final

    def size(self):
        return count(self.root)


class DFA:
    def __init__(self, root):
        self.delta = []
        self.finals = set()
        self.start = 0
        number = {id(root): 0}
        order = [root]
        for node in order:
            row = {}
            for ch, child in node.next.items():
                if id(child) not in number:
                    number[id(child)] = len(order)
                    order.append(child)
                row[ch] = number[id(child)]
            if node.final:
                self.finals.add(len(self.delta))
            self.delta.append(row)

    def step(self, state, ch):
        return self.delta[state].get(ch)

    def is_final(self, state):
        return state in self.finals

    def edges(self, state):
        return self.delta[state].items()

    def search(self, word):
        state = self.start
        for ch in word:
            state = self.step(state, ch)
            if state is None:
                return False
        return self.is_final(state)

    def alphabet(self):
        return sorted({ch for row in self.delta for ch in row})

    def size(self):
        return len(self.delta), sum(len(row) for row in self.delta)


def signature(node):
    return node.final, tuple(sorted((c, id(n)) for c, n in node.next.items()))


def trie_to_dfa(trie):
    register = {}

    def merge(node):
        for ch, child in node.next.items():
            node.next[ch] = merge(child)
        return register.setdefault(signature(node), node)

    return DFA(merge(trie.root))


def build_dfa(sorted_words):
    root = Node()
    register = {}
    path = []
    previous = ""

    def merge_down_to(length):
        while len(path) > length:
            parent, ch, child = path.pop()
            parent.next[ch] = register.setdefault(signature(child), child)

    for word in sorted_words:
        if word <= previous:
            raise ValueError("words must be sorted and have no duplicates")
        common = 0
        while (common < len(word) and common < len(previous)
               and word[common] == previous[common]):
            common += 1

        merge_down_to(common)
        node = path[-1][2] if path else root
        for ch in word[common:]:
            child = Node()
            node.next[ch] = child
            path.append((node, ch, child))
            node = child
        node.final = True
        previous = word

    merge_down_to(0)
    return DFA(root)


def count(root):
    seen, stack, edges = {id(root)}, [root], 0
    while stack:
        node = stack.pop()
        edges += len(node.next)
        for child in node.next.values():
            if id(child) not in seen:
                seen.add(id(child))
                stack.append(child)
    return len(seen), edges
