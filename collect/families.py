"""Groups the files of an index in families, to show one row per family
in the search results.

    uv run collect/run.py families data/db-dev

The index keeps files that neardup.py does not group: a transposed copy,
an excerpt, a copy with repeated notes, or a near copy that its LSH
missed. The search shows them as separate results. This step gives each
file a family: the file id of the first file (smallest id) of its
family. It writes doc_family.npy (uint32, one value per file) in each
part of the index. File ids are global: part-000 first, then part-001...
The index is in rank order (most copies first), so the first file of a
family is its best known one.

Two files are related (an edge) when:
1. pitches: estimated Jaccard similarity of their sets of 8-note windows
   >= 0.5 and lengths within 25 % (the rule of neardup.py);
2. intervals (any key): the same rule on the windows of 7 intervals;
3. intervals without repeated notes: the same rule;
4. exact keys: the same interval sequence (a transposed copy, also short
   melodies with too few windows for MinHash); or the same interval
   sequence after removing repeated notes, when that sequence has at
   least 8 notes and the lengths are within a factor 2. A key needs at
   least 9 distinct windows: the voices of unrelated files share the
   lines of one repeated pitch or of a short riff;
5. containment: at least 80 % of the 7-interval windows of the shorter
   file are in the longer one, the shorter one has at least 9 distinct
   windows, and the longer one is at most 8 times longer (a longer file
   is a medley or a compilation: it is not grouped). An excerpt in more
   than 50 files is a common pattern (a scale, an arpeggio, a loop): it
   joins no family.

The MinHash is the one of neardup.py (one permutation, 64 bins), with an
LSH of 32 bands of 2 bins: neardup.py (16 bands of 4) finds a pair at
Jaccard 0.5 with a probability of 64 % only. In a bucket, each file is
paired with the first file of the bucket and with the file before it.

The containment candidates come from the suffix array of the "transpose"
mode: 3 anchors of a file (its first, middle and last 12 intervals) are
searched, and a candidate must contain all the anchors that are not too
common.

Families form in 2 steps:
1. Leaders (as neardup.leaders) with the edges 1 to 4: files are taken
   by id; a file that no family has yet starts a family and takes the
   files directly related to it. No chains.
2. Containment works one way: the family of an excerpt joins the family
   of its container. A container never joins its excerpt, so 2 pieces
   that contain the same short pattern stay apart. With no chains: an
   excerpt family joins the container family with the smallest id that
   joins no other family, and only when it has at most as many files
   (a riff in 2,000 files does not join the one remix that quotes it).
   A container family that more than MAX_EXCERPTS families would join
   gets none: it is a medley, a long improvisation or a scale, and the
   excerpts of different songs would join through it. On the full
   collection, with chains and no limit, one family had 10,165 files of
   about 1,000 songs.
"""

import json
import os
import resource
import sys
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from pydivsufsort import sa_search

SEP = 255  # whatthemidi.index.SEP: the separator, and no interval
BINS = 64  # MinHash bins (neardup.py)
BANDS, ROWS = 32, 2
THRESHOLD = 0.5
MIN_LENGTH_RATIO = 0.75
MIN_NO_REPEAT_NOTES = 8
MAX_NO_REPEAT_RATIO = 2
WINDOW = 7  # intervals per window: 8 notes
MIN_WINDOWS = 9  # distinct windows of an excerpt
MIN_CONTAINMENT = 0.8
MAX_CONTAINER_RATIO = 8
ANCHOR = 12  # intervals per anchor
ANCHOR_CAP = 5000  # an anchor found in more places is not used
MAX_CANDIDATES = 300  # containers checked per file
MAX_CONTAINERS = 50  # an excerpt in more files is a common pattern (a scale, an arpeggio, a loop): no family
MAX_EXCERPTS = 5  # excerpt families that join one container family, at most
TASK_FILES = 5000  # files per task: larger tasks need much more memory
EMPTY = np.uint32(0xFFFFFFFF)
FORMS = ("pitches", "intervals", "no_repeats")


