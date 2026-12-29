// Approximate search, as whatthemidi/approx.py: the query with extra notes
// between its notes (polyphony: another voice under a held melody note), or
// with a few notes missing (a wrong note in the query).
//
// approx.py reads the hits of its seeds in the whole index. A backend on S3
// cannot read that many hits, so the work is cut in 2:
// 1. candidates (core.js): the files that contain the most 4-note pieces of
//    the query, among the pieces found in at most SEED_FILES files;
// 2. alignFile() here, on the melody of each candidate: the regions around
//    the exact pieces of SEED_MIN notes, grouped by transposition, then the
//    dynamic programming of approx.py.

import { encode, isTranspose, mod12, occurrences } from './modes.js';

export const SEED_MIN = 3;
export const MAX_INSERT = 3; // extra notes between 2 consecutive query notes
export const MAX_SKIP = 2; // query notes missing in a row
export const INSERT_COST_BELOW = 0.1;
export const INSERT_COST_ABOVE = 0.4;
export const INSERT_PENALTY_BELOW = 0.2;
export const INSERT_PENALTY_ABOVE = 1.0;
export const SKIP_PENALTY = 4.0;
export const MIN_QUALITY = 0.75;
export const MIN_NOTES = 6; // shorter queries: exact search only
export const MAX_REGIONS = 20; // regions aligned per file
const NEG = -1e9;

export const penalty = (a) =>
  INSERT_PENALTY_BELOW * (a.inserted - a.insertedAbove) + INSERT_PENALTY_ABOVE * a.insertedAbove + SKIP_PENALTY * a.skipped;

/**
 * Best alignment of the query (pitches) in window (pitches), as align() of
 * approx.py: {score, inserted, skipped, matched (indexes in window), above}, or null.
 */
export function align(window, query, shift) {
  const m = query.length;
  const w = window.length;
  const match = (i, j) => window[j] === query[i] + shift;
  // costs[dj][j]: cost of the dj - 1 extra notes between a melody note at j - dj and the next one at j
  const costs = [null, new Float64Array(w)];
  for (let dj = 2; dj <= MAX_INSERT + 1; dj++) {
    const c = new Float64Array(w);
    if (dj < w) {
      for (let t = 1; t < dj; t++) {
        for (let j = 0; j < w - dj; j++) {
          c[j + dj] += window[t + j] < window[j] ? INSERT_COST_BELOW : INSERT_COST_ABOVE;
        }
      }
    }
    costs.push(c);
  }
  const dp = Array.from({ length: m }, () => new Float64Array(w).fill(NEG));
  const backI = Array.from({ length: m }, () => new Int8Array(w));
  const backJ = Array.from({ length: m }, () => new Int8Array(w));
  for (let i = 0; i < m; i++) {
    const best = dp[i];
    for (let j = 0; j < w; j++) if (i <= MAX_SKIP && match(i, j)) best[j] = 1.0 - i;
    for (let di = 1; di <= Math.min(MAX_SKIP + 1, i); di++) {
      const prev = dp[i - di];
      for (let dj = 1; dj <= MAX_INSERT + 1; dj++) {
        if (dj >= w) break;
        for (let j = dj; j < w; j++) {
          const cand = prev[j - dj] + 1.0 - (di - 1) - costs[dj][j];
          if (cand > best[j] && match(i, j)) {
            best[j] = cand;
            backI[i][j] = di;
            backJ[i][j] = dj;
          }
        }
      }
    }
  }
  // end: the last query notes can be missing; on a tie the larger i (Python max of tuples)
  let score = -Infinity;
  let end = -1;
  for (let i = Math.max(0, m - 1 - MAX_SKIP); i < m; i++) {
    let top = NEG;
    for (let j = 0; j < w; j++) if (dp[i][j] > top) top = dp[i][j];
    const s = top - (m - 1 - i);
    if (s >= score) {
      score = s;
      end = i;
    }
  }
  if (score <= NEG / 2) return null;
  let i = end;
  let j = 0;
  for (let k = 1; k < w; k++) if (dp[i][k] > dp[i][j]) j = k;
  const matched = [j];
  let inserted = 0;
  let above = 0;
  let skipped = m - 1 - i;
  for (;;) {
    const di = backI[i][j];
    const dj = backJ[i][j];
    if (di === 0) {
      skipped += i;
      break;
    }
    skipped += di - 1;
    inserted += dj - 1;
    for (let t = j - dj + 1; t < j; t++) if (window[t] >= window[j - dj]) above++;
    i -= di;
    j -= dj;
    matched.push(j);
  }
  return { score, inserted, skipped, matched: matched.reverse(), above };
}

/**
 * The approximate matches of the query (pitches) in one melody (pitches):
 * [{start, notes, quality, inserted, skipped, insertedAbove}] by start.
 */
export function alignFile(pitches, query, octave, transpose) {
  const m = query.length;
  if (m < MIN_NOTES) return [];
  // "octave" and "transpose": seeds of intervals; "octave" keeps the shifts of whole octaves
  const moved = transpose || octave;
  const mode = moved ? 'transpose' : 'exact';
  const text = encode(pitches, mode);
  const q = encode(query, mode);
  const seed = SEED_MIN - (isTranspose(mode) ? 1 : 0); // values of a seed of SEED_MIN notes
  // hits: position in the melody, position in the query, transposition
  const hits = [];
  for (let qi = 0; qi + seed <= q.length; qi++) {
    for (const x of occurrences(text, q.subarray(qi, qi + seed))) {
      const shift = moved ? pitches[x] - query[qi] : 0;
      if (!transpose && mod12(shift) !== 0) continue;
      hits.push({ x, qi, shift });
    }
  }
  hits.sort((a, b) => a.shift - b.shift || a.x - b.x);
  // regions: hits of one transposition close to each other
  const span = m * (MAX_INSERT + 1);
  const regions = [];
  for (const h of hits) {
    const r = regions.at(-1);
    if (r && r.shift === h.shift && h.x - r.last.x <= span) {
      r.last = h;
      r.hits.push(h);
    } else regions.push({ shift: h.shift, first: h, last: h, hits: [h] });
  }
  // evidence: the query notes covered by the seeds of the region
  for (const r of regions) {
    const covered = new Uint8Array(m + 1);
    for (const h of r.hits) covered.fill(1, h.qi, h.qi + SEED_MIN);
    r.coverage = covered.reduce((s, c) => s + c, 0);
  }
  regions.sort((a, b) => b.coverage - a.coverage || a.first.x - b.first.x);
  const out = [];
  for (const r of regions.slice(0, MAX_REGIONS)) {
    if (r.coverage < m * 0.4) break;
    const lo = Math.max(0, r.first.x - r.first.qi * (MAX_INSERT + 1) - 1);
    const hi = Math.min(pitches.length, r.last.x + (m - r.last.qi) * (MAX_INSERT + 1) + 1);
    const a = align(pitches.slice(lo, hi), query, r.shift);
    if (!a) continue;
    const quality = a.score / m;
    if (quality < MIN_QUALITY) continue;
    if (a.inserted === 0 && a.skipped === 0) continue; // an exact match: the exact search has it
    const notes = a.matched.map((j) => lo + j);
    out.push({ start: notes[0], notes, quality, inserted: a.inserted, skipped: a.skipped, insertedAbove: a.above });
  }
  // one alignment per start
  const seen = new Set();
  return out.filter((x) => !seen.has(x.start) && seen.add(x.start)).sort((a, b) => a.start - b.start);
}
