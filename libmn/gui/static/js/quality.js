// The Audio report, one album at a time, on its page in Check quality's place. Nothing is measured here: Tools › Scan
// audio measures every song (the server's audio_scan) and keeps each album's report; this page reads it (GET
// /api/audio/report). An album not scanned yet says so, with Scan this album. The report answers one question, is the
// album damaged? Then, with Settings' Quality check on, what it is made from (decide.album_quality's verdict, one bold line), then at most a few facts a listener
// acts on; under it the chosen song's highest frequency over time (a line), the songs on the left with each one's call,
// and the chosen song's analysis on the right: every measure the scan kept, with the threshold it is read against.

import { api, url, on, waitJob } from "./api.js";
import { h, clear, icon, errorText, toast, withUnits, qualityNote, kHzText, kHz } from "./ui.js";

const LOSSY = new Set(["MP3", "AAC", "OGG", "OPUS"]);
// a song's call (decide.track_verdict) as a word and a dot: [word, dot kind]
// (the codec named only when its frame grid was found: decide.codec_evidence)
const SOURCE_WORD = { aac: "AAC source", vorbis: "Vorbis source", mp3: "MP3 source" }; // short: the song column is narrow
function callWord(call, t) {
  switch (call?.verdict) {
    case "lossy_source":
      return [SOURCE_WORD[call.codec] || "Compressed source", "warn"];
    case "lossy":
      return ["Compressed", ""];
    default:
      return null; // no call: nothing said
  }
}
// the same call, said under the plot, in the words every screen uses (qualityNote in ui.js)
function callNote(r, t) {
  if (LOSSY.has(t.format)) return "Compressed";
  const c = r.call || {};
  return qualityNote({ verdict: c.verdict, cutoff_hz: c.cutoff_hz, codec: c.codec });
}

// what else a listener is told (decide.listener_facts): a word for the song's row, and the sentence for the album
const FACTS = {
  // where and how much
  damaged: {
    word: "Damaged",
    warn: true,
    say: (s, f) => {
      const where = f.where || {},
        at = (p) => st.album.tracks.findIndex((t) => t.path === p);
      const songs = [...(f.songs || [])].sort((a, b) => at(a) - at(b)); // in the album's order, as the list
      if (songs.length > 3 || !songs.some((p) => where[p])) return `Damaged: ${s.name}`;
      return (
        "Damaged: " +
        songs
          .map((p) => {
            const t = st.album.tracks.find((x) => x.path === p);
            return (t?.title || p.split("/").pop()) + (where[p] ? ` · ${where[p]}` : "");
          })
          .join("; ")
      );
    },
  },
  missing: { warn: true, say: (s, f) => f.text },
  speed: { word: "Wrong speed", warn: true, say: (s) => `Wrong speed: ${s.name}` },
  emphasis: { word: "Too bright", warn: true, say: (s) => `Too bright: ${s.name}` },
  inverted: { word: "Out of phase", warn: true, say: (s) => `Out of phase: ${s.name}` },
  clipped: { word: "Clipped", warn: true, say: (s) => `Clipped: ${s.all ? "every song" : s.name}` },
  gaps: { warn: true, say: () => "Gaps between songs that should run together" },
  mono: { say: (s) => `Mono: ${s.all ? s.name.toLowerCase() : s.name}` }, // never a lone "Mono"
};
const FACT_FIRST = ["damaged", "speed", "emphasis", "inverted", "clipped"];

let st = null,
  card = null,
  onDone = () => {};
const els = {};

// a scan finished this album (here or from Tools › Scan audio): read its report again
on("audio-report", (e) => {
  if (st && card?.isConnected && (!e.folder || e.folder === st.album.folder) && !st.scanning) loadReport();
});

/** Fill `el` with the album's Audio report; `done()` is called on Back. */
export function openAudioReport(el, album, done) {
  card = el;
  onDone = done || (() => {});
  st = {
    album,
    index: 0,
    results: {},
    running: false,
    spectrum: {},
    verdict: null,
    report: null,
    scanning: null,
    more: { tracks: {}, album: null, facts: null, running: false },
  };
  render();
  loadReport();
}

