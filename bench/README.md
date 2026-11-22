# bench: suffix array against SQLite FTS5

The measurements here were made from 18 to 20 November 2026, with version 1
of the static index (exact mode only) and the FTS5 database of the old
`demo/sqlite-s3/build_db.py`. Both are in the git history (commit
`6ab2388`). The web app now uses version 2 of the static index and the
databases of `whatthemidi/sqlite_export.py` (see the main README), and
`bench/parity.mjs` checks that its backends give the same results. The
section "Version 2 on S3" (21 November) measures the search of the page
on the 3 backends.

`fts5.py` indexes the same melodies with SQLite FTS5 and compares the
search time with the suffix array, locally and on
[sqlite4all.reduck.ai](https://sqlite4all.reduck.ai/) (hosted SQLite
over HTTP).

**Result:** keep the suffix array. On the full index, FTS5 is slower on
172 of 190 queries (13 times slower for the median query), and its worst
query takes 937 ms. On sqlite4all, the network takes 97 to 99 % of the
time of a search, also on a database of maximal size (1 GiB).

**With no server** (a page that reads S3 with range GETs): the static
suffix array of the full collection (27.8 GB) answers a new visitor's first
search in 177 ms, against 486 ms for FTS5 with the reduck-sqlite reader
(520 ms with the fzstd of a browser), with 14 times fewer bytes.

**With a server on Cloudflare** (D1 and a Worker): 43 ms for a search once
warm, 117 to 145 ms for a new visitor, $5.80 per month up to 8.4 M searches.

**Version 2, the search of the page on S3** (9.2 M voices, 2.17 G notes, 4
modes, with the records of the results): open and first search of a new
visitor in 1.2 s on the static index (167 GB) and 2.8 s on SQLite in
the browser (27 GB), for queries of 6 notes or more. The 3 backends give
the same results.

## Method

- **Tokens:** each melody is one row of a contentless FTS5 table
  (`content=''`, `columnsize=0`). It has one token for each 4
  consecutive pitches, in 8 hex digits: `3c3e4043` is C4 D4 E4 G4.
- **Queries:** a query of n notes is the phrase of its n - 3 tokens. A
  phrase matches only consecutive tokens, so it finds the same exact
  sequences as the suffix array.
- **Test set:** the 10 tunes of `collect/evaluate.py`, plus 30 random
  pieces each of 4, 6, 8, 12, 16 and 32 notes, taken from the indexed
  melodies. For each of the 190 queries, the engines must find the same
  number of files.
- **Measurement:** best of 3 runs, with the pages in the disk cache, on
  an Apple M4 Max. Only the exact mode is measured (no transposition).

| Column         | Measures                                                              |
| -------------- | --------------------------------------------------------------------- |
| suffix array   | `sa_search`, then the number of files with the sequence               |
| FTS5           | `SELECT count(*) FROM m WHERE m MATCH ?`                              |
| FTS5, first 10 | `SELECT rowid … LIMIT 10`: 10 files, not ranked                       |
| what-the-midi  | the search of the server: the 10 best files, ranked, with their notes |

## Lakh `clean_midi`: 13,598 melodies, 22.7 M notes

| Engine                                  | Median   | p90     | Max     |
| --------------------------------------- | -------- | ------- | ------- |
| suffix array                            | 0.011 ms | 0.01 ms | 0.4 ms  |
| FTS5, local                             | 0.051 ms | 0.12 ms | 0.2 ms  |
| FTS5 on sqlite4all, time in SQLite      | 0.26 ms  | 0.40 ms | 0.5 ms  |
| FTS5 on sqlite4all, time of the request | 38.6 ms  | 44.5 ms | 56.4 ms |

The upload took 82 s (900 requests of 240 KB, 23.8 s of SQLite time).
The remote database is 103 MB, the same as the local one.

## Full index: 4.19 M melodies, 1.74 G notes (local only)

| Engine         | Median   | p90     | Max    |
| -------------- | -------- | ------- | ------ |
| suffix array   | 0.015 ms | 0.57 ms | 53 ms  |
| FTS5           | 0.29 ms  | 6.6 ms  | 937 ms |
| FTS5, first 10 | 0.14 ms  | 1.9 ms  | 20 ms  |
| what-the-midi  | 0.12 ms  | 1.9 ms  | 15 ms  |

|       | Suffix array (exact mode) | FTS5                                              |
| ----- | ------------------------- | ------------------------------------------------- |
| Size  | 8.7 GB (5 bytes per note) | 6.1 GB (3.5 bytes per note)                       |
| Build | 1.6 min                   | 26 min (one thread, of which 2 min of `optimize`) |

The worst cases:

- **FTS5: long runs of one note.** 32 × C#7 takes 937 ms, against 51 ms
  for the suffix array. All the tokens of the phrase are the same
  frequent token, and FTS5 reads its positions in every file.
- **Suffix array: 4 frequent notes.** E5 E5 E5 E5 (122k files) takes
  53 ms, against 7 ms for FTS5. A 4-note query is one FTS5 token: FTS5
  reads 1 list of files, but the suffix array reads each occurrence to
  count the files. The search of the server reads at most 100k
  occurrences (15 ms).

## What FTS5 cannot do here

1. **Queries of 1 to 3 notes:** they are shorter than a token. They need
   prefix queries (`3c3e40*`).
2. **The occurrences in each file:** the result cards and the ranking use
   their number and positions. A contentless table gives only the files.
3. **Transposition and ignore octave:** each mode needs 1 more token
   column, so about 4 times the size.
4. **Seeds of the tolerant search:** the suffix array gives the number of
   hits of a 3 to 8-note piece without reading them. FTS5 reads the
   lists.

## One shard of maximal size on sqlite4all

