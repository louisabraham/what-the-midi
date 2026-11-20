"""Builds the search index from the voices in data/store/melodies/.

One index entry per distinct voice (ingest.py: the top line of a track of a
file; the same line in several files is one entry). The near copies are not
merged: families.py gives them a family id, and the search shows one
result per family.

- name: the best path among all the files with the voice: not a checksum,
  then a file name with words (see _is_cryptic), then the first source in
  sources.SOURCES, then the shortest. When all the paths are checksums,
  the name is the title.
- title: the GigaMIDI metadata ("Artist - Title", found by MD5), else the
  title written in a file (its text events)
- label: the name of the track of the voice in that file, else its instrument
- copies: the number of files with the voice (a melody found in many files
  is probably a well-known song)

The files are written in rank order: copies desc, then versions desc, then
name. A search returns the first files that match, so every backend (the
server, the static index, SQLite) gives the same results with no score. A
melody is cut at MAX_NOTES notes: longer files are medleys or generated
data, and the readers then read a bounded record per file.
"""

import re
import shutil
import sys
from collections import Counter, defaultdict
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from whatthemidi.index import write_index  # noqa: E402
from whatthemidi.midi import Melody, is_title  # noqa: E402

from ingest import connect  # noqa: E402
from metadata import display_title  # noqa: E402
from sources import SOURCES  # noqa: E402

# notes per index part: a part must stay under 2**31 notes (32-bit suffix arrays)
PART_NOTES = 1_500_000_000
MAX_NOTES = 65_536  # notes of a melody, at most
HASH_NAME = re.compile(r"^[0-9a-f]{32,64}$", re.I)


_EXTENSIONS = re.compile(r"(\.(mid|midi|kar|rmi))+$", re.I)


def _stem(path):
    """File name without its MIDI extensions ("a.mid.mid" -> "a")."""
    return _EXTENSIONS.sub("", path.rsplit("/", 1)[-1])


def _is_hash(path):
    """True for a file named by a checksum (Lakh full, Los Angeles...)."""
    return bool(HASH_NAME.match(_stem(path)))


def _is_cryptic(path):
    """True for a file name that says little: fewer than 4 letters, or more
    digits than letters ("47746575hnn (36385).mid", "s1003.mid")."""
    stem = _stem(path)
    letters = sum(c.isalpha() for c in stem)
    return letters < 4 or sum(c.isdigit() for c in stem) > letters


def file_names(db):
    """For each voice hash: its best (rank, source, path, label), its best
    (rank, title), and its number of files."""
    priority = {s.name: i for i, s in enumerate(SOURCES)}
    best, title, copies = {}, {}, Counter()
    rows = db.execute("""
        SELECT v.hash, f.source, f.path, f.title, m.title, m.artist, v.label
        FROM voices v JOIN files f ON f.md5 = v.md5 LEFT JOIN metadata m ON m.md5 = f.md5
        UNION ALL
        SELECT v.hash, a.source, a.path, f.title, m.title, m.artist, v.label
        FROM aliases a JOIN voices v ON v.md5 = a.md5 JOIN files f ON f.md5 = a.md5
        LEFT JOIN metadata m ON m.md5 = f.md5
    """)
    for key, source, path, file_title, meta_title, meta_artist, label in rows:
        copies[key] += 1
        p = priority.get(source, len(priority))
        rank = (_is_hash(path), _is_cryptic(path), p, len(path), path)
        if key not in best or rank < best[key][0]:
            best[key] = (rank, source, path, label)
        candidates = []
        if meta_title:
            candidates.append(((0, p), display_title(meta_title, meta_artist)))
        if is_title(file_title):  # the rules may be newer than the ingestion
            candidates.append(((1, p), file_title))
        for t_rank, t in candidates:
            if key not in title or t_rank < title[key][0]:
                title[key] = (t_rank, t)
    return best, title, copies


def _strip_common_dir(paths):
    """Removes the first directory when all the paths have the same one
    (e.g. "clean_midi/" in Lakh)."""
    first = {p.split("/", 1)[0] if "/" in p else None for p in paths}
    if len(first) == 1 and None not in first:
        return [p.split("/", 1)[1] for p in paths]
    return list(paths)


