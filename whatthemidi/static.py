"""Static index: the search of the web app on a static host (S3, R2, a CDN),
with no server. A browser reads it with HTTP range requests; the reader is
web/src/lib/static-index.js. Version 3: the trees of "exact" and
"transpose" (the reader searches "octave" in the exact tree, once per octave
shift), compressed nodes, the first files of a range with no extra read,
and the data of the score and the player.

Files (integers are little-endian; a "part" is one object of at most
part_bytes, and nothing is split between 2 parts):

    manifest.json           sizes, the parts of each array, the modes
    text-<part>.bin         the exact pitches of all the files, a separator (255) after
                            each file, 1 byte per note: to check a key
    docs-<part>.bin         16 bytes per file id, and one more at the end:
                            u32 start in the text, u32 family, u64 offset of the record
                            (the record ends where the next one starts)
    records-<part>.bin      one stream of records, one per file, in id order (see
                            record()), each compressed alone with raw deflate,
                            cut in parts of exactly part_bytes
    <mode>/root.bin         the root node of the tree of the mode
    <mode>/L<k>-<part>.bin  the nodes of level k; level 0 holds the leaves

pack() puts all the .bin files in one file, index.bin; "pack" in the
manifest then has the place of each one.

Each node (the root too) is compressed alone with raw deflate (RFC 1951:
DecompressionStream('deflate-raw') in a browser). File ids are in rank
order (collect/build.py), so the results of a search are the smallest file
ids of a range of the suffix array.

Leaf: `leaf` consecutive ranks of the suffix array of the mode.

    u32 n
    u8  id_k[n] for k < id_bytes   byte k of the file of each suffix (little-endian, by byte)
    varint off[n]   start of the suffix in its file (in the text: the start of the file in docs + off)
    u8  c[n]        values that the key has in common with the key before it (0 for the first key of the leaf)
    u8  len[n]      values stored after them
    u8  dup[n]
    u8  dupo[n]     only in a tree with "octave": dup of the "octave" order (below)
    u8  values[sum(len)]

key[r] is the first d[r] values of the suffix at rank r, with
d[r] = 1 + max(LCP(r - 1, r), LCP(r, r + 1)), at least key_min, at most CAP
and the length of the suffix. So a query of m <= CAP values compares
completely with every key except at most one in the whole array: a key that
is a proper prefix of the query. The reader then reads the text of that
suffix (1 range request) and computes the values of the mode from it.

dup[r] = min(CAP, LCP(r, r')) where r' is the next rank of a suffix of the
same file (0 if there is none). In the range [lo, hi) of the suffixes that
start with a query of m values,

    files = (hi - lo) - #{r in [lo, hi) : dup[r] >= m}

"octave" (the exact tree, "octave": true in the manifest): a query moved by
whole octaves is in the ranges of the exact tree of its octave shifts. A
file with the query at 2 octaves is in 2 of these ranges. In the order of
(pitch class of the first note, intervals after it), the suffixes of all
the shifts are one range; dupo[r] is the number of notes that the suffix at
rank r has in common, in that order, with the next suffix of the same file
(octave_dup()). Then for a query of m notes,

    files = sum of (hi - lo) - #{r in the ranges : dupo[r] >= m}

Internal node: up to `fanout` children of the level below.

    u32 n
    u32 first     index of the first child in its level
    u32 pos[n]    position of the first suffix of each child (to check its key)
    u32 part[n], off[n], size[n]   where each child is
    u8  c[n], len[n], values[...]  the key of the first suffix of each child, front coded
    then for each child, in varints: the number of ids, the k smallest distinct file
    ids of the child (the first, then the differences), the number h of non-zero
    counts, and the counts #{r in the child : dup[r] >= m} for m = 1..h; with
    "octave", then the same for dupo

A search that goes down the tree to the 2 leaves at the ends of its range
reads, in the nodes on the way, the summaries of all the children between
them: so it has the number of files and the k first files with no other read.
The summaries are the ones of whatthemidi/summary.py, which the server uses.
"""

import json
import os
import re
import resource
import shutil
import struct
import subprocess
import sys
import threading
import time
import zlib
from collections import deque
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import numpy as np