`fts5.py shard` takes the first melodies of the full index until the
FTS5 file reaches 984 MiB (1 GiB minus a margin):

- 217,143 melodies, 265.8 M notes. The remote database `midi-shard0` is
  1,031,356,416 bytes, 96 % of the 1 GiB limit.
- 40 melodies of more than 27,700 notes are left out (on both sides).
  Their tokens do not fit in one request (256 KiB), and sqlite4all keeps
  at most 1 MiB in one value.
- The upload took 14 min (10,188 requests, 7.3 min of SQLite time).
- No `optimize`: on a 1 GiB database it would need a second copy of the
  index and more than the 5 s limit of a statement (29 s locally). The
  local copy is not optimized either, so both have the same segments.

| Engine                                  | Median   | p90     | Max     |
| --------------------------------------- | -------- | ------- | ------- |
| suffix array                            | 0.027 ms | 0.09 ms | 8.6 ms  |
| FTS5, local                             | 1.07 ms  | 2.6 ms  | 12.8 ms |
| FTS5 on sqlite4all, time in SQLite      | 1.06 ms  | 4.0 ms  | 7.0 ms  |
| FTS5 on sqlite4all, time of the request | 33.0 ms  | 36.2 ms | 43.6 ms |
| FTS5, local, after `optimize`           | 0.089 ms | 0.44 ms | 9.9 ms  |

- **FTS5 against the suffix array:** FTS5 is slower on 186 of 190
  queries (34 times slower for the median query).
- **Network:** it takes 97 % of the time of a remote request (median).
  On the server, SQLite is as fast as locally.
- **No `optimize`:** FTS5 is 12 times slower. The many segments of an
  index built by small transactions are each searched.

What the upload found on sqlite4all:

1. **`LOCAL_STORAGE_LIMIT`**, an error that the documentation does not
   list: after about 4,300 requests (459 MB), the database refused all
   writes for about 70 s, until the server had copied the writes to S3.
   `upload` now waits 15 s and sends the batch again.
2. **A contentless FTS5 table cannot be scanned** (`SELECT rowid FROM
m`: "table does not support scanning"). Each batch now writes its
   number to the table `uploaded`, so an upload can continue where it
   stopped.

## The shard read from S3, with no server

The reader of reduck-sqlite (`reduck-sqlite/reader`: SQLite in
WebAssembly) reads `midi-shard0` straight from its objects, through
CloudFront. The service stores it in 1,003 chunks of 1 MiB (251,796
pages). `open` takes 0.4 to 0.5 s: 9 GETs, 3.7 MB (the interior pages of
the B-trees and the hot chunks). `bench/reader.mjs` then runs the 190
queries one after the other, with the 256 MiB cache of the reader:
"cold" is the first run of a query (it GETs the chunks it needs, and
the cache keeps those of the queries before), "warm" the best of 3 runs
after it.

|                                   | Median       | p90    | Max    |
| --------------------------------- | ------------ | ------ | ------ |
| cold, read-ahead 16 (the default) | 6.3 s        | 12.4 s | 17.4 s |
| cold, read-ahead 0                | 1.0 s        | 3.9 s  | 4.7 s  |
| warm (the chunks are in memory)   | 0.37 ms      | 1.5 ms | 7.6 ms |
| GETs, read-ahead 16               | 239 (206 MB) | 460    | 646    |
| GETs, read-ahead 0                | 20 (17 MB)   | 76     | 93     |

