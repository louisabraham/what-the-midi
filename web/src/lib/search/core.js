// The search of the web app, the same for every backend. A backend gives 4
// primitives (backends/*.js):
//
//   info()                         {name, files, notes}
//   find(mode, patterns, {k})      for each pattern (values of the mode, see
//                                  modes.js): {files, ids}, the number of files
//                                  that contain it and the k smallest file ids
//   find(mode, patterns, {allCap}) ids: all the files, or null when more than allCap
//   families(ids)                  the family of each file (the id of its first member)
//   records(ids)                   {id, name, title, source, copies, versions,
//                                  family, ppq, pitches, ticks, tempo} of each file
//
// File ids are in rank order (copies desc, then versions desc, then name:
// collect/build.py), so the results are the first files that match. Files of
// one family (near copies, excerpts, transposed copies) show as one result.

import { alignFile, MIN_NOTES, penalty } from './approx.js';
import { encode, isTranspose, modeName, occurrences } from './modes.js';
import { secondsOf } from './tempo.js';

export const MAX_NOTES = 64;
export const MIN_QUERY = 6; // shorter queries: the SQLite tokens are 6 notes long (whatthemidi/sqlite_export.py)
export const LIMIT = 10;
export const K = 50; // files asked to find(): enough for LIMIT families
export const FILES_CAP = 10_000; // files counted, at most (SQLite cannot count more fast)
export const CONTEXT = 8; // notes shown before and after a match
export const MAX_POSITIONS = 10; // occurrence times listed per file
export const SEED_FILES = 5_000; // approximate search: pieces in more files are not used
export const CANDIDATES = 50; // approximate search: files aligned (about 2 GETs each on a bucket)

const NAMES = ['C', 'C#', 'D', 'D#', 'E', 'F', 'F#', 'G', 'G#', 'A', 'A#', 'B'];
const nameOf = (p) => `${NAMES[p % 12]}${Math.floor(p / 12) - 1}`;

/** The notes of a file around a match: {match, start, ppq, notes: [{p, tick, sec}]}. */
export function contextOf(record, pos, len, context = CONTEXT, matched = null) {
  const n = record.pitches.length;
  const start = Math.max(0, pos - context);
  const end = Math.min(n, pos + len + context);
  const sec = (record.seconds ??= secondsOf(record.tempo, record.ppq));
  const notes = [];
  for (let i = start; i < end; i++) notes.push({ p: record.pitches[i], tick: record.ticks[i], sec: round(sec(record.ticks[i]), 3) });
  const match = { pos, len };
  if (matched) match.notes = matched.map((x) => x - pos);
  return { match, start, ppq: record.ppq, notes };
}

const round = (x, d) => Math.round(x * 10 ** d) / 10 ** d;

function card(record, positions, len, context, extra = {}) {
  const sec = (record.seconds ??= secondsOf(record.tempo, record.ppq));
  return {
    doc: record.id,
    file: record.name,
    title: record.title,
    label: record.label ?? null,
    source: record.source,
    copies: record.copies,
    versions: record.versions,
    family: record.family,
    occurrences: positions.length,
    positions: positions.slice(0, MAX_POSITIONS).map((pos) => ({ pos, sec: round(sec(record.ticks[pos]), 2) })),
    record,
    ...extra,
  };
}

/** The first file of each family, in order: [{id, similar}] (similar: the other files of its family in ids). */
export function collapse(ids, families, limit) {
  const kept = new Map();
  ids.forEach((id, i) => {
    const f = families[i];
    if (kept.has(f)) kept.get(f).similar++;
    else kept.set(f, { id, similar: 0 });
  });
  return [...kept.values()].slice(0, limit);
}

function check(notes) {
  if (notes.length < MIN_QUERY) throw new Error(`enter at least ${MIN_QUERY} notes`);
  if (notes.length > MAX_NOTES) throw new Error(`at most ${MAX_NOTES} notes`);
}

/**
 * Searches notes (MIDI numbers). Returns the shape of /api/search of the
 * server: {query, files_total, files_exact, files_approximate, results}.
 */