def load_shards(store: Path, sources):
    """Yields (melody hash, Melody) of the shards of these sources."""
    for source in sources:
        for shard in sorted((store / "melodies").glob(f"{source}-*.npz")):
            with np.load(shard) as z:
                keys, off, ppq = z["keys"], z["offsets"], z["ppq"]
                pitches, ticks = z["pitches"], z["ticks"]
                t_off, t_ticks, t_mspq = z["tempo_offsets"], z["tempo_ticks"], z["tempo_mspq"]
            for k in range(len(keys)):
                a, b = off[k], off[k + 1]
                c, d = t_off[k], t_off[k + 1]
                yield str(keys[k]), Melody(pitches[a:b], ticks[a:b], int(ppq[k]),
                                           t_ticks[c:d], t_mspq[c:d])


def rank_order(copies, versions, names):
    """File order of the index: copies desc, then versions desc, then name."""
    return sorted(range(len(names)), key=lambda i: (-copies[i], -versions[i], names[i]))


def cut(melody: Melody, n=MAX_NOTES) -> Melody:
    """The first n notes of a melody."""
    if len(melody) <= n:
        return melody
    return Melody(melody.pitches[:n], melody.ticks[:n], melody.ppq, melody.tempo_ticks, melody.tempo_mspq)


def build(store: Path, db_dir: Path, only=None, part_notes=PART_NOTES, limit=None):
    """limit: only the first files in rank order (a small index for development)."""
    present = {p.name.rsplit("-", 1)[0] for p in (store / "melodies").glob("*.npz")}
    sources = [s.name for s in SOURCES if s.name in present and (not only or s.name in only)]
    print("sources:", ", ".join(sources))
    best, title, copies = file_names(connect(store))

    names, titles, labels, doc_source, from_title, doc_copies, versions, melodies = [], [], [], [], [], [], [], []
    n_melodies = 0
    for key, melody in load_shards(store, sources):
        n_melodies += 1
        rank, source, path, label = best[key]
        t = title.get(key, (None, None))[1]
        use_title = bool(rank[0] and t)  # only checksum paths: the title is the name
        names.append(t.replace("/", "∕") if use_title else path)
        titles.append(t if is_title(t) else None)  # the rules may be newer than the ingestion
        labels.append(label)
        doc_source.append(source)
        from_title.append(use_title)
        doc_copies.append(copies[key])
        versions.append(1)
        melodies.append(cut(melody))
    order = rank_order(doc_copies, versions, names)[:limit]
    names, titles, labels, doc_source, from_title, doc_copies, versions, melodies = (
        [x[i] for i in order]
        for x in (names, titles, labels, doc_source, from_title, doc_copies, versions, melodies))
    print(f"{n_melodies:,} voices, {len(melodies):,} indexed, {sum(map(len, melodies)):,} notes")

    # names, without the top directory common to all the files of a source
    all_sources = sorted(set(doc_source), key=[s.name for s in SOURCES].index)
    by_source = defaultdict(list)
    for i, s in enumerate(doc_source):
        if not from_title[i]:
            by_source[s].append(i)
    for idx in by_source.values():
        for i, p in zip(idx, _strip_common_dir([names[i] for i in idx])):
            names[i] = p

    source_index = {s: i for i, s in enumerate(all_sources)}
    doc_sources = [source_index[s] for s in doc_source]
    extra = dict(sources=all_sources)

    bounds, size = [0], 0
    for i, m in enumerate(melodies):
        if size + len(m) + 1 > part_notes and i > bounds[-1]:
            bounds.append(i)
            size = 0
        size += len(m) + 1
    bounds.append(len(melodies))

    def part(path, a, b):
        return write_index(path, names[a:b], melodies[a:b], doc_sources=doc_sources[a:b],
                           doc_copies=doc_copies[a:b], titles=titles[a:b], labels=labels[a:b],
                           doc_versions=versions[a:b], **extra)

    if len(bounds) == 2:
        return part(db_dir, 0, len(melodies))
    print(f"{len(bounds) - 1} parts")
    tmp = db_dir.with_name(db_dir.name + ".parts")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.mkdir(parents=True)
    metas = [part(tmp / f"part-{k:03d}", a, b) for k, (a, b) in enumerate(zip(bounds, bounds[1:]))]
    shutil.rmtree(db_dir, ignore_errors=True)
    tmp.rename(db_dir)
    return {"parts": len(metas), "files": sum(m["files"] for m in metas),
            "notes": sum(m["notes"] for m in metas)}
