# bench: the suffix array, on a server and on a bucket

The app searches with suffix arrays only: in the memory of a server, or as
a static index that the page reads from a bucket with range GETs.
SQLite FTS5 (local, in the browser, and on Cloudflare D1) was measured in
November 2026 and removed: on the full index it was 13 times slower for
the median query, and 2.3 times slower than the static index for a new
visitor of the page on S3. The code and all the tables are in the git
history (commit `6a2b1b8`).

| File | Measures |
| --- | --- |
| `parity.mjs` | the server and the static index give the same results |
| `visitor.mjs` | a new visitor: open, then 2 searches of the page |
| `first-results.mjs` | the time to the first results on the static index, in the 3 modes |
| `static.mjs` | the count and the first files only, with a network model |

`queries.json`: 190 queries, the 10 tunes of `collect/evaluate.py` and 30
random pieces each of 4, 6, 8, 12, 16 and 32 notes. The page searches
those of 6 notes or more.

```sh
uv run what-the-midi serve data/db-all
node bench/parity.mjs --server http://127.0.0.1:8765 --static data/static-v3-all
node bench/visitor.mjs --server http://127.0.0.1:8765 --static https://<host>/static/v3/all
node bench/first-results.mjs --static https://<host>/static/v3/all
node bench/static.mjs --dir data/static-v3-all --run queries
```

## New visitors, version 2 on S3

22 November 2026, 9.2 M voices, 2.17 G notes, from Paris to eu-west-3.
20 visitors, each a new Node process (empty caches, new connections):
open, then 2 searches of 6 notes or more, with the records of the 10
results (`results/visitor-s3-all.json`).

| Backend | Open | Open + 1st search (p90) | 2nd search (p90) | GETs, bytes per visitor |
| --- | --- | --- | --- | --- |
| Server (on this computer) | 13 ms | 37 ms (59 ms) | 4 ms (99 ms) | 6 requests, 0.86 MB |
| Static index | 210 ms | 1,194 ms (1,373 ms) | 481 ms (756 ms) | 126, 1.5 MB |

- **A round of GETs costs 30 to 90 ms on S3.** A range GET takes about 32
  ms in a region of an object that was read a short time before, and about
  72 ms in a region that was not. The size of the range has almost no
  effect (4 KB: 37 ms, 256 KB: 37 ms). So the design keeps the number of
  rounds small: 2 per search, for any query length or collection size.
- **In a browser,** S3 gives at most 6 connections (HTTP/1.1), so the
  searches with many GETs are slower than in Node. A CDN with HTTP/2
  (CloudFront, R2) removes this limit. Chrome also does the GETs of one file
  one after the other when its cache is on, so the reader uses
  `cache: 'no-store'` for range GETs (see "Hugging Face").
- A public page needs a CORS rule that allows the `Range` header.

## Version 3: 2 trees, compressed nodes, "any octave"

23 November 2026, the same collection (9.2 M voices, 2.17 G notes).

- **"Ignore octave" is now "any octave":** the whole query moves by whole
  octaves, and its intervals do not change (before: each note to its
  pitch class, so C4 E5 G3 matched C E G). "Any key" already finds every
  octave, so the modes are exact, any octave and any key. "Any octave"
  is the search of the exact text once per octave shift: 8 searches for
  the median query, 10 at p90, 11 at most (160 queries of 6 notes or
  more). The shifts run at the same time, so the number of rounds does
  not change: on the static index, 8 leaves and 8 internal nodes instead
  of 1 or 2 of each.
- **Count of files:** a file can have the query at 2 octaves. A sum over
  the shifts counts it twice in 13 of the 160 queries, up to 15 % too
  many. The exact tree of the static index has one more byte per note,
  `dupo`: in the order (pitch class of the first note, intervals), the
  notes in common with the next suffix of the same file. Then the count
  is exact, as with `dup` (`static.octave_dup`, 9 min for the full
  collection). The server takes the union of the file ids of
  the shifts when each shift has at most 10,000 files (the count of the
  page stops at 10,000).