from .index import MODES, SEP, tempo_map
from .midi import is_title
from .summary import (CAP, CHUNK, K, block_first, block_hist, dup_array, group_first, group_hist, padded_text,
                      rank_ids, words)
from .summary import capped_lcp  # noqa: F401  (tests)

FORMAT = "what-the-midi-static"
VERSION = 3
LEVEL = 9  # deflate level of the nodes
MAX_PART = 1 << 32  # bytes of a part, at most: the offsets in a node are 32-bit
DEFAULT_PART = 256 << 20  # a CDN caches objects of up to 512 MB (Cloudflare)
DOC_BYTES = 16


class Uploader:
    """Copies each finished file to a bucket (`aws s3 cp`, so AWS_PROFILE and
    the other settings of the AWS CLI apply), then deletes it: the static
    index of the whole collection does not fit on the disk. At most `pending`
    files wait for the upload: then the build waits too."""

    def __init__(self, out: Path, url: str, jobs: int = 4, pending: int = 16, log=print):
        self.out, self.url, self.log = Path(out), url.rstrip("/"), log
        self.pool = ThreadPoolExecutor(jobs)
        self.slots = threading.BoundedSemaphore(pending)
        self.futures = []
        self.sizes: dict[str, int] = {}  # the files sent and deleted
        self.sent = 0

    def copy(self, path: Path, keep=False):
        """Sends path (in out); deletes it after, unless keep."""
        self.slots.acquire()
        done = [f for f in self.futures if f.done()]
        for f in done:
            f.result()  # raises the error of a failed upload
        self.futures = [f for f in self.futures if f not in done]
        self.futures.append(self.pool.submit(self._send, Path(path), keep))

    def _send(self, path: Path, keep: bool):
        try:
            rel = path.relative_to(self.out).as_posix()
            size = path.stat().st_size
            attempt = 0
            while True:
                r = subprocess.run(["aws", "s3", "cp", "--only-show-errors", "--no-progress", str(path),
                                    f"{self.url}/{rel}"], capture_output=True, text=True, check=False)
                if r.returncode == 0:
                    break
                attempt += 1
                error = r.stderr.strip()[-300:]
                # an expired login (AWS SSO): wait until someone logs in again
                login = any(w in error.lower() for w in ("expired", "sso", "credentials", "token"))
                if not login and attempt >= 5:
                    raise RuntimeError(f"upload of {rel} failed: {error}")
                if not login or attempt % 30 == 1:
                    self.log(f"  upload {rel}: {error} (attempt {attempt}"
                             f"{'; waiting for a new login' if login else ''})", flush=True)
                time.sleep(60 if login else 10 * attempt)
            if not keep:
                self.sizes[rel] = size
                path.unlink()
            self.sent += size
        finally:
            self.slots.release()

    def wait(self):
        for f in self.futures:
            f.result()
        self.futures = []


def finished(sink, path):
    """A file of the index is complete."""
    if sink:
        sink.copy(path)


class PartWriter:
    """Writes blobs one after the other in files of at most part_bytes."""

    def __init__(self, out: Path, name: str, part_bytes: int, sink=None):
        self.out, self.name, self.part_bytes, self.sink = out, name, part_bytes, sink
        self.parts: list[str] = []
        self.file = None
        self.size = 0

    def write(self, data: bytes) -> tuple[int, int, int]:
        if self.file is None or (self.size and self.size + len(data) > self.part_bytes):
            self._next()
        offset = self.size
        self.file.write(data)
        self.size += len(data)
        return len(self.parts) - 1, offset, len(data)

    def _next(self):
        if self.file:
            self.file.close()
            finished(self.sink, self.out / self.parts[-1])
        self.parts.append(f"{self.name}-{len(self.parts):05d}.bin")
        (self.out / self.parts[-1]).parent.mkdir(parents=True, exist_ok=True)
        self.file = open(self.out / self.parts[-1], "wb")
        self.size = 0

    def close(self) -> list[str]:
        if self.file:
            self.file.close()
            finished(self.sink, self.out / self.parts[-1])
            self.file = None
        return self.parts