def part_dirs(db_dir: Path):
    """The directories of the index parts, in file id order."""
    db_dir = Path(db_dir)
    if (db_dir / "meta.json").exists():
        return [db_dir]
    parts = sorted(db_dir.glob("part-*"))
    if not parts:
        raise FileNotFoundError(f"{db_dir}: no index (meta.json or part-NNN/)")
    return parts


def _mix(x):
    """splitmix64"""
    x = (x ^ (x >> np.uint64(30))) * np.uint64(0xBF58476D1CE4E5B9)
    x = (x ^ (x >> np.uint64(27))) * np.uint64(0x94D049BB133111EB)
    return x ^ (x >> np.uint64(31))


# ---------------------------------------------------------------- melodies of a task


def _read(part: str, a: int, b: int):
    """The melodies a..b-1 of a part: pitches (int16) and their offsets."""
    part = Path(part)
    ds = np.load(part / "doc_starts.npy")
    text = np.load(part / "text_exact.npy", mmap_mode="r")
    raw = np.asarray(text[ds[a]:ds[b]]).astype(np.int16)
    is_note = np.ones(len(raw), bool)
    is_note[ds[a + 1:b + 1] - ds[a] - 1] = False  # the separators
    offsets = np.r_[0, np.cumsum(np.diff(ds[a:b + 1]) - 1)]
    return raw[is_note], offsets


def _forms(pitches, offsets):
    """{form: (values, offsets, bits, k)} for the MinHash, and the number
    of notes of each melody without repeated notes."""
    n = len(offsets) - 1
    melody = np.repeat(np.arange(n), np.diff(offsets))
    same = melody[1:] == melody[:-1]
    iv = np.diff(pitches)[same] + 128
    iv_off = np.r_[0, np.cumsum(np.maximum(np.diff(offsets) - 1, 0))]
    keep = np.r_[True, (np.diff(pitches) != 0) | ~same]
    pr, pr_melody = pitches[keep], melody[keep]
    pr_off = np.r_[0, np.cumsum(np.bincount(pr_melody, minlength=n))]
    ivr = np.diff(pr)[pr_melody[1:] == pr_melody[:-1]] + 128
    ivr_off = np.r_[0, np.cumsum(np.maximum(np.diff(pr_off) - 1, 0))]
    return {
        "pitches": (pitches, offsets, 7, 8),
        "intervals": (iv, iv_off, 8, WINDOW),
        "no_repeats": (ivr, ivr_off, 8, WINDOW),
    }, np.diff(pr_off)


def signatures(values, offsets, bits, k):
    """(melodies, BINS) uint32 one-permutation MinHash of the windows of k
    values of each melody values[offsets[i]:offsets[i+1]] (neardup.py)."""
    m = len(offsets) - 1
    sig = np.full(m * BINS, EMPTY, dtype=np.uint32)
    n = len(values) - k + 1
    if n <= 0:
        return sig.reshape(m, BINS)
    v = values.astype(np.uint64)
    code = np.zeros(n, dtype=np.uint64)
    for j in range(k):
        code = (code << np.uint64(bits)) | v[j:j + n]
    start = np.arange(n, dtype=np.int64)
    melody = np.searchsorted(offsets, start, side="right") - 1
    inside = start + k <= offsets[melody + 1]
    x = _mix(code[inside])
    b = (x >> np.uint64(64 - 6)).astype(np.int64)
    np.minimum.at(sig, melody[inside] * BINS + b, (x & np.uint64(0xFFFFFFFF)).astype(np.uint32))
    return sig.reshape(m, BINS)


def sequence_keys(values, offsets, salt):
    """64-bit hash of each sequence values[offsets[i]:offsets[i+1]]."""
    n = len(offsets) - 1
    melody = np.repeat(np.arange(n), np.diff(offsets))
    local = np.arange(len(values), dtype=np.int64) - offsets[melody]
    h = _mix(((values.astype(np.uint64) << np.uint64(32)) | local.astype(np.uint64)) ^ np.uint64(salt))
    out = np.zeros(n, dtype=np.uint64)
    np.add.at(out, melody, h)  # modulo 2**64
    return _mix(out ^ _mix(np.diff(offsets).astype(np.uint64) + np.uint64(salt)))


def _signature_task(args):
    part, a, b, form = args
    forms, _ = _forms(*_read(part, a, b))
    return signatures(*forms[form])


