# what-the-midi

Want to identify a melody? Enter the notes, or play them on the
on-screen piano. The app searches them in a MIDI collection in less than
a millisecond, shows the score around each match, and plays it.

The command line tool `midi-grep.py` searches a pattern of MIDI pitches
in MIDI files, without an index.

## Usage

Requirements: [uv](https://docs.astral.sh/uv/) and Node.js.

```sh
uv sync
(cd web && npm install && npm run build:server)

# index a directory of MIDI files
uv run what-the-midi index path/to/midi/files data/db

# or download the public MIDI collections, remove duplicates, and index them
uv run collect/run.py all
uv run collect/run.py build data/db

uv run what-the-midi summarize data/db      # the arrays of the search primitives (1 min per 100 M notes)
uv run what-the-midi serve data/db          # http://127.0.0.1:8765
uv run what-the-midi search data/db "E5 D#5 E5 D#5 E5 B4 D5 C5 A4"
uv run what-the-midi search data/db "E E F G G F E D" --transpose
```

[`collect/`](collect/README.md) downloads 10 public collections (the 130k
files of https://redd.it/3ajwe4, Lakh MIDI, Los Angeles MIDI, GigaMIDI…),
removes the files with the same bytes or the same melody, groups the
almost identical melodies, and builds the index (`--limit 100000`: the
100,000 first files only, for development).

Frontend development: run `serve` on port 8765, then `npm run dev:server`
in `web/`. Vite sends `/api` requests to the server.

### One page, 2 backends

The normal build of the page (`npm run build`) reads the static index only.
`npm run build:server` adds the server and a switch, "Search on": the same
search, the same results, from 2 backends, both on suffix arrays. The search runs in the page
(`web/src/lib/search/`); a backend gives only 4 primitives: the number of
files and the first files that contain a pattern, all the files of a rare
pattern, the family of a file, and the record of a file (name, metadata,
notes, ticks, tempo).

| Backend | Where the data is | Build |
| --- | --- | --- |
| Server | `what-the-midi serve`: suffix arrays in memory | `index` or `collect/run.py build`, then `summarize` |
| Static index | a bucket or a CDN, read with range GETs, no server | `what-the-midi static data/db data/static` |

```sh
uv run what-the-midi static data/db data/static       # 2 trees; --modes exact to build one at a time
uv run what-the-midi serve-static data/static         # a local copy, port 8766 (or: aws s3 sync to a bucket)
uv run what-the-midi static data/db data/static --upload s3://<bucket>/static/v3/all   # sends and deletes each part: less disk
uv run what-the-midi pack data/static data/static-pack   # one file, for Hugging Face (below)
# http://127.0.0.1:8765/?backend=static&static=<url>
node bench/parity.mjs --server http://127.0.0.1:8765 --static data/static
```

**The public page** is https://louisabraham.github.io/what-the-midi/ (GitHub
Pages, no server). `.github/workflows/pages.yml` builds it
(`npm run build`) and publishes it at each push to `master` that changes
`web/`.

**Hugging Face** hosts the full index for free:
`https://huggingface.co/datasets/louisabraham/what-the-midi-index/resolve/main`.
It redirects each GET to an address of its CDN, valid for 1 hour for the
whole file. So `pack` puts the index in one file (at most 50 GB there): the
reader needs one redirect, then reads directly from the CDN. For a CDN that
caches whole files (Cloudflare: 512 MB at most), keep the files of 256 MiB.

The page "Sources" (`web/sources.html`) lists the collections and explains
the processing. Its numbers come from `collect/run.py report data/db-all`.

The page takes the default URL of the static index from `VITE_STATIC_URL`
in `web/.env.local` (not in git).

- **Same results:** the files are numbered in rank order (most copies
  first), so the results of a search are the first files that contain
  it, on every backend. The files of one family (near copies, excerpts,
  other keys) show as one result. `bench/parity.mjs` runs the same
  searches on the backends and compares every field.
- **Static index (`whatthemidi/static.py`, version 3):** a tree over the
  suffix array of "exact" and one of "any key", a shared text, and a
  record per file. The nodes on the way down hold the number of files
  and the 50 first files of each child, so a search reads 2 rounds of
  GETs, then the records of the results. "Any octave" makes the search
  of the exact tree once per octave shift, at the same time; one more
  byte per note in the exact tree (`dupo`) counts a file with the melody
  at 2 octaves once. Each node is compressed with deflate, and a leaf
  stores the file of each suffix and its start in the file, not its
  position in the whole text; each record is compressed alone too. About
  8.7 bytes per note and tree: 46.4 GB for the full collection (20.6 GB
  exact, 20.5 GB any key, 5.3 GB of text, docs and records), in files of
  256 MiB (a CDN caches them).
  Version 2 had 4 trees of 18 bytes per note: 167 GB. Build: 57 min, 47
  GB of RAM; `--upload` sends each part during the build.

Tests: `uv run pytest`.

## How it works

### Melody extraction: one melody per voice

[symusic](https://github.com/Yikai-Liao/symusic) (a C++ MIDI parser)
reads the files. When symusic refuses a file (for example a data byte
above 127), [mido](https://github.com/mido/mido) reads it and clips the
bad bytes. Python processes parse the files in parallel.

The index holds the voices of each file: one voice per track (a MIDI
track and channel), the highest note at each onset of that track
(`parse_voices` in `whatthemidi/midi.py`). Drums are left out, and so
are bass lines: a voice whose notes are under C3 on average, unless all
the voices of the file are. The same voice in several files is one index
entry; its card shows the name of the track ("♪ Vocal") or its
instrument.

Measured on the 4,324 pop files of Lakh `clean_midi` with a melody track
named "Melody", "Vocal" or similar:

| Rule | 8-note sequences of the melody in the index | Notes indexed |
| --- | --- | --- |
| highest note at each onset, all tracks (the rule before) | 2.4 % | x1.00 |
| one line per voice, without bass (now) | 99.9 % | x1.21 |
| one line per voice | 100 % | x1.54 |

The rule before lost the melody of most songs: the guitar and piano
notes fill every held melody note, so the top line is mostly
accompaniment. A match must now stay inside one voice: a tune that moves
from one instrument to another is not found exactly. The approximate
search still helps for solo piano (one voice with chords) and for wrong
notes in a query.

### Index

All the melodies go in one array of notes, with a separator after each
file. We build 2 texts over this array:

| Text      | Value at note `i`             |
| --------- | ----------------------------- |
| exact     | `pitch[i]`                    |
| transpose | `pitch[i+1] - pitch[i] + 127` |

The page has 3 search modes:

| Mode | Search |
| --- | --- |
| exact | the exact text |
| any octave | the exact text, once for each shift of the whole query by whole octaves (8 to 10 shifts): the intervals of the query do not change |
| any key | the transpose text: a transposed melody has the same intervals, so one search, not 12. It also finds the melody in any octave |

The separator (255) is in no query, so a match never continues from one
file into the next. A file can have the melody at 2 octaves: "any octave"
counts it once (see "Static index" above).

[pydivsufsort](https://github.com/louisabraham/pydivsufsort) builds a
suffix array for each text (to learn about suffix arrays:
https://louisabraham.github.io/notebooks/suffix_arrays.html).

The index also stores the tick of each note, and the tempo changes of
each file to convert ticks to seconds. That is 24 bytes per note. The
suffix arrays use 32-bit integers, so one index holds at most 2^31
notes: a larger collection is split in parts (`part-000/`, `part-001/`…)
that the server searches one after the other.

### Search

`sa_search` finds the range of suffixes that start with the query. The
files are numbered in rank order: most copies first, then most versions,
then by name (`collect/build.py`). A melody found in many files is
probably a well-known song, so the results are the first files of the
range. The summaries of `whatthemidi/summary.py` give the number of
files and the first files of a range without reading it: for each block
of 4,096 suffixes, its 50 smallest file ids and how many of its suffixes
repeat a file. On the 10 tunes of `collect/evaluate.py`, this order puts
the right piece first for 8 tunes, and in the first 10 results for all
of them (full index, 29 December 2026).

A query has 6 to 64 notes. The
page shows 10 results.

### Approximate search

When the exact search finds fewer files than the page shows, the
approximate search adds files where the query matches with extra notes
between its notes (at most 3 between 2 query notes) or with notes missing
(at most 2 in a row, for a wrong note in the query).

In the page (`web/src/lib/search/approx.js`, the same on every backend):

1. Candidates: the files with the rarest 4-note pieces of the query
   (pieces in at most 5,000 files), 100 at most.
2. In the melody of each candidate: the regions around its exact pieces
   of 3 notes, grouped by transposition, then the dynamic programming
   that aligns the query.

The server (`whatthemidi/approx.py`, for the CLI and `/api/search`) reads
all the hits of its seeds (exact pieces of 3 to 8 notes with at most
5,000 hits) with the suffix array, and aligns 400 regions. It finds more:
on Italian Concerto 1 (100,000 first files), 23 files against 22 for the
page, and on Italian Concerto 3, 2 against 0. A backend on a bucket
cannot read that many hits.

Approximate results come after the exact ones: fewest differences first
(0.2 per extra note below the melody, 1 per extra note above it, 4 per
missing note), then rank order. The result card shows "≈ 2 extra" and
highlights only the matched notes.

### Memory

The index is a directory of `.npy` files. The server memory-maps them:
the operating system reads only the pages that a search uses, and can
remove them from RAM when it needs memory.

### Note names

English convention: middle C is C4 (MIDI 60). The query accepts note
names (`C4`, `D#5`, `Bb3`, `F♯4`) and MIDI numbers (`60`). A note
without an octave number goes to the octave closest to the previous note.

## Performance

On an Apple M4 Max (16 cores, 128 GB RAM):

| Index                              | Files  | Unique melodies        | Notes | Index on disk  | Build  |
| ---------------------------------- | ------ | ---------------------- | ----- | -------------- | ------ |
| Lakh `clean_midi`                  | 17k    | 14k                    | 24 M  | 0.6 GB         | 4 s    |
| 10 public collections (`collect/`) | 11.3 M | 9.8 M voices, 7.6 M families | 2.33 G | 37 GB, 2 parts | 11 min |

- The index on disk: 37 GB with the 2 texts and their summaries.
- Summaries (`summarize`) of the 2 texts and families, at the same time:
  12 min.
- Search in the full index: 1 to 2 ms, about 30 ms when the disk cache
  is cold.
- The server keeps the file names and titles in RAM (1.7 GB for the full
  index) and memory-maps the rest.
- The build needs about 52 GB of RAM for the full index.
- With no server, from S3, the open and the first results of a new
  visitor: 0.55 s (version 3 of the static index, 9.2 M voices, queries of
  6 notes or more; see `bench/README.md`).

## API

The primitives of the page (`web/src/lib/search/backends/server.js`):

- `GET /api/info`: name, files, notes, modes
- `POST /api/find` `{mode, patterns: [[values]], k, all_cap}`: for each
  pattern, the number of files, the k first file ids and their families
  (with `all_cap`: all the ids, or null when more files than all_cap)
- `POST /api/records` `{ids}`: name, metadata, pitches, ticks, tempo

And the search of the server, for scripts (the CLI uses it):

- `GET /api/search?q=E5+D%235+E5&octave=0&transpose=0&limit=10&context=8`
- `GET /api/context?doc=12&pos=40&len=9&context=8`: notes around a match
- `GET /api/stats`

## Limitations

- A tune that moves from one instrument to another during the query is
  not found exactly (see "Melody extraction").
- The ranking uses only the number of matches in each file and the
  number of copies of its melody. Different arrangements of a song are
  different melodies, so their copies are not added together.