def write_array(out: Path, name: str, data: np.ndarray, part_bytes: int, unit: int = 1, sink=None) -> list[str]:
    """data in parts of part_bytes (a multiple of unit bytes)."""
    raw = np.ascontiguousarray(data).view(np.uint8).ravel()
    step = part_bytes // unit * unit
    parts = []
    for k, s in enumerate(range(0, max(1, len(raw)), step)):
        parts.append(f"{name}-{k:05d}.bin")
        with open(out / parts[-1], "wb") as f:
            f.write(memoryview(raw[s : s + step]))
        finished(sink, out / parts[-1])
    return parts


def varints(values: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """LEB128 of each value (< 2**35): (the bytes, the number of bytes of each value)."""
    v = np.asarray(values, dtype=np.uint64)
    nbytes = np.ones(len(v), dtype=np.int64)
    for k in range(1, 5):
        nbytes += v >= np.uint64(1 << (7 * k))
    start = np.cumsum(nbytes) - nbytes
    out = np.empty(int(nbytes.sum()), dtype=np.uint8)
    for k in range(5):
        has = nbytes > k
        byte = (v[has] >> np.uint64(7 * k)) & np.uint64(0x7F)
        more = (nbytes[has] > k + 1).astype(np.uint64) << np.uint64(7)
        out[start[has] + k] = (byte | more).astype(np.uint8)
    return out, nbytes


def deflate(data: bytes) -> bytes:
    """Raw deflate (no zlib header): DecompressionStream('deflate-raw')."""
    c = zlib.compressobj(LEVEL, zlib.DEFLATED, -15)
    return c.compress(data) + c.flush()


def summaries(first: np.ndarray, *hists: np.ndarray) -> list[bytes]:
    """The summary of each child (a row of first and of each hist), in varints."""
    n, k = first.shape
    count = (first >= 0).sum(axis=1)
    ids = np.where(first >= 0, first, 0).astype(np.int64)
    deltas = ids.copy()
    deltas[:, 1:] -= ids[:, :-1]
    blocks = [np.concatenate([count[:, None], deltas], axis=1)]
    valid = [np.arange(k + 1)[None, :] <= count[:, None]]
    for hist in hists:
        h = (hist > 0).sum(axis=1)  # hist is not increasing in m
        blocks.append(np.concatenate([h[:, None], hist.astype(np.int64)], axis=1))
        valid.append(np.arange(hist.shape[1] + 1)[None, :] <= h[:, None])
    rows, valid = np.concatenate(blocks, axis=1), np.concatenate(valid, axis=1)
    data, nbytes = varints(rows[valid])
    per_row = np.zeros(n, dtype=np.int64)
    np.add.at(per_row, np.nonzero(valid)[0], nbytes)
    ends = np.cumsum(per_row)
    raw = data.tobytes()
    return [raw[e - s : e] for s, e in zip(per_row.tolist(), ends.tolist())]


def front_coded(keys: list[bytes]) -> tuple[np.ndarray, np.ndarray, bytes]:
    c = np.zeros(len(keys), dtype=np.uint8)
    for j in range(1, len(keys)):
        a, b = keys[j - 1], keys[j]
        k, m = 0, min(len(a), len(b))
        while k < m and a[k] == b[k]:
            k += 1
        c[j] = k
    lens = np.array([len(k) for k in keys], dtype=np.uint8) - c
    return c, lens, b"".join(k[ci:] for k, ci in zip(keys, c.tolist()))


def internal_node(first: int, children: list[tuple], text: np.ndarray, sa, d, sums: list[bytes]) -> bytes:
    """children: (part, offset, size, first rank) of each child; sums: their summaries."""
    ranks = [ch[3] for ch in children]
    pos = np.asarray(sa[ranks], dtype=np.int64)
    keys = [text[p : p + int(d[r])].tobytes() for p, r in zip(pos.tolist(), ranks)]
    c, lens, values = front_coded(keys)
    loc = np.array([ch[:3] for ch in children], dtype=np.uint32).T
    return deflate(b"".join([
        np.array([len(children), first], dtype="<u4").tobytes(),
        pos.astype("<u4").tobytes(),
        loc.astype("<u4").tobytes(),
        c.tobytes(), lens.tobytes(), values, *sums,
    ]))


def part_dirs(src) -> list[Path]:
    """The parts of an index with several parts (part-000/, part-001/…), or []."""
    return sorted(Path(src).glob("part-*"))


def load_source(src, mode="exact", sa=True):
    """(buf, sa, doc_starts) of src: an index part or an index with several
    parts. buf is the text of the mode in a buffer of padded_text(). The
    parts go one after the other in one text, and pydivsufsort builds its
    suffix array again (about 2 min for 1.74 G notes): one static index for
    the whole collection, so a search reads one tree."""
    src = Path(src)
    dirs = part_dirs(src) or [src]
    texts = [np.load(d / f"text_{mode}.npy", mmap_mode="r") for d in dirs]
    starts = [np.load(d / "doc_starts.npy") for d in dirs]
    offsets = np.cumsum([0] + [len(t) for t in texts])
    n = int(offsets[-1])
    buf = padded_text(n)
    for t, o in zip(texts, offsets):
        buf[o : o + len(t)] = t
    doc_starts = np.concatenate([s[:-1] + o for s, o in zip(starts, offsets)] + [[n]]).astype(np.int64)
    if not sa:
        return buf, None, doc_starts
    if len(dirs) == 1:
        return buf, np.load(src / f"sa_{mode}.npy"), doc_starts
    if n >= 2**32:
        raise ValueError("more than 2**32 notes: the leaves store 32-bit positions")
    from pydivsufsort import divsufsort

    sa = divsufsort(buf[:n])  # 64-bit integers from 2**31 notes
    return buf, sa.astype(np.int32, copy=False) if n < 2**31 - 1 else sa, doc_starts


def record(name, title, source, copies, versions, ppq, pitches, tick_bytes, tempo_ticks, tempo_mspq,
           label=None) -> bytes:
    """One file: everything the web app shows. Little-endian:

        u32 ppq, u32 copies, u32 versions, u16 source (index in manifest sources, 65535: none)
        u16 n, name (UTF-8);  u16 n, title (UTF-8; 65535: no title);  u16 n, label (the same)
        u16 t, u32 tempo_ticks[t], u32 tempo_mspq[t]
        u32 notes, u8 pitches[notes], varint tick differences[notes] (the first from 0)
    """
    name_b = name.encode()[:65535]
    title_b = title.encode()[:65534] if title else None
    label_b = label.encode()[:65534] if label else None
    return b"".join([
        struct.pack("<IIIH", ppq, copies, versions, source),
        struct.pack("<H", len(name_b)), name_b,
        struct.pack("<H", 65535 if title_b is None else len(title_b)), title_b or b"",
        struct.pack("<H", 65535 if label_b is None else len(label_b)), label_b or b"",
        struct.pack("<H", len(tempo_ticks)), np.asarray(tempo_ticks, "<u4").tobytes(), np.asarray(tempo_mspq, "<u4").tobytes(),
        struct.pack("<I", len(pitches)), np.asarray(pitches, np.uint8).tobytes(), tick_bytes,
    ])


class StreamWriter:
    """One stream of bytes in files of exactly part_bytes (the last one shorter):
    a blob can go on in the next file, and the reader joins the 2 range GETs."""

    def __init__(self, out: Path, name: str, part_bytes: int, sink=None):
        self.out, self.name, self.part_bytes, self.sink = out, name, part_bytes, sink
        self.parts: list[str] = []
        self.file, self.size, self.total = None, 0, 0

    def write(self, data: bytes) -> int:
        """Writes data; returns its offset in the stream."""
        offset = self.total
        view = memoryview(data)
        while len(view):
            if self.file is None or self.size == self.part_bytes:
                if self.file:
                    self.file.close()
                    finished(self.sink, self.out / self.parts[-1])
                self.parts.append(f"{self.name}-{len(self.parts):05d}.bin")
                self.file = open(self.out / self.parts[-1], "wb")
                self.size = 0
            n = min(len(view), self.part_bytes - self.size)
            self.file.write(view[:n])
            self.size += n
            view = view[n:]
        self.total += len(data)
        return offset

    def close(self) -> list[str]:
        if self.file:
            self.file.close()
            finished(self.sink, self.out / self.parts[-1])
            self.file = None
        return self.parts


def tick_varints(ticks, doc_starts, i0, i1):
    """(bytes, end of each file in them) of the tick differences of files [i0, i1)."""
    a, b = int(doc_starts[i0]), int(doc_starts[i1])
    t = np.asarray(ticks[a:b], dtype=np.int64)
    local = np.asarray(doc_starts[i0 : i1 + 1], dtype=np.int64) - a
    diff = np.diff(t, prepend=0)
    diff[local[:-1]] = t[local[:-1]]  # the first note of a file: from 0
    is_note = np.ones(b - a, dtype=bool)
    is_note[local[1:] - 1] = False  # the separator after each file
    data, nbytes = varints(np.maximum(diff, 0)[is_note])
    notes_end = np.r_[0, np.cumsum(local[1:] - local[:-1] - 1)]
    return data.tobytes(), np.r_[0, np.cumsum(nbytes)][notes_end]  # file i: bytes [ends[i], ends[i + 1])


def iter_records(src, sources: list, log=print, chunk=1 << 16):
    """(file id, start in the text, family, record) of all the files of src
    (an index, one part or several), in id order. sources: filled with the
    names of the collections (the record holds an index in it)."""
    dirs = part_dirs(src) or [Path(src)]
    text_offset, first_id = 0, 0
    for d in dirs:
        names = json.loads((d / "names.json").read_text())
        titles = json.loads((d / "titles.json").read_text()) if (d / "titles.json").exists() else [None] * len(names)
        labels = json.loads((d / "labels.json").read_text()) if (d / "labels.json").exists() else [None] * len(names)
        part_sources = json.loads((d / "sources.json").read_text()) if (d / "sources.json").exists() else []
        doc_sources = np.load(d / "doc_sources.npy") if (d / "doc_sources.npy").exists() else None
        copies = np.load(d / "doc_copies.npy") if (d / "doc_copies.npy").exists() else np.ones(len(names), np.uint32)
        versions = np.load(d / "doc_versions.npy") if (d / "doc_versions.npy").exists() else np.ones(len(names), np.uint32)
        family = np.load(d / "doc_family.npy") if (d / "doc_family.npy").exists() else np.arange(len(names)) + first_id
        ppq = np.load(d / "ppq.npy")
        doc_starts = np.load(d / "doc_starts.npy")
        text = np.load(d / "text_exact.npy", mmap_mode="r")
        ticks = np.load(d / "ticks.npy", mmap_mode="r")
        t_starts, t_ticks, t_mspq = np.load(d / "tempo_starts.npy"), np.load(d / "tempo_ticks.npy"), np.load(d / "tempo_mspq.npy")
        source_ids = []
        for s in part_sources:
            if s not in sources:
                sources.append(s)
            source_ids.append(sources.index(s))
        for i0 in range(0, len(names), chunk):
            i1 = min(len(names), i0 + chunk)
            raw, ends = tick_varints(ticks, doc_starts, i0, i1)
            for i in range(i0, i1):
                a, b = int(doc_starts[i]), int(doc_starts[i + 1]) - 1
                src_id = source_ids[doc_sources[i]] if doc_sources is not None else 65535
                title = titles[i] if titles[i] and is_title(titles[i]) else None
                tt, tm = tempo_map(t_ticks[t_starts[i] : t_starts[i + 1]], t_mspq[t_starts[i] : t_starts[i + 1]],
                                   int(ticks[b - 1]) if b > a else 0)
                data = record(names[i], title, src_id, int(copies[i]), int(versions[i]), int(ppq[i]),
                              text[a:b], raw[ends[i - i0] : ends[i - i0 + 1]], tt, tm, labels[i])
                yield first_id + i, text_offset + a, int(family[i]), data
        text_offset += len(text)
        first_id += len(names)
        log(f"  records of {d.name}: {len(names):,} files", flush=True)


def write_files(src, out: Path, part_bytes: int, log=print, sink=None) -> dict:
    """docs and records of all the files of src."""
    sources, docs = [], []
    writer = StreamWriter(out, "records", part_bytes, sink)
    for _, start, family, data in iter_records(src, sources, log):
        docs.append((start, family, writer.write(deflate(data))))
    record_parts = writer.close()
    n = int(load_source(src, "exact", sa=False)[2][-1])
    table = np.zeros(len(docs) + 1, dtype=[("start", "<u4"), ("family", "<u4"), ("record", "<u8")])
    table[:-1] = docs
    table[-1] = (n, 0, writer.total)  # the end of the last record
    return {
        "files": len(docs),
        "sources": sources,
        "docs": {"bytes": DOC_BYTES, "part_bytes": part_bytes // DOC_BYTES * DOC_BYTES,
                 "parts": write_array(out, "docs", table, part_bytes, DOC_BYTES, sink)},
        "records": {"part_bytes": part_bytes, "parts": record_parts},
    }


def octave_dup(src) -> np.ndarray:
    """dupo of each position of the text (see the module docstring): the
    suffixes of the transpose text in the order of the transpose suffix
    array, one pitch class of their first note at a time; in that order,
    dup_array() with plus=1 (the first note: the same pitch class)."""
    buf, sa, doc_starts = load_source(src, "transpose")
    n = len(sa)
    exact = load_source(src, "exact", sa=False)[0]
    w = words(buf, n)
    pcs = np.empty(n, dtype=np.uint8)  # pitch class of the first note of each suffix, in the order of sa; SEP: 12
    for s in range(0, n, CHUNK):
        p = exact[np.asarray(sa[s : s + CHUNK], dtype=np.int64)]
        pcs[s : s + CHUNK] = np.where(p == SEP, 12, p % 12)
    del exact
    out = np.zeros(n, dtype=np.uint8)
    for pc in range(12):
        sel = np.asarray(sa[pcs == pc], dtype=np.int64)
        out[sel] = dup_array(w, n, sel, doc_starts, plus=1)
        del sel
    return out


def build_mode(src, out: Path, mode: str, leaf, fanout, root_max, key_min, part_bytes, k, log, step,
               sink=None, octave=False) -> dict:
    """The tree of one mode in out/<mode>/; with octave, the dupo column (exact)."""
    dupo_pos = None
    if octave:
        dupo_pos = octave_dup(src)
        step(f"{mode}: octave dup")
    buf, sa, doc_starts = load_source(src, mode)
    n = len(sa)
    if n >= 2**32:
        raise ValueError("more than 2**32 notes: split the index in parts")
    text, w = buf[:n], words(buf, n)
    step(f"{mode}: load")

    # lcp[r] = min(CAP, LCP(r - 1, r)), lcp[0] = lcp[n] = 0
    lcp = np.zeros(n + 1, dtype=np.uint8)
    lcp[1:n] = capped_lcp(w, n, sa[:-1], sa[1:])
    d = np.maximum(lcp[:n], lcp[1:])
    d += 1
    np.clip(d, key_min, CAP, out=d)
    end = np.flatnonzero(sa >= n - CAP)  # suffixes of fewer than CAP values
    d[end] = np.minimum(d[end], n - sa[end].astype(np.int64)).astype(np.uint8)
    del end
    step(f"{mode}: keys")

    dup = dup_array(w, n, sa, doc_starts)
    del w
    ids = rank_ids(sa, doc_starts)
    dupo = None
    if dupo_pos is not None:
        dupo = np.empty(n, dtype=np.uint8)
        for s in range(0, n, CHUNK):
            dupo[s : s + CHUNK] = dupo_pos[np.asarray(sa[s : s + CHUNK], dtype=np.int64)]
        del dupo_pos
    step(f"{mode}: dup and ids")

    # leaves, compressed by a pool of threads (zlib releases the GIL) while the next group is cut
    id_bytes = 3 if len(doc_starts) - 1 <= 1 << 24 else 4
    c = lcp[:n]
    del lcp
    c[::leaf] = 0
    assert (c <= d).all()
    lens = d - c
    writer = PartWriter(out, f"{mode}/L0", part_bytes, sink)
    nodes = []  # (part, offset, size, first rank) of each node of the current level
    group = leaf * max(1, (1 << 22) // leaf)
    pool = ThreadPoolExecutor(os.cpu_count() or 4)
    pending = deque()  # (first ranks, futures) of the groups being compressed

    def flush(keep):
        while len(pending) > keep:
            firsts, futures = pending.popleft()
            for s, f in zip(firsts, futures):
                nodes.append((*writer.write(f.result()), s))

    raw_bytes = 0
    for g in range(0, n, group):
        e = min(n, g + group)
        ln = lens[g:e].astype(np.int64)
        begin = np.cumsum(ln) - ln
        idx = np.repeat(sa[g:e].astype(np.int64) + c[g:e] - begin, ln) + np.arange(int(ln.sum()))
        values = text[idx]
        ends = np.r_[begin, ln.sum()]
        id_g = ids[g:e].astype("<u4").view(np.uint8).reshape(-1, 4)
        off, nbytes = varints(sa[g:e].astype(np.int64) - doc_starts[ids[g:e]])
        off_end = np.r_[0, np.cumsum(nbytes)]
        firsts, blobs = [], []
        for s in range(g, e, leaf):
            t = min(e, s + leaf)
            i, j = s - g, t - g
            blobs.append(b"".join([
                np.array([t - s], dtype="<u4").tobytes(),
                *(np.ascontiguousarray(id_g[i:j, x]).tobytes() for x in range(id_bytes)),
                off[off_end[i] : off_end[j]].tobytes(),
                c[s:t].tobytes(), lens[s:t].astype(np.uint8).tobytes(), dup[s:t].tobytes(),
                dupo[s:t].tobytes() if dupo is not None else b"",
                values[ends[i] : ends[j]].tobytes(),
            ]))
            firsts.append(s)
        raw_bytes += sum(map(len, blobs))
        pending.append((firsts, [pool.submit(deflate, x) for x in blobs]))
        flush(2)
    flush(0)
    pool.shutdown()
    levels = [{"nodes": len(nodes), "parts": writer.close()}]
    first, hists = block_first(ids, leaf, k), [block_hist(dup, leaf)]
    if dupo is not None:
        hists.append(block_hist(dupo, leaf))
    del ids, dup, dupo
    step(f"{mode}: leaves")

    while True:
        sums = summaries(first, *hists)
        if len(nodes) <= root_max:
            break
        writer = PartWriter(out, f"{mode}/L{len(levels)}", part_bytes, sink)
        upper = []
        for s in range(0, len(nodes), fanout):
            data = internal_node(s, nodes[s : s + fanout], text, sa, d, sums[s : s + fanout])
            upper.append((*writer.write(data), nodes[s][3]))
        levels.append({"nodes": len(upper), "parts": writer.close()})
        nodes = upper
        first, hists = group_first(first, fanout, k), [group_hist(h, fanout) for h in hists]
    (out / mode).mkdir(parents=True, exist_ok=True)
    (out / mode / "root.bin").write_bytes(internal_node(0, nodes, text, sa, d, sums))
    finished(sink, out / mode / "root.bin")
    step(f"{mode}: internal nodes")
    return {"notes": n, "levels": levels, "root": f"{mode}/root.bin", "octave": octave, "id_bytes": id_bytes,
            "key_values_per_rank": round(float(lens.mean()), 2), "leaf_bytes_raw": raw_bytes}


def build(src, out, modes=MODES, leaf=4096, fanout=256, root_max=None, key_min=0,
          part_bytes=DEFAULT_PART, k=K, progress=True, upload=None, jobs=4):
    """Writes the static index of the modes of the index in src (one part
    or several) to out. The text, docs and records are written with the
    first mode; the manifest lists the modes built so far, so the modes of a
    large collection can be built (and uploaded) one at a time. The root
    holds at most root_max children (default: fanout); levels are added
    until it does.

    upload: a bucket URL (s3://bucket/prefix). Each file goes there when it
    is complete and is then deleted; out keeps manifest.json and build.json,
    which are sent too. The manifest is sent after the files of each mode, so
    a reader never sees a mode with missing files."""
    src, out = Path(src), Path(out)
    out.mkdir(parents=True, exist_ok=True)
    root_max = root_max or fanout
    part_bytes = min(part_bytes, MAX_PART)
    log = print if progress else (lambda *a, **k: None)
    sink = Uploader(out, upload, jobs, log=log) if upload else None
    started = time.time()
    times = {}

    def step(name):
        now = time.time()
        times[name] = round(now - step.t, 1)
        peak = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024)
        log(f"  {name}: {times[name]} s, peak RAM {peak / 1e9:.1f} GB", flush=True)
        step.t = now

    step.t = started
    path = out / "manifest.json"
    manifest = json.loads(path.read_text()) if path.exists() else None
    if manifest is None or manifest.get("version") != VERSION:
        buf, _, doc_starts = load_source(src, "exact", sa=False)
        n = int(doc_starts[-1])
        files = write_files(src, out, part_bytes, log, sink)
        manifest = {
            "format": FORMAT, "version": VERSION, "cap": CAP, "k": k, "leaf": leaf, "fanout": fanout,
            "key_min": key_min, "compression": "deflate-raw", "notes": n, "files": files["files"],
            "sources": files["sources"],
            "text": {"part_bytes": part_bytes, "parts": write_array(out, "text", buf[:n], part_bytes, sink=sink)},
            "docs": files["docs"], "records": files["records"], "modes": {},
        }
        del buf
        step("text, docs and records")
    for mode in modes:
        manifest["modes"][mode] = build_mode(src, out, mode, leaf, fanout, root_max, key_min,
                                             part_bytes, k, log, step, sink, octave=mode == "exact")
        path.write_text(json.dumps(manifest, indent=1))
        if sink:
            sink.wait()
            sink.copy(path, keep=True)
            sink.wait()
            step(f"{mode}: upload ({sink.sent / 1e9:.1f} GB sent)")
    sizes = {str(f.relative_to(out)): f.stat().st_size for f in out.rglob("*") if f.is_file()}
    if sink:
        sizes.update(sink.sizes)
    stats = {
        "notes": manifest["notes"],
        "files": manifest["files"],
        "total_bytes": sum(sizes.values()),
        # text-00000.bin, docs-…, records-…, then <mode>/…
        "bytes": {key: sum(v for name, v in sizes.items() if re.match(rf"{key}[-/]", name))
                  for key in ["text", "docs", "records", *manifest["modes"]]},
        "seconds": round(time.time() - started, 1),
        "peak_ram_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss * (1 if sys.platform == "darwin" else 1024),
        "steps": times,
    }
    (out / "build.json").write_text(json.dumps(stats, indent=1))
    if sink:
        sink.copy(out / "build.json", keep=True)
        sink.wait()
    return stats


def pack(src, out) -> dict:
    """Writes the static index src as 2 files: index.bin (all the .bin files,
    one after the other) and manifest.json with "pack": {"file", "at": {name:
    [start, size]}}. For a host that redirects each file to an address of its
    CDN (Hugging Face): the reader then needs one redirect for all its GETs."""
    src, out = Path(src), Path(out)
    manifest = json.loads((src / "manifest.json").read_text())
    if "pack" in manifest:
        raise ValueError(f"{src} is already one file")
    if out.resolve() == src.resolve():
        raise ValueError("the output directory must not be the static index")
    out.mkdir(parents=True, exist_ok=True)
    at, start = {}, 0
    with open(out / "index.bin", "wb") as w:
        for f in sorted(src.rglob("*.bin")):
            with open(f, "rb") as r:
                shutil.copyfileobj(r, w, 1 << 24)
            at[f.relative_to(src).as_posix()] = [start, w.tell() - start]
            start = w.tell()
    manifest["pack"] = {"file": "index.bin", "at": at}
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    return {"files": len(at), "bytes": start}


def serve(out_dir, host="127.0.0.1", port=8766):
    """Serves a static index like a public bucket: range requests, and CORS
    for a page on another origin (npm run dev)."""
    from aiohttp import web

    @web.middleware
    async def cors(request, handler):
        if request.method == "OPTIONS":
            response = web.Response()
        else:
            response = await handler(request)
        response.headers["Access-Control-Allow-Origin"] = "*"
        response.headers["Access-Control-Allow-Headers"] = "Range"
        response.headers["Access-Control-Expose-Headers"] = "Content-Range, Content-Length"
        return response

    app = web.Application(middlewares=[cors])
    app.router.add_static("/", Path(out_dir))
    web.run_app(app, host=host, port=port)