// the album's last scan: each song's measurements and call, the album's verdict and the problems found
async function loadReport() {
  const mine = st;
  let r;
  try {
    r = await api("/audio/report", { query: { folder: mine.album.folder } });
  } catch (e) {
    r = { error: errorText(e) };
  }
  if (st !== mine) return;
  mine.report = r;
  mine.results = {};
  if (r.scanned) {
    for (const t of mine.album.tracks) {
      mine.results[t.path] =
        r.tracks?.[t.path] ||
        (LOSSY.has(t.format) ? { call: { verdict: "lossy" } } : r.quality_check ? new Error("Couldn't measure") : {});
    }
    mine.verdict = r.quality?.verdict && r.quality.verdict !== "none" ? r.quality : null;
    const f = r.forensics || {};
    mine.more = { ...mine.more, tracks: f.tracks || {}, album: f.album || null, facts: f.facts || null };
  }
  renderTracks();
  renderSummary();
  renderFacts();
  showTrack();
}

/** Scan this album (the same scan as Tools › Scan audio, on one album), then read its report. */
async function scanThis() {
  const mine = st;
  mine.scanning = { started: true };
  mine.askScan = false;
  renderSummary();
  renderFacts();
  try {
    const { job_id } = await api("/audio/scan", {
      method: "POST",
      body: { folders: [mine.album.folder], force: true },
    });
    await waitJob(job_id, (p) => {
      if (st === mine) {
        mine.scanning = p || mine.scanning;
        renderSummary();
      }
    });
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Couldn't scan it: ${errorText(e)}`, "bad", 8000);
  }
  if (st !== mine) return;
  mine.scanning = null;
  await loadReport();
}

// The page: the songs down the whole left side; on the right the head (verdict, facts), the chosen song's
// highest-frequency line and its analysis.
function render() {
  const al = st.album;
  els.tracks = h("ol.track-list.scroll", { "aria-label": "Songs" });
  els.summary = h("p.q-verdict", { role: "status" });
  els.facts = h("div.q-facts-box", { "aria-label": "Also found" });
  els.plotHead = h("div.q-plot-head");
  els.plot = h("div.spec-box.q-plot");
  els.analysis = h("div.q-analysis");
  const title = al.tracks.find((t) => t.album)?.album || al.folder.split("/").pop();
  clear(
    card,
    h(
      "aside.q-side",
      h("button.tool-link.q-back", { type: "button", onclick: () => onDone(), title: al.folder }, "← ", title),
      h("section.q-tracks", { "aria-label": "Songs" }, h("div.q-label", "Songs"), els.tracks),
    ),
    h(
      "div.q-main",
      h("div.q-head", h("h1.q-title", "Audio report"), els.summary, (els.meta = h("p.q-meta")), els.facts),
      (els.spectro = h(
        "section.q-spectro",
        { "aria-label": "Highest frequency", hidden: true },
        els.plotHead,
        els.plot,
      )),
      h("section.q-analysis-box", { "aria-label": "Analysis" }, els.analysis),
    ),
  );
  renderTracks();
  renderSummary();
  renderFacts();
  showTrack();
}

const pathOf = (i) => st.album.tracks[i]?.path;
const factsOf = (path) => st.more.facts?.tracks?.[path] || [];

function renderTracks() {
  if (!els.tracks?.isConnected) return;
  clear(
    els.tracks,
    ...st.album.tracks.map((t, i) => {
      const r = st.results[t.path];
      let v = r && !(r instanceof Error) ? callWord(LOSSY.has(t.format) ? { verdict: "lossy" } : r.call, t) : null;
      // a fault a listener would act on is the song's word (Damaged before anything; then the call when it's a warning)
      const fact = FACT_FIRST.find((k) => factsOf(t.path).includes(k));
      if (fact && (fact === "damaged" || !v || v[1] !== "warn")) v = [FACTS[fact].word, "warn"];
      return h(
        "li",
        h(
          "button.track-row" + (i === st.index ? ".on" : ""),
          {
            type: "button",
            "aria-current": i === st.index ? "true" : null,
            onclick: () => {
              st.index = i;
              renderTracks();
              showTrack();
            },
          },
          h("span.track-n", (t.disc > 1 ? `${t.disc}-` : "") + (t.track || "–")),
          h("span.ellipsis.grow", t.title || t.path.split("/").pop()),
          h("span.dim.small", fmtFormat(t)),
          // a dot and a word (DESIGN.md §3.6); the word gives way on a narrow list, the dot keeps its name
          v
            ? h(
                "span.track-verdict",
                { title: v[0] },
                h("span.track-dot" + (v[1] ? "." + v[1] : ""), { role: "img", "aria-label": v[0] }),
                h("span.track-word", { "aria-hidden": "true" }, v[0]),
              )
            : r === undefined && st.running
              ? h("span.spinner")
              : null,
        ),
      );
    }),
  );
}