- **Compressed nodes:** each node is compressed with raw deflate
  (`DecompressionStream('deflate-raw')` in a browser, no library), and a
  leaf stores the file id in 3 bytes and the start of the suffix in its
  file (a varint) instead of its position in the whole text. The text
  check of the one key that can be shorter than the query then reads the
  docs entry of the file first (one more round, only for that key). On
  30 parts of the leaves of version 2, the bytes per note:

  | Column | Version 2 | Compressed |
  | --- | --- | --- |
  | position, or start in the file | 4.0 | about 1.5 |
  | file id | 4.0 | about 2.2 |
  | `c`, `len`, `dup` | 3.0 | about 1.3 |
  | key values | 7.0 | about 2.7 |
  | total | 18.0 | 7.7 (zstd), 8.0 (deflate) |

  The keys are long because of copies: a key has 36.8 notes on average
  (38.8 % at the cap of 64), of which 29.6 are the same as in the key
  before. An r-index would not be much smaller: the BWT of the exact text
  has 821 M runs (2.7 notes per run), because the deduplication removed
  the exact copies.

| | Version 2 | Version 3 |
| --- | --- | --- |
| Trees | exact, octave, any key, any key and octave | exact (with `dupo`), any key |
| Per tree | 39.2 to 40.0 GB (18.0 to 18.4 bytes per note) | 19.0 GB and 18.9 GB (8.7 bytes per note) |
| Text, docs, records | 9.0 GB | 4.9 GB: each record compressed alone (records 6.6 GB to 2.6 GB) |
| Total on S3 | 166.7 GB ($4.00 per month) | 42.8 GB ($1.03 per month) |
| Build | 3.9 h with the upload, 44 GB of RAM | 57 min, 47 GB of RAM (the leaves: 5 min per tree) |

With GigaMIDI (29 December 2026: 9.8 M voices, 2.33 G notes): 46.4 GB, 57
min, 47 GB of RAM. The server and the static index gave the same results in
585 searches.

The development collection (`data/db-lakhv`, 86,750 voices, 26.3 M
notes): 459 MB instead of 2,093 MB.

### Speed of version 3

29 December 2026, 9.2 M voices, from S3 (eu-west-3). Each visitor is a new
Node process. The 2 versions take turns on the same queries.

| Mode | Version | Open + 1st search (p90) | GETs, KB of the open and the search |
| --- | --- | --- | --- |
| exact (20 visitors) | 2 | 588 ms (706 ms) | 11, 273 KB |
| exact | 3 | 545 ms (708 ms) | 11, 268 KB |
| any octave (12) | 2 (each note in its pitch class) | 641 ms (697 ms) | 10, 268 KB |
| any octave | 3 (8 to 10 shifts) | 576 ms (625 ms) | 29, 1,480 KB |
| any key (12) | 2 | 596 ms (706 ms) | 9, 265 KB |
| any key | 3 | 584 ms (677 ms) | 9, 187 KB |

The times are to the first results, without the approximate search. Version
3 has the speed of version 2 with a quarter of the storage.

### R2 and a CDN

- **`r2.dev` cannot serve the page.** It limits the rate of the requests and
  answers 429: one search sends 10 to 30 GETs at the same time. It also has
  no cache. A bucket needs its own domain.
- **One GET of 32 KB, one after the other** (40 each, new places in the
  files): S3 89 ms (p90 116 ms), R2 with `r2.dev` 148 ms (p90 390 ms). So R2
  needs the cache of its domain to be as fast as S3.
- **R2 with no cache is about 2 times slower than S3.** The index with
  GigaMIDI (9.8 M voices), new visitors, signed GETs on the S3 address of R2,
  a few minutes after the upload:

  | Mode | Open + 1st search on R2 (p90) | On S3, 9.2 M voices |
  | --- | --- | --- |
  | exact (20 visitors) | 1,267 ms (1,994 ms) | 545 ms (708 ms) |
  | any octave (12) | 1,440 ms (1,748 ms) | 576 ms (625 ms) |
  | any key (12) | 1,259 ms (1,781 ms) | 584 ms (677 ms) |

