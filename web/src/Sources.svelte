<script>
  // the numbers: `uv run collect/run.py report data/db-all`
  import data from './sources.json';

  const fmt = (n) => n.toLocaleString('en');
  const short = (n) =>
    n >= 1e9 ? `${(n / 1e9).toFixed(2)} billion` : n >= 1e6 ? `${(n / 1e6).toFixed(1)} million` : fmt(n);
  const percent = (a, b) => `${Math.round((100 * a) / b)} %`;

  const main = (text) => text.split(' (')[0]; // without the remark in parentheses
  const steps = [
    { n: data.files, unit: 'files read', title: 'Read every file',
      text: 'We read the MIDI files directly from the archives of the collections. A file that the first parser does not accept goes to a second one, which corrects invalid bytes.' },
    { n: data.different_files, unit: 'different files', title: 'Remove the copies',
      text: 'The collections contain each other. Two files with the same bytes (the same MD5 checksum) count as one file. We keep all their names, to choose the best one later.' },
    { n: data.voices, unit: 'voices', title: 'Take one melody per voice',
      text: 'A MIDI file has one track per instrument. For each track we keep the highest note at each moment. We leave out the drums, the bass lines (under C3 on average), and the voices of fewer than 8 notes.' },
    { n: data.melodies, unit: 'different melodies', title: 'Keep each melody once',
      text: 'The same voice is often in many files, with other instruments or another tempo. It becomes one entry, and we count its copies: a melody with many copies is probably a well-known song, so it comes first in the results.' },
    { n: data.families, unit: 'families', title: 'Group the variants',
      text: 'Another key, an excerpt, or a version with a few different notes: these melodies are one family. The results show one line per family.' },
    { n: data.notes, unit: 'notes in the index', title: 'Build the index',
      text: 'All the melodies become one long text of notes, and a second text of the intervals between the notes, to search in any key. A suffix array sorts all the positions of each text. Then a search reads only a few small pieces, for any size of the collection.' },
  ];
</script>