Chunks and pages that each query reads (counted by wrapping the
reader's `page()`, median):

| Queries  | Chunks read  | Pages read    | GETs, read-ahead 0 | Cold   | Warm    |
| -------- | ------------ | ------------- | ------------------ | ------ | ------- |
| 10 tunes | 56           | 167           | 29                 | 1.5 s  | 0.88 ms |
| 4 notes  | 15           | 22            | 3                  | 0.15 s | 0.06 ms |
| 8 notes  | 48           | 104           | 16                 | 0.84 s | 0.21 ms |
| 16 notes | 94           | 256           | 42                 | 2.1 s  | 0.58 ms |
| 32 notes | 159          | 540           | 78                 | 4.1 s  | 1.5 ms  |
| all 190  | 53 (max 176) | 134 (max 599) | 20                 | 1.0 s  | 0.37 ms |

- **Scattered pages:** a query reads about 2.5 pages of each chunk it
  needs (1 % of the 1 MiB it fetches). Each token of the phrase is looked
  up in every FTS5 segment, and the index has many segments because it
  was never optimized. Even a 4-note query (1 token) reads 15 chunks.
- **One round trip per missing chunk:** SQLite learns the next page only
  after it reads the one before, so the reader runs the statement again
  after each GET: 51 ms per GET from the client.
- **The read-ahead costs 6 times the time and 9 times the bytes here.**
  Its size doubles at each wait in a B-tree, also inside one statement,
  and its counter is never reset. An FTS5 lookup jumps between segments
  far apart in the same B-tree (`m_data`), so the chunks it fetches ahead
  are rarely read. With the default, the 190 queries downloaded 41.4 GB
  in 21.6 min; without read-ahead, 4.7 GB in 4.6 min.
- **Warm**, the reader answers in 0.37 ms: 90 times faster than a
  request to the sqlite4all API (33 ms), but 14 times slower than the
  suffix array (0.027 ms).

### Ways to make the reader faster

Measured on the same 190 queries (median cold query; the first line is
the default):

| Reader setting                                                    | Median | 32 notes | Downloaded | 190 queries  |
| ----------------------------------------------------------------- | ------ | -------- | ---------- | ------------ |
| read-ahead 16, cache 256 MiB                                      | 6.3 s  | 13.0 s   | 41.4 GB    | 21.6 min     |
| read-ahead 0, cache 256 MiB                                       | 1.0 s  | 4.1 s    | 4.7 GB     | 4.6 min      |
| read-ahead 16 after the fix (reduck-sqlite `f4ef1cd`: scans only) | 1.2 s  | 4.3 s    | 5.1 GB     | 5.1 min      |
| + one query per token first, all at once (`--warm-tokens`)        | 0.72 s | 2.5 s    | 4.7 GB     | 3.1 min      |
| read-ahead 0, cache 2 GiB                                         | 0.19 s | 0.05 s   | 0.85 GB    | 0.9 min      |
| all the chunks first (`--prefetch`: 27 s, 32 GETs at a time)      | 1 ms   | 2 ms     | 0.85 GB    | 27 s + 0.2 s |

- **More than the database was downloaded** because the cache (256 MiB)
  is smaller than the database: the 190 queries read 990 of its 1,003
  chunks, so the cache drops chunks that a later query fetches again.
  With a 2 GiB cache, each chunk was fetched exactly once (854 MB).
- **A wait costs 51 ms:** 24.5 ms for the GET of a whole chunk (0.87 MB)
  and 24 ms of CPU (21.7 ms of zstd in JavaScript, 2.5 ms of checksum). A
  range GET of 4 to 64 KiB takes 9.3 to 9.7 ms, and Node's native zstd
  decompresses a chunk in 1.1 ms.
- **A longer query reads more pages, although it finds fewer files.**
  FTS5 looks up each token of the phrase in each of the 17 segments
  before it compares their positions: about 20 pages per token. The
  matches of the first tokens do not make the lookups of the next ones
  cheaper. The suffix array instead compares the whole query at each of
  its 28 steps, so its time does not depend on the length.

Pages read per query, counted locally with a counting VFS
(`uv run --with apsw bench/fts5.py pages ...`), median:

| Queries              | 17 segments | after `optimize` (1 segment) |
| -------------------- | ----------- | ---------------------------- |
| 4 notes (1 token)    | 62          | 12                           |
| 16 notes (13 tokens) | 360         | 58                           |
| 32 notes (29 tokens) | 630         | 102                          |
| all 190              | 194         | 42                           |

Of the 194 pages, 55 are interior pages, which the reader fetches at
`open`. 46 are leaf pages of the term index `m_idx`, which is only
4.9 MiB.

## Visitors who make 1 or 2 searches

`bench/cold.mjs` opens a new `Database` for each visitor (an empty cache)
and runs 2 queries; 40 visitors. The variants were written by
`sqlite-convert` (reduck-sqlite, branch `convert`, `docs/convert.md`) from
the same shard, and read from S3 (eu-west-3, signed GETs, about 35 ms per
GET from the client). "Warm-up": before the phrase query, one query per
token of the phrase, all at once (`--warm-tokens`).

| Layout                                               | zstd   | Warm-up | Open + 1st query (p90) | 2nd query  | Downloaded |
| ---------------------------------------------------- | ------ | ------- | ---------------------- | ---------- | ---------- |
| as sqlite4all stores it: 17 segments, 1 MiB chunks   | fzstd  | no      | 4.64 s (8.5 s)         | 3.1 s      | 63 MB      |
| FTS5 `optimize`, 64 KiB frames, range GETs, hot list | fzstd  | no      | 0.87 s (1.9 s)         | 0.61 s     | 3.6 MB     |
| same                                                 | native | no      | 0.46 s (1.1 s)         | 0.32 s     | 3.6 MB     |
| `optimize`, 64 KiB chunks, hot list                  | native | yes     | 0.34 s (0.50 s)        | 0.11 s     | 3.5 MB     |
| `optimize`, 64 KiB frames, range GETs, no hot list   | fzstd  | yes     | **0.37 s** (0.47 s)    | **0.11 s** | 2.4 MB     |
| same                                                 | native | yes     | 0.30 s (0.41 s)        | 0.10 s     | 2.4 MB     |

The real `midi-shard0` through CloudFront, as sqlite4all stores it: 2.8 s
(p90 7.7 s). With a model of a CloudFront link that hits its cache (9 ms per
GET, 57 MB/s: `--dir` with `--latency` and `--mbps`), the best layout takes
0.19 s with fzstd and 0.12 s with the native zstd.

## Static suffix array: no SQLite, no server

`whatthemidi/static.py` (`what-the-midi static`) cuts the suffix array of
the shard into blocks. `web/src/lib/static-index.js` (7 KB, no
WebAssembly, no dependency) reads them with GETs and range GETs, in a
browser or in Node. `bench/static.mjs` runs the same
190 queries and the same 40 visitors as `cold.mjs`, with the same network
model and the same S3 store.

### Layout

- **Leaf:** 4,096 consecutive suffixes. For each: its position (4 bytes),
  its key (front coded) and its `dup` (1 byte).
- **Key:** the shortest prefix that separates the suffix from its 2
  neighbours (7.4 notes on average). For a query, at most one key in the
  whole array is shorter than the query and equal to its start; the reader
  then GETs that suffix from the text (75 of the 190 queries, 1 range GET).
- **`dup`:** the LCP with the next suffix of the same file. In the range
  of a query of m notes, `files = matches - #{dup >= m}`: the number of
  files with no list of files. The reader GETs the `dup` bytes only when
  the matches fill more than the 2 leaves at their ends (6 of the 190
  queries, at most 245 KB).
- **Internal nodes:** 256 children. The root (10 KB) comes with the
  manifest at `open`.

A search is 2 rounds of GETs (1 internal node, then the leaves of the
first and the last match, in parallel), plus at most 1 for the text and 1
for `dup`.

|        | Static suffix array                                   | FTS5 (`v6-f16`)                        |
| ------ | ----------------------------------------------------- | -------------------------------------- |
| Stored | 4.37 GB (leaves 3.82 GB, text and `dup` 0.27 GB each) | 0.87 GB                                |
| Build  | 66 s, 10.2 GB of RAM                                  | 26 min for FTS5, then `sqlite-convert` |

### Results

Visitors (`--run visitors`, 40 visitors, a new index each, then 2
queries), with the model of `cold.mjs` (9 ms per GET, 57 MB/s):

| Layout                                                     | Open   | 1st query | Open + 1st (p90)  | 2nd query | Downloaded  |
| ---------------------------------------------------------- | ------ | --------- | ----------------- | --------- | ----------- |
| FTS5 `v6-f16`, fzstd, warm-up (best of `cold.mjs`)         | 112 ms | 70 ms     | 185 ms (231 ms)   | 51 ms     | 2.4 MB      |
| FTS5 `v6-f16`, native zstd, warm-up                        | 68 ms  | 57 ms     | 124 ms (162 ms)   | 37 ms     | 2.4 MB      |
| static, 4,096 per leaf, 256 per node                       | 12 ms  | 27 ms     | **39 ms** (49 ms) | 27 ms     | **0.15 MB** |
| static, 16,384 per leaf, the root over the leaves (654 KB) | 28 ms  | 20 ms     | 48 ms (61 ms)     | 20 ms     | 1.1 MB      |
| static, keys of at least 32 notes (8.6 GB)                 | 12 ms  | 26 ms     | 38 ms (43 ms)     | 26 ms     | 0.30 MB     |

The 190 queries (`--run queries`, each on a new index, open not counted):

| Layout                            | Cold median | p90   | Max   | GETs | Downloaded | Warm     |
| --------------------------------- | ----------- | ----- | ----- | ---- | ---------- | -------- |
| static, 4,096 per leaf            | 27 ms       | 38 ms | 48 ms | 2    | 69 KB      | 0.014 ms |
| static, root over the leaves      | 21 ms       | 33 ms | 45 ms | 1    | 234 KB     | 0.007 ms |
| static, keys of at least 32 notes | 26 ms       | 28 ms | 43 ms | 2    | 141 KB     | 0.006 ms |

- **3 to 5 times faster than the best FTS5 layout in this model, with 16
  times fewer bytes.** The time is the number of rounds of GETs: 2 for a
  search, as many as the tree has levels, and it does not depend on the
  number of notes of the query.
- **The keys of at least 32 notes** remove the text GET of the long
  queries (p90 28 ms instead of 38 ms), for twice the storage.
- **The root over the leaves** saves a round, but `open` downloads 654 KB
  and each leaf is 234 KB.
- **Warm** (the nodes in memory): 0.014 ms, about the time of the suffix
  array in Python (0.027 ms), 26 times faster than FTS5 warm (0.37 ms).
- **Correct:** for the 190 queries, the same numbers of files as the
  suffix array and FTS5. `tests/test_static.py` compares the reader with
  a brute-force search, for 3 tree shapes.

### On S3

The same bucket as `cold.mjs` (eu-west-3, signed GETs, the `s3Store` of
the reduck-sqlite reader), on 18 November at 23:00. The FTS5 rows were
measured again at the same time (yesterday at 20:50: 366 ms and 303 ms).

| Layout                                                   | Open   | 1st query | Open + 1st (p90)    | 2nd query | Downloaded  |
| -------------------------------------------------------- | ------ | --------- | ------------------- | --------- | ----------- |
| FTS5 `v6-f16`, fzstd (what a browser runs), warm-up      | 186 ms | 245 ms    | 424 ms (603 ms)     | 180 ms    | 2.4 MB      |
| FTS5 `v6-f16`, native zstd, warm-up                      | 137 ms | 170 ms    | 312 ms (410 ms)     | 103 ms    | 2.4 MB      |
| static, 4,096 per leaf, files of 64 MiB                  | 34 ms  | 127 ms    | 161 ms (222 ms)     | 128 ms    | **0.15 MB** |
| static, 4,096 per leaf, 1 file per level                 | 36 ms  | 117 ms    | 151 ms (198 ms)     | 120 ms    | **0.15 MB** |
| static, root over 16,384-suffix leaves, 1 file per level | 54 ms  | 88 ms     | **140 ms** (206 ms) | 93 ms     | 1.1 MB      |

The 190 queries, each on a new index (open not counted):

| Layout                       | Cold median | p90    | Max    |
| ---------------------------- | ----------- | ------ | ------ |
| static, files of 64 MiB      | 136 ms      | 192 ms | 252 ms |
| static, 1 file per level     | 120 ms      | 170 ms | 224 ms |
| static, root over the leaves | 94 ms       | 140 ms | 258 ms |

- **Open and the first search: 2.2 to 3 times faster than FTS5**
  (140 ms against 312 ms with native zstd, 424 ms with the fzstd of a
  browser), with 2 to 16 times fewer bytes. The second search takes about
  the same time (93 to 120 ms against 103 ms): after its first search,
  the FTS5 reader has the hot pages in its cache.
- **A round of GETs costs 30 to 90 ms on S3, not 9 ms.** A range GET takes
  about 32 ms in a region of an object that was read a short time before
  (the same bytes, or up to 64 KB from them), and about 72 ms (55 to 107
  ms) in a region that was not read. The size of the range has almost no
  effect (4 KB: 37 ms, 256 KB: 37 ms). A search reads one leaf of 3.8 GB
  of leaves: almost always a region that was not read. Measured with
  sequential range GETs of 60 KB on one connection.
- **1 file per level** (now the default) is 10 ms faster than files of 64
  MiB: with 61 files of leaves, most searches read a file that no search
  read a short time before.
- **The root over the leaves** removes the round of the internal node (a
  region that many searches read, so about 32 ms), for 654 KB at open.

For a public page: a public bucket or CloudFront, and a CORS rule that
allows the `Range` header.

### The full collection: 4.19 M melodies, 1.74 G notes

`what-the-midi static data/db-all` puts the 2 parts of the index in one
text and builds its suffix array again (pydivsufsort, 32-bit: up to 2^31
notes), so a search still reads one tree. FTS5, 2 databases with the
same FTS5 table (`fts5.py`, optimized), written by `sqlite-convert
-preset reader -optimize=false`:

- `all-f16`: `data/fts5-all.sqlite`, converted on 18 November, with every
  interior page in bundles, the settings of `v6-f16`. Its open reads the
  bundles (7.0 MB).
- `what-the-midi-all`: the database of the demo
  (`demo/sqlite-s3/build_db.py`: the rows in order of copies, and a table
  of the files), converted on 20 November with `-bundle-max 256`, now in
  the reader preset: 1 bundle (0.56 MB) with the top 2 levels of each
  B-tree. The open of the reader (reduck-sqlite `ff4784a`) does not wait
  for it: the first search reads it.

The queries: `data/bench/all-queries.json`, the 190 queries of
`fts5.py bench` on the full index, with their number of files.

|        | Static suffix array                                     | FTS5 `all-f16`              | FTS5 `what-the-midi-all`             |
| ------ | ------------------------------------------------------- | --------------------------- | ------------------------------------ |
| Stored | 27.8 GB (6 files of leaves, 24.0 GB), 3,334 objects     | 5.1 GB, 5,569 chunks        | 5.2 GB, 5,843 chunks                 |
| Build  | 8 min, 26.3 GB of RAM                                   | 26 min for FTS5, then 1 min | 35 min for the database, then 9 s    |
| Upload | 26 min (18 MB/s)                                        | 10 min                      | 5 min                                |
| Open   | 75 KB: the manifest and a root of 1,661 children        | 7.0 MB: the interior pages  | the manifest only                    |
| Tree   | 425,197 leaves, 1,661 internal nodes: 2 rounds a search |                             | 0.56 MB of top levels, at 1st search |

On S3, 40 visitors. The static index and `all-f16` on 19 November at
01:33, `what-the-midi-all` on 20 November at 01:05 (2 runs of each
decoder: the second is within 15 ms on open + 1st):

| Layout                                         | Open   | 1st query | Open + 1st (p90)    | 2nd query  | Downloaded  |
| ---------------------------------------------- | ------ | --------- | ------------------- | ---------- | ----------- |
| FTS5 `all-f16`, fzstd, warm-up                 | 537 ms | 275 ms    | 812 ms (1,207 ms)   | 231 ms     | 8.5 MB      |
| FTS5 `all-f16`, native zstd, warm-up           | 301 ms | 223 ms    | 523 ms (841 ms)     | 153 ms     | 8.5 MB      |
| FTS5 `what-the-midi-all`, fzstd, warm-up       | 204 ms | 297 ms    | 520 ms (979 ms)     | 231 ms     | 3.05 MB     |
| FTS5 `what-the-midi-all`, native zstd, warm-up | 197 ms | 293 ms    | 486 ms (842 ms)     | 212 ms     | 3.05 MB     |
| static, 4,096 per leaf, files of 4 GiB         | 34 ms  | 143 ms    | **177 ms** (269 ms) | **125 ms** | **0.22 MB** |

On 20 November from 01:13 to 01:17 the link was slower (ping 62 ms to
S3, 84 ms for a GET of a small object on an open connection). One run
after the other, open + 1st (p90): static 202 ms (535 ms), FTS5
`what-the-midi-all` native 1,358 ms (2,367 ms) and fzstd 1,300 ms
(2,507 ms), static again 366 ms (542 ms). A slow link costs FTS5 more:
it makes about 30 GETs for a first search, against 2 or 3 for the static
index.

The 190 queries of the static index, each on a new index: 139 ms median,
p90 224 ms, max 383 ms on S3; 27 ms, 38 ms and 113 ms in the model of
`cold.mjs` (open + first: 39 ms, p90 52 ms, as for the shard).

- **2.7 to 2.9 times faster than the best FTS5 layout for a new
  visitor** (177 ms against 486 ms native and 520 ms fzstd), with 14
  times fewer bytes (0.22 MB against 3.05 MB). The second search is also
  faster (125 ms against 212 ms and 231 ms).
- **The bundle of the top levels helps FTS5 most with fzstd:** open + 1st
  goes from 812 ms to 520 ms (fzstd) and from 523 ms to 486 ms (native),
  because a visitor decodes 3.05 MB instead of 8.5 MB. The open still
  takes 200 ms (the head, then the manifest), and the second search is
  slower than with `all-f16` (212 ms against 153 ms, native): it reads
  interior pages that were in the bundles of `all-f16`.
- **The static index grows with the collection, but not its search.**
  From the shard to the full collection (6.5 times the notes), open + 1st
  goes from 151 ms to 177 ms: the same 2 rounds. The first query takes
  26 ms more (143 ms against 117 ms), probably because the internal nodes
  (17 MB against 2.6 MB) and the leaves have more regions that no search
  read a short time before.
  FTS5 goes from 312 ms to 486 ms (native, `what-the-midi-all`).
- **The query with the most matches** (32 notes, 3.77 M matches in 92
  files: a pattern that repeats inside a few files): 3.9 MB of `dup`
  bytes to count the files, 249 ms on S3.
- **The build fits in RAM:** 26.3 GB at the peak (15 bytes per note),
  because the LCP reads 8-byte words through an unaligned view of the
  text (no copy), and the `dup` pairs are sorted one group of files (2^27
  notes) at a time. Before: about 80 bytes per note, 140 GB here.
- **A file is at most 4 GiB:** the offsets in a node are 32-bit.

## The full index on sqlite4all

- With the shard above, a database holds about 265 M notes. The full
  index (1.74 G notes) needs 7 databases, and each search is 7 requests
  in parallel. The account limit was 10 GiB this afternoon; the API now
  shows 1 TB.
- The upload is about 15.5 GB of requests and 50 min of SQLite time,
  with pauses for `LOCAL_STORAGE_LIMIT`: about 1.5 to 2 hours.

## Version 2 on S3: the search of the page, 3 backends

21 November 2026. The full collection with one melody per voice: 9.2 M
voices, 2.17 G notes, 4 modes. The data is on S3 (eu-west-3); the
measurements run from Paris. The times are for the whole search of the
page (`web/src/lib/search/core.js`): the count, the first files, their
families, and the records of the 10 results. The tables above measure
only the count.

| | Static index | SQLite in browser |
| --- | --- | --- |
| On S3 | 166.7 GB, 634 objects: about 39.5 GB per mode, 9.0 GB shared (text, docs, records) | 27.4 GB: 5.2 to 8.8 GB per mode, 2.0 GB of records |
| Build | 3.9 h for the 4 modes with the upload (`--upload`), 44 GB of RAM | 33 to 43 min per mode, 2 min for the records |
| Upload | during the build (14 MB/s) | 3 to 12 min per database |

The storage costs about $4.00 per month for the static index and $0.66
for SQLite (S3 Standard, $0.024 per GB per month).

**Same results:** `bench/parity.mjs` on the server (`data/db-all`), the
static index and SQLite on S3: 152 searches (9 tunes and the 29 queries
of 6 notes or more among the first 60 of `all-queries.json`, in the 4
modes), 0 different. (21 November, with 4-note tokens and queries of 1
note or more: 286 searches, 0 different.)

**New visitors** (`bench/visitor.mjs`): 20 visitors per backend, each a
new Node process (empty caches, new connections), open, then 2 searches
of 6 notes or more of `all-queries.json` (exact, then ignore octave),
with the approximate search when the exact one finds fewer than 10 files
(22 November, 6-note tokens):

| Backend | Open | Open + 1st search (p90) | 2nd search (p90) | GETs, bytes per visitor |
| --- | --- | --- | --- | --- |
| Server (on this computer) | 13 ms | 37 ms (59 ms) | 4 ms (99 ms) | 6 requests, 0.86 MB |
| Static index | 210 ms | **1,194 ms** (1,373 ms) | **481 ms** (756 ms) | 126, 1.5 MB |
| SQLite in browser | 640 ms | 2,796 ms (3,279 ms) | 1,080 ms (5,726 ms) | 169, 4.7 MB |

On 21 November, with the queries of 1 note or more (a sixth of them have
4 notes) and 4-note tokens: static index 684 ms (p90 822 ms), SQLite
1,232 ms (p90 2,695 ms). The long queries are slower on every backend:
the static index did not change and went from 684 to 1,194 ms. For SQLite
with the same queries before and after the 6-note tokens, see
`bench/first-results.mjs` below. Opening the "exact" database now reads
a manifest of 3.0 MB instead of 1.8 MB (one GET, about 70 ms more).

- **The static index is 2.3 times faster than SQLite for a new visitor**,
  with 3 times fewer bytes. Its open reads the manifest and the root of
  each tree; a search reads 2 rounds of nodes, then the docs and the
  records of the results.
- **SQLite reads a phrase in 8 ranges of file ids at the same time**
  (`SLICES` in `backends/sqlite.js`). A phrase of common tokens reads
  long doclists: the 9 tokens of Happy Birthday (any key) are each in
  197,000 to 1.2 M files, the phrase in 1,228, and FTS5 reads 13.5 MB to
  count them. SQLite learns the next page only after it reads the one
  before, so one statement makes one GET at a time (288 GETs, 15.2 s).
  With 8 ranges, the GETs run 8 at a time, for the same bytes: the search
  went from 17.3 s to 3.7 s in Node, and from about 20 s to 4.1 s in
  Chromium (static index: 1.6 s). The new visitors of 21 November went
  from 2,365 ms (p90 6,308 ms) to 1,232 ms (p90 2,695 ms). Read-ahead 16 of the
  reader instead: 9.1 s and 124 MB, because it GETs whole chunks.
- **In a browser,** S3 gives at most 6 connections (HTTP/1.1), so the
  searches with many GETs are slower than in Node. The approximate search
  of "F5 A4 A#4 C5 D5 C5 F5 A#4" (Chromium, 3 approximate results on every
  backend): static 5.7 s (129 GETs, 1.8 MB), SQLite 2.0 s (145 GETs, 4.4
  MB; 3.9 s before the 8 ranges), server 64 ms. In Node, static takes 1.1 s for the same search. A
  CDN with HTTP/2 (CloudFront, R2) removes the limit of 6 connections.
- **6-note tokens** (22 November): the databases "exact" and "any key"
  had tokens of 4 notes (4 pitches, 3 intervals), now 6 (6 pitches, 5
  intervals). A phrase reads the doclist of each of its tokens, and a
  4-note token is in up to 1.2 M files. With 6 notes, "any key" has 147 M
  distinct tokens instead of 3.4 M, but FTS5 finds a token in a b-tree of
  about the same depth. The databases are 1.7 times larger on S3 (exact
  5.15 to 8.77 GB, any key 3.54 to 6.04 GB). A query needs 6 notes or
  more; the table `short` keeps the 4-note patterns (27.1 M in exact, 3.4
  M in any key) for the approximate search, so its results do not
  change. `bench/first-results.mjs`: 41 searches per mode (the queries of
  6 notes or more, and Happy Birthday), each in a new Node process, time
  to the exact results that the page shows first:

  | Mode | Tokens | p50 | p90 | Max | Bytes p50 | With the approximate results, p50 / p90 |
  | --- | --- | --- | --- | --- | --- | --- |
  | Exact | 4 notes | 1,989 ms | 3,344 ms | 6,290 ms | 1.6 MB | 2,825 / 4,504 ms |
  | Exact | 6 notes | **1,352 ms** | **2,534 ms** | 3,645 ms | 0.8 MB | 2,647 / 3,773 ms |
  | Any key | 4 notes | 3,396 ms | 13,364 ms | 25,910 ms | 3.1 MB | 3,914 / 14,185 ms |
  | Any key | 6 notes | **1,621 ms** | **3,368 ms** | 13,889 ms | 1.3 MB | 3,266 / 5,173 ms |

  The 4-note times were measured while the 6-note databases were built
  on the same computer (`bench/results/first-results-*.json`). Happy
  Birthday (any key): 5.9 s to 3.4 s in Node, 342 to 87 GETs, 14.9 to 3.0
  MB; in Chromium, 4.1 s to 2.9 s (static index: 2.1 s).
  - Now the 7 tokens of Happy Birthday cost about 4 GETs each, one after
    the other: about 1.5 s. A query per token first, all at once, does
    not help: the reader ran the 7 lookups one after the other too (27
    GETs in 1.7 s).
  - The slowest search is 3 equal notes, then 9 equal notes 35
    semitones higher (any key, 527 files): its phrase has the token "6
    equal notes" 4 times, a token of very many files, and FTS5 reads its doclist at
    each file of the other tokens: 820 GETs, 9.4 MB, 13.9 s (24.1 s with
    4-note tokens).

## Cloudflare D1: the FTS5 database behind a Worker

The FTS5 database of the old page (`data/demo-all.sqlite`: exact mode,
4.19 M melodies, 1.74 G notes) in one D1 database, and a Worker that
searches it (`d1/worker/src/index.js`). Measured on 20 November 2026,
from Paris: the Worker ran in CDG, the D1 primary in AMS.

**Result:** a search with one round trip to D1 (`&mode=one`: the first
10 files and their rows in one `db.batch`) takes 43 ms once warm, and
117 to 145 ms for a new visitor. This is faster than the 2 backends with
no server, but it costs a server: the $5 per month of Workers Paid.

| | 1st search, new visitor: median (p90) | 2nd search | Warm: median / p90 / max | D1 SQL time: median / p90 / max |
|---|---|---|---|---|
| D1, 3 steps as the old page | 133 (175) ms | 104 ms | 91 / 105 / 165 ms | 2.5 / 14 / 71 ms |
| D1, one batch (`mode=one`) | 117 to 145 (150 to 175) ms | 66 to 77 ms | 43 / 54 / 114 ms | 0.9 / 3.9 / 69 ms |
| reduck-sqlite reader on S3 | 486 to 520 (840 to 980) ms | 212 to 231 ms | | |
| Static suffix array on S3 | 177 ms | 125 ms | | |

- After 10 min with no request, the first search took 221 ms (3 steps)
  and 232 ms (one batch).
- 0 errors in about 2,000 requests.
- Read replicas: on, but after 17 min D1 still answered all the requests
  from the primary. The Sessions API did not change the time (72 against
  73 ms).
- A Worker placed next to D1 (`placement` hint `azure:westeurope`): 83 ms
  warm instead of 91, but 170 ms for the 1st search instead of 133.

**Cost per month** (`d1/cost.py`, with the measured rows read per search;
prices of 20 November 2026):

| Searches per month | 3 steps | One batch |
|---|---|---|
| 1 k | $5.80 | $5.80 |
| 100 k | $5.80 | $5.80 |
| 1 M | $32.27 | $5.80 |

- $5.80 = $5 of Workers Paid (for the account: the other Workers use it
  too) + $0.80 of storage (6.07 GB; 5 GB included, then $0.75 per GB).
- D1 counts the rows that FTS5 gives back: 51,472 per search with 3
  steps (94 % in step 1, one count per token, which only the page
  needs), 2,963 with one batch. With one batch, the 25 B rows included
  are enough for 8.4 M searches per month.
- Requests (10 M included) and CPU (1.6 ms median per request; 30 M ms
  included) cost nothing at these numbers.
- The new collection in 4 modes would be about 43 GB (scaled from the
  Lakh databases of `sqlite_export.py`): about $34 per month, in 6
  databases, because the octave modes are larger than the 10 GB of a
  D1 database.

**The import (1 h 45 min):**

1. D1 does not let a client write the FTS5 shadow tables (`m_data`,
   `m_idx`: "may not be modified"), with `/query` or with an import. So
   D1 builds the FTS5 index again from the documents.
2. `files`: a SQL file of 327 MB, `wrangler d1 execute --file`: 58 s.
3. FTS5 (`d1/load_fts.py`): 1,100 batches of pitches (gzip) to a route of
   the Worker, which makes the tokens and runs one `INSERT … SELECT FROM
   json_each(?)` per batch: 79 min. One statement per batch, because a
   `db.batch` runs each statement in a savepoint and FTS5 then writes one
   segment per statement.
4. Merge to 1 segment with `('merge', -N)` steps of about 45,000 pages:
   6.3 min. The result is 6.07 GB, as the local file.

**Problems found:**

- D1 binds the JSON numbers as REAL: FTS5 then ignores `rowid = ?` and
  rejects `('automerge', ?)`. 19 batches (41,730 rows) were lost this
  way and loaded again. Write integers in the SQL text.
- A value is at most 8,388,640 bytes: 10 melodies (more than 932,000
  notes) are cut, and 2 of the 190 queries find 1 file fewer.
- `hashsize` of 64 MB gave `SQLITE_NOMEM`; 16 MB works.
- "D1 DB is overloaded" came 25 times during the load and the merge; a
  pause of 2 s between batches stopped most of them.

## Commands

```sh
uv run collect/run.py build data/db-lakh --only lakh_clean
uv run bench/fts5.py local data/db-lakh data/fts5-lakh.sqlite
API_KEY=rsk_... uv run bench/fts5.py upload data/db-lakh midi-lakh
API_KEY=rsk_... uv run bench/fts5.py bench data/db-lakh data/fts5-lakh.sqlite midi-lakh -o data/bench/fts5-lakh.json
uv run bench/fts5.py local data/db-all data/fts5-all.sqlite   # 26 min
uv run bench/fts5.py bench data/db-all data/fts5-all.sqlite -o data/bench/fts5-all.json
uv run bench/fts5.py shard data/db-all data/shard     # 4 min
API_KEY=rsk_... uv run bench/fts5.py upload data/shard midi-shard0 -j 8 --no-optimize
API_KEY=rsk_... uv run bench/fts5.py bench data/shard data/shard/fts5.sqlite midi-shard0 -o data/bench/fts5-shard.json
uv run bench/fts5.py queries data/shard data/bench/fts5-shard.json
node bench/reader.mjs --base https://<cloudfront domain> --db <database id> [--read-ahead 0]
```

Static suffix array:

```sh
uv run what-the-midi static data/shard data/static/shard-l4k --names-from data/db-all/part-000   # 65 s
node bench/static.mjs --dir data/static/shard-l4k --run check
node bench/static.mjs --dir data/static/shard-l4k --run visitors --out data/bench/static/dir-l4k.json
node bench/static.mjs --dir data/static/shard-l4k --run queries --out data/bench/static/dir-l4k-queries.json
aws s3 sync data/static/shard-l4k s3://<bucket>/static/v1/shard-l4k
node bench/static.mjs --s3 <bucket> --region eu-west-3 --prefix static/v1/shard-l4k --run visitors

# the full collection
uv run what-the-midi static data/db-all data/static/all-l4k --root-max 2048   # 8 min, 26 GB of RAM
uv run bench/fts5.py queries data/db-all data/bench/fts5-all.json -o data/bench/all-queries.json
node bench/static.mjs --dir data/static/all-l4k --run check --queries data/bench/all-queries.json
aws s3 sync data/static/all-l4k s3://<bucket>/static/v1/all-l4k
node bench/static.mjs --s3 <bucket> --region eu-west-3 --prefix static/v1/all-l4k --run visitors --queries data/bench/all-queries.json
sqlite-convert -db data/fts5-all.sqlite -to s3://<bucket> -region eu-west-3 -id all-f16 -preset reader -optimize=false
node bench/cold.mjs --s3 <bucket> --region eu-west-3 --db all-f16 --range-gets --warm-tokens [--zstd native] --queries data/bench/all-queries.json
uv run demo/sqlite-s3/build_db.py data/db-all data/demo-all.sqlite   # 35 min
sqlite-convert -db data/demo-all.sqlite -to s3://<bucket> -region eu-west-3 -id what-the-midi-all -preset reader -optimize=false
node bench/cold.mjs --base https://<bucket>.s3.eu-west-3.amazonaws.com --db what-the-midi-all --range-gets --warm-tokens [--zstd native] --queries data/bench/all-queries.json
```

Version 2 on S3, the search of the page (`<host>`: the host of the bucket):

```sh
uv run what-the-midi static data/db-all data/static/all --upload s3://<bucket>/static/v2/all   # 3.9 h
uv run what-the-midi sqlite data/db-all data/sqlite-all --name what-the-midi-all
sqlite-convert -db data/sqlite-all/what-the-midi-all-exact.sqlite -to s3://<bucket> -region eu-west-3 -id what-the-midi-all-exact -preset reader -optimize=false   # each database
uv run what-the-midi serve data/db-all
node bench/parity.mjs --server http://127.0.0.1:8765 --static https://<host>/static/v2/all --sqlite https://<host> --db what-the-midi-all
node bench/visitor.mjs --server http://127.0.0.1:8765 --static https://<host>/static/v2/all --sqlite https://<host> --db what-the-midi-all --out bench/results/visitor-s3-all.json
node bench/first-results.mjs --sqlite https://<host> --db what-the-midi-all --out bench/results/first-results-6note.json
```

Cloudflare D1 (`d1/`; the Worker is deployed with `WRITES = true` and the
secret `LOAD_KEY` for the import, then again without them). The scripts
read the old `data/db-all` and `data/demo-all.sqlite` (exact mode, one
melody per file):

```sh
cd bench/d1/worker && npx wrangler d1 create what-the-midi-all && npx wrangler deploy
D1_URL=https://<worker> LOAD_KEY=... uv run --no-project --with numpy python3 bench/d1/load_fts.py   # 79 min
D1_URL=https://<worker> node bench/d1/bench.mjs --mode one --out bench/d1/results/bench-one.json
python3 bench/d1/cost.py bench/d1/results/bench-one.json 6.07
```

`bench/reader.mjs` needs the reader built in `../reduck-sqlite/reader`
(`npm run build`), and `data/bench/shard-queries.json`: the queries of
`fts5.py` with their number of files, which the script checks.