function fmtFormat(t) {
  if (t.bits && t.rate) return withUnits(`${t.format} ${t.bits}/${t.rate / 1000}`);
  if (t.kbps) return withUnits(`${t.format} ${t.kbps}`);
  return t.format || "";
}

// the album's verdict, decided by the server (decide.album_quality: the card, the page and Health check say the same),
// as one bold line in the words every screen uses (qualityNote in ui.js); its number is the songs' own
function verdictWords(q) {
  const tracks = st.album.tracks,
    lossyN = tracks.filter((t) => LOSSY.has(t.format)).length;
  let words = qualityNote({
    verdict: q.verdict,
    cutoff_hz: q.cutoff_hz,
    codec: q.codec,
    compressed: lossyN < tracks.length ? lossyN : 0,
    lossless: tracks.length - lossyN,
  });
  if (!words) return "";
  // the songs with this verdict stop at different places: the range, so no song's own number contradicts it
  const same = (c) => c?.verdict === q.verdict;
  const cuts = Object.values(st.results)
    .filter((r) => r && !(r instanceof Error) && same(r.call))
    .map((r) => r.call?.cutoff_hz)
    .filter(Boolean)
    .map((hz) => (hz / 1000).toFixed(1));
  const lo = Math.min(...cuts),
    hi = Math.max(...cuts);
  if (cuts.length > 1 && lo !== hi)
    words = words.replace(/stops at [\d.]+ kHz/, `stops at ${lo.toFixed(1)}–${hi.toFixed(1)} kHz`);
  // how many of the songs measured carry it, when not all do (the research's "counts, not probabilities")
  return q.songs && q.of && q.songs < q.of && !lossyN ? `${words} · ${q.songs} of ${q.of} songs` : words;
}
// a verdict that is itself a problem: what's under it is "No other problems."
const BAD_VERDICTS = new Set(["lossy_source", "padded"]);

function renderSummary() {
  if (!els.summary) return;
  const r = st.report,
    sc = st.scanning;
  renderMeta();
  if (sc) {
    // this album's songs as they finish, or (a library scan already running) how far it is
    const words =
      sc.folder && sc.folder !== st.album.folder && sc.albums > 1
        ? `Scan audio: ${sc.album} of ${sc.albums} albums done…`
        : sc.songs
          ? `Scanned ${sc.song} of ${sc.songs} songs…`
          : "Scanning…";
    return clear(els.summary, h("span.spinner"), h("b", " " + words));
  }
  if (!r) return clear(els.summary, h("span.spinner"), " Reading the report…");
  if (r.error) return clear(els.summary, h("b", "Couldn't read the report: "), r.error);
  if (!r.scanned) return clear(els.summary, h("b", "Not scanned yet"));
  const words = st.verdict ? verdictWords(st.verdict) : "";
  clear(els.summary, words ? h("b", words) : null); // no call, nothing said
}

// when it was scanned, and whether the files changed since (then Scan again)
function renderMeta() {
  if (!els.meta) return;
  const r = st.report;
  if (!r?.scanned || st.scanning) return clear(els.meta);
  const when = new Date(r.at * 1000).toLocaleDateString([], { dateStyle: "medium" });
  clear(
    els.meta,
    `Scanned ${when}`,
    r.stale
      ? [
          " · Files changed since · ",
          h("button.tool-link", { type: "button", onclick: () => scanThis() }, "Scan again"),
        ]
      : null,
  );
}

// ---- the few facts a listener would act on, under the verdict ------------------------------------------------------
function names(paths) {
  const all = st.album.tracks.length;
  if (paths.length && paths.length === all)
    return { name: all === 1 ? "The song" : `All ${all} songs`, one: all === 1, all: true };
  const titles = paths.map((p) => st.album.tracks.find((t) => t.path === p)?.title || p.split("/").pop());
  return {
    name: titles.length <= 3 ? titles.join(", ").replace(/, ([^,]*)$/, " and $1") : `${titles.length} songs`,
    one: titles.length === 1,
    all: false,
  };
}