export async function search(backend, { notes, octave = false, transpose = false, limit = LIMIT, context = CONTEXT, approximate = true, candidates = CANDIDATES }) {
  check(notes);
  const started = performance.now();
  const mode = modeName(octave, transpose);
  const values = encode(notes, mode);
  const [found] = await backend.find(mode, [values], { k: K });
  // the families of the first files, `limit` at a time, until `limit` families
  const families = [];
  while (families.length < found.ids.length && new Set(families).size < limit) {
    families.push(...(await backend.families(found.ids.slice(families.length, families.length + limit))));
  }
  const shown = collapse(found.ids.slice(0, families.length), families, limit);
  const records = await backend.records(shown.map((s) => s.id));
  const results = records.map((r, i) => {
    const positions = occurrences(encode(r.pitches, mode), values);
    if (!positions.length) throw new Error(`${backend.id}: file ${r.id} does not contain the query`);
    return { ...card(r, positions, notes.length, context, { similar: shown[i].similar }), ...contextOf(r, positions[0], notes.length, context) };
  });
  const out = {
    query: notes.map((midi) => ({ midi, name: nameOf(midi) })),
    files_total: Math.min(found.files, FILES_CAP),
    files_exact: found.files <= FILES_CAP,
    files_approximate: 0,
    results,
    elapsed_ms: round(performance.now() - started, 1),
  };
  if (!(approximate && found.files < limit && notes.length >= MIN_NOTES)) return out;
  // approximate: 'later' returns the exact results now, and out.more() adds the others
  const more = async () => {
    const found2 = await approximateResults(backend, notes, mode, octave, transpose, new Set(found.ids), context, candidates);
    out.files_approximate = found2.length;
    out.results = [...results, ...found2.slice(0, limit - results.length)];
    out.elapsed_ms = round(performance.now() - started, 1);
    return out;
  };
  if (approximate === 'later') {
    out.more = more;
    return out;
  }
  return more();
}

/**
 * Files with an approximate match and no exact one, best first. Candidates:
 * the files with the rarest 4-note pieces of the query (the sum of
 * log(files / files with the piece)); then alignFile() on each melody.
 */
async function approximateResults(backend, notes, mode, octave, transpose, exclude, context, max = CANDIDATES) {
  const values = encode(notes, mode);
  const w = isTranspose(mode) ? 3 : 4; // values of 4 notes
  const seeds = new Map();
  for (let i = 0; i + w <= values.length; i++) seeds.set(values.subarray(i, i + w).join(','), values.subarray(i, i + w));
  const [found, info] = await Promise.all([backend.find(mode, [...seeds.values()], { allCap: SEED_FILES }), backend.info()]);
  const weight = new Map();
  for (const r of found) {
    for (const id of r.ids ?? []) if (!exclude.has(id)) weight.set(id, (weight.get(id) ?? 0) + Math.log(info.files / r.files));
  }
  const candidates = [...weight].sort((a, b) => b[1] - a[1] || a[0] - b[0]).slice(0, max).map(([id]) => id);
  if (!candidates.length) return [];
  const records = await backend.records(candidates);
  const out = [];
  for (const r of records) {
    const aligned = alignFile(r.pitches, notes, octave, transpose);
    if (!aligned.length) continue;
    const best = aligned.reduce((a, b) => (penalty(b) < penalty(a) ? b : a));
    const len = best.notes.at(-1) - best.notes[0] + 1;
    out.push({
      ...card(r, aligned.map((a) => a.start), len, context),
      ...contextOf(r, best.start, len, context, best.notes),
      approximate: { quality: round(best.quality, 3), inserted: best.inserted, inserted_above: best.insertedAbove, skipped: best.skipped },
      penalty: penalty(best),
    });
  }
  out.sort((a, b) => a.penalty - b.penalty || a.doc - b.doc);
  // one result per family
  const seen = new Set();
  return out.filter((x) => !seen.has(x.family) && seen.add(x.family));
}