def _key_task(args):
    part, a, b = args
    forms, no_repeat_notes = _forms(*_read(part, a, b))
    iv, iv_off, _, _ = forms["intervals"]
    ivr, ivr_off, _, _ = forms["no_repeats"]
    distinct = np.array([len(windows(iv[iv_off[i] : iv_off[i + 1]])) for i in range(len(iv_off) - 1)])
    return sequence_keys(iv, iv_off, 2), sequence_keys(ivr, ivr_off, 3), no_repeat_notes, distinct


# ---------------------------------------------------------------- MinHash edges


def candidate_pairs(sig):
    """Pairs (i, j), i < j, with the same values in one band of ROWS bins.
    In a bucket (files in id order), each file is paired with the first
    file and with the file before it."""
    n = len(sig)
    codes = []
    for band in range(BANDS):
        cols = sig[:, band * ROWS:(band + 1) * ROWS]
        ok = np.flatnonzero((cols != EMPTY).all(axis=1))
        if len(ok) < 2:
            continue
        key = np.zeros(len(ok), dtype=np.uint64)
        for r in range(ROWS):
            key = _mix(key ^ cols[ok, r].astype(np.uint64))
        order = np.argsort(key, kind="stable")  # stable: by id in a bucket
        key, ok = key[order], ok[order]
        same = np.r_[False, key[1:] == key[:-1]]
        first = np.maximum.accumulate(np.where(same, 0, np.arange(len(key))))
        members = np.flatnonzero(same)
        for a in (ok[members - 1], ok[first[members]]):
            codes.append(a.astype(np.int64) * n + ok[members])
    if not codes:
        return np.zeros((0, 2), dtype=np.int64)
    codes = np.unique(np.concatenate(codes))
    return np.stack([codes // n, codes % n], axis=1)


def similarity(sig, pairs):
    """Estimated Jaccard similarity of the pairs (neardup.similarity)."""
    out = np.empty(len(pairs))
    step = 2_000_000
    for s in range(0, len(pairs), step):
        a, b = sig[pairs[s:s + step, 0]], sig[pairs[s:s + step, 1]]
        full = (a != EMPTY) | (b != EMPTY)
        same = (a == b) & (a != EMPTY)
        out[s:s + step] = same.sum(axis=1) / np.maximum(full.sum(axis=1), 1)
    return out


def minhash_edges(sig, lengths):
    pairs = candidate_pairs(sig)
    sim = similarity(sig, pairs)
    la, lb = lengths[pairs[:, 0]], lengths[pairs[:, 1]]
    return pairs[(sim >= THRESHOLD) & (np.minimum(la, lb) >= MIN_LENGTH_RATIO * np.maximum(la, lb))]


def key_edges(keys, ok=None):
    """Each file paired with the first file (smallest id) of the same key."""
    idx = np.arange(len(keys)) if ok is None else np.flatnonzero(ok)
    order = idx[np.argsort(keys[idx], kind="stable")]
    k = keys[order]
    first = np.r_[True, k[1:] != k[:-1]]
    head = order[np.maximum.accumulate(np.where(first, np.arange(len(k)), 0))]
    return np.stack([head[~first], order[~first]], axis=1)


# ---------------------------------------------------------------- containment


class _Index:
    """The "transpose" text and suffix array of each part (memory-mapped)."""

    def __init__(self, parts):
        self.parts, offset = [], 0
        for part in parts:
            ds = np.load(Path(part) / "doc_starts.npy")
            self.parts.append(dict(
                # "c" (copy-on-write) and not "r": sa_search needs writable arrays
                text=np.load(Path(part) / "text_transpose.npy", mmap_mode="c"),
                sa=np.load(Path(part) / "sa_transpose.npy", mmap_mode="c"),
                ds=ds, offset=offset))
            offset += len(ds) - 1
        self.offsets = np.array([p["offset"] for p in self.parts] + [offset])
        self.lengths = np.concatenate([np.diff(p["ds"]) - 1 for p in self.parts])

    def intervals(self, doc):
        """Intervals + 127 of a file (whatthemidi.index.encode)."""
        k = int(np.searchsorted(self.offsets, doc, side="right") - 1)
        p, local = self.parts[k], doc - self.offsets[k]
        return np.asarray(p["text"][p["ds"][local]:p["ds"][local + 1] - 2])

    def files_with(self, pattern: bytes):
        """Files that contain the pattern, or None when it is too common."""
        found, total = [], 0
        for p in self.parts:
            count, left = sa_search(p["text"], p["sa"], pattern)
            total += count
            if total > ANCHOR_CAP:
                return None
            if count:
                pos = np.asarray(p["sa"][left:left + count], dtype=np.int64)
                found.append(np.searchsorted(p["ds"], pos, side="right") - 1 + p["offset"])
        return np.unique(np.concatenate(found)) if found else np.zeros(0, dtype=np.int64)


def windows(iv):
    """The distinct windows of WINDOW intervals."""
    n = len(iv) - WINDOW + 1
    if n <= 0:
        return np.zeros(0, dtype=np.uint64)
    v = iv.astype(np.uint64)
    code = np.zeros(n, dtype=np.uint64)
    for j in range(WINDOW):
        code = (code << np.uint64(8)) | v[j:j + n]
    return np.unique(code)


def containers(index: _Index, doc: int):
    """The files that contain the file doc and are 1 to MAX_CONTAINER_RATIO
    times longer."""
    iv = index.intervals(doc)
    own = windows(iv)
    if len(own) < MIN_WINDOWS:
        return []
    width = min(ANCHOR, len(iv))
    cand = None
    for s in sorted({0, (len(iv) - width) // 2, len(iv) - width}):
        found = index.files_with(iv[s:s + width].tobytes())
        if found is not None:
            cand = found if cand is None else np.intersect1d(cand, found, assume_unique=True)
    if cand is None:  # all the anchors are too common
        return []
    lengths = index.lengths
    n = lengths[doc]
    cand = cand[(cand != doc) & (lengths[cand] >= n) & (lengths[cand] <= MAX_CONTAINER_RATIO * n)]
    out = []
    for c in cand[:MAX_CANDIDATES].tolist():
        if np.isin(own, windows(index.intervals(c)), assume_unique=True).mean() >= MIN_CONTAINMENT:
            out.append(c)
    return out if len(out) <= MAX_CONTAINERS else []


_index = None


def _containment_task(args):
    parts, a, b = args
    global _index
    if _index is None:
        _index = _Index(parts)
    return [(d, c) for d in range(a, b) for c in containers(_index, d)]


# ---------------------------------------------------------------- families


def leaders(n, pairs):
    """neardup.leaders with the file id as rank (smaller first): the
    leader of each file. A file takes the files directly related to it
    that no family has yet."""
    a, b = np.minimum(pairs[:, 0], pairs[:, 1]), np.maximum(pairs[:, 0], pairs[:, 1])
    order = np.lexsort((b, a))
    leader = np.full(n, -1, dtype=np.int64)
    for i, j in zip(a[order].tolist(), b[order].tolist()):
        if leader[i] == -1:
            leader[i] = i
        if leader[i] == i and leader[j] == -1:
            leader[j] = i
    free = leader == -1
    leader[free] = np.flatnonzero(free)
    return leader


def attach(family, pairs, max_excerpts=MAX_EXCERPTS):
    """The family of each excerpt (pairs[:, 0]) joins the family of a
    container (pairs[:, 1]), with no chains (see the module docstring).
    Returns the families, each named by its smallest file id."""
    n = len(family)
    size = np.bincount(family, minlength=n)
    fe, fc = family[pairs[:, 0]], family[pairs[:, 1]]
    keep = (fe != fc) & (size[fe] <= size[fc])
    fe, fc = fe[keep], fc[keep]
    joins = np.zeros(n, dtype=bool)
    joins[fe] = True
    fe, fc = fe[~joins[fc]], fc[~joins[fc]]  # only containers that join nothing
    order = np.lexsort((fc, fe))
    fe, fc = fe[order], fc[order]
    first = np.r_[True, fe[1:] != fe[:-1]][: len(fe)]  # the container family with the smallest id
    fe, fc = fe[first], fc[first]
    ok = np.bincount(fc, minlength=n)[fc] <= max_excerpts
    target = np.arange(n)
    target[fe[ok]] = fc[ok]
    group = target[family]
    first_id = np.full(n, n, dtype=np.int64)
    np.minimum.at(first_id, group, np.arange(n))
    return first_id[group]


def _peak_rss_gb():
    """Peak RSS of this process and of its largest worker, in GB."""
    unit = 1 if sys.platform == "darwin" else 1024  # bytes on macOS, KiB on Linux
    own = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * unit / 2**30
    child = resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss * unit / 2**30
    return own, child


def _save(path: Path, values):
    tmp = path.with_name(path.name + ".tmp")
    with open(tmp, "wb") as f:
        np.save(f, values)
    os.replace(tmp, path)  # a server that reads the index sees the old or the new file


def group(db_dir, jobs=None):
    """Writes doc_family.npy in each part of the index db_dir. Returns statistics."""
    started = time.time()
    parts = [str(p) for p in part_dirs(db_dir)]
    sizes = [len(np.load(Path(p) / "doc_starts.npy")) - 1 for p in parts]
    lengths = np.concatenate([np.diff(np.load(Path(p) / "doc_starts.npy")) - 1 for p in parts])
    n = len(lengths)
    tasks = [(p, a, min(a + TASK_FILES, size)) for p, size in zip(parts, sizes) for a in range(0, size, TASK_FILES)]
    seconds, edges = {}, {}

    with Pool(jobs) as pool:
        t = time.time()
        results = pool.map(_key_task, tasks, chunksize=1)
        interval_keys, no_repeat_keys, no_repeat_notes, distinct = (np.concatenate(x) for x in zip(*results))
        del results
        # a melody of few distinct windows (one repeated pitch, a short riff) is no key:
        # the voices of unrelated files have it
        varied = distinct >= MIN_WINDOWS
        edges["keys"] = key_edges(interval_keys, varied)
        nr = key_edges(no_repeat_keys, varied & (no_repeat_notes >= MIN_NO_REPEAT_NOTES))
        la, lb = lengths[nr[:, 0]], lengths[nr[:, 1]]
        edges["keys"] = np.concatenate([edges["keys"], nr[np.maximum(la, lb) <= MAX_NO_REPEAT_RATIO * np.minimum(la, lb)]])
        seconds["exact keys"] = time.time() - t

        for form in FORMS:  # one form at a time: one signature array in memory
            t = time.time()
            sig = np.concatenate(pool.map(_signature_task, [(*task, form) for task in tasks], chunksize=1))
            edges[form] = minhash_edges(sig, lengths)
            del sig
            seconds[f"MinHash {form}"] = time.time() - t

        t = time.time()
        found = pool.map(_containment_task, [(parts, a, min(a + TASK_FILES, n))
                                             for a in range(0, n, TASK_FILES)], chunksize=1)
        edges["containment"] = np.array([e for f in found for e in f], dtype=np.int64).reshape(-1, 2)
        seconds["containment"] = time.time() - t

    t = time.time()
    near = np.concatenate([edges[k] for k in ("keys", *FORMS)])
    first_step = leaders(n, near)
    family = attach(first_step, edges["containment"])
    offset = 0
    for part, size in zip(parts, sizes):
        _save(Path(part) / "doc_family.npy", family[offset:offset + size].astype(np.uint32))
        offset += size
    seconds["families"] = time.time() - t

    _, members = np.unique(family, return_counts=True)
    own, child = _peak_rss_gb()
    return {
        "files": n,
        "families": len(members),
        "grouped": n - len(members),
        "grouped_share": round((n - len(members)) / n, 4),
        "grouped_without_containment": n - len(np.unique(first_step)),
        "largest_family": int(members.max()),
        "families_of_100_or_more": int((members >= 100).sum()),
        "edges": {k: len(e) for k, e in edges.items()},
        "seconds": {k: round(v, 1) for k, v in {**seconds, "total": time.time() - started}.items()},
        # the RSS of the workers includes the pages of the memory-mapped index
        "peak_rss_gb": {"main": round(own, 1), "largest_worker": round(child, 1)},
    }


if __name__ == "__main__":
    print(json.dumps(group(Path(sys.argv[1])), indent=1))
