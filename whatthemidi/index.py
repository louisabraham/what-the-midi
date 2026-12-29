"""Suffix array index of the melodies of a MIDI collection.

All the melodies are concatenated in one array of notes, with a separator
after each file. Two texts are built over this array, so that a position
in a text is also a position in the note array:

    exact             pitch
    transpose         interval to the next note + 127

The separator byte (255) is not in any query, so a match never crosses
two files. The suffix arrays are built with pydivsufsort.

The 3 search modes (SEARCH_MODES):

    exact             the pitches of the query
    octave            the query moved by whole octaves: one search of the
                      exact text per octave shift (octave_shifts())
    transpose         the query in any key (and so in any octave)

On disk, each array is a .npy file. load() memory-maps them, so the
operating system reads only the pages that a search touches.
"""

import json
import os
import shutil
import time
from multiprocessing import Pool
from pathlib import Path

import numpy as np
from pydivsufsort import divsufsort, sa_search
from tqdm import tqdm

from . import approx
from .midi import is_title, parse_voices, ticks_to_seconds
from .summary import FILES_CAP, Finder

MODES = ("exact", "transpose")  # the texts and suffix arrays of an index
SEARCH_MODES = ("exact", "octave", "transpose")
SEP = 255
FORMAT_VERSION = 2
MIDI_SUFFIXES = {".mid", ".midi", ".kar", ".rmi"}

MAX_QUERY_NOTES = 64
MAX_LIMIT = 50
MAX_CONTEXT = 32
SCAN_CAP = 100_000  # max number of matches grouped by file per search
MAX_POSITIONS = 10  # max number of occurrences listed per file


def mode_name(octave: bool, transpose: bool) -> str:
    """The search mode. "Any key" already ignores the octave of the melody."""
    if transpose:
        return "transpose"
    return "octave" if octave else "exact"