- **Memory of the reader:** 72 searches (24 queries in the 3 modes, full
  index, Node) kept 1,145 MB, because each key of a node was one array and
  nothing was removed. Now the keys of a node are in one array, and the cache
  keeps 16 MB of the bytes read (`CACHE_BYTES`): 124 MB, for 5% more GETs and
  11% more bytes than with no limit.
- **Not measured:** the cache on a domain. From the Cloudflare docs: the
  free plan caches files of up to 512 MB, and `.bin` files by default. The
  part files are 256 MiB. "Origin Range Requests", a setting in a Cache
  Rule, reads only blocks of 1 MiB from the bucket for a part that is not
  in the cache. "Smart Tiered Cache" adds a second cache near the bucket.

## Hugging Face: a free host

30 December 2026, the small index (lakh_clean: 86,750 melodies, 459 MB) in a
public dataset, `louisabraham/what-the-midi-index-test`. Address of the
index: `https://huggingface.co/datasets/<name>/resolve/main`. Each search is
a new visitor: headless Chrome with an empty profile. Medians (p90):

| Mode | Open + exact results (12 visitors) | With approximate results (4) | GETs |
| --- | --- | --- | --- |
| exact | 559 ms (844 ms) | 1,288 ms (1,322 ms) | 4, then 105 |
| any octave | 847 ms (907 ms) | 1,678 ms (1,729 ms) | 19, then 153 |
| any key | 748 ms (983 ms) | 1,399 ms (1,688 ms) | 5, then 111 |

- **The browser cache made it slow.** With the cache of Chrome on, the
  approximate results took 10 to 18 s: the GETs of one file waited for each
  other. With `cache: 'no-store'`: 1.2 to 1.9 s, the same results.
- **Limit:** 3,000 file GETs per 5 minutes for each IP address, then 429.
  That is about 20 to 28 searches with approximate results.
- The first visitors after the upload waited 3 to 4 s (measured with the
  browser cache on).

The full index (9.8 M melodies, 46.4 GB, 181 files) in
`louisabraham/what-the-midi-index`; upload: 9 minutes. The same test, 12
visitors per mode, open + exact results, medians (p90):

| Mode | New search | The same search again | GETs |
| --- | --- | --- | --- |
| exact | 1,924 ms (2,568 ms) | 972 ms (1,053 ms) | 7 |
| any octave | 2,327 ms (2,914 ms) | 1,322 ms (1,616 ms) | 30 |
| any key | 2,095 ms (2,893 ms) | 1,242 ms (1,670 ms) | 8 |

- **A range that was not read before is slow:** the CDN of Hugging Face gets
  it from its storage first. The first 10 visitors after the upload waited
  3.5 to 7.1 s.
- With approximate results, for searches already done before (4 visitors per
  mode): 3.5 to 3.7 s, 118 to 208 GETs.

### One file, one address

Hugging Face redirects each GET to an address of its CDN (about 0.1 s). The
address is valid for the whole file, for 1 hour, and the GETs on it do not
count in the limit. So the index is one file (`what-the-midi pack`), and the
reader keeps the address after the first GET. The same test, medians (p90):

| Mode | New search | The same search again | With approximate results: new, again (4 visitors) |
| --- | --- | --- | --- |
| exact | 1,329 ms (1,635 ms) | 453 ms (486 ms) | 2,195 ms, 685 ms |
| any octave | 1,441 ms (1,650 ms) | 499 ms (578 ms) | 2,556 ms, 919 ms |
| any key | 1,413 ms (1,766 ms) | 465 ms (506 ms) | 2,604 ms, 1,081 ms |

- 181 files before: 1.9 to 2.3 s for a new search, 1.0 to 1.3 s again.
- A visitor now uses 2 GETs of the limit of 3,000 per 5 minutes: the
  manifest and the first GET of the index.
- When an address fails (too old), the reader asks for a new one.
