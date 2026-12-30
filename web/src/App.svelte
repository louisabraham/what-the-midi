<script>
  import { BACKENDS } from './lib/search/backends/index.js';
  import { MIN_QUERY, search } from './lib/search/core.js';
  import { midiToName, parseQuery } from './lib/notes.js';
  import Piano from './lib/Piano.svelte';
  import { playNotes } from './lib/player.js';
  import Result from './lib/Result.svelte';
  import Score from './lib/Score.svelte';

  const EXAMPLES = [
    { label: 'Für Elise', q: 'E5 D#5 E5 D#5 E5 B4 D5 C5 A4', transpose: false },
    { label: 'Ode to Joy (any key)', q: 'E4 E4 F4 G4 G4 F4 E4 D4', transpose: true },
    { label: 'Happy Birthday (any key)', q: 'G4 G4 A4 G4 C5 B4 G4 G4 A4 G4 D5 C5', transpose: true },
  ];

  const url = new URLSearchParams(location.search);
  const remembered = (() => { try { return localStorage.getItem('backend'); } catch { return null; } })();
  let backendId = $state([url.get('backend'), remembered, BACKENDS[0].id].find((b) => BACKENDS.some((x) => x.id === b)));
  let query = $state(url.get('q') ?? '');
  let octave = $state(url.get('octave') === '1');
  let transpose = $state(url.get('transpose') === '1');
  let pianoOctave = $state(4);

  let data = $state(null);
  let error = $state(null);
  let few = $state(0); // the notes of a query shorter than MIN_QUERY
  let loading = $state(false);
  let info = $state(null);
  let opened = $state(null); // {ms} or {error}
  let requestId = 0;

  // one backend per id, opened at its first use: {backend, info, ms}
  const backends = new Map();
  function backendOf(id) {
    if (!backends.has(id)) {
      const t = performance.now();
      const p = BACKENDS.find((b) => b.id === id).load()
        .then(async (backend) => ({ backend, info: await backend.info(), ms: performance.now() - t }));
      p.catch(() => backends.delete(id));
      backends.set(id, p);
    }
    return backends.get(id);
  }

  $effect(() => {
    const id = backendId;
    try { localStorage.setItem('backend', id); } catch { /* private window */ }
    info = opened = null;
    backendOf(id).then(
      (b) => { if (id === backendId) { info = b.info; opened = { ms: b.ms }; } },
      (e) => { if (id === backendId) opened = { error: e.message }; },
    );
  });

  async function run(q, octave, transpose, id) {
    const params = new URLSearchParams();
    if (q.trim()) params.set('q', q.trim());
    if (octave) params.set('octave', '1');
    if (transpose) params.set('transpose', '1');
    if (url.has('backend') || id !== BACKENDS[0].id) params.set('backend', id);
    if (url.has('static')) params.set('static', url.get('static'));
    history.replaceState(null, '', params.size ? `?${params}` : location.pathname);

    const rid = ++requestId;
    if (!q.trim()) {
      data = error = null;
      few = 0;
      return;
    }
    loading = true;
    try {
      const notes = parseQuery(q);
      few = notes.length < MIN_QUERY ? notes.length : 0;
      if (few) {
        data = error = null;
        return;
      }
      const { backend } = await backendOf(id);
      const before = { ...backend.stats };
      const count = (r) => ({
        ...r,
        requests: (backend.stats.requests ?? 0) - (before.requests ?? 0),
        bytes: (backend.stats.bytes ?? 0) - (before.bytes ?? 0),
      });
      // the exact results first; the approximate ones (more GETs) after them
      const result = await search(backend, { notes, octave, transpose, approximate: 'later' });
      if (rid !== requestId) return;
      data = { ...count(result), pending: !!result.more };
      error = null;
      loading = false;
      if (result.more) {
        const full = await result.more();
        if (rid !== requestId) return;
        data = count(full);
      }
    } catch (e) {
      if (rid !== requestId) return;
      error = e;
    } finally {
      if (rid === requestId) loading = false;
    }
  }

  // search 250 ms after the last change
  $effect(() => {
    const args = [query, octave, transpose, backendId];
    const timer = setTimeout(() => run(...args), 250);
    return () => clearTimeout(timer);
  });

  function addNote(midi) {
    query = `${query.trim()} ${midiToName(midi)}`.trim();
  }

  function removeNote() {
    query = query.trim().split(/[\s,;]+/).slice(0, -1).join(' ');
  }

  function example(e) {
    query = e.q;
    transpose = e.transpose;
    octave = false;
  }

  let queryNotes = $derived(data?.query.map((n) => ({ p: n.midi, tick: 0 })) ?? []);
  const fmt = (n) => n.toLocaleString('en');
  const size = (b) => (b < 1e6 ? `${Math.round(b / 1e3)} KB` : `${(b / 1e6).toFixed(1)} MB`);
</script>