<main>
  <header>
    <p class="back"><a href="./">← Search a melody</a></p>
    <h1>Where the melodies come from</h1>
    <p class="lead">
      What the MIDI searches {short(data.melodies)} melodies. They come from {data.collections.length} public
      collections of MIDI files. This page lists the collections, and says what we did with their files.
    </p>
  </header>

  <section>
    <h2>From files to melodies</h2>
    <ol class="steps">
      {#each steps as s (s.title)}
        <li>
          <p class="count"><strong>{short(s.n)}</strong> {s.unit}</p>
          <div>
            <h3>{s.title}</h3>
            <p>{s.text}</p>
          </div>
        </li>
      {/each}
    </ol>
  </section>

  <section>
    <h2>The collections</h2>
    <p>
      We read them in this order. A melody that is in several collections counts only for the first
      one, so the number of new melodies depends on the order.
    </p>
    <div class="scroll">
      <table>
        <thead>
          <tr><th scope="col">Collection</th><th scope="col" class="num">Files</th>
            <th scope="col" class="num">Already seen</th><th scope="col" class="num">New melodies</th>
            <th scope="col">Licence</th></tr>
        </thead>
        <tbody>
          {#each data.collections as c (c.name)}
            <tr>
              <th scope="row">
                <a href={c.homepage}>{main(c.title)}</a>
                <span>{c.about}{#if c.credit}{' '}Credit: <a href={c.credit_url}>{c.credit}</a>.{/if}</span>
              </th>
              <td class="num">{fmt(c.files)}</td>
              <td class="num">{percent(c.dup_bytes, c.files)}</td>
              <td class="num">{fmt(c.melodies)}</td>
              <td title={c.license}>{main(c.license)}</td>
            </tr>
          {/each}
        </tbody>
        <tfoot>
          <tr><th scope="row">Total</th><td class="num">{fmt(data.files)}</td>
            <td class="num">{percent(data.files - data.different_files, data.files)}</td>
            <td class="num">{fmt(data.melodies)}</td><td></td></tr>
        </tfoot>
      </table>
    </div>
    <p class="note">
      “Already seen”: files with the same bytes as a file read before. {fmt(data.errors)} files have an
      error, and {short(data.short)} files have no voice of 8 notes or more. “Unknown” licence: the
      authors of the collection give none. The rights to each song stay with its authors.
    </p>
  </section>

  <section>
    <h2>Why one melody per voice?</h2>
    <p>
      A simple rule is to keep the highest note of the whole file at each moment. We used it first. But
      a guitar or a piano plays between the notes of the singer, so that line is mostly accompaniment.
      We compared the rules on 4,324 pop songs that have a track with the name “Melody” or “Vocal”:
    </p>
    <dl class="compare">
      <div><dt>Highest note of the whole file</dt><dd>2.4 % <span>of the melody is in the index</span></dd></div>
      <div><dt>One line per voice, without bass</dt><dd>99.9 % <span>of the melody is in the index</span></dd></div>
    </dl>
  </section>

  <section>
    <h2>Names and titles</h2>
    <p>
      Many files have a checksum as their name. We show the best name among all the copies of a file.
      The title comes from the GigaMIDI metadata ({fmt(data.titles)} titles), or from the text in the
      MIDI file. A title can be wrong: we do not correct it.
    </p>
  </section>

  <section>
    <h2>Limits</h2>
    <ul>
      <li>When a tune moves from one instrument to another, the exact search does not find it.</li>
      <li>Two arrangements of one song can stay in two families.</li>
      <li>We keep at most 65,536 notes of a voice.</li>
    </ul>
  </section>
</main>

<style>
  main {
    max-width: 860px;
    margin: 0 auto;
    padding: 24px 16px 64px;
    display: flex;
    flex-direction: column;
    gap: 36px;
  }
  a {
    color: var(--accent);
  }
  .back {
    margin: 0 0 12px;
  }
  h1 {
    margin: 0;
    font-size: 1.8rem;
    line-height: 1.2;
    text-wrap: balance;
  }
  h2 {
    margin: 0 0 8px;
    font-size: 1.25rem;
  }
  p,
  ul {
    margin: 0;
    max-width: 68ch;
  }
  .lead {
    margin-top: 10px;
    font-size: 1.05rem;
    color: var(--muted);
  }
  .steps {
    list-style: none;
    margin: 0;
    padding: 0;
  }
  .steps li {
    display: grid;
    grid-template-columns: 11rem 1fr;
    gap: 4px 24px;
    padding: 14px 0;
    border-top: 1px solid var(--border);
  }
  .count {
    color: var(--muted);
    font-size: 0.9rem;
  }
  .count strong {
    display: block;
    color: var(--text);
    font-size: 1.3rem;
    font-variant-numeric: tabular-nums;
  }
  .steps h3 {
    margin: 0 0 2px;
    font-size: 1rem;
  }
  .scroll {
    margin-top: 14px;
    overflow-x: auto;
  }
  table {
    width: 100%;
    min-width: 640px;
    border-collapse: collapse;
    font-size: 0.92rem;
  }
  th,
  td {
    padding: 9px 12px 9px 0;
    border-bottom: 1px solid var(--border);
    text-align: left;
    vertical-align: top;
  }
  thead th {
    color: var(--muted);
    font-weight: 500;
  }
  tbody th {
    font-weight: 600;
    max-width: 22rem;
  }
  tbody th span {
    display: block;
    color: var(--muted);
    font-weight: 400;
    font-size: 0.85rem;
  }
  tfoot th,
  tfoot td {
    font-weight: 600;
    border-bottom: none;
  }
  .num {
    text-align: right;
    font-variant-numeric: tabular-nums;
    white-space: nowrap;
  }
  .note {
    margin-top: 10px;
    color: var(--muted);
    font-size: 0.85rem;
  }
  .compare {
    display: grid;
    grid-template-columns: repeat(auto-fit, minmax(240px, 1fr));
    gap: 12px;
    margin: 14px 0 0;
  }
  .compare div {
    padding: 14px 16px;
    background: var(--surface);
    border: 1px solid var(--border);
    border-radius: 6px;
  }
  .compare dt {
    color: var(--muted);
    font-size: 0.9rem;
  }
  .compare dd {
    margin: 4px 0 0;
    font-size: 1.3rem;
    font-weight: 600;
  }
  .compare span {
    font-size: 0.9rem;
    font-weight: 400;
  }
  ul {
    padding-left: 1.2rem;
  }
  @media (max-width: 560px) {
    .steps li {
      grid-template-columns: 1fr;
    }
    table {
      min-width: 560px;
    }
    tbody th {
      max-width: 13rem;
    }
  }
</style>