def octave_shifts(values) -> list[int]:
    """The shifts by whole octaves (0 too) that keep the pitches in 0..127."""
    lo, hi = int(min(values)), int(max(values))
    return list(range(-12 * (lo // 12), 128 - hi, 12))


def encode(notes: np.ndarray, mode: str) -> np.ndarray:
    """Encodes an array of notes for a search mode.

    notes: int array, with -1 for the separators.
    Returns a uint8 array of the same length. Positions without a value
    (separators, and in the transpose modes the last note of a file) are SEP.
    """
    notes = np.asarray(notes, dtype=np.int16)
    is_note = notes >= 0
    out = np.full(len(notes), SEP, dtype=np.uint8)
    if mode in ("exact", "octave"):  # "octave": the exact pitches, searched at each octave shift
        out[is_note] = notes[is_note]
    elif mode == "transpose":
        interval = notes[1:] - notes[:-1]
        valid = is_note[:-1] & is_note[1:]
        out[:-1][valid] = interval[valid] + 127
    else:
        raise ValueError(f"unknown mode {mode!r}")
    return out


def encode_query(notes, mode: str) -> np.ndarray:
    """Pattern to search for a list of MIDI numbers."""
    k = len(notes)
    encoded = encode(np.append(np.asarray(notes, dtype=np.int16), -1), mode)
    return encoded[: k - 1] if mode == "transpose" else encoded[:k]


def find_midi_files(root):
    root = Path(root)
    for dirpath, _, filenames in os.walk(root):
        for filename in filenames:
            if Path(filename).suffix.lower() in MIDI_SUFFIXES:
                path = Path(dirpath) / filename
                yield path.relative_to(root).as_posix(), path


def _parse_worker(item):
    name, path = item
    try:
        return name, parse_voices(path, min_notes=1), None
    except Exception as e:  # broken files are common in large collections
        return name, None, f"{type(e).__name__}: {e}"


def build(midi_dir, db_dir, jobs=None, progress=True):
    """Parses all the MIDI files under midi_dir and writes the index to
    db_dir: one entry per voice of each file (midi.parse_voices), in the
    order of the file names."""
    started = time.time()
    files = sorted(find_midi_files(midi_dir))
    voices, failed = {}, {}
    with Pool(jobs) as pool:
        results = pool.imap_unordered(_parse_worker, files, chunksize=16)
        for name, found, error in tqdm(
            results, total=len(files), unit="file", disable=not progress
        ):
            if found is None:
                failed[name] = error
            elif found:
                voices[name] = found
    entries = [(name, v) for name in sorted(voices) for v in voices[name]]
    meta = write_index(
        db_dir,
        [name for name, _ in entries],
        (v.melody for _, v in entries),
        labels=[v.label for _, v in entries],
        progress=progress,
        extra_meta={"failed": len(failed), "parse_seconds": round(time.time() - started, 1)},
    )
    (Path(db_dir) / "failed.json").write_text(json.dumps(failed, ensure_ascii=False, indent=1))
    return meta


def write_index(db_dir, names, melodies, sources=None, doc_sources=None,
                doc_copies=None, titles=None, doc_versions=None, extra_meta=None,
                progress=True, labels=None):
    """Writes the index of the melodies (an iterable of Melody, in the
    order of names) to db_dir.

    sources: names of the collections; doc_sources: index in sources of
    the collection of each melody; doc_copies: number of files with each
    melody (more copies rank first when the number of matches is equal);
    titles: title of each file, or None; doc_versions: number of similar
    melodies that the file stands for (collect/neardup.py).

    The index is written to a new directory that then replaces db_dir, so
    a server that has the old index open keeps working.
    """
    started = time.time()
    db_dir = Path(db_dir)
    tmp = db_dir.with_name(db_dir.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)

    melodies = list(melodies)
    sizes = np.array([len(m) + 1 for m in melodies], dtype=np.int64)
    doc_starts = np.r_[0, np.cumsum(sizes)].astype(np.int64)
    total = int(doc_starts[-1])
    if total >= 2**31 - 1:
        raise ValueError("more than 2**31 notes: not supported")

    notes = np.full(total, -1, dtype=np.int16)
    ticks = np.zeros(total, dtype=np.uint32)
    ppq = np.zeros(len(names), dtype=np.uint32)
    tempo_starts = np.r_[0, np.cumsum([len(m.tempo_ticks) for m in melodies])].astype(np.int64)
    tempo_ticks = np.zeros(tempo_starts[-1], dtype=np.uint32)
    tempo_mspq = np.zeros(tempo_starts[-1], dtype=np.uint32)
    for i, m in enumerate(melodies):
        a, b = doc_starts[i], doc_starts[i + 1] - 1
        notes[a:b] = m.pitches
        ticks[a:b] = m.ticks
        ppq[i] = m.ppq
        c, d = tempo_starts[i], tempo_starts[i + 1]
        tempo_ticks[c:d] = m.tempo_ticks
        tempo_mspq[c:d] = m.tempo_mspq
    del melodies

    for mode in tqdm(MODES, desc="suffix arrays", disable=not progress):
        text = encode(notes, mode)
        sa = divsufsort(text)
        np.save(tmp / f"text_{mode}.npy", text)
        np.save(tmp / f"sa_{mode}.npy", sa.astype(np.int32, copy=False))
        del text, sa
    np.save(tmp / "ticks.npy", ticks)
    np.save(tmp / "tempo_starts.npy", tempo_starts)
    np.save(tmp / "tempo_ticks.npy", tempo_ticks)
    np.save(tmp / "tempo_mspq.npy", tempo_mspq)
    np.save(tmp / "doc_starts.npy", doc_starts)
    np.save(tmp / "ppq.npy", ppq)
    (tmp / "names.json").write_text(json.dumps(list(names), ensure_ascii=False))
    if sources is not None:
        (tmp / "sources.json").write_text(json.dumps(list(sources)))
        np.save(tmp / "doc_sources.npy", np.asarray(doc_sources, dtype=np.uint16))
    if doc_copies is not None:
        np.save(tmp / "doc_copies.npy", np.asarray(doc_copies, dtype=np.uint32))
    if titles is not None:
        (tmp / "titles.json").write_text(json.dumps(list(titles), ensure_ascii=False))
    if doc_versions is not None:
        np.save(tmp / "doc_versions.npy", np.asarray(doc_versions, dtype=np.uint32))
    if labels is not None:
        (tmp / "labels.json").write_text(json.dumps(list(labels), ensure_ascii=False))
    meta = {
        "version": FORMAT_VERSION,
        "files": len(names),
        "notes": total - len(names),
        **(extra_meta or {}),
        "index_seconds": round(time.time() - started, 1),
    }
    (tmp / "meta.json").write_text(json.dumps(meta, indent=1))

    old = db_dir.with_name(db_dir.name + ".old")
    shutil.rmtree(old, ignore_errors=True)
    if db_dir.exists():
        db_dir.rename(old)
    tmp.rename(db_dir)
    shutil.rmtree(old, ignore_errors=True)
    return meta


def _check_query(notes, limit):
    if not notes:
        raise ValueError("empty query")
    if len(notes) > MAX_QUERY_NOTES:
        raise ValueError(f"at most {MAX_QUERY_NOTES} notes")
    return max(1, min(int(limit), MAX_LIMIT))


MAX_TEMPOS = 65_535  # a record of the static index stores the number of tempo changes in 16 bits


def tempo_map(tempo_ticks, tempo_mspq, last_tick):
    """The tempo changes that set the time of a note: up to the last note
    (some files have a tempo change on every tick, also after a melody cut
    at MAX_NOTES), and at most MAX_TEMPOS of them. The same on every backend."""
    n = min(MAX_TEMPOS, max(1, int(np.searchsorted(tempo_ticks, last_tick, side="right"))))
    return tempo_ticks[:n], tempo_mspq[:n]


class Database:
    """One index: at most 2**31 notes (32-bit suffix arrays)."""

    def __init__(self, db_dir):
        db_dir = Path(db_dir)
        self.meta = json.loads((db_dir / "meta.json").read_text())
        if self.meta.get("version") != FORMAT_VERSION:
            raise ValueError(f"{db_dir}: index format {self.meta.get('version')}, "
                             f"expected {FORMAT_VERSION}. Run `index` again.")
        self.names = json.loads((db_dir / "names.json").read_text())

        def load(name):
            # "c" (copy-on-write) and not "r": sa_search needs writable arrays
            return np.load(db_dir / f"{name}.npy", mmap_mode="c")

        self.texts = {mode: load(f"text_{mode}") for mode in MODES}
        self.sas = {mode: load(f"sa_{mode}") for mode in MODES}
        self.ticks = load("ticks")
        self.tempo_starts = np.load(db_dir / "tempo_starts.npy")
        self.tempo_ticks = load("tempo_ticks")
        self.tempo_mspq = load("tempo_mspq")
        self.doc_starts = np.load(db_dir / "doc_starts.npy")
        self.ppq = np.load(db_dir / "ppq.npy")
        self.sources, self.doc_sources = None, None
        if (db_dir / "sources.json").exists():
            self.sources = json.loads((db_dir / "sources.json").read_text())
            self.doc_sources = np.load(db_dir / "doc_sources.npy")
        self.copies = None
        if (db_dir / "doc_copies.npy").exists():
            self.copies = np.load(db_dir / "doc_copies.npy")
        self.versions = None
        if (db_dir / "doc_versions.npy").exists():
            self.versions = np.load(db_dir / "doc_versions.npy")
        self.titles = None
        if (db_dir / "titles.json").exists():
            self.titles = json.loads((db_dir / "titles.json").read_text())
        self.families = np.load(db_dir / "doc_family.npy") if (db_dir / "doc_family.npy").exists() else None
        self.labels = json.loads((db_dir / "labels.json").read_text()) if (db_dir / "labels.json").exists() else None
        self.dir, self.id_offset, self._finders = db_dir, 0, {}

    # ------------------------------------------------ primitives of the web app (web/src/lib/search)

    def finder(self, mode: str) -> Finder:
        if mode not in self._finders:
            self._finders[mode] = Finder(self.texts[mode], self.sas[mode], self.doc_starts,
                                         self.id_offset, self.dir, mode)
        return self._finders[mode]

    def find_files(self, mode: str, patterns, k: int, all_cap: int = 0):
        """For each pattern (values of the mode): {matches, files, ids}: the
        number of files that contain it and the k smallest file ids. With
        all_cap: ids holds all the files, or None when more than all_cap."""
        if mode not in SEARCH_MODES:
            raise ValueError(f"unknown mode {mode!r}")
        out = []
        for values in patterns:
            if not 1 <= len(values) <= MAX_QUERY_NOTES or not all(0 <= v < SEP for v in values):
                raise ValueError(f"1 to {MAX_QUERY_NOTES} values from 0 to {SEP - 1}")
            if mode == "octave":
                out.append(self._find_octave(list(values), k, all_cap))
            elif all_cap:
                files, ids = self.finder(mode).find_all(bytes(values), all_cap)
                out.append({"files": files, "ids": ids})
            else:
                matches, files, ids = self.finder(mode).find(bytes(values), k)
                out.append({"matches": matches, "files": files, "ids": ids})
        return out

    def _find_octave(self, values, k, all_cap):
        """find_files of "octave": the union of the exact searches at each
        octave shift. A file can match at 2 octaves: the number of files is
        the size of the union of the ids when every shift has at most cap
        files (FILES_CAP, or all_cap); else it is only more than cap."""
        finder = self.finder("exact")
        pats = [bytes(v + s for v in values) for s in octave_shifts(values)]
        cap = all_cap or FILES_CAP
        found = [finder.find(p, 1) for p in pats]
        matches, over = sum(f[0] for f in found), sum(f[1] for f in found)
        if max(f[1] for f in found) > cap:
            ids = None
        else:
            ids = sorted(set().union(*(finder.find_all(p, cap)[1] for p, f in zip(pats, found) if f[1])))
        if all_cap:
            return {"files": len(ids) if ids is not None else over,
                    "ids": ids if ids is not None and len(ids) <= all_cap else None}
        if ids is None:  # more than FILES_CAP files: the k first ones of each shift
            ids = sorted(set().union(*(finder.find(p, k)[2] for p, f in zip(pats, found) if f[1])))
            return {"matches": matches, "files": over, "ids": ids[:k]}
        return {"matches": matches, "files": len(ids), "ids": ids[:k]}

    def family(self, doc: int) -> int:
        """The family of a file (local number): the file id of its first member."""
        return int(self.families[doc]) if self.families is not None else doc + self.id_offset

    def families_of(self, ids):
        return [self.family(i) for i in ids]

    def record(self, doc: int) -> dict:
        """Everything the web app shows about a file (doc: local number)."""
        a, b = int(self.doc_starts[doc]), int(self.doc_starts[doc + 1]) - 1
        c, d = int(self.tempo_starts[doc]), int(self.tempo_starts[doc + 1])
        title = self.titles[doc] if self.titles else None
        return {
            "id": doc + self.id_offset,
            "name": self.names[doc],
            "title": title if is_title(title) else None,
            "label": self.labels[doc] if self.labels else None,
            "source": self.source(doc),
            "copies": int(self.copies[doc]) if self.copies is not None else 1,
            "versions": int(self.versions[doc]) if self.versions is not None else 1,
            "family": self.family(doc),
            "ppq": int(self.ppq[doc]),
            "pitches": self.texts["exact"][a:b].tolist(),
            "ticks": self.ticks[a:b].tolist(),
            "tempo": dict(zip(("ticks", "mspq"), (t.tolist() for t in tempo_map(
                self.tempo_ticks[c:d], self.tempo_mspq[c:d], int(self.ticks[b - 1]) if b > a else 0)))),
        }

    def records(self, ids):
        for i in ids:
            if not 0 <= i < len(self.names):
                raise ValueError(f"unknown file {i}")
        return [self.record(i) for i in ids]

    def source(self, doc: int):
        """Name of the collection of a file, or None."""
        return None if self.sources is None else self.sources[self.doc_sources[doc]]

    def seconds(self, doc: int, positions) -> np.ndarray:
        """Time in seconds of notes of a file (positions local to the file)."""
        c, d = self.tempo_starts[doc], self.tempo_starts[doc + 1]
        ticks = self.ticks[self.doc_starts[doc] + np.asarray(positions, dtype=np.int64)]
        return ticks_to_seconds(ticks, self.tempo_ticks[c:d], self.tempo_mspq[c:d], int(self.ppq[doc]))

    def doc_length(self, doc: int) -> int:
        return int(self.doc_starts[doc + 1] - self.doc_starts[doc] - 1)

    def find(self, notes, octave=False, transpose=False):
        """Returns (count, positions) where positions are the first
        matches (at most SCAN_CAP) in the global note array."""
        mode = mode_name(octave, transpose)
        pattern = encode_query(notes, mode)
        if len(pattern) == 0:
            raise ValueError("a search with transposition needs at least 2 notes")
        text = "exact" if mode == "octave" else mode
        shifts = octave_shifts(pattern) if mode == "octave" else [0]
        total, scanned = 0, []
        for s in shifts:
            count, left = sa_search(self.texts[text], self.sas[text], (pattern.astype(np.int16) + s).astype(np.uint8).tobytes())
            if count:
                total += count
                scanned.append(np.asarray(self.sas[text][left : left + min(count, SCAN_CAP)], dtype=np.int64))
        if not total:
            return 0, np.zeros(0, dtype=np.int64)
        return total, np.concatenate(scanned)[:SCAN_CAP]

    def groups(self, notes, octave=False, transpose=False, limit=10):
        """Matches grouped by file, for the `limit` best files.

        Returns (number of matches, number of files, [(score,
        occurrences, copies, doc, positions in the file), ...]), best
        score first: log2(1 + occurrences) + log2(copies). A melody that
        many files have is probably a well-known song; a file that repeats
        the query many times is often a loop or an exercise, so the number
        of occurrences counts less and less.
        """
        count, positions = self.find(notes, octave, transpose)
        if count == 0:
            return 0, 0, []
        docs = np.searchsorted(self.doc_starts, positions, side="right") - 1
        order = np.lexsort((positions, docs))
        docs, positions = docs[order], positions[order]
        firsts = np.flatnonzero(np.r_[True, docs[1:] != docs[:-1]])
        counts = np.diff(np.r_[firsts, len(docs)])
        uniq = docs[firsts]
        copies = self.copies[uniq].astype(np.int64) if self.copies is not None else np.ones_like(uniq)
        score = np.log2(1 + counts) + np.log2(np.maximum(copies, 1))
        best = np.lexsort((uniq, -score))[:limit]
        return int(count), len(firsts), [
            (float(score[i]), int(counts[i]), int(copies[i]), int(uniq[i]),
             positions[firsts[i] : firsts[i] + counts[i]] - self.doc_starts[uniq[i]])
            for i in best
        ]

    def result(self, doc, positions, length, context, occurrences, copies, alignment=None):
        """One file of the search result (positions local to the file).
        alignment: the best approximate match (approx.Alignment), or None."""
        shown = positions[:MAX_POSITIONS]
        extra = {}
        if alignment is not None:
            length = alignment.notes[-1] - alignment.notes[0] + 1
            extra = {"approximate": {
                "quality": round(float(alignment.quality), 3),
                "inserted": alignment.inserted,
                "inserted_above": alignment.inserted_above,
                "skipped": alignment.skipped,
            }}
        out = {
            "doc": doc,
            "file": self.names[doc],
            # the rules for titles may be newer than the index
            "title": self.titles[doc] if self.titles and is_title(self.titles[doc]) else None,
            "source": self.source(doc),
            "copies": copies,
            "versions": int(self.versions[doc]) if self.versions is not None else 1,
            "occurrences": occurrences,
            "positions": [
                {"pos": int(p), "sec": round(float(s), 2)}
                for p, s in zip(shown, self.seconds(doc, shown))
            ],
            **self.context(doc, int(positions[0]), length, context),
            **extra,
        }
        if alignment is not None:  # highlight only the matched notes
            out["match"]["notes"] = [p - alignment.notes[0] for p in alignment.notes]
        return out

    def approximate_groups(self, notes, octave=False, transpose=False, exclude=()):
        """Files with an approximate match and no exact match, best first:
        [(quality, score, occurrences, copies, doc, positions, best alignment)]."""
        out = []
        for doc, alignments in approx.search(self, notes, octave, transpose).items():
            if doc in exclude:
                continue
            best = min(alignments, key=lambda a: a.penalty)
            copies = int(self.copies[doc]) if self.copies is not None else 1
            # the score of an exact match, minus each difference with the query
            score = float(np.log2(1 + len(alignments)) + np.log2(max(copies, 1)) - best.penalty)
            positions = np.array(sorted(a.start for a in alignments))
            out.append((best.quality, score, len(alignments), copies, doc, positions, best))
        out.sort(key=lambda g: (-g[1], g[4]))
        return out

    def search(self, notes, octave=False, transpose=False, limit=10, context=8, approximate=True):
        """Searches a melody and groups the matches by file (at most `limit`
        files). When the exact search finds fewer than `limit` files, the
        approximate search (approx.py) adds files after them."""
        limit = _check_query(notes, limit)
        count, files, groups = self.groups(notes, octave, transpose, limit)
        results = [self.result(doc, positions, len(notes), context, occurrences, copies)
                   for _, occurrences, copies, doc, positions in groups]
        n_approx = 0
        if approximate and files < limit:
            exact_docs = {doc for _, _, _, doc, _ in groups}
            approx_groups = self.approximate_groups(notes, octave, transpose, exact_docs)
            n_approx = len(approx_groups)
            results += [self.result(doc, positions, len(notes), context, occ, copies, best)
                        for _, _, occ, copies, doc, positions, best in approx_groups[: limit - files]]
        return {
            "total": count,
            "files_total": files,
            "files_exact": count <= SCAN_CAP,
            "files_approximate": n_approx,
            "results": results,
        }

    def context(self, doc: int, pos: int, length: int, context: int = 8):
        """Notes of a file around a match (positions are local to the file)."""
        if not 0 <= doc < len(self.names):
            raise ValueError("unknown file")
        n = self.doc_length(doc)
        if not (0 <= pos < n and 1 <= length <= MAX_QUERY_NOTES * (approx.MAX_INSERT + 1)
                and pos + length <= n):
            raise ValueError("match outside the file")
        context = max(0, min(int(context), MAX_CONTEXT))
        start = max(0, pos - context)
        end = min(n, pos + length + context)
        a = self.doc_starts[doc]
        return {
            "match": {"pos": pos, "len": length},
            "start": start,
            "ppq": int(self.ppq[doc]),
            "notes": [
                {"p": int(p), "tick": int(t), "sec": round(float(s), 3)}
                for p, t, s in zip(
                    self.texts["exact"][a + start : a + end],
                    self.ticks[a + start : a + end],
                    self.seconds(doc, np.arange(start, end)),
                )
            ],
        }


class _Names:
    """The file names of several parts, as one list."""

    def __init__(self, parts, offsets):
        self.parts, self.offsets = parts, offsets

    def __len__(self):
        return int(self.offsets[-1])

    def __getitem__(self, doc):
        k = int(np.searchsorted(self.offsets, doc, side="right") - 1)
        return self.parts[k].names[doc - self.offsets[k]]


class MultiDatabase:
    """An index in several parts (db_dir/part-NNN), searched as one.
    File numbers continue from one part to the next."""

    def __init__(self, parts):
        self.parts = parts
        self.offsets = np.r_[0, np.cumsum([len(p.names) for p in parts])]
        for part, offset in zip(parts, self.offsets):
            part.id_offset = int(offset)  # before the first find(): the finders keep it
        self.names = _Names(parts, self.offsets)
        self.meta = {
            "version": FORMAT_VERSION,
            "parts": len(parts),
            "files": sum(p.meta["files"] for p in parts),
            "notes": sum(p.meta["notes"] for p in parts),
        }

    def find_files(self, mode, patterns, k, all_cap=0):
        """Database.find_files over the parts: file ids continue from one part to the next."""
        out = [{"matches": 0, "files": 0, "ids": []} for _ in patterns]
        for part in self.parts:
            for o, r in zip(out, part.find_files(mode, patterns, k, all_cap)):
                o["matches"] += r.get("matches", 0)
                o["files"] += r["files"]
                if o["ids"] is None or r["ids"] is None:
                    o["ids"] = None
                else:  # the ids of a part are larger than those before
                    o["ids"] = o["ids"] + r["ids"] if all_cap else (o["ids"] + r["ids"])[:k]
        if all_cap:
            for o in out:
                if o["files"] > all_cap:
                    o["ids"] = None
        return out

    def families_of(self, ids):
        out = []
        for i in ids:
            part, local = self._locate(i)
            out.append(part.family(local))
        return out

    def records(self, ids):
        out = []
        for i in ids:
            part, local = self._locate(i)
            out.append({**part.record(local), "id": i})
        return out

    def _locate(self, doc):
        if not 0 <= doc < len(self.names):
            raise ValueError("unknown file")
        k = int(np.searchsorted(self.offsets, doc, side="right") - 1)
        return self.parts[k], int(doc - self.offsets[k])

    def source(self, doc):
        part, local = self._locate(doc)
        return part.source(local)

    def context(self, doc, pos, length, context=8):
        part, local = self._locate(doc)
        return part.context(local, pos, length, context)

    def search(self, notes, octave=False, transpose=False, limit=10, context=8, approximate=True):
        limit = _check_query(notes, limit)
        total, files, exact, groups = 0, 0, True, []
        for k, part in enumerate(self.parts):
            count, n_files, part_groups = part.groups(notes, octave, transpose, limit)
            total, files, exact = total + count, files + n_files, exact and count <= SCAN_CAP
            groups += [(score, occ, copies, int(self.offsets[k] + doc), k, doc, positions)
                       for score, occ, copies, doc, positions in part_groups]
        groups.sort(key=lambda g: (-g[0], g[3]))
        results = []
        for _, occ, copies, global_doc, k, doc, positions in groups[:limit]:
            result = self.parts[k].result(doc, positions, len(notes), context, occ, copies)
            results.append({**result, "doc": global_doc})
        n_approx = 0
        if approximate and files < limit:
            exact_docs = {(k, doc) for _, _, _, _, k, doc, _ in groups}
            approx_groups = []
            for k, part in enumerate(self.parts):
                exclude = {doc for kk, doc in exact_docs if kk == k}
                approx_groups += [(q, sc, occ, cop, int(self.offsets[k] + doc), k, doc, pos, best)
                                  for q, sc, occ, cop, doc, pos, best
                                  in part.approximate_groups(notes, octave, transpose, exclude)]
            approx_groups.sort(key=lambda g: (-g[1], g[4]))
            n_approx = len(approx_groups)
            for _, _, occ, copies, global_doc, k, doc, positions, best in approx_groups[: limit - files]:
                result = self.parts[k].result(doc, positions, len(notes), context, occ, copies, best)
                results.append({**result, "doc": global_doc})
        return {"total": total, "files_total": files, "files_exact": exact,
                "files_approximate": n_approx, "results": results}


def open_database(db_dir):
    """Database or MultiDatabase, from what db_dir contains."""
    db_dir = Path(db_dir)
    if (db_dir / "meta.json").exists():
        return Database(db_dir)
    parts = sorted(db_dir.glob("part-*"))
    if not parts:
        raise FileNotFoundError(f"{db_dir}: no index (meta.json or part-NNN/)")
    return MultiDatabase([Database(p) for p in parts])
