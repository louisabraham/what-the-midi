// Ticks to seconds with a tempo map, as ticks_to_seconds() of whatthemidi/midi.py.

export const DEFAULT_MSPQ = 500_000; // microseconds per quarter note = 120 BPM

/** tempo: {ticks, mspq}, the time of each tempo change and the microseconds
 * per quarter note from that time. Returns a function tick -> seconds. */
export function secondsOf(tempo, ppq) {
  const order = tempo.ticks.map((_, i) => i).sort((a, b) => tempo.ticks[a] - tempo.ticks[b] || a - b);
  let tt = order.map((i) => tempo.ticks[i]);
  let mspq = order.map((i) => tempo.mspq[i]);
  if (!tt.length || tt[0] > 0) {
    tt = [0, ...tt];
    mspq = [DEFAULT_MSPQ, ...mspq];
  }
  const perTick = mspq.map((x) => x / ppq / 1e6);
  const start = [0];
  for (let i = 1; i < tt.length; i++) start.push(start[i - 1] + (tt[i] - tt[i - 1]) * perTick[i - 1]);
  return (tick) => {
    // the last change at or before tick (with several at one tick, the last one)
    let lo = 0;
    let hi = tt.length;
    while (hi - lo > 1) {
      const mid = (lo + hi) >> 1;
      if (tt[mid] <= tick) lo = mid;
      else hi = mid;
    }
    return start[lo] + (tick - tt[lo]) * perTick[lo];
  };
}
