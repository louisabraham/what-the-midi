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
(cd web && npm install && npm run build)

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

[`collect/`](collect/README.md) downloads 9 public collections (the 130k
files of https://redd.it/3ajwe4, Lakh MIDI, Los Angeles MIDI, GigaMIDI…),
removes the files with the same bytes or the same melody, groups the
almost identical melodies, and builds the index (`--limit 100000`: the
100,000 first files only, for development).

Frontend development: run `serve` on port 8765, then `npm run dev` in
`web/`. Vite sends `/api` requests to the server.

### One page, 3 backends

The page has a switch, "Search on": the same search, the same results,
from 3 backends. The search runs in the page (`web/src/lib/search/`); a
backend gives only 4 primitives: the number of files and the first files
that contain a pattern, all the files of a rare pattern, the family of a
file, and the record of a file (name, metadata, notes, ticks, tempo).

| Backend | Where the data is | Build |
| --- | --- | --- |
| Server | `what-the-midi serve`: suffix arrays in memory | `index` or `collect/run.py build`, then `summarize` |
| Static index | a bucket or a CDN, read with range GETs, no server | `what-the-midi static data/db data/static` |
| SQLite in browser | a bucket, read by the reduck-sqlite reader (SQLite in WebAssembly), no server | `what-the-midi sqlite data/db data/sqlite --name <name>`, then `sqlite-convert` |

```sh
uv run what-the-midi static data/db data/static       # 4 modes; --modes exact to build one at a time
uv run what-the-midi serve-static data/static         # a local copy, port 8766 (or: aws s3 sync to a bucket)
uv run what-the-midi static data/db data/static --upload s3://<bucket>/static/v2/all   # sends and deletes each part: less disk
uv run what-the-midi sqlite data/db data/sqlite --name what-the-midi-dev
sqlite-convert -db data/sqlite/what-the-midi-dev-exact.sqlite -to file://$PWD/data/sqlite-store -id what-the-midi-dev-exact -preset reader
uv run what-the-midi serve-static data/sqlite-store --port 8768
# http://127.0.0.1:8765/?backend=static&static=<url>  or  ?backend=sqlite&sqlite=<url>&db=<name>
node bench/parity.mjs --server http://127.0.0.1:8765 --static data/static --sqlite data/sqlite-store --db what-the-midi-dev
```

The page takes its default URLs from `web/.env.local` (not in git):
`VITE_STATIC_URL`, `VITE_SQLITE_BASE` and `VITE_SQLITE_DB`.

- **Same results:** the files are numbered in rank order (most copies
  first), so the results of a search are the first files that contain
  it, on every backend. The files of one family (near copies, excerpts,
  other keys) show as one result. `bench/parity.mjs` runs the same
  searches on the backends and compares every field.
- **Static index (`whatthemidi/static.py`):** one tree per mode over the
  suffix array, a shared text, and a record per file. The nodes on the
  way down hold the number of files and the 50 first files of each
  child, so a search reads 2 rounds of GETs, then the records of the
  results. About 18 bytes per note and mode: 167 GB for the 4 modes of
  the full collection, 9 GB of it shared by the modes (text, docs,
  records), in files of 256 MiB (a CDN caches them). Build: 3.9 h for
  the 4 modes, 44 GB of RAM; `--upload` sends each part during the build.
- **SQLite in browser (`whatthemidi/sqlite_export.py`):** one FTS5
  database per mode, with tokens of 6 notes (5 intervals in "any key"),
  a table of the 4-note patterns for the approximate search, and a
  database of the records. 27.4 GB on S3 for the full collection (25.4 GB
  for the 4 modes, 2.0 GB of records); 33 to 43 min to build each mode.
  FTS5 reads the list of files of each token of a phrase, and a 4-note
  token is in up to 1.2 M files: with 6-note tokens, Happy Birthday (any
  key) reads 3.0 MB instead of 14.9 MB. So a query needs at least 6
  notes. The page reads a phrase in 8 ranges of file ids at the same
  time, so that the GETs of a long doclist run in parallel. The
  reader is a private package of reduck-sqlite: Vite takes it from
  `../reduck-sqlite/reader` (`READER=`), and without it the page has no
  SQLite backend.
- The page shows the number of files, not of matches: FTS5 cannot count
  the matches.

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
file. We build 4 texts over this array, one for each search mode:

| Mode                      | Value at note `i`              |
| ------------------------- | ------------------------------ |
| exact                     | `pitch[i]`                     |
| ignore octave             | `pitch[i] % 12`                |
| any key (transposition)   | `pitch[i+1] - pitch[i] + 127`  |
| any key and ignore octave | `(pitch[i+1] - pitch[i]) % 12` |

A transposed melody has the same intervals, so the transposition modes
need one search, not 12. The separator (255) is in no query, so a match
never continues from one file into the next.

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
the right piece first for 8 tunes, against 7 for the score of the
server before (`log2(1 + matches) + log2(copies)`).

A query has 6 to 64 notes (the SQLite tokens are 6 notes long). The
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
| 9 public collections (`collect/`)  | 9.2 M  | 9.2 M voices, 7.2 M families | 2.17 G | 59 GB, 2 parts | 12 min |

- Summaries (`summarize`): 21 min, 19 GB of RAM. Families: 6 min, 11 GB.
- Search in the full index: 1 to 2 ms, about 30 ms when the disk cache
  is cold.
- The server keeps the file names and titles in RAM (1.7 GB for the full
  index) and memory-maps the rest.
- The build needs about 52 GB of RAM for the full index.
- SQLite FTS5 with 4-note tokens, on the same notes: 13 times slower for
  the median query, 937 ms for the worst one (`bench/README.md`).
- With no server, from S3, the open and the first search of a new
  visitor: 1.2 s on the static index, 2.8 s on SQLite in the browser
  (`bench/visitor.mjs`, queries of 6 notes or more; "Version 2 on S3" in
  `bench/README.md`).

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