<main>
  <header class="top">
    <h1>What the MIDI</h1>
    <p>
      Search a melody in
      {#if info}{fmt(info.files)} melodies ({fmt(info.notes)} notes) from public MIDI files{:else}a MIDI collection{/if}.
      <a href="sources.html">Where do they come from?</a>
    </p>
    <fieldset class="backends">
      {#if BACKENDS.length > 1}
        <legend>Search on</legend>
        {#each BACKENDS as b (b.id)}
          <label title={b.about}><input type="radio" name="backend" value={b.id} bind:group={backendId} /> {b.label}</label>
        {/each}
      {/if}
      <span class="status" class:error={opened?.error}>
        {#if opened?.error}cannot open: {opened.error}{:else if !opened}opening…{:else if BACKENDS.length > 1}opened in {Math.round(opened.ms)} ms{/if}
      </span>
    </fieldset>
  </header>

  <section class="search">
    <form onsubmit={(e) => { e.preventDefault(); run(query, octave, transpose); }}>
      <label for="q">Notes</label>
      <div class="row">
        <input id="q" type="text" bind:value={query} autocomplete="off" spellcheck="false"
          placeholder="E5 D#5 E5 D#5 E5 B4 D5 C5 A4" aria-invalid={!!error}
          aria-describedby="help" />
        <button type="button" onclick={removeNote} disabled={!query} aria-label="Remove the last note">⌫</button>
        <button type="button" onclick={() => (query = '')} disabled={!query}>Clear</button>
      </div>
      <p id="help" class="help">
        Note names (middle C = C4, sharps C#4, flats Bb3) or MIDI numbers (60).
        Without an octave number, the note closest to the previous one. At least {MIN_QUERY} notes.
      </p>
    </form>

    <Piano onnote={addNote} bind:octave={pianoOctave} />

    <div class="options">
      <label title={transpose ? 'Any key already finds the melody in every octave' : 'The whole melody one or more octaves higher or lower'}>
        <input type="checkbox" bind:checked={octave} disabled={transpose} /> Any octave
      </label>
      <label><input type="checkbox" bind:checked={transpose} /> Any key (transposition)</label>
      <span class="examples">
        Examples:
        {#each EXAMPLES as e (e.label)}
          <button type="button" class="link" onclick={() => example(e)}>{e.label}</button>
        {/each}
      </span>
    </div>

    {#if error}
      <p class="error" role="alert">{error.message}</p>
    {:else if few}
      <p class="help" role="status">At least {MIN_QUERY} notes: {MIN_QUERY - few} more.</p>
    {:else if queryNotes.length}
      <div class="query">
        <Score notes={queryNotes} />
        <button type="button" onclick={() => playNotes(queryNotes.map((n, i) => ({ p: n.p, sec: i * 0.35 })))}>
          ▶ Play the query
        </button>
      </div>
    {/if}
  </section>

  {#if data && !error}
    <section class="results" aria-busy={loading}>
      <p class="summary">
        {#if data.files_total}
          {fmt(data.files_total)}{data.files_exact ? '' : '+'} {data.files_total === 1 ? 'file' : 'files'}
          · {Math.round(data.elapsed_ms)} ms {#if data.requests}· {data.requests} {data.requests === 1 ? 'request' : 'requests'}, {size(data.bytes)}{/if}
          {#if data.files_total > data.results.length}· the {data.results.length} most copied{/if}
          {#if data.files_approximate}· {fmt(data.files_approximate)} approximate{/if}
          {#if data.pending}· looking for approximate matches…{/if}
        {:else if data.pending}
          No exact match · looking for approximate matches…
        {:else if data.files_approximate}
          No exact match · {fmt(data.files_approximate)} approximate {data.files_approximate === 1 ? 'match' : 'matches'}
          (extra notes between your notes, or notes not found)
        {:else}
          No match. Try fewer notes, “Any octave”, or “Any key”.
        {/if}
      </p>
      {#each data.results as result (result.doc)}
        <Result {result} />
      {/each}
    </section>
  {/if}
</main>

<style>
  main {
    max-width: 860px;
    margin: 0 auto;
    padding: 24px 16px 64px;
    display: flex;
    flex-direction: column;
    gap: 20px;
  }
  .top h1 {
    margin: 0;
    font-size: 1.8rem;
  }
  .top p {
    margin: 4px 0 0;
    color: var(--muted);
  }
  .top a {
    color: var(--accent);
  }
  .search {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  label[for='q'] {
    font-weight: 600;
  }
  .row {
    display: flex;
    gap: 6px;
    margin-top: 6px;
  }
  input[type='text'] {
    flex: 1;
    min-width: 0;
    font: inherit;
    font-size: 1.05rem;
    padding: 8px 10px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--surface);
    color: var(--text);
  }
  input[aria-invalid='true'] {
    border-color: var(--error);
  }
  .row button,
  .query button {
    font: inherit;
    padding: 0 12px;
    border: 1px solid var(--border);
    border-radius: 6px;
    background: var(--surface);
    color: var(--text);
    cursor: pointer;
  }
  .row button:disabled {
    opacity: 0.4;
    cursor: default;
  }
  .help {
    margin: 6px 0 0;
    font-size: 0.85rem;
    color: var(--muted);
  }
  .options {
    display: flex;
    flex-wrap: wrap;
    gap: 8px 20px;
    align-items: center;
  }
  .examples {
    color: var(--muted);
    font-size: 0.9rem;
  }
  .link {
    background: none;
    border: none;
    padding: 0 4px;
    color: var(--accent);
    font: inherit;
    text-decoration: underline;
    cursor: pointer;
  }
  .error {
    margin: 0;
    color: var(--error);
  }
  .query {
    display: flex;
    flex-direction: column;
    gap: 6px;
    align-items: flex-start;
  }
  .query :global(.score) {
    max-width: 100%;
  }
  .query button {
    padding: 6px 12px;
  }
  .results {
    display: flex;
    flex-direction: column;
    gap: 12px;
  }
  .results[aria-busy='true'] {
    opacity: 0.6;
  }
  .summary {
    margin: 0;
    color: var(--muted);
  }
  .backends {
    display: flex;
    flex-wrap: wrap;
    gap: 4px 14px;
    align-items: center;
    border: none;
    margin: 10px 0 0;
    padding: 0;
  }
  .backends legend {
    float: left;
    margin-right: 4px;
    padding: 0;
    color: var(--muted);
  }
  .backends .status {
    color: var(--muted);
    font-size: 0.85rem;
  }
</style>