function renderFacts() {
  if (!els.facts?.isConnected) return;
  const m = st.more,
    n = st.album.tracks.length,
    done = Object.keys(m.tracks).length;
  if (st.scanning) return clear(els.facts);
  if (st.report && !st.report.scanned && !st.report.error) {
    return clear(
      els.facts,
      h("p.q-facts-note", "Tools › Scan audio measures every album; this one alone:"),
      h("button.btn.secondary.sm", { type: "button", onclick: () => scanThis() }, "Scan this album"),
    );
  }
  if (m.error) return clear(els.facts, h("p.q-facts-note", `Couldn't look for problems: ${m.error}`));
  if (!m.facts) {
    return clear(
      els.facts,
      m.running || st.running
        ? h(
            "p.q-facts-note",
            h("span.spinner"),
            st.running ? " Problems next…" : ` Looking for problems: ${Math.min(done + 1, n)} of ${n}…`,
          )
        : null,
    );
  }
  const facts = m.facts.facts || [];
  if (!facts.length) {
    return clear(
      els.facts,
      h("p.q-facts-note", BAD_VERDICTS.has(st.verdict?.verdict) ? "No other problems." : "No problems found."),
    );
  }
  // Health check's damage check is said at once; the rest follows as the songs are checked
  const looking =
    m.running || st.running
      ? h(
          "p.q-facts-note",
          h("span.spinner"),
          st.running ? " Problems next…" : ` Looking for other problems: ${Math.min(done + 1, n)} of ${n}…`,
        )
      : null;
  clear(
    els.facts,
    h(
      "ul.q-facts-list",
      ...facts.map((f) => {
        const say = FACTS[f.kind];
        if (!say) return null;
        return h(
          "li.q-fact",
          h("span.issue-dot" + (say.warn ? "" : ".plain")),
          h("span.grow", say.say(names(f.songs || []), f)),
        );
      }),
    ),
    looking,
  );
}

// ---- the chosen song's analysis: the call and the measure that decided it, then a few rows, each a quantity, its
// value and, where the term is obscure, what it means. A row about a problem shows only when there is one. Fits under
// the plot without scrolling.
const pct = (v) => `${(v * 100).toFixed(1)} %`;
const dB = (v, unit = "dB") => `${v > 0 ? "+" : v < 0 ? "−" : ""}${Math.abs(v).toFixed(1)} ${unit}`;
const clock = (s) => `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`;
const times = (v) => `${Math.round(v)}×`;
const CODEC_NAMES = {
  flac: "FLAC",
  alac: "ALAC",
  mp3: "MP3",
  aac: "AAC",
  vorbis: "Ogg Vorbis",
  opus: "Opus",
  wavpack: "WavPack",
  ape: "Monkey's Audio",
};

const best = (gs) => (gs || []).reduce((a, b) => (!a || (b.contrast || 0) > (a.contrast || 0) ? b : a), null);

// the measure that decided the call, said with what it means
function basis(r, t, lim) {
  const c = r?.call || {};
  if (LOSSY.has(t.format) || c.verdict === "lossy") {
    return `The file is ${t.format}: compressed by design, so its source isn't measured.`;
  }
  if (!r || r instanceof Error) return "The song couldn't be decoded for measuring.";
  const mp3 = best(r.mp3_grid),
    grid = best((r.grid || []).filter((g) => g.codec === c.codec));
  switch (c.verdict) {
    case "lossy_source":
      if (c.codec === "mp3" && mp3) {
        return (
          `MP3 frame structure found (${times(mp3.contrast)} contrast; real recordings stay under ${times(lim.mp3_grid_firm)}): ` +
          "the audio went through an MP3 encoder before it became this file."
        );
      }
      if (grid) {
        return (
          `${c.codec === "vorbis" ? "Ogg Vorbis" : "AAC"} frame structure found (${times(grid.contrast)} contrast; real ` +
          `recordings stay under ${times(lim.grid_firm)}): the audio went through that encoder before it became this file.`
        );
      }
      return "A compressing codec's frame structure found in the audio.";
    case "unknown":
      return c.why === "quiet" ? "Too short or too quiet to measure." : "No MP3, AAC or Vorbis frame structure found.";
    default:
      return ""; // the quality check is off: nothing measured for it
  }
}

