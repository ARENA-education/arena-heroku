"""Comparing two versions of a master file line by line, quickly.

Used to match the lines of a preview's master file (the pull request merged into main) with the pull request's own
(review.py), and a checkout's file with the pull request's (audit.py). Both are long files that differ in a few places.
"""

import bisect
import difflib


def opcodes(old: list[str], new: list[str]) -> list[tuple[str, int, int, int, int]]:
    """How `old` becomes `new`, as difflib gives opcodes: runs of equal lines, with one change between each two.

    difflib alone takes a second over a long master file with a change near each end: it weighs every blank line
    against every other. So the two are first lined up where that is certain, and difflib only sees what is left:
    the lines they start and end with alike are paired off (in an audit that is nearly all of the file), then the
    lines found once in each, wherever those come in the same order in both (a "patience" diff)."""
    n, m = len(old), len(new)
    p = 0
    while p < n and p < m and old[p] == new[p]:
        p += 1
    s = 0
    while s < n - p and s < m - p and old[n - 1 - s] == new[m - 1 - s]:
        s += 1
    pairs = [(k, k) for k in range(p)]  # (line of old, the line of new it is), in order
    at_i, at_j = p, p
    for i, j in _anchors(old, new, p, n - s, p, m - s) + [(n - s, m - s)]:
        if old[at_i:i] == new[at_j:j]:
            pairs.extend((at_i + k, at_j + k) for k in range(i - at_i))
        elif i > at_i and j > at_j:
            between = difflib.SequenceMatcher(None, old[at_i:i], new[at_j:j], autojunk=False)
            for a, b, size in between.get_matching_blocks():
                pairs.extend((at_i + a + k, at_j + b + k) for k in range(size))
        if i < n - s:
            pairs.append((i, j))
        at_i, at_j = i + 1, j + 1
    pairs.extend((n - s + k, m - s + k) for k in range(s))
    ops, i, j, k = [], 0, 0, 0
    while k < len(pairs):
        a, b = pairs[k]
        if (a, b) != (i, j):
            ops.append(("replace" if a > i and b > j else "delete" if a > i else "insert", i, a, j, b))
        run = k
        while run + 1 < len(pairs) and pairs[run + 1] == (pairs[run][0] + 1, pairs[run][1] + 1):
            run += 1
        i, j = pairs[run][0] + 1, pairs[run][1] + 1
        ops.append(("equal", a, i, b, j))
        k = run + 1
    if (i, j) != (n, m):
        ops.append(("replace" if n > i and m > j else "delete" if n > i else "insert", i, n, j, m))
    return ops


def _anchors(old: list[str], new: list[str], i1: int, i2: int, j1: int, j2: int) -> list[tuple[int, int]]:
    """The lines found once in old[i1:i2] and once in new[j1:j2], as (line of old, line of new): the longest run of
    them that comes in the same order in both."""
    seen_old: dict[str, int] = {}
    for i in range(i1, i2):
        seen_old[old[i]] = -1 if old[i] in seen_old else i
    seen_new: dict[str, int] = {}
    for j in range(j1, j2):
        seen_new[new[j]] = -1 if new[j] in seen_new else j
    both = sorted((i, seen_new[line]) for line, i in seen_old.items() if i >= 0 and seen_new.get(line, -1) >= 0)
    # the longest increasing run of new's lines, by patience sorting: tails[k] ends the best run of length k + 1
    tails: list[int] = []
    tail_at: list[int] = []
    back = [-1] * len(both)
    for k, (_, j) in enumerate(both):
        pile = bisect.bisect_left(tails, j)
        if pile == len(tails):
            tails.append(j)
            tail_at.append(k)
        else:
            tails[pile] = j
            tail_at[pile] = k
        back[k] = tail_at[pile - 1] if pile else -1
    found = []
    k = tail_at[-1] if tail_at else -1
    while k >= 0:
        found.append(both[k])
        k = back[k]
    return found[::-1]
