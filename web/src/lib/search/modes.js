// The 4 search modes, as encode() of whatthemidi/index.py:
//
//   exact             pitch
//   octave            pitch % 12
//   transpose         interval to the next note + 127
//   transpose_octave  interval to the next note % 12
//
// In the transposition modes a melody of n notes has n - 1 values: value i is
// the interval from note i to note i + 1.

export const SEP = 255;
export const MODES = ['exact', 'octave', 'transpose', 'transpose_octave'];

export const modeName = (octave, transpose) =>
  transpose ? (octave ? 'transpose_octave' : 'transpose') : octave ? 'octave' : 'exact';

export const isTranspose = (mode) => mode.startsWith('transpose');

// Python % is a floor modulo: the result is never negative
export const mod12 = (x) => ((x % 12) + 12) % 12;

/** The values of a sequence of pitches in a mode (a query or a melody). */
export function encode(pitches, mode) {
  const n = pitches.length;
  if (mode === 'exact') return Uint8Array.from(pitches);
  if (mode === 'octave') return Uint8Array.from(pitches, mod12);
  if (!isTranspose(mode)) throw new Error(`unknown mode ${mode}`);
  const out = new Uint8Array(Math.max(0, n - 1));
  for (let i = 0; i + 1 < n; i++) {
    const d = pitches[i + 1] - pitches[i];
    out[i] = mode === 'transpose' ? d + 127 : mod12(d);
  }
  return out;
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
