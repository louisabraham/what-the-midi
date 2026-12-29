// The 3 search modes, as whatthemidi/index.py:
//
//   exact      pitch
//   octave     pitch, at every shift by whole octaves (octaveShifts()): the
//              intervals of the query stay the same
//   transpose  interval to the next note + 127 (any key, so any octave too)
//
// In "transpose" a melody of n notes has n - 1 values: value i is the
// interval from note i to note i + 1.

export const SEP = 255;
export const MODES = ['exact', 'octave', 'transpose'];

/** The search mode. "Any key" already ignores the octave of the melody. */
export const modeName = (octave, transpose) => (transpose ? 'transpose' : octave ? 'octave' : 'exact');

export const isTranspose = (mode) => mode === 'transpose';

/** The shifts by whole octaves (0 too) that keep the pitches in 0..127. */
export function octaveShifts(values) {
  let lo = 127;
  let hi = 0;
  for (const v of values) {
    lo = Math.min(lo, v);
    hi = Math.max(hi, v);
  }
  const out = [];
  for (let s = -12 * Math.floor(lo / 12); hi + s <= 127; s += 12) out.push(s);
  return out;
}

// Python % is a floor modulo: the result is never negative
export const mod12 = (x) => ((x % 12) + 12) % 12;

/** The values of a sequence of pitches in a mode (a query or a melody). */
export function encode(pitches, mode) {
  const n = pitches.length;
  if (mode === 'exact' || mode === 'octave') return Uint8Array.from(pitches); // "octave": searched at each shift
  if (!isTranspose(mode)) throw new Error(`unknown mode ${mode}`);
  const out = new Uint8Array(Math.max(0, n - 1));
  for (let i = 0; i + 1 < n; i++) out[i] = pitches[i + 1] - pitches[i] + 127;
  return out;
}

/** Start of each match of the query (pitches, at least 2) in a melody (pitches), in a mode. */
export function matchPositions(pitches, query, mode) {
  if (mode === 'exact') return occurrences(Uint8Array.from(pitches), Uint8Array.from(query));
  const found = occurrences(encode(pitches, 'transpose'), encode(query, 'transpose'));
  return mode === 'transpose' ? found : found.filter((i) => mod12(pitches[i] - query[0]) === 0);
}

/** Start of each occurrence of pattern in text (overlapping ones too). */
export function occurrences(text, pattern) {
  const m = pattern.length;
  const out = [];
  if (!m) return out;
  // KMP: the melodies have up to 65,536 notes
  const fail = new Int32Array(m);
  for (let i = 1, k = 0; i < m; i++) {
    while (k && pattern[i] !== pattern[k]) k = fail[k - 1];
    if (pattern[i] === pattern[k]) k++;
    fail[i] = k;
  }
  for (let i = 0, k = 0; i < text.length; i++) {
    while (k && text[i] !== pattern[k]) k = fail[k - 1];
    if (text[i] === pattern[k]) k++;
    if (k === m) {
      out.push(i - m + 1);
      k = fail[k - 1];
    }
  }
  return out;
}
