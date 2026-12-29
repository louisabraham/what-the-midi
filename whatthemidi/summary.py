"""What a search needs beyond the suffix array, the same for every backend:
the number of files that contain a pattern, and the first files that
contain it. File ids are in rank order (collect/build.py: copies desc,
then versions desc, then name), so the first files are the results.

For one suffix array (one mode of one index part, or the text of a static
index):

    dup[r]    min(CAP, LCP of the suffix at rank r and of the next rank of a
              suffix of the same file), 0 if there is none. In the range
              [lo, hi) of the suffixes that start with m values,
              files = (hi - lo) - #{r in [lo, hi) : dup[r] >= m}

Summaries of blocks of BLOCK ranks (the leaves of the static index) and of
groups of FANOUT blocks (its internal nodes), so that a search reads
neither the whole range of a frequent pattern nor the file of each rank:

    first[b]  the K smallest distinct file ids of block b, ascending, -1 after the last
    hist[b]   hist[b, m - 1] = #{r in block b : dup[r] >= m}, for m = 1..CAP

The k <= K smallest ids of a range are the k smallest of the union of the
summaries of its full blocks and groups and of the ids of its partial
blocks. The server keeps these arrays next to each suffix array
(`what-the-midi summarize`); static.py writes them into the nodes.
"""

import json
import time
from pathlib import Path

import numpy as np
from pydivsufsort import sa_search

CAP = 64  # longest pattern, and largest dup value
BLOCK = 4096  # ranks per block: the leaf of the static index
FANOUT = 256  # blocks per group: the children of an internal node of the static index
K = 50  # smallest distinct file ids kept per block and per group
FILES_CAP = 10_000  # a search counts the files up to this number
CHUNK = 1 << 24  # ranks processed at a time
GROUP = 1 << 27  # notes of the files whose dup pairs are sorted at a time
NONE = -1


def padded_text(n: int) -> np.ndarray:
    """A buffer for a text of n values, with CAP + 8 zeros after it for words()."""
    return np.zeros(n + CAP + 8, dtype=np.uint8)


def words(buf: np.ndarray, n: int) -> np.ndarray:
    """W[p] = buf[p : p + 8] as a big-endian u64, for p < n + CAP, where buf
    comes from padded_text(n). An unaligned view of buf with no copy: an
    array would add 8 bytes per note, for gathers 3 times faster."""
    assert len(buf) >= n + CAP + 8 and not buf[n:].any()
    return np.ndarray((n + CAP,), dtype=">u8", buffer=buf, strides=(1,))


def capped_lcp(w: np.ndarray, n: int, a: np.ndarray, b: np.ndarray, cap: int = CAP) -> np.ndarray:
    """min(cap, LCP of the suffixes that start at a and b), element by element."""
    out = np.empty(len(a), dtype=np.uint8)
    for s in range(0, len(a), CHUNK):
        aa = np.asarray(a[s : s + CHUNK], dtype=np.int64)
        bb = np.asarray(b[s : s + CHUNK], dtype=np.int64)
        res = np.full(len(aa), cap, dtype=np.int64)
        idx = np.arange(len(aa))
        x_a, x_b = aa, bb
        for t in range(0, cap, 8):
            x = w[x_a + t] ^ w[x_b + t]
            hit = x != 0
            xh = x[hit]
            zero_bytes = np.zeros(len(xh), dtype=np.int64)  # leading zero bytes of xh
            for k in range(1, 8):
                zero_bytes += xh < np.uint64(1 << (8 * k))
            res[idx[hit]] = np.minimum(cap, t + zero_bytes)
            keep = ~hit
            idx, x_a, x_b = idx[keep], x_a[keep], x_b[keep]
            if not len(idx):
                break
        # the zeros after the end are not notes
        res = np.minimum(res, n - np.maximum(aa, bb))
        out[s : s + CHUNK] = res
    return out


def dup_array(w: np.ndarray, n: int, sa: np.ndarray, doc_starts: np.ndarray, plus: int = 0) -> np.ndarray:
    """dup[r] for each rank (see the module docstring). For the files of one
    group of about GROUP notes at a time: sort (file, rank) packed in one
    integer, 10 times faster than a stable argsort of the files.

    sa can be any array of positions in an order (len(sa) <= n). plus: added
    to the LCP of each pair (at most CAP), for an order whose first value is
    not in the text of w (static.octave_dup)."""
    dup = np.zeros(len(sa), dtype=np.uint8)
    if not len(sa):
        return dup
    cuts = np.unique(doc_starts[np.searchsorted(doc_starts, np.minimum(np.arange(0, n + GROUP, GROUP), n))])
    for p0, p1 in zip(cuts[:-1].tolist(), cuts[1:].tolist()):
        ranks = np.concatenate([
            s + np.flatnonzero((sa[s : s + CHUNK] >= p0) & (sa[s : s + CHUNK] < p1))
            for s in range(0, len(sa), CHUNK)
        ])
        key = np.searchsorted(doc_starts, sa[ranks], side="right")
        key -= 1
        key <<= 32
        key |= ranks
        del ranks
        key.sort()
        order = key & 0xFFFFFFFF
        key >>= 32
        same = key[1:] == key[:-1]
        del key
        first, after = order[:-1][same], order[1:][same]
        del order, same
        lcp = capped_lcp(w, n, sa[first], sa[after])
        if plus:
            lcp = np.minimum(CAP, lcp.astype(np.int64) + plus).astype(np.uint8)
        dup[first] = lcp
        del first, after, lcp
    return dup