// [quantity, value, what it means, a problem?]
const row = (k, v, note = null, flag = false) => ({ k, v, note, flag });

function renderAnalysis() {
  if (!els.analysis?.isConnected) return;
  const t = st.album.tracks[st.index];
  if (!t || !st.report?.scanned) return clear(els.analysis);
  const r = st.results[t.path],
    rep = st.more.tracks[t.path],
    lim = st.report.limits || {};
  const ok = r && !(r instanceof Error);
  const fx = rep?.facts || {};
  const rows = [];

  const rate = fx.sample_rate || t.rate,
    bits = fx.bits || t.bits,
    kbps = fx.kbps || t.kbps;
  const codec = CODEC_NAMES[fx.codec] || t.format || "";
  rows.push(
    row(
      "Format",
      [
        codec,
        bits && !LOSSY.has(t.format) ? `${bits} bit / ${kHz(rate)} kHz` : rate ? `${kHz(rate)} kHz` : null,
        kbps ? `${kbps} kbps` : null,
      ]
        .filter(Boolean)
        .join(" · "),
      [fx.channels === 1 ? "mono file" : null, fx.duration ? clock(fx.duration) : null].filter(Boolean).join(" · ") ||
        null,
    ),
  );

  if (ok && r.top_hz && r.nyquist_hz) {
    rows.push(row("Highest frequency", kHzText(r.top_hz), `of the ${kHzText(r.nyquist_hz)} the file can hold`));
  }
  // damage, from the scan's damage check (said in words: decide.listener_facts' "where"); the verdict's own measures
  // are the basis above. Nothing else is measured.
  const damaged = (st.more.facts?.facts || []).find((f) => f.kind === "damaged" && (f.songs || []).includes(t.path));
  if (damaged)
    rows.push(
      row("Damaged", damaged.where?.[t.path] || "doesn't decode cleanly", "a player skips the bad frames", true),
    );

  clear(
    els.analysis,
    h("p.qa-basis", basis(r, t, lim)),
    h(
      "dl.qa-grid",
      ...rows.map((x) =>
        h(
          "div.qa-row" + (x.flag ? ".bad" : ""),
          h("dt", x.flag ? h("span.issue-dot") : null, x.k),
          h("dd", h("span.qa-v", x.v), x.note ? h("span.qa-note", x.note) : null),
        ),
      ),
    ),
  );
}

function showTrack() {
  const path = pathOf(st.index);
  if (!path) {
    clear(els.plot, h("div.empty", "No songs to check."));
    return;
  }
  // nothing is measured before a scan: no plot until the album has a report
  if (!st.report?.scanned) {
    if (els.spectro) els.spectro.hidden = true;
    clear(els.plotHead);
    clear(els.plot);
    clear(els.analysis);
    return;
  }
  if (els.spectro) els.spectro.hidden = false;
  const t = st.album.tracks[st.index];
  const r = st.results[path];
  clear(
    els.plotHead,
    h(
      "div.q-song",
      h("b.ellipsis", t.title || path.split("/").pop()),
      h("span.q-call", r instanceof Error ? "Couldn't tell" : r ? callNote(r, t) : ""),
    ),
    h("span.q-legend", "Highest frequency"),
  );
  const canvas = h("canvas", { role: "img", "aria-label": `Highest frequency over time, ${path.split("/").pop()}` });
  const wait = h("div.empty", h("span.spinner"), " Reading the frequencies…");
  clear(els.plot, canvas, wait);
  const draw = (d) => {
    wait.remove();
    // stops watching once the plot has left the page (another song, or back to the album)
    const ro = new ResizeObserver(() => {
      if (!canvas.isConnected) ro.disconnect();
      else drawHighest(canvas, d);
    });
    ro.observe(canvas);
    drawHighest(canvas, d);
  };
  // the route keeps its old name (it served the 3D view too): levels[slice][bin]
  Promise.resolve(st.spectrum[path] || api("/track/spectrum3d", { query: { path, slices: 480, bins: 512 } }))
    .then((d) => {
      st.spectrum[path] = d;
      if (pathOf(st.index) === path && canvas.isConnected) draw(d);
    })
    .catch((e) => {
      if (pathOf(st.index) === path) clear(wait, icon("alert"), `Couldn't read the frequencies: ${errorText(e)}`);
    });
  renderAnalysis();
}

// ---- the plot: time across, 0 Hz to the file's Nyquist frequency up, each moment's highest frequency (its top band
// within 60 dB of that moment's loudest) as one line in the page's ink. Silence (under -75 dB) leaves a gap.
const RANGE_DB = 90; // the levels are 0..1 over -90..0 dB (audio.spectrum3d)
function highest(levels) {
  const peak = Math.max(...levels);
  if (peak < 15 / RANGE_DB) return null; // under -75 dB: silence, no line
  const floor = Math.max(peak - 60 / RANGE_DB, 6 / RANGE_DB);
  for (let b = levels.length - 1; b >= 0; b--) if (levels[b] >= floor) return (b + 1) / levels.length;
  return null;
}

// One shape of scale for every album, stretched between 16 and 24 kHz, where the calls are made, so that part has
// room: [Hz, height] points, straight between them, cut at the file's Nyquist frequency (the plot's top).
const SCALE = [
  [0, 0],
  [16000, 0.28],
  [20000, 0.45],
  [24000, 0.64],
  [48000, 0.86],
  [96000, 1],
];
const Y_TICKS = [0, 10, 16, 20, 24, 48, 96];
function scaleY(hz) {
  const v = Math.max(0, Math.min(hz, 96000));
  for (let i = 1; i < SCALE.length; i++) {
    const [h0, y0] = SCALE[i - 1],
      [h1, y1] = SCALE[i];
    if (v <= h1) return y0 + ((v - h0) / (h1 - h0)) * (y1 - y0);
  }
  return 1;
}

function drawHighest(canvas, d) {
  const dpr = window.devicePixelRatio || 1,
    W = canvas.clientWidth,
    H = canvas.clientHeight;
  if (!W || !H || !d.levels?.length) return;
  canvas.width = W * dpr;
  canvas.height = H * dpr;
  const x = canvas.getContext("2d");
  x.scale(dpr, dpr);
  const ink = getComputedStyle(canvas).color || "rgb(46, 46, 51)";
  const L = 52,
    R = 12,
    T = 8,
    B = 24,
    w = Math.max(10, W - L - R),
    ht = Math.max(10, H - T - B);
  const nyq = d.nyquist_hz,
    top = scaleY(nyq),
    cols = d.levels.length;
  const yOf = (hz) => T + ht - (scaleY(Math.min(hz, nyq)) / top) * ht;

  // kHz up the side to the Nyquist frequency, minutes across the bottom, in the same ink
  x.font = '500 10px "Heros", "Helvetica Neue", Helvetica, Arial, sans-serif';
  x.fillStyle = ink;
  x.strokeStyle = ink;
  x.textAlign = "right";
  x.textBaseline = "middle";
  const ticks = Y_TICKS.filter((k) => k * 1000 < nyq - 1500);
  for (const k of ticks) x.fillText(`${k} kHz`, L - 6, yOf(k * 1000));
  x.fillText(kHzText(nyq), L - 6, T + 4);
  x.globalAlpha = 0.3;
  x.lineWidth = 1;
  x.strokeRect(L + 0.5, T + 0.5, w - 1, ht - 1);
  x.globalAlpha = 1;
  x.textAlign = "center";
  x.textBaseline = "top";
  const tick = [1, 2, 5, 10, 15, 30, 60, 120, 300].find((s) => d.duration / s <= 10) || 600;
  for (let s = 0; s <= d.duration + 0.01; s += tick) {
    x.fillText(
      `${Math.floor(s / 60)}:${String(Math.round(s % 60)).padStart(2, "0")}`,
      L + (s / d.duration) * w,
      T + ht + 6,
    );
  }

  // the highest-frequency line
  const path = new Path2D();
  let pen = false;
  d.levels.forEach((lv, s) => {
    const f = highest(lv);
    if (f == null) {
      pen = false;
      return;
    }
    const px = L + ((s + 0.5) / cols) * w,
      py = yOf(f * nyq);
    if (pen) path.lineTo(px, py);
    else path.moveTo(px, py);
    pen = true;
  });
  x.lineJoin = "round";
  x.strokeStyle = ink;
  x.lineWidth = 1.5;
  x.stroke(path);
}