def rank_ids(sa: np.ndarray, doc_starts: np.ndarray, id_offset: int = 0) -> np.ndarray:
    """The file id of each rank (int32)."""
    out = np.empty(len(sa), dtype=np.int32)
    for s in range(0, len(sa), CHUNK):
        ids = np.searchsorted(doc_starts, sa[s : s + CHUNK], side="right") - 1 + id_offset
        out[s : s + CHUNK] = ids
    return out


def smallest_distinct(rows: np.ndarray, k: int = K) -> np.ndarray:
    """For each row: its k smallest distinct values >= 0, ascending, NONE after the last."""
    big = np.iinfo(np.int32).max
    s = np.sort(np.where(rows < 0, big, rows), axis=1)
    new = np.ones(s.shape, dtype=bool)
    new[:, 1:] = s[:, 1:] != s[:, :-1]
    new &= s != big
    nth = np.cumsum(new, axis=1)
    r, c = np.nonzero(new & (nth <= k))
    out = np.full((len(rows), k), NONE, dtype=np.int32)
    out[r, nth[r, c] - 1] = s[r, c]
    return out


def block_first(ids: np.ndarray, block: int = BLOCK, k: int = K) -> np.ndarray:
    """first[b] for the blocks of ids (the file id of each rank)."""
    nb = -(-len(ids) // block)
    out = np.empty((nb, k), dtype=np.int32)
    step = max(1, CHUNK // block)
    for b in range(0, nb, step):
        x = np.asarray(ids[b * block : (b + step) * block], dtype=np.int32)
        rows = -(-len(x) // block)
        pad = np.full(rows * block, NONE, dtype=np.int32)
        pad[: len(x)] = x
        out[b : b + rows] = smallest_distinct(pad.reshape(rows, block), k)
    return out


def block_hist(dup: np.ndarray, block: int = BLOCK) -> np.ndarray:
    """hist[b, m - 1] = #{r in block b : dup[r] >= m}."""
    nb = -(-len(dup) // block)
    out = np.empty((nb, CAP), dtype=np.uint32)
    step = max(1, CHUNK // block)
    for b in range(0, nb, step):
        d = np.asarray(dup[b * block : (b + step) * block], dtype=np.int64)
        rows = -(-len(d) // block)
        counts = np.bincount(np.arange(len(d)) // block * (CAP + 1) + d, minlength=rows * (CAP + 1))
        ge = np.cumsum(counts.reshape(rows, CAP + 1)[:, ::-1], axis=1)[:, ::-1]  # ge[:, v] = #{dup >= v}
        out[b : b + rows] = ge[:, 1:]
    return out


def group_first(first: np.ndarray, fanout: int = FANOUT, k: int = K) -> np.ndarray:
    """The summaries of groups of fanout consecutive rows of first."""
    ng = -(-len(first) // fanout)
    pad = np.full((ng * fanout, first.shape[1]), NONE, dtype=np.int32)
    pad[: len(first)] = first
    return smallest_distinct(pad.reshape(ng, fanout * first.shape[1]), k)


def group_hist(hist: np.ndarray, fanout: int = FANOUT) -> np.ndarray:
    ng = -(-len(hist) // fanout)
    pad = np.zeros((ng * fanout, CAP), dtype=np.uint64)
    pad[: len(hist)] = hist
    return pad.reshape(ng, fanout, CAP).sum(axis=1).astype(np.uint32)


def merge_first(lists, k: int) -> list[int]:
    """The k smallest distinct ids of several arrays (NONE ignored)."""
    if not lists:
        return []
    x = np.concatenate([np.asarray(a, dtype=np.int64).ravel() for a in lists])
    x = np.unique(x[x >= 0])
    return x[:k].tolist()


# ---------------------------------------------------------------- files of the server


def summary_paths(part: Path, mode: str) -> dict[str, Path]:
    return {name: part / f"{name}_{mode}.npy" for name in ("dup", "first", "gfirst", "hist")} | {
        "settings": part / f"summary_{mode}.json"}


def summarize(part: Path, mode: str, id_offset: int = 0, block=BLOCK, fanout=FANOUT, k=K,
              progress=print) -> dict:
    """Writes dup, first, gfirst (groups of fanout blocks) and hist (prefix
    sums over the blocks) of one mode of an index part."""
    part = Path(part)
    started = time.time()
    text = np.load(part / f"text_{mode}.npy", mmap_mode="r")
    sa = np.load(part / f"sa_{mode}.npy", mmap_mode="r")
    doc_starts = np.load(part / "doc_starts.npy")
    n = len(sa)
    buf = padded_text(n)
    buf[:n] = text
    dup = dup_array(words(buf, n), n, sa, doc_starts)
    del buf
    first = block_first(rank_ids(sa, doc_starts, id_offset), block, k)
    hist = block_hist(dup, block)
    prefix = np.zeros((len(hist) + 1, CAP), dtype=np.uint32)
    np.cumsum(hist, axis=0, out=prefix[1:])
    paths = summary_paths(part, mode)
    np.save(paths["dup"], dup)
    np.save(paths["first"], first)
    np.save(paths["gfirst"], group_first(first, fanout, k))
    np.save(paths["hist"], prefix)
    paths["settings"].write_text(json.dumps({"block": block, "fanout": fanout, "k": k, "id_offset": id_offset}))
    stats = {"part": part.name, "mode": mode, "ranks": n, "seconds": round(time.time() - started, 1)}
    progress(json.dumps(stats), flush=True)
    return stats


class Finder:
    """find() on one suffix array, with the arrays of summarize()."""

    def __init__(self, text, sa, doc_starts, id_offset, part: Path, mode: str):
        self.text, self.sa, self.doc_starts, self.id_offset = text, sa, doc_starts, id_offset
        paths = summary_paths(part, mode)
        missing = [p.name for p in paths.values() if not p.exists()]
        if missing:
            raise FileNotFoundError(f"{part}: no {', '.join(missing)}. Run `what-the-midi summarize`.")
        settings = json.loads(paths["settings"].read_text())
        if settings["id_offset"] != id_offset:
            raise ValueError(f"{part}: summarized with file ids from {settings['id_offset']}, not {id_offset}")
        self.block, self.fanout, self.k = settings["block"], settings["fanout"], settings["k"]
        self.dup = np.load(paths["dup"], mmap_mode="r")
        self.first = np.load(paths["first"], mmap_mode="r")
        self.gfirst = np.load(paths["gfirst"], mmap_mode="r")
        self.prefix = np.load(paths["hist"], mmap_mode="r")

    def ids(self, lo, hi):
        """The file ids of the ranks [lo, hi)."""
        pos = np.asarray(self.sa[lo:hi], dtype=np.int64)
        return np.searchsorted(self.doc_starts, pos, side="right") - 1 + self.id_offset

    def range(self, pattern: bytes) -> tuple[int, int]:
        count, left = sa_search(self.text, self.sa, pattern)
        return (left, left + count) if count else (0, 0)  # no match: left is None

    def find(self, pattern: bytes, k: int) -> tuple[int, int, list[int]]:
        """(matches, files, the k smallest file ids) of an encoded pattern."""
        if not 1 <= k <= self.k:
            raise ValueError(f"k: 1 to {self.k}")
        lo, hi = self.range(pattern)
        if hi <= lo:
            return 0, 0, []
        m = len(pattern)
        BLOCK, FANOUT = self.block, self.fanout  # noqa: N806
        b0, b1 = -(-lo // BLOCK), hi // BLOCK  # full blocks [b0, b1)
        if b0 >= b1:
            dups = int(np.count_nonzero(self.dup[lo:hi] >= m))
            return hi - lo, hi - lo - dups, merge_first([self.ids(lo, hi)], k)
        dups = int(self.prefix[b1, m - 1]) - int(self.prefix[b0, m - 1])
        dups += int(np.count_nonzero(self.dup[lo : b0 * BLOCK] >= m))
        dups += int(np.count_nonzero(self.dup[b1 * BLOCK : hi] >= m))
        g0, g1 = -(-b0 // FANOUT), b1 // FANOUT  # full groups [g0, g1)
        lists = [self.ids(lo, b0 * BLOCK), self.ids(b1 * BLOCK, hi)]
        if g0 < g1:
            lists += [self.gfirst[g0:g1], self.first[b0 : g0 * FANOUT], self.first[g1 * FANOUT : b1]]
        else:
            lists.append(self.first[b0:b1])
        return hi - lo, hi - lo - dups, merge_first(lists, k)

    def find_all(self, pattern: bytes, cap: int) -> tuple[int, list[int] | None]:
        """(files, all the file ids ascending) of an encoded pattern, or
        (files, None) when more than cap files contain it."""
        lo, hi = self.range(pattern)
        if hi <= lo:
            return 0, []
        ids = np.unique(self.ids(lo, hi)) if hi - lo <= 64 * cap else None
        if ids is None:  # many matches: count the files first
            files = self.find(pattern, 1)[1]
            if files > cap:
                return files, None
            ids = np.unique(self.ids(lo, hi))
        return len(ids), (ids.tolist() if len(ids) <= cap else None)

