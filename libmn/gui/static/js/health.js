// Library Health Check, inside the Library (library.js): the whole library's report, simpler. One summary and a bar,
// then one line per problem: damaged files, wrong extension, unreadable files (must fix), duplicates, missing songs,
// quality verdicts, tags and covers (worth fixing), each with its count and one fix for all of it; Not matched to
// MusicBrainz and Low quality are notes, uncounted. Opened, a line lists its albums with their own fix and Ignore.
// Health check, Organize files and Clean tags are the Tools tab's switch; filing new albums is Add Music › Files. An
// album's Cover section is drawn here too: find a cover in the Cover Art Archive, only when asked.

import { api, url, on, waitJob, jobs, cancelJob } from "./api.js";
import { h, clear, icon, toast, errorText, noFolder, stopButton, fmtBytes, plural } from "./ui.js";
import { askLong, duration, timeLeft, estimates } from "./activity.js";
import { showOrganize } from "./organize.js";
import { showCleanup } from "./cleanup.js";
import { showScan } from "./scan.js";
import { saved, keptFor } from "./tagundo.js";

const state = {
  data: null,
  selected: null,
  musicbrainz: false,
  progress: null,
  plan: null,
  busy: "",
  confirm: "",
  match: {}, // album folder -> Match on MusicBrainz in the report: {busy, meta, matches, picked, preview, error}
  sugg: { items: {}, running: false, done: 0, total: 0 }, // the best match found for each album without IDs (after a check)
  saving: "", // an album whose match is being confirmed, or "all"
  bulk: null, // Confirm all, reviewed before saving: {busy, items: [{folder, meta, diff, error...}], skip: Set}
  covers: {}, // album folder -> {searching, stage, found: {covers, releases, credit}, done: {written, px, embedded, replaced}}
  organize: false, // Organize files ("organize") or Clean up ("cleanup") open in the report's place (Tools)
  quality: null, // Check quality open under an album's row: {folder, el} (one element, kept across redraws)
  files: new Set(), // "<line>:<folder>": an album's Details opened on that line
  open: new Set(), // the problem lines opened
  coverAll: null, // Find covers for every album on the No cover or Small cover line: {line, busy, items, skip, i}
  mergeAll: null, // Merge every pair on the Two copies line: {busy, plans: [{from, plan, error}], skip}
  sameFiles: false, // the Same file twice line's extra copies being planned or moved to the Trash
  loudnessAll: false, // Even loudness for every album on the No ReplayGain line
  showApproved: false, // the albums approved as they are, listed at the foot (Show)
  approving: "", // an album being approved or unapproved
  approvedToast: null, // the last "Approved … Undo" toast, taken away by Unapprove
};
let coverEl = null,
  reportEl = null,
  hooks = {};
const listeners = new Set();
const changed = () => {
  for (const fn of listeners) fn();
  renderReport();
};

/** hooks: libraryChanged(), editTags(folder), matchTags(folder) (Edit tags with a MusicBrainz search under way; opts as
 *  tagedit.js openTagEditor), coverOf(folder) -> {src, embedded}, analyse(folder), openAlbum(folder), thumb(folder) -> element */
export function mountHealth(opts) {
  hooks = opts || {};
  on("health", () => load());
  on("drive", () => load());
  let quality = null; // Check quality kept a new verdict: the report says it
  on("quality", (e) => {
    if (e.quality?.changed && !quality)
      quality = setTimeout(() => {
        quality = null;
        load();
      }, 500);
  });
  let pending = null; // a match found: the report learns of it, at most every half second
  on("suggestion", () => {
    if (!pending)
      pending = setTimeout(() => {
        pending = null;
        loadSuggestions();
      }, 500);
  });
  on("progress", (e) => {
    if (e.stage === "health" && state.data?.running === e.job_id) {
      state.progress = e;
      changed();
    }
    // the background update (the music folder changed): its count, beside "Updating"
    else if (e.stage === "health" && state.data?.refreshing === e.job_id) {
      state.refresh = e;
      renderReport();
    }
  });
  on("integrity", () => load()); // the damage check started or ended: its files are in the report
}

export function onHealth(fn) {
  listeners.add(fn);
}
export function healthData() {
  return state.data;
}
export function checking() {
  return !!state.data?.running;
}
export function progressText() {
  const p = state.progress;
  return p ? `Checking… ${p.index} of ${p.total}${p.step === "MusicBrainz" ? " · MusicBrainz" : ""}` : "Checking…";
}

export async function loadSuggestions() {
  try {
    state.sugg = await api("/health-check/suggestions");
  } catch {
    /* keep the last */
  }
  renderReport();
}

export async function load() {
  loadSuggestions();
  try {
    state.data = await api("/health-check");
  } catch (e) {
    state.data = { error: errorText(e), albums: [] };
  }
  if (!state.data.running) state.progress = null;
  if (!state.data.refreshing) state.refresh = null;
  changed();
  if (state.selected) select(state.selected, coverEl, true);
}

/* * Health check (above the albums): the library's report on the right. A check never starts by itself: it can take
 * minutes on a large library, so Check library asks first. */
export function showReport(el) {
  reportEl = el;
  renderReport();
}

/* * The confirmation before a check: what it does and how long it may take, with the damage check as a tick, then Check library or Not now. */
function askCheck(d) {
  const mb = state.musicbrainz;
  // the estimate is for a first check; albums checked before and unchanged since go much quicker (said below)
  return h(
    "div.report-ask-wrap",
    askLong({
      kind: mb ? "health-mb" : "health",
      title: d.checked ? "Check the library again" : "Check your library",
      what: "Reads every album's tags and files" + (mb ? ", and MusicBrainz at 1 request/s" : "") + ".",
      startLabel: "Check library",
      start: () => {
        state.asking = false;
        run(!d.checked);
      },
      back: d.checked
        ? () => {
            state.asking = false;
            renderReport();
          }
        : null,
    }),
  );
}
export function hideReport() {
  reportEl = null;
  state.organize = false;
}
/** Organize files, in the report's place (after showReport). */
export function openOrganize() {
  openPanel("organize");
}
/** Clean tags, in the report's place (after showReport): where its jobs' strip row leads. */
export function openCleanup() {
  openPanel("cleanup");
}
/** Even loudness, in the report's place. */
export function openLoudness() {
  openPanel("loudness");
}
/** Scan audio, in the report's place. */
export function openScan() {
  openPanel("scan");
}
/** The report itself, from Clean up or Organize files. */
export function openChecks() {
  openPanel(false);
}
/* * The Not matched to MusicBrainz line, opened and in view: where Connections sends albums with no MusicBrainz
 * IDs. */
export function openNotMatched() {
  state.open.add("match");
  openPanel(false);
  if (reportEl) renderReport();
  setTimeout(() => document.querySelector('section[data-line="match"]')?.scrollIntoView({ block: "start" }), 300);
}
function openPanel(name) {
  if (reportEl) delete reportEl.dataset.organize;
  state.organize = name;
  onTool?.(name || false);
  renderReport();
}

/** Check the library, and with `damage` every file for damage after it (the server's queue runs them in turn, the
 *  activity strip shows both); `quiet` when its result is the page, no toast. */
export async function run(quiet = false, damage = false) {
  try {
    const { job_id } = await api("/health-check/scan", { method: "POST", body: { musicbrainz: state.musicbrainz } });
    state.data = { ...(state.data || {}), running: job_id };
    changed();
    if (damage) checkDamage();
    await waitJob(job_id);
    await load();
    if (!quiet) toast(`Checked: ${tallyWords(tally(state.data.albums || []))}`);
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Check library failed: ${errorText(e)}`, "bad");
    await load();
  }
}

// the listed damaged and misnamed files tested again, only those: one that passes leaves the list
async function recheckDamage() {
  try {
    const { job_id } = await api("/integrity/recheck", { method: "POST" });
    load();
    const r = await waitJob(job_id);
    toast(
      r.passed
        ? `${plural(r.passed, "file")} passed and left the list · ${r.damaged} still damaged`
        : `Still damaged: ${plural(r.damaged, "file")}`,
      r.damaged ? "bad" : "",
    );
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Damage check failed: ${errorText(e)}`, "bad");
  }
  load();
}

// the damage check (libmn/integrity.py), queued after the library check; what it finds is in the report's groups
async function checkDamage() {
  try {
    const { job_id } = await api("/integrity/check", { method: "POST" });
    load();
    const r = await waitJob(job_id);
    const found = r.damaged ? `${r.damaged} damaged file${r.damaged === 1 ? "" : "s"}` : "";
    toast(
      r.stopped
        ? `Damage check stopped: ${r.checked} of ${r.files} files${found ? ` · ${found}` : ""}`
        : found
          ? `Damage check: ${found}`
          : `Damage check: ${r.files} FLAC files, none damaged`,
      found ? "bad" : "",
    );
  } catch (e) {
    if (String(e.message) !== "cancelled") toast(`Damage check failed: ${errorText(e)}`, "bad");
  }
  load();
}

/** Show one album's Cover section in `cover`. */
// leaving an album (another album, or another tab) forgets its cover search: coming back shows Find covers again; a
// cover just saved is still said
export function resetCovers() {
  for (const c of Object.values(state.covers)) {
    c.found = null;
    c.page = 0;
  }
}

export function select(folder, cover, keep) {
  coverEl = cover;
  if (state.selected !== folder || !keep) state.confirm = "";
  state.selected = folder;
  renderRight();
}

function renderRight() {
  if (coverEl?.isConnected) renderCover();
}

const noMB = (a, f) => f.kind === "tags" && f.severity === "bad" && !a.mb_ids;

// finding another cover, in one row with the album's colours under its cover: a small Find more covers button; a cover
// found shows in the big cover's place (hooks.preview), with its previous, Use and next here in the button's place,
// then, small, which pressing it is, "n of m" and the Cover Art Archive. Once found there's no searching again on the
// same visit: leaving the album resets it, and the big cover is its own again.
function renderCover() {
  const folder = state.selected;
  const current = hooks.coverOf ? hooks.coverOf(folder) : null;
  const c = state.covers[folder] || {};
  const found = c.found?.covers || [];
  const at = Math.min(c.page || 0, Math.max(0, found.length - 1)),
    o = found[at];
  // previous and next sit on the big cover itself
  const go = (to) => {
    state.covers[folder].page = to;
    state.confirm = "";
    renderRight();
  };
  hooks.preview?.(
    folder,
    o
      ? {
          src: url(`/covers/image/${o.id}`),
          alt: `Cover of ${o.title}`,
          title: [o.title, o.artist, o.label, o.catalog, o.comment].filter(Boolean).join(" · "),
          prev: at > 0 ? () => go(at - 1) : null,
          next: at < found.length - 1 ? () => go(at + 1) : null,
          // the × closes the search: the album's own cover and Find more covers again
          close: () => {
            c.found = null;
            c.page = 0;
            state.confirm = "";
            renderRight();
          },
        }
      : null,
  );
  const what = o
    ? (o.exact ? "Your release · " : "") +
      [o.date && o.date.slice(0, 4), o.country, o.formats, o.label].filter(Boolean).join(" · ")
    : "";
  // nothing found, or the search failed: said in plain words, with Try again. Upload cover, beside it, takes one from a
  // file.
  const note = c.error
    ? h(
        "p.cover-note",
        { role: "status" },
        c.error,
        " ",
        h("button.btn.ghost.sm", { type: "button", onclick: () => findCovers(folder) }, "Try again"),
      )
    : c.found && !found.length
      ? h("p.cover-note", { role: "status" }, "No covers found.")
      : c.found
        ? h(
            "p.cover-note",
            { title: "Saved to this album's folder only" },
            `${what ? what + " · " : ""}${at + 1} of ${found.length} · `,
            h("a", { href: "https://coverartarchive.org", target: "_blank", rel: "noopener" }, "Cover Art Archive"),
          )
        : null;
  clear(
    coverEl,
    o
      ? coverActs(folder, o, !!current)
      : !c.found && !c.error
        ? h(
            "button.btn.secondary.sm.cover-find",
            {
              type: "button",
              disabled: !!c.searching,
              // while it looks, only "Looking…" in the button, which keeps its size; where it's looking in its tooltip
              onclick: () => findCovers(folder),
              title: c.searching ? `Looking… ${c.stage || "MusicBrainz"}` : "From the Cover Art Archive",
              "aria-label": c.searching ? `Looking for covers: ${c.stage || "MusicBrainz"}` : null,
            },
            c.searching ? h("span.spinner") : icon("search"),
            h("span.btn-label", c.searching ? "Looking…" : "Find covers"),
          )
        : null,
    // a cover from a file on this computer
    !o && !c.searching
      ? h(
          "button.btn.secondary.sm.cover-upload",
          {
            type: "button",
            onclick: () => uploadCover(folder),
            title: "JPEG or PNG; the current cover goes to the Trash",
          },
          icon("upload"),
          h("span.btn-label", "Upload cover"),
        )
      : null,
    note,
    c.done && !o ? coverDone(c.done) : null,
  );
}

// Upload cover: a JPEG or PNG picked on this computer becomes the album's cover; its own goes to the Trash
function uploadCover(folder) {
  const input = h("input", { type: "file", accept: "image/jpeg,image/png" });
  input.onchange = async () => {
    const f = input.files?.[0];
    if (!f) return;
    try {
      const r = await fetch(url("/covers/upload", { folder }), {
        method: "POST",
        headers: { "content-type": f.type || "application/octet-stream" },
        body: f,
      });
      const out = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(out.error || r.statusText);
      toast(`Cover set${out.trash ? "; the old one is in the Trash" : ""}`, "good");
      resetCovers();
      hooks.libraryChanged && hooks.libraryChanged();
    } catch (e) {
      toast(`Couldn't use that image: ${errorText(e)}`, "bad", 8000);
    }
  };
  input.click();
}

// a found cover's Use (Replace, asked first, when the album has one); previous and next are on the big cover
function coverActs(folder, o, has) {
  const key = `cover:${o.id}`,
    asking = state.confirm === key;
  return h(
    "div.cover-acts",
    { role: "group", "aria-label": "Covers found" },
    h(
      "button.btn.sm" + (has && asking ? ".danger" : ".primary"),
      { type: "button", disabled: !!state.busy, onclick: () => (has && !asking ? ask(key) : useCover(folder, o, has)) },
      state.busy === key ? h("span.spinner") : null,
      has && asking ? "Replace" : "Use this cover",
    ),
  );
}

function coverDone(d) {
  const what = [d.px ? `${d.px} px` : "", d.embedded ? `also in ${plural(d.embedded, "song")}` : ""]
    .filter(Boolean)
    .join(" · ");
  return h(
    "span.cover-done",
    icon("check"),
    h("b", d.replaced ? "Cover replaced" : "Cover saved"),
    h("span.muted", what),
  );
}

// replacing a cover asks first: the first click says so, the second replaces (the old one goes to the Trash)
function ask(key) {
  state.confirm = key;
  renderRight();
}

// why a cover search failed, as a person would say it: MusicBrainz busy (503, rate limits) or not reached
function coverError(text) {
  if (/\b(503|502|504|429)\b|busy|rate/i.test(text)) return "MusicBrainz is busy. Try again in a minute.";
  if (/answer|reach|timed? ?out|connect|network|offline/i.test(text)) return "Couldn't reach MusicBrainz.";
  return "Cover search failed. Try again in a minute.";
}

async function findCovers(folder) {
  const c = (state.covers[folder] = {
    ...(state.covers[folder] || {}),
    searching: true,
    stage: "",
    done: null,
    page: 0,
    error: "",
  });
  renderRight();
  try {
    const { job_id } = await api("/covers/find", { method: "POST", body: { folder } });
    c.found = await waitJob(job_id, (e) => {
      if (e.stage !== "covers") return;
      c.stage = e.step === "release" ? `Release ${e.index} of ${e.total}` : "Finding the releases";
      if (state.selected === folder) renderRight();
    });
  } catch (e) {
    c.error = coverError(errorText(e));
  } finally {
    c.searching = false;
    if (state.selected === folder) renderRight();
  }
}

async function useCover(folder, o, replace) {
  state.busy = `cover:${o.id}`;
  state.confirm = "";
  renderRight();
  try {
    const r = await api("/covers/use", { method: "POST", body: { folder, id: o.id, replace } });
    const c = state.covers[folder] || (state.covers[folder] = {});
    c.done = { written: r.written, px: r.px, embedded: r.embedded, replaced: !!r.trash };
    c.found = null; // chosen: the others are no longer offered (Find covers brings them back)
    toast(
      replace
        ? "Cover replaced" + (r.embedded ? ` (and in ${r.embedded} songs)` : "") + "; the old one is in the Trash"
        : `Saved ${r.written} in ${folder}`,
      "good",
      7000,
    );
    hooks.libraryChanged && hooks.libraryChanged();
    await load();
  } catch (e) {
    toast(`Couldn't save the cover: ${errorText(e)}`, "bad");
  } finally {
    state.busy = "";
    renderRight();
  }
}

// ---- the library's report: a summary, the bar and one line per problem ---------------------------------------------
const placed = (a, where) => (a.findings || []).filter((f) => f.place === where);
// Low quality: the quality findings not counted above; Not matched: albums without MusicBrainz IDs a compressed album
// at a good bit rate (256 kbps MP3/AAC) isn't low quality: only low bit rates (severity "bad"), a mixed album and
// lossless below CD are listed
const lowFinding = (f) =>
  f.kind === "low_quality" && f.place === "more" && !(f.severity !== "bad" && f.text.startsWith("Compressed:"));
const lowQuality = (a) => (a.findings || []).some(lowFinding);
const unmatched = (a) => !a.mb_ids && a.track_count;

function renderReport() {
  const el = reportEl;
  if (!el || !el.isConnected) return;
  if (state.organize) {
    // drawn by organize.js or cleanup.js, which keep it up to date
    if (el.dataset.organize !== state.organize) {
      el.dataset.organize = state.organize;
      const show = { organize: showOrganize, cleanup: showCleanup, loudness: showCleanup, scan: showScan }[
        state.organize
      ];
      show(el, {
        back: () => openPanel(false),
        changed: () => {
          hooks.libraryChanged?.();
          load();
        },
      });
    }
    return;
  }
  const d = state.data || {};
  const away = d.root && d.library_ok === false; // the drive is unplugged: the last check is shown as it was
  const again = h(
    "button.btn.secondary.sm",
    {
      type: "button",
      onclick: () => {
        state.asking = true;
        renderReport();
      },
      disabled: !!d.running || away || !d.root || state.asking || !d.checked,
    },
    d.running ? h("span.spinner") : icon("refresh"),
    d.running ? "Checking" : d.checked ? "Check library again" : "Check library",
  );
  const sub = d.checked ? summary(d) : d.running ? "" : away ? "Drive not connected" : "Not checked yet";
  // the summary under the title, the buttons at the right
  const head = h(
    "div.card-head.report-head",
    h(
      "div.report-titles.grow",
      h("h1.report-title", "Check library"),
      h(
        "div.report-sums",
        h(
          "span.card-sub.ellipsis",
          { title: away ? `${d.root} not connected: last check shown` : "" },
          away && d.checked ? `Drive not connected · ${sub}` : sub,
        ),
        d.checked && !d.running && d.damage?.running ? damageLine(d.damage) : null,
      ),
    ), // when it last ran: on its line
    d.refreshing
      ? h(
          "span.card-sub.row",
          { title: "The music folder changed: the albums that changed are checked again" },
          h("span.spinner"),
          state.refresh?.total
            ? `Checking changed albums: ${state.refresh.index} of ${state.refresh.total}`
            : "Checking changed albums",
        )
      : null,
    d.root && d.checked ? again : null,
  ); // before a first check, the ask's own Check library is the one       // no folder: nothing to organize, clean up or check yet
  if (d.error) return clear(el, head, h("div.empty", icon("alert"), h("b", "Couldn't read the report"), d.error));
  if (d.running) {
    const p = state.progress,
      j = liveJob(d.running, p);
    const left = j && p ? timeLeft(j) : null;
    const bar = h(
      "div.progress" + (p?.total ? "" : ".indeterminate"),
      h("i", { style: { width: p?.total ? `${Math.round((100 * p.index) / p.total)}%` : "" } }),
    );
    return clear(
      el,
      head,
      h(
        "div.empty.report-wait",
        h("b", j?.state === "queued" && !p ? "Waiting for the job before it" : progressText()),
        bar,
        left != null ? h("span.small", `${duration(left)} left`) : null,
        j?.state === "queued"
          ? h(
              "button.btn.secondary.sm",
              { type: "button", onclick: () => cancelJob(d.running).catch(() => {}) },
              "Cancel",
            )
          : stopButton(d.running, { stopping: j?.stopping }),
      ),
    );
  }
  if (!d.checked && away)
    return clear(el, head, h("div.empty", icon("alert"), h("b", "Drive not connected"), `Connect ${d.root}.`));
  if (!d.checked && !d.root) return clear(el, head, noFolder());
  if (!d.checked || state.asking) return clear(el, head, askCheck(d));
  const albums = d.albums || [];
  const quality = albums.filter(lowQuality),
    match = albums.filter(unmatched);
  if (
    state.quality &&
    !albums.some((a) => a.folder === state.quality.folder && (a.kinds || []).includes("low_quality"))
  )
    state.quality = null;
  const scrolled = el.querySelector(".report-scroll")?.scrollTop || 0; // a redraw keeps the list where it was
  const approved = d.approved || [];
  about = d.about || {};
  const away2 = new Set(approved.map((a) => a.folder));
  const t = tally(albums, away2),
    fine = t.fine;
  // two folders whose tags give the same album and artist: each row says its folder, so they don't read as one twice
  const seen = new Map();
  for (const a of albums) {
    const k = `${a.album}\u0000${a.artist}`;
    seen.set(k, (seen.get(k) || 0) + 1);
  }
  state.twice = new Set([...seen].filter(([, n]) => n > 1).map(([k]) => k));
  // one scroll for the whole page, its head included; under the head the library as one bar, then one line per problem,
  // each with its count and one fix for all of it
  const lines = problemLines(albums, d, quality, match);
  const needs = lines.some((l) => l.dot !== "ok" && l.dot !== "note");
  clear(
    el,
    h(
      "div.report-scroll.scroll",
      head,
      libraryBar({ severe: t.bad, attention: t.need }, fine),
      h("div.report-lines", ...lines.map((l) => problemLine(l, albums))),
      !needs ? h("div.empty.report-none", icon("check"), h("b", "Nothing needs attention")) : null,
      approvedFoot(fine, approved),
    ),
  );
  if (scrolled) el.querySelector(".report-scroll").scrollTop = scrolled;
}

// ---- one line per problem ---------------------
// Each line is one kind of problem: a dot (red must fix, amber worth fixing, green none found, a ring for a note), its
// name, how many, and one button that fixes every album on it (Rename, Merge all, Find covers for all, Check these files
// again), each change shown before it's saved. Opened, a line lists its albums as the report's rows did: that problem's
// words, Details, the album's own fix and Ignore. An album with two problems is on both lines.
let about = {};
const MISNAMED_RE = /: [\w/-]+ data, \.\w+ name$/;
const EXT = { MP3: "mp3", M4A: "m4a", OGG: "ogg", WAV: "wav", AIFF: "aiff", FLAC: "flac", WV: "wv", APE: "ape" };
// the real format a misnamed file's words name: "Kite Song.flac: MP3 data, .flac name" or "an MP3 named .flac"
const realExt = (t) => {
  const m = /: (\w+) data,|an? (\w+)(?: file)? named/.exec(t || "");
  const f = m && (m[1] || m[2]);
  return f ? EXT[f.toUpperCase()] || f.toLowerCase() : "";
};
const LINES = [
  ["damaged", "bad", "Damaged files"],
  ["misnamed", "bad", "Wrong file extension"],
  ["unreadable", "bad", "Files that can't be read"],
  ["duplicates", "warn", "Two copies of one album"],
  ["samefiles", "warn", "Same file twice"],
  ["missing", "warn", "Missing songs"],
  ["quality", "warn", "Not the quality the files claim"],
  ["tags", "warn", "Tags missing or disagreeing"],
  ["cover", "warn", "No cover"],
  ["small", "warn", "Small cover"],
  ["other", "warn", "Other problems"],
];
const DOT_WORDS = { bad: "must fix", warn: "worth fixing", ok: "none found", note: "note" };
const WORTH_LINE = (f) =>
  f.kind === "duplicates"
    ? "duplicates"
    : f.kind === "missing_tracks"
      ? "missing"
      : f.kind === "tags"
        ? "tags"
        : f.kind === "missing_art"
          ? /^No cover/.test(f.text)
            ? "cover"
            : "small"
          : f.kind === "low_quality"
            ? "quality"
            : "other";

function problemLines(albums, d, quality, match) {
  const rows = {};
  const add = (key, a, found, words) => {
    const have = (rows[key] ||= []).find((r) => r.a === a);
    if (have) {
      have.found.push(...found);
      have.words.push(...words);
    } else rows[key].push({ a, found: [...found], words: [...words] });
  };
  // a folder the report has no row for (a copy, a clipped album checked since) gets one from its path
  const byFolder = new Map(albums.map((a) => [a.folder, a]));
  const albumOf = (folder) => {
    if (!byFolder.has(folder)) {
      const parts = folder === "." ? [] : folder.split("/");
      byFolder.set(folder, {
        folder,
        album: parts[parts.length - 1] || "",
        artist: parts.length > 1 ? parts[0] : "",
        findings: [],
        kinds: [],
        track_count: 1,
        mb_ids: true,
      });
    }
    return byFolder.get(folder);
  };
  // the same file twice (samefiles.py): each extra copy on its folder's row, with the copy that stays
  const sf = d.same_files || {};
  for (const g of sf.groups || [])
    for (const x of g.extra) {
      const i = x.lastIndexOf("/");
      add("samefiles", albumOf(i < 0 ? "." : x.slice(0, i)), [], [`${x.slice(i + 1)}: same as ${g.keep}`]);
    }
  for (const a of albums) {
    if (a.damaged?.length) add("damaged", a, [], damageWords({ damaged: a.damaged }));
    const fixF = placed(a, "fix"),
      misF = fixF.filter((f) => MISNAMED_RE.test(f.text)),
      bad = fixF.filter((f) => !MISNAMED_RE.test(f.text));
    if (misF.length || a.misnamed?.length)
      add("misnamed", a, misF, [...misF.map((f) => f.text), ...(a.misnamed || []).map(misnamedWords)]);
    if (bad.length)
      add(
        "unreadable",
        a,
        bad,
        bad.map((f) => f.text),
      );
    for (const f of placed(a, "worth")) add(WORTH_LINE(f), a, [f], [f.text]);
  }
  const files = (key) =>
    (rows[key] || []).reduce((n, r) => n + (key === "damaged" ? r.a.damaged.length : r.words.length), 0);
  const out = [];
  for (const [key, dot, title] of LINES) {
    const rs = rows[key];
    if (!rs?.length) continue;
    const n = rs.length;
    const count =
      key === "damaged" || key === "misnamed"
        ? plural(files(key), "file")
        : key === "duplicates"
          ? plural(n, "pair")
          : key === "samefiles"
            ? plural(sf.copies || 0, "extra copy", "extra copies")
            : lineCount(rs);
    out.push({
      key,
      dot,
      title,
      count,
      rows: rs,
      batch: batchFor(key, rs, d),
      panel: key === "duplicates" ? mergeAllPanel() : key === "cover" || key === "small" ? coverAllPanel(key) : null,
      sub: key === "samefiles" ? fmtBytes(sf.bytes) : "",
      body:
        key === "damaged"
          ? damageAbout(d)
          : key === "samefiles" && about.same_files
            ? h("p.report-about", about.same_files)
            : null,
    });
  }
  // the damage check with nothing found is a line too, green, so "no damage" is said and not left out
  const g = d.damage || {};
  const when = g.checked_at
    ? `checked ${new Date(g.checked_at * 1000).toLocaleDateString([], { dateStyle: "medium" })}`
    : "";
  const dl = out.find((l) => l.key === "damaged");
  if (dl) dl.sub = g.running ? "checking" : when;
  if (!rows.damaged?.length) {
    // never checked: the check is offered on its own line, with its time on this library
    const never = !g.checked_at && !g.running;
    out.push({
      key: "damage-ok",
      dot: g.checked_at ? "ok" : "note",
      title: "Damaged files",
      rows: [],
      count: g.checked_at ? `0 of ${g.checked || g.files || 0}` : "not checked",
      sub: g.running ? "checking" : when,
      batch: never ? h("button.btn.secondary.sm", { type: "button", onclick: () => openScan() }, "Scan audio…") : null,
    });
  }
  if (match.length)
    out.push({
      key: "match",
      dot: "note",
      title: "Not matched to MusicBrainz",
      count: lineCount(match.map((a) => ({ a }))),
      rows: match.map((a) => ({ a, found: [], words: [] })),
      body: h("div", about.not_matched ? h("p.report-about", about.not_matched) : null, suggestBar(albums)),
    });
  if (quality.length)
    out.push({
      key: "low",
      dot: "note",
      title: "Low quality",
      count: lineCount(quality.map((a) => ({ a }))),
      ignore: true,
      rows: quality.map((a) => ({ a, found: [], words: [] })),
      body: about.low_quality ? h("p.report-about", about.low_quality) : null,
    });
  // clipping, from Scan audio's measure (audio.clipping): a note, as it's how the album was mastered, not a fault to mend
  const clip = (d.clipping?.albums || []).map((c) => ({
    a: albumOf(c.folder),
    found: [],
    words: [`${c.clipped.length} of ${plural(c.measured, "song")} clipped`],
  }));
  if (clip.length)
    out.push({
      key: "clipped",
      dot: "note",
      title: "Clipped",
      count: lineCount(clip),
      ignore: true,
      rows: clip,
      sub: d.clipping.measured ? `of ${d.clipping.measured} scanned` : "",
      body: about.clipping ? h("p.report-about", about.clipping) : null,
    });
  // songs without ReplayGain (health.AlbumHealth.no_replaygain): a note, with Even loudness for all of them
  const rg = albums
    .filter((a) => a.no_replaygain > 0)
    .map((a) => ({
      a,
      found: [],
      words: [`${a.no_replaygain} of ${plural(a.track_count, "song")} without ReplayGain`],
    }));
  if (rg.length)
    out.push({
      key: "replaygain",
      dot: "note",
      title: "No ReplayGain",
      count: lineCount(rg),
      ignore: true,
      rows: rg,
      batch: h(
        "button.btn.secondary.sm",
        { type: "button", disabled: !!state.loudnessAll, onclick: () => loudnessAll(rg) },
        state.loudnessAll ? h("span.spinner") : null,
        rg.length > 1 ? `Even loudness for all ${rg.length}` : "Even loudness",
      ),
      body: about.replaygain ? h("p.report-about", about.replaygain) : null,
    });
  for (const l of out) if (l.dot === "bad" || l.dot === "warn") l.ignore = true;
  return out;
}

// the library as one bar under the head: must fix, worth fixing and fine, in proportion
function libraryBar(c, fine) {
  const bad = c.severe || 0,
    warn = Math.max(0, (c.attention || 0) - bad);
  if (!bad && !warn && !fine) return null;
  const parts = [
    [bad, "bad", "must fix"],
    [warn, "warn", "worth fixing"],
    [fine, "ok", "fine"],
  ].filter(([n]) => n);
  const total = bad + warn + fine;
  // the bar's segments are albums: its legend says so, with each count beside its colour
  return h(
    "div.report-bar-wrap",
    h("div.report-bar", { "aria-hidden": "true" }, ...parts.map(([n, k]) => h(`i.${k}`, { style: { flexGrow: n } }))),
    h(
      "p.report-legend",
      h("span.report-legend-of", `${plural(total, "album")}:`),
      ...parts.map(([n, k, w]) => h("span.report-legend-item", h(`i.${k}`, { "aria-hidden": "true" }), `${n} ${w}`)),
    ),
  );
}

// how the damage check decides, said once inside its line
function damageAbout(d) {
  return about.damage_check ? h("p.report-about", about.damage_check) : null;
}

// a line's one fix for all of its albums, or none where each album needs its own (tags, missing songs, quality)
function batchFor(key, rows, d) {
  const n = rows.length;
  if (key === "damaged") {
    const g = d.damage || {};
    return h(
      "button.btn.secondary.sm",
      {
        type: "button",
        disabled: !!g.running,
        onclick: recheckDamage,
        title: "Tests only the files listed here; one that passes leaves the list",
      },
      g.running ? h("span.spinner") : icon("refresh"),
      "Check these files again",
    );
  }
  if (key === "misnamed") {
    const exts = [...new Set(rows.flatMap((r) => r.words.map(realExt)).filter(Boolean))];
    return h(
      "button.btn.primary.sm",
      { type: "button", disabled: !!state.renaming || !!state.approving, onclick: () => renameAll(rows) },
      state.renaming ? h("span.spinner") : null,
      exts.length === 1
        ? `Rename to .${exts[0]}`
        : `Rename ${plural(
            rows.reduce((k, r) => k + r.words.length, 0),
            "file",
          )}`,
    );
  }
  if (key === "samefiles") {
    const c = d.same_files?.copies || 0;
    return h(
      "button.btn.secondary.sm",
      { type: "button", disabled: !!state.sameFiles || !!state.busy, onclick: sameFilesFix },
      state.sameFiles ? h("span.spinner") : null,
      `Move ${plural(c, "copy", "copies")} to the Trash`,
    );
  }
  if (key === "duplicates") {
    if (state.mergeAll) return null;
    return h(
      "button.btn.secondary.sm",
      { type: "button", disabled: !!state.busy, onclick: () => mergeAllStart(rows) },
      n > 1 ? `Merge all ${n}` : "Review merge",
    );
  }
  if (key === "cover" || key === "small") {
    // albums only: loose songs and folders still to sort have no album to look up
    const albums = rows.filter((r) => isAlbum(r.a) && r.a.folder !== "."),
      n = albums.length;
    if (state.coverAll?.line === key || !n) return null;
    return h(
      "button.btn.secondary.sm",
      { type: "button", disabled: !!state.coverAll, onclick: () => coverAllAsk(key, albums) },
      key === "small"
        ? n > 1
          ? `Find larger covers for all ${n}`
          : "Find a larger cover"
        : n > 1
          ? `Find covers for all ${n}`
          : "Find covers",
    );
  }
  return null;
}

function problemLine(l) {
  const has = l.rows.length > 0,
    open = has && state.open.has(l.key);
  const toggle = () => {
    open ? state.open.delete(l.key) : state.open.add(l.key);
    renderReport();
  };
  const head = h(
    "div.line-head",
    h(
      "button.line-toggle",
      {
        type: "button",
        disabled: !has,
        "aria-expanded": has ? String(open) : null,
        onclick: toggle,
        "aria-label": `${l.title} (${DOT_WORDS[l.dot]}): ${l.count}${l.sub ? `, ${l.sub}` : ""}`,
      },
      has ? icon("chevron") : h("span.line-chev"),
      h("span.issue-dot." + l.dot, { "aria-hidden": "true" }),
      h("span.line-title", l.title),
      h("span.line-n", l.count),
      l.sub ? h("span.line-sub", l.sub) : null,
    ),
    l.batch || null,
  );
  return h(
    "section.report-line" + (open ? ".open" : ""),
    { "data-line": l.key, "aria-label": l.title },
    head,
    open
      ? h(
          "div.line-body",
          l.body || null,
          l.ignore && l.rows.length > 1
            ? h(
                "div.line-tools",
                ignoreAllButton(
                  l.title,
                  l.rows.map((r) => r.a),
                ),
              )
            : null,
          h("ul.report-list", ...l.rows.map((r) => lineRow(r, l))),
        )
      : null,
    l.panel || null,
  );
}

// one album on a line: the line's problem in words, Details, the album's own fix for it, Ignore
function lineRow(r, l) {
  const a = r.a;
  if (l.key === "match") return reportRow(a, "match");
  if (l.key === "low") return reportRow(a, "quality");
  // the red lines' fix is the line's own (Rename, Check these files again); a row there offers none of its own
  const fx = ["damaged", "misnamed", "unreadable"].includes(l.key) ? null : r.found.find(fixable);
  let act = fx ? actionFor(a, fx) : null,
    under = null;
  const dkey = `${l.key}:${a.folder}`,
    open = state.files.has(dkey);
  const own = { ...a, damaged: l.key === "damaged" ? a.damaged : [], misnamed: l.key === "misnamed" ? a.misnamed : [] };
  if (r.found.length || own.damaged?.length || own.misnamed?.length) {
    act = [
      h(
        "button.btn.ghost.sm",
        {
          type: "button",
          "aria-expanded": String(open),
          onclick: () => {
            open ? state.files.delete(dkey) : state.files.add(dkey);
            renderReport();
          },
        },
        open ? "Hide details" : "Details",
      ),
      act,
    ];
    if (open) under = details(own, r.found);
  }
  const plan = l.key === "duplicates" && state.plan?.from === a.folder ? state.plan : null;
  return h(
    "li.report-item",
    h(
      "div.report-row",
      h(
        "button.report-open",
        { type: "button", onclick: () => hooks.openAlbum && hooks.openAlbum(a.folder) },
        hooks.thumb ? hooks.thumb(a.folder) : null,
        h(
          "span.list-main",
          h(
            "span.ellipsis",
            h("b", a.album || a.folder),
            a.artist ? h("span.dim", ` · ${a.artist === "?" ? "No artist" : a.artist}`) : null,
            state.twice?.has(`${a.album}\u0000${a.artist}`)
              ? h("span.dim", ` · ${a.folder === "." ? "music folder" : a.folder}`)
              : null,
          ),
          r.words.length ? h("span.report-prob", { title: r.words.join("\n") }, r.words.join(" · ")) : null,
        ),
      ),
      h("span.report-act", act, approveButton(a)),
    ),
    under,
    plan ? mergePanel(plan) : null,
    l.key === "quality" && state.quality?.folder === a.folder ? state.quality.el : null,
  );
}

// ---- Rename to .mp3: every misnamed file on the line given its real extension, after a yes; Undo names them back ----
async function renameAll(rows) {
  const names = rows.flatMap((r) =>
    r.words.map((w) => {
      const f = w.split(":")[0],
        e = realExt(w);
      return e ? `${f} → ${f.replace(/\.\w+$/, "")}.${e}` : f;
    }),
  );
  if (
    !confirm(
      `Rename ${plural(names.length, "file")}?\n\n${names.slice(0, 8).join("\n")}${names.length > 8 ? `\n+ ${names.length - 8} more` : ""}\n\nThe audio isn't changed.`,
    )
  )
    return;
  state.renaming = true;
  renderReport();
  try {
    const r = await api("/health-check/rename-misnamed", {
      method: "POST",
      body: { folders: rows.map((x) => x.a.folder) },
    });
    const n = r.renamed.length;
    if (n)
      toast(`Renamed ${plural(n, "file")}`, "good", 10000, {
        label: "Undo",
        fn: async () => {
          try {
            const u = await api("/health-check/rename-misnamed/undo", { method: "POST", body: { renamed: r.renamed } });
            toast(`Named back: ${plural(u.renamed.length, "file")}`);
            for (const f of u.failed || []) toast(f, "bad", 8000);
          } catch (e) {
            toast(`Couldn't undo: ${errorText(e)}`, "bad", 8000);
          }
          hooks.libraryChanged && hooks.libraryChanged();
          load();
        },
      });
    for (const f of r.failed || []) toast(f, "bad", 8000);
    if (!n && !(r.failed || []).length) toast("Nothing to rename: each file's name matches what it is");
    hooks.libraryChanged && hooks.libraryChanged();
  } catch (e) {
    toast(`Couldn't rename: ${errorText(e)}`, "bad", 8000);
  }
  state.renaming = false;
  await load();
}

// ---- Same file twice: every extra copy to the Trash after a yes (one copy of each stays); Undo puts them back -------
async function sameFilesFix() {
  state.sameFiles = true;
  renderReport();
  try {
    // planned again now: each copy hashed once more, so a file changed since the check is never moved
    const p = await api("/health-check/same-files/plan", { method: "POST", body: {} });
    if (!p.files) {
      toast("Nothing to move: the copies changed since the check");
      return;
    }
    const names = p.groups.flatMap((g) => g.extra.map((x) => `${x} (kept: ${g.keep})`));
    if (
      !confirm(
        `Move ${plural(p.files, "copy", "copies")} to the Trash (${fmtBytes(p.bytes)})?\n\n${names.slice(0, 8).join("\n")}` +
          `${names.length > 8 ? `\n+ ${names.length - 8} more` : ""}\n\nOne copy of each stays.`,
      )
    )
      return;
    const { job_id } = await api("/health-check/same-files", { method: "POST", body: { token: p.token } });
    const r = await waitJob(job_id);
    for (const n of r.notes || []) toast(n, "bad", 8000);
    if (r.trashed.length)
      toast(`Moved ${plural(r.trashed.length, "copy", "copies")} to the Trash`, "good", 15000, {
        label: "Undo",
        fn: () => undoMerges([r.journal]),
      });
    hooks.libraryChanged && hooks.libraryChanged();
  } catch (e) {
    toast(`Couldn't move the copies: ${errorText(e)}`, "bad", 8000);
  } finally {
    state.sameFiles = false;
    await load();
  }
}

// ---- Even loudness for all: the No ReplayGain line's albums measured and tagged (cleaning.loudness_run, `folders`) ----
async function loudnessAll(rows) {
  const folders = rows.map((r) => r.a.folder);
  const e = await estimates();
  const per = e?.jobs?.loudness?.seconds && e?.library?.albums ? e.jobs.loudness.seconds / e.library.albums : null;
  const time = per ? ` ${duration(per * folders.length).replace(/^./, (c) => c.toUpperCase())}.` : "";
  if (
    !confirm(`Measure ${plural(folders.length, "album")} and add ReplayGain tags?${time}\n\nThe audio isn't changed.`)
  )
    return;
  state.loudnessAll = true;
  renderReport();
  try {
    const { job_id } = await api("/cleanup/loudness", { method: "POST", body: { folders } });
    const r = await waitJob(job_id);
    if (r.measured) toast(`ReplayGain added: ${plural(r.measured, "album")}`, "good");
    for (const f of r.failed || []) toast(`${f.folder}: ${f.reason}`, "bad", 8000);
  } catch (e) {
    toast(`Couldn't add ReplayGain: ${errorText(e)}`, "bad", 8000);
  }
  state.loudnessAll = false;
  await load();
}

// ---- Merge all: each pair's plan side by side, ticked, then merged one after another --------------------------------
async function mergeAllStart(rows) {
  const m = (state.mergeAll = { busy: "plan", plans: [], skip: new Set() });
  state.plan = null;
  renderReport();
  for (const r of rows) {
    const f = r.found.find((x) => x.kind === "duplicates" && fixable(x));
    if (!f) continue;
    const item = { from: r.a.folder, album: r.a.album || r.a.folder };
    try {
      item.plan = await api("/health-check/merge-plan", { method: "POST", body: { folders: f.folders } });
    } catch (e) {
      item.error = errorText(e);
      m.skip.add(item.from);
    }
    if (state.mergeAll !== m) return;
    m.plans.push(item);
    renderReport();
  }
  m.busy = "";
  renderReport();
}

const formats = (xs) => [...new Set(xs)].join(", ");
function mergeAllPanel() {
  const m = state.mergeAll;
  if (!m) return null;
  const n = m.plans.filter((p) => p.plan && !m.skip.has(p.from)).length;
  const row = (p) => {
    const songs = p.plan?.songs || [];
    const trash = songs.reduce((k, s) => k + s.drop.length, 0);
    return h(
      "li",
      h(
        "label.check.merge-all-row",
        h("input", {
          type: "checkbox",
          checked: !m.skip.has(p.from),
          disabled: !p.plan || m.busy === "merge",
          onchange: (e) => {
            e.target.checked ? m.skip.delete(p.from) : m.skip.add(p.from);
            renderReport();
          },
        }),
        h("b.ellipsis", p.album),
        p.error
          ? h("span.dim.small", p.error)
          : [
              h(
                "span.small",
                { title: p.plan.target },
                `Keep ${formats(songs.map((s) => s.keep.format))} in ${p.plan.target}`,
              ),
              h(
                "span.dim.small",
                trash
                  ? `To the Trash: ${plural(trash, "song")} (${formats(songs.flatMap((s) => s.drop.map((x) => x.format)))})`
                  : "Nothing to the Trash",
              ),
            ],
      ),
      p.plan ? mergeFiles(p.plan) : null,
    );
  };
  return h(
    "div.match-panel.merge-all",
    { role: "group", "aria-label": "Merge all" },
    h("ul.bulk-list", ...m.plans.map(row)),
    h(
      "div.row.match-buttons",
      m.busy === "plan"
        ? h("span.dim.small.row", h("span.spinner"), "Planning…")
        : h(
            "span.dim.small",
            "Best copy of each song kept, in its Artist/Album folder; the rest to the Trash. Undo after.",
          ),
      h("span.grow"),
      h(
        "button.btn.secondary.sm",
        {
          type: "button",
          disabled: m.busy === "merge",
          onclick: () => {
            state.mergeAll = null;
            renderReport();
          },
        },
        "Cancel",
      ),
      h(
        "button.btn.primary.sm",
        { type: "button", disabled: !n || !!m.busy, onclick: mergeAll },
        m.busy === "merge" ? h("span.spinner") : icon("check"),
        `Merge ${plural(n, "album")}`,
      ),
    ),
  );
}

async function mergeAll() {
  const m = state.mergeAll;
  m.busy = "merge";
  state.busy = "merge";
  renderReport();
  let done = 0,
    moved = 0,
    trashed = 0;
  const journals = [];
  for (const p of m.plans) {
    if (!p.plan || m.skip.has(p.from)) continue;
    try {
      const { job_id } = await api("/health-check/merge", {
        method: "POST",
        body: { folders: p.plan.folders, token: p.plan.token },
      });
      const r = await waitJob(job_id);
      done++;
      moved += r.moved.length;
      trashed += r.trashed.length;
      journals.push(r.journal);
      for (const n of r.notes || []) toast(n, "bad", 8000);
    } catch (e) {
      toast(`${p.album}: merge failed: ${errorText(e)}`, "bad", 8000);
    }
  }
  if (done)
    toast(
      `Merged ${plural(done, "album")}: ${plural(moved, "file")} moved, ${plural(trashed, "file")} to the Trash`,
      "good",
      15000,
      { label: "Undo", fn: () => undoMerges(journals) },
    );
  state.mergeAll = null;
  state.busy = "";
  hooks.libraryChanged && hooks.libraryChanged();
  await load();
}

// ---- Find covers for all: each album's covers looked for in turn, the first offered in a tile, ticked, then used -------
// first how long it may take, then the search
async function coverAllAsk(line, rows) {
  // two albums of one name are told apart by their folder
  const names = rows.map((r) => r.a.album || r.a.folder);
  const items = rows.map((r, i) => ({
    folder: r.a.folder,
    offers: null,
    at: 0,
    error: "",
    album: names.filter((x) => x === names[i]).length > 1 ? `${names[i]} (${r.a.folder})` : names[i],
  }));
  state.coverAll = { line, busy: "ask", i: 0, job: null, stopped: false, skip: new Set(), items, seconds: null };
  renderReport();
  const e = await estimates();
  if (state.coverAll?.busy === "ask") {
    state.coverAll.seconds = (e?.per_album?.covers || 20) * items.length;
    renderReport();
  }
}

async function coverAllStart() {
  const c = state.coverAll;
  c.busy = "find";
  renderReport();
  for (const it of c.items) {
    if (state.coverAll !== c || c.stopped) break;
    c.i++;
    it.searching = true;
    renderReport();
    // MusicBrainz busy: waits 20 s, then 40 s, and asks again before saying so on the tile
    for (let tries = 0; ; tries++) {
      try {
        const { job_id } = await api("/covers/find", { method: "POST", body: { folder: it.folder } });
        c.job = job_id;
        it.offers = (await waitJob(job_id)).covers || [];
        it.error = "";
      } catch (e) {
        it.offers = [];
        if (String(e.message) === "cancelled") break;
        it.error = coverError(errorText(e));
        if (/busy/.test(it.error) && tries < 2 && !c.stopped && state.coverAll === c) {
          it.offers = null;
          it.waiting = true;
          renderReport();
          await new Promise((ok) => setTimeout(ok, 20000 * (tries + 1)));
          it.waiting = false;
          if (!c.stopped && state.coverAll === c) continue;
        }
      }
      break;
    }
    it.searching = false;
    if (!it.offers.length) c.skip.add(it.folder);
    if (state.coverAll === c) renderReport();
  }
  if (state.coverAll !== c) return;
  c.busy = "";
  c.job = null;
  renderReport();
}

function coverAllPanel(line) {
  const c = state.coverAll;
  if (!c || c.line !== line) return null;
  if (c.busy === "ask") {
    return h(
      "div.match-panel.cover-all",
      { role: "group", "aria-label": "Find covers" },
      h(
        "div.long-ask",
        h("div.long-ask-head", icon("clock"), h("b", `Find covers for ${plural(c.items.length, "album")}?`)),
        h("p", "MusicBrainz and the Cover Art Archive, one album at a time. Nothing is saved until you choose Use."),
        h("p.long-ask-est", c.seconds == null ? "Estimating…" : h("b", `${duration(c.seconds)}.`)),
        h(
          "div.row.long-ask-acts",
          h("button.btn.primary.sm", { type: "button", onclick: coverAllStart }, "Find covers"),
          h(
            "button.btn.secondary.sm",
            {
              type: "button",
              onclick: () => {
                state.coverAll = null;
                renderReport();
              },
            },
            "Not now",
          ),
        ),
      ),
    );
  }
  const ready = c.items.filter((it) => it.offers?.length && !c.skip.has(it.folder)).length;
  const found = c.items.filter((it) => it.offers?.length).length;
  const tile = (it) => {
    const o = it.offers?.[it.at];
    const step = (k) => {
      it.at = Math.max(0, Math.min(it.offers.length - 1, it.at + k));
      renderReport();
    };
    return h(
      "li.cover-all-tile",
      o
        ? h("img", {
            src: url(`/covers/image/${o.id}`),
            alt: `Cover of ${it.album}`,
            loading: "lazy",
            title: [o.title, o.date && o.date.slice(0, 4), o.country, o.label].filter(Boolean).join(" · "),
          })
        : h(
            "div.cover-all-none",
            it.waiting
              ? "MusicBrainz busy · trying again"
              : it.searching
                ? h("span.spinner")
                : it.offers
                  ? it.error || "None found"
                  : "",
          ),
      h(
        "label.check.small",
        h("input", {
          type: "checkbox",
          checked: !!o && !c.skip.has(it.folder),
          disabled: !o || c.busy === "use",
          onchange: (e) => {
            e.target.checked ? c.skip.delete(it.folder) : c.skip.add(it.folder);
            renderReport();
          },
        }),
        h("span.ellipsis", it.album),
      ),
      it.offers?.length > 1
        ? h(
            "span.cover-all-step",
            h(
              "button.btn.ghost.sm",
              {
                type: "button",
                disabled: it.at === 0,
                "aria-label": `Previous cover for ${it.album}`,
                onclick: () => step(-1),
              },
              "‹",
            ),
            h("span.small", `${it.at + 1} of ${it.offers.length}`),
            h(
              "button.btn.ghost.sm",
              {
                type: "button",
                disabled: it.at >= it.offers.length - 1,
                "aria-label": `Next cover for ${it.album}`,
                onclick: () => step(1),
              },
              "›",
            ),
          )
        : null,
    );
  };
  return h(
    "div.match-panel.cover-all",
    { role: "group", "aria-label": "Covers found" },
    h(
      "div.row.match-buttons",
      c.busy === "find"
        ? h("span.dim.small.row", h("span.spinner"), `Looking: ${c.i} of ${c.items.length} · ${found} found`)
        : h(
            "span.dim.small",
            `${found} of ${plural(c.items.length, "album")} found · `,
            h("a", { href: "https://coverartarchive.org", target: "_blank", rel: "noopener" }, "Cover Art Archive"),
          ),
      h("span.grow"),
      h(
        "button.btn.secondary.sm",
        {
          type: "button",
          disabled: c.busy === "use",
          onclick: () => {
            c.stopped = true;
            if (c.job) cancelJob(c.job).catch(() => {});
            state.coverAll = null;
            renderReport();
          },
        },
        c.busy === "find" ? "Stop" : "Cancel",
      ),
      h(
        "button.btn.primary.sm",
        { type: "button", disabled: !ready || c.busy === "use", onclick: useAllCovers },
        c.busy === "use" ? h("span.spinner") : icon("check"),
        `Use ${plural(ready, "cover")}`,
      ),
    ),
    h("ul.cover-all-grid", ...c.items.map(tile)),
  );
}

async function useAllCovers() {
  const c = state.coverAll;
  if (c.job) {
    c.stopped = true;
    cancelJob(c.job).catch(() => {});
  }
  c.busy = "use";
  renderReport();
  let saved = 0;
  for (const it of c.items) {
    const o = it.offers?.[it.at];
    if (!o || c.skip.has(it.folder)) continue;
    try {
      await api("/covers/use", { method: "POST", body: { folder: it.folder, id: o.id, replace: c.line === "small" } });
      saved++;
    } catch (e) {
      toast(`${it.album}: couldn't save the cover: ${errorText(e)}`, "bad", 8000);
    }
  }
  if (saved)
    toast(
      `Saved ${plural(saved, "cover")}${c.line === "small" ? "; the old ones are in the Trash" : ""}`,
      "good",
      7000,
    );
  state.coverAll = null;
  hooks.libraryChanged && hooks.libraryChanged();
  await load();
}

// ---- Tools: the top bar's Tools tab (was Health check) opens on a switch of the three, drawn over the report by
// library.js (`toolsSwitch`); Organize files and Clean tags show in the report's place
export const TOOLS = [
  [false, "Check library"],
  ["scan", "Scan audio"],
  ["cleanup", "Clean tags"],
  ["loudness", "Even loudness"],
  ["organize", "Organize files"],
];
let onTool = null;
/** library.js's switch follows the tool shown (`fn(name)`: false for Health check). */
export function onToolChange(fn) {
  onTool = fn;
}
/** The tool shown: false (Check library), "scan", "cleanup", "loudness" or "organize". */
export function currentTool() {
  return state.organize || false;
}

// the job running now, as the server last said, for the time left (activity.js)
const liveJob = (id, progress) =>
  id && jobs.get(id) ? { ...jobs.get(id), progress: progress || jobs.get(id).progress } : null;

// the damage check's state, under the summary (it was a box of its own): running, when it last ran, or never
function damageLine(g) {
  if (!g) return null;
  const tip = "Each FLAC decoded and compared with its stored checksum";
  if (g.running)
    return h("span.card-sub.report-damage", { title: tip }, h("span.spinner"), "Checking files for damage");
  if (!g.checked_at) return h("span.card-sub.report-damage", { title: tip }, "Damage: not checked");
  const when = new Date(g.checked_at * 1000).toLocaleDateString([], { dateStyle: "medium" });
  return h(
    "span.card-sub.report-damage",
    { title: tip },
    `Damage: checked ${when}` +
      (g.stopped ? ` · ${g.checked} of ${g.files} files` : "") +
      (g.moved ? ` · ${g.moved} moved, not checked` : ""),
  );
}

function summary(d) {
  const c = d.counts || {};
  const when = d.checked_at
    ? new Date(d.checked_at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })
    : "";
  // a stopped check: the albums it reached (and those checked before), the rest waiting for the next check
  const partly = d.stopped && d.total > c.albums ? `Stopped at ${c.albums} of ${d.total} folders` : "";
  return [
    partly,
    tallyWords(tally(d.albums || [], new Set((d.approved || []).map((a) => a.folder)))),
    when && `Checked ${when}`,
  ]
    .filter(Boolean)
    .join(" · ");
}

// albums as Albums lists them (<Artist>/<Album> folders) counted apart from folders still to sort, so Health check's
// numbers are the cards'
const isAlbum = (a) => a.in_layout !== false;
function tally(albums, ignored = new Set()) {
  const own = albums.filter((a) => isAlbum(a) && a.track_count && !ignored.has(a.folder));
  return {
    need: own.filter((a) => a.group).length,
    bad: own.filter((a) => a.group === "fix").length,
    fine: own.filter((a) => !a.group).length,
    toSort: albums.filter((a) => !isAlbum(a) && a.track_count).length,
  };
}
function tallyWords(t) {
  return [
    t.need
      ? `${t.need} album${t.need === 1 ? " needs" : "s need"} attention`
      : t.fine
        ? `All ${plural(t.fine, "album")} fine`
        : "",
    t.toSort ? `${plural(t.toSort, "folder")} to sort` : "",
  ]
    .filter(Boolean)
    .join(" · ");
}
// a line's count: its albums, and the folders not yet in Artist/Album folders apart
function lineCount(rows) {
  const n = rows.filter((r) => isAlbum(r.a)).length,
    u = rows.length - n;
  return [n ? plural(n, "album") : "", u ? `${plural(u, "folder")} to sort` : ""].filter(Boolean).join(", ");
}

// the matches found for albums without MusicBrainz IDs: how far the search is, and Confirm all
const best = (folder) => {
  const x = state.sugg.items?.[folder];
  return x?.status === "done" ? x.best : null;
};
function ready(albums) {
  return albums.filter((a) => !a.mb_ids && best(a.folder));
}

function suggestBar(albums) {
  const unmatchedN = albums.filter((a) => !a.mb_ids).length;
  if (!unmatchedN) return null;
  const g = state.sugg,
    ok = ready(albums);
  // said once here, not on every row: what the search found, or that MusicBrainz couldn't be reached
  const items = Object.values(g.items || {});
  const offline = !ok.length && items.length && items.every((x) => x.status === "error" && unreachable(x.error));
  const status = g.running
    ? h("span.suggest-status", h("span.spinner"), `Finding matches: ${g.done} of ${g.total}`)
    : h(
        "span.suggest-status",
        ok.length
          ? `${ok.length} match${ok.length === 1 ? "" : "es"} found`
          : offline
            ? "Couldn't reach MusicBrainz"
            : "No close matches found",
      );
  // Review all shows every album's changes first (bulkPanel); only Save writes, and the toast after offers Undo
  const all =
    ok.length && !state.bulk
      ? h(
          "button.btn.primary.sm",
          { type: "button", disabled: !!state.saving, onclick: () => reviewAll(ok) },
          icon("check"),
          `Review all ${ok.length}`,
        )
      : null;
  return h(
    "div.note-box.report-lead",
    h(
      "div.grow",
      h("div.suggest-line", status, h("span.grow"), all),
      ok.length ? h("span.card-sub", "Fills titles, year, artist and songs; keeps label and catalogue no.") : null,
      state.bulk ? bulkPanel() : null,
    ),
  );
}
// WavPack, AIFF, WAV, APE: tags flacmn can't write, so no match is offered (retag.read_album's RetagError)
const untaggable = (e) => /whose tags can be edited/.test(e || "");
const unreachable = (e) => /reach|connect|timed? ?out|network|resolve|HTTP|SSL/i.test(e || "");

// another format under a .flac name, tersely (as health.misnamed_text): "Kite Song.flac: MP3 data, .flac name"
const misnamedWords = (x) => {
  const name = x.file.split("/").pop(),
    m = /an? (\S+)(?: file)? named \.(\w+)/.exec(x.detail || "");
  return m ? `${name}: ${m[1]} data, .${m[2]} name` : `${name}: ${x.detail}`;
};
// the damage check's files for one album, tersely: the fact and its number; the names are under Show files
function damageWords(a) {
  const dmg = a.damaged || [];
  // and why: "2 damaged files: corrupt audio, file cut short"
  const why = [...new Set(dmg.map((x) => (x.detail || "").replace(/ at \d+:\d\d$/, "")).filter(Boolean))];
  const n = dmg.length ? plural(dmg.length, "damaged file") + (why.length ? `: ${why.join(", ")}` : "") : "";
  return [n, ...(a.misnamed || []).map(misnamedWords)].filter(Boolean);
}

// ---- a row's Details ----------------------------------------------------------------------------------------------
const clock = (sec) => `${Math.floor(sec / 60)}:${String(Math.floor(sec % 60)).padStart(2, "0")}`;
// one damaged file, measured (integrity.measure), as two plain lines under its name: "Corrupt audio at 0:03, 0:14 and
// 2:28" and "0.57 seconds affected"
const listed = (xs) => (xs.length > 1 ? `${xs.slice(0, -1).join(", ")} and ${xs.at(-1)}` : xs[0]);
function damagedFacts(x) {
  const why = (x.detail || "damaged").replace(/ at \d+:\d\d$/, "");
  const at = x.at?.length
    ? listed(x.at.map(clock).concat(x.more ? [`${x.more} more places`] : []))
    : / at \d+:\d\d$/.test(x.detail || "")
      ? x.detail.split(" at ").pop()
      : "";
  const a = x.affected; // the exact time
  const much = !a ? "" : `${a < 10 ? +a.toFixed(2) : Math.round(a)} seconds affected`;
  const first = at ? `${why} at ${at}` : why;
  return [first[0].toUpperCase() + first.slice(1), much].filter(Boolean);
}
// what it means and what fixes it: two bullets
const say = (means, fix) =>
  h("ul.report-bullets", means ? h("li", means) : null, fix ? h("li", h("b", "Fix: "), fix) : null);

function details(a, found) {
  const dmg = a.damaged || [],
    mis = a.misnamed || [];
  const unplaced = dmg.some((x) => x.at && !x.at.length);
  return h(
    "div.report-details",
    { "aria-label": `Details for ${a.album || a.folder}` },
    dmg.length
      ? h(
          "div.report-detail",
          h("b", plural(dmg.length, "damaged file")),
          h(
            "ul.report-bullets",
            ...dmg.map((x) =>
              h(
                "li",
                h("span.report-file", x.file.split("/").pop()),
                h("ul.report-bullets.report-sub", ...damagedFacts(x).map((t) => h("li", t))),
              ),
            ),
            h("li", about.damaged),
            unplaced ? h("li", about.damaged_unplaced) : null,
            h("li", h("b", "Fix: "), about.damaged_fix),
          ),
        )
      : null,
    mis.length
      ? h(
          "div.report-detail",
          h("b", plural(mis.length, "file") + " in another format"),
          h(
            "ul.report-bullets",
            ...mis.map((x) => h("li", misnamedWords(x))),
            h("li", about.misnamed),
            h("li", h("b", "Fix: "), about.misnamed_fix),
          ),
        )
      : null,
    ...found.map((f) => h("div.report-detail", h("b", f.text), say(f.means, f.fix))),
  );
}

// a finding's fix, in the report's row: one button, only where it fixes that problem: Review merge for two folders of
// one album, Edit tags for a tag problem (a .cue sheet isn't one), Check quality, Find covers
const fixable = (f) =>
  f.kind === "duplicates"
    ? (f.folders?.length || 0) > 1
    : f.kind === "tags"
      ? !/\.cue sheet/.test(f.text)
      : f.kind === "low_quality" || f.kind === "missing_art";
function actionFor(a, f) {
  if (f.kind === "missing_art") return openButton(a, "Find covers");
  if (f.kind === "tags") {
    return h("button.btn.secondary.sm", { type: "button", onclick: () => hooks.editTags(a.folder) }, "Edit tags");
  }
  if (f.kind === "low_quality") {
    // the album's Audio report, on its page
    return h(
      "button.btn.secondary.sm",
      { type: "button", onclick: () => hooks.analyse && hooks.analyse(a.folder) },
      "Audio report",
    );
  }
  if (f.kind === "duplicates") {
    const folders = f.folders?.length ? f.folders : [a.folder];
    const open = state.plan?.from === a.folder;
    return h(
      "button.btn.secondary.sm",
      {
        type: "button",
        disabled: !!state.busy,
        "aria-expanded": String(open),
        onclick: () => (open ? ((state.plan = null), renderReport()) : loadPlan(folders, a.folder)),
      },
      state.busy === "plan" && !open ? h("span.spinner") : null,
      open ? "Close" : "Review merge",
    );
  }
  return null;
}

const openButton = (a, label) =>
  h("button.btn.secondary.sm", { type: "button", onclick: () => hooks.openAlbum && hooks.openAlbum(a.folder) }, label);

function reportRow(a, mode) {
  let words = [],
    act = null,
    under = null,
    shown = [];
  const m = mode === "match" ? state.match[a.folder] : null;
  if (mode === "fix") {
    shown = placed(a, "fix");
    words = [...shown.map((f) => f.text), ...damageWords(a)];
  } else if (mode === "worth") {
    const found = (shown = placed(a, "worth"));
    words = found.map((f) => f.text);
    const pick = (k) => found.find((f) => f.kind === k && fixable(f));
    const main = pick("duplicates") || pick("tags") || pick("low_quality") || pick("missing_art");
    act = main ? actionFor(a, main) : null;
  } else if (mode === "quality") {
    shown = (a.findings || []).filter(lowFinding);
    words = shown.map((f) => f.text);
    // compressed files have nothing more to check: the Audio report is for lossless songs, else no button
    act = a.lossless ? actionFor(a, { kind: "low_quality" }) : null;
  } else {
    act = matchActions(a, m);
  }
  // Details: what each problem on the row means and what fixes it, under the row
  if (mode !== "match" && (shown.length || a.damaged?.length || a.misnamed?.length)) {
    const open = state.files.has(a.folder);
    act = [
      h(
        "button.btn.ghost.sm",
        {
          type: "button",
          "aria-expanded": String(open),
          onclick: () => {
            open ? state.files.delete(a.folder) : state.files.add(a.folder);
            renderReport();
          },
        },
        open ? "Hide details" : "Details",
      ),
      act,
    ];
    if (open) under = details(a, mode === "fix" ? shown : shown.filter((f) => f.means));
  }
  const dupes = mode === "worth" ? placed(a, "worth").find((f) => f.kind === "duplicates" && fixable(f)) : null;
  const plan = dupes && state.plan?.from === a.folder ? state.plan : null;
  // a plain row on the paper, not a band in the album's colour
  return h(
    "li.report-item",
    h(
      "div.report-row",
      h(
        "button.report-open",
        { type: "button", onclick: () => hooks.openAlbum && hooks.openAlbum(a.folder) },
        hooks.thumb ? hooks.thumb(a.folder) : null,
        h(
          "span.list-main",
          h(
            "span.ellipsis",
            h("b", a.album || a.folder),
            a.artist ? h("span.dim", ` · ${a.artist === "?" ? "No artist" : a.artist}`) : null,
            state.twice?.has(`${a.album}\u0000${a.artist}`)
              ? h("span.dim", ` · ${a.folder === "." ? "music folder" : a.folder}`)
              : null,
          ),
          words.length ? h("span.report-prob", { title: words.join("\n") }, words.join(" · ")) : null,
          mode === "match" && !m ? suggestion(a.folder) : null,
        ),
      ),
      h("span.report-act", act, mode === "match" ? null : approveButton(a)),
    ),
    under,
    m ? matchPanel(a, m) : null,
    plan ? mergePanel(plan) : null,
    state.quality?.folder === a.folder && mode !== "match" ? state.quality.el : null,
  );
}

// ---- albums ignored as they are: Ignore on a row takes the album out of every list and count but Not matched, kept by
// the server (approved.json) until its songs change; the foot says how many and Show lists them, each with Show again
async function approve(folder, yes, name = "") {
  state.approving = folder;
  renderReport();
  try {
    await api(yes ? "/health-check/approve" : "/health-check/unapprove", { method: "POST", body: { folder } });
    if (yes && state.quality?.folder === folder) state.quality = null;
    if (yes && state.match[folder]) delete state.match[folder];
    await load();
    state.approvedToast?.remove(); // an earlier "Ignored … Undo" is stale now
    state.approvedToast = null;
    const what = name || folder.split("/").pop();
    if (yes)
      state.approvedToast = toast(`Ignored ${what} until its songs change`, "", 6000, {
        label: "Undo",
        fn: () => approve(folder, false, name),
      });
    else toast(`Back in Check library: ${what}`);
  } catch (e) {
    toast(`Couldn't ${yes ? "ignore" : "show"} it: ${errorText(e)}`, "bad");
  } finally {
    state.approving = "";
    renderReport();
  }
}

// Ignore all: every album in one group, after a yes; Undo puts them all back
async function ignoreAll(title, rows) {
  const n = rows.length;
  if (!n || !confirm(`Ignore all ${plural(n, "album")} in ${title}? They come back when their songs change.`)) return;
  const folders = rows.map((a) => a.folder);
  state.approving = "*";
  renderReport();
  try {
    await api("/health-check/approve", { method: "POST", body: { folders } });
    if (folders.includes(state.quality?.folder)) state.quality = null;
    for (const f of folders) delete state.match[f];
    await load();
    state.approvedToast?.remove();
    state.approvedToast = toast(`Ignored ${plural(n, "album")}`, "", 6000, {
      label: "Undo",
      fn: async () => {
        for (const folder of folders)
          await api("/health-check/unapprove", { method: "POST", body: { folder } }).catch(() => {});
        await load();
        renderReport();
        toast(`Back in Check library: ${plural(n, "album")}`);
      },
    });
  } catch (e) {
    toast(`Couldn't ignore them: ${errorText(e)}`, "bad");
  } finally {
    state.approving = "";
    renderReport();
  }
}
const ignoreAllButton = (title, rows) =>
  h(
    "button.tool-link.report-ignore-all",
    {
      type: "button",
      disabled: !!state.approving,
      title: "Hide every album here from Check library until its songs change",
      onclick: () => ignoreAll(title, rows),
    },
    state.approving === "*" ? h("span.spinner") : null,
    "Ignore all",
  );

function approveButton(a) {
  return h(
    "button.btn.ghost.sm.report-approve",
    {
      type: "button",
      disabled: !!state.approving,
      title: "Hide from Check library until its songs change",
      onclick: () => approve(a.folder, true, a.album),
    },
    state.approving === a.folder ? h("span.spinner") : null,
    "Ignore",
  );
}

function approvedFoot(fine, approved) {
  const line = [fine > 0 ? `${fine} fine` : "", approved.length ? `${approved.length} ignored` : ""].filter(Boolean);
  if (!line.length) return null;
  return h(
    "div.report-foot",
    h(
      "p.report-fine",
      line.join(" · "),
      approved.length
        ? [
            " · ",
            h(
              "button.tool-link.report-show",
              {
                type: "button",
                "aria-expanded": String(state.showApproved),
                onclick: () => {
                  state.showApproved = !state.showApproved;
                  renderReport();
                  if (state.showApproved)
                    reportEl
                      ?.querySelector(".report-approved")
                      ?.scrollIntoView({ block: "nearest", behavior: "smooth" });
                },
              },
              state.showApproved ? "Hide" : "Show",
            ),
          ]
        : null,
    ),
    state.showApproved && approved.length
      ? h(
          "ul.report-list.report-approved",
          { "aria-label": "Ignored" },
          ...approved.map((a) =>
            h(
              "li.report-item",
              h(
                "div.report-row",
                h(
                  "button.report-open",
                  { type: "button", onclick: () => hooks.openAlbum && hooks.openAlbum(a.folder) },
                  hooks.thumb ? hooks.thumb(a.folder) : null,
                  h(
                    "span.list-main",
                    h(
                      "span.ellipsis",
                      h("b", a.album || a.folder),
                      a.artist ? h("span.dim", ` · ${a.artist === "?" ? "No artist" : a.artist}`) : null,
                    ),
                    h(
                      "span.report-prob",
                      [...(a.findings || []).filter((f) => !noMB(a, f)).map((f) => f.text), ...damageWords(a)].join(
                        " · ",
                      ),
                    ),
                  ),
                ),
                h(
                  "span.report-act",
                  h(
                    "button.btn.secondary.sm",
                    {
                      type: "button",
                      disabled: !!state.approving,
                      title: "List it in Check library again",
                      onclick: () => approve(a.folder, false, a.album),
                    },
                    state.approving === a.folder ? h("span.spinner") : null,
                    "Show again",
                  ),
                ),
              ),
            ),
          ),
        )
      : null,
  );
}

// what the search found for one album, under its findings
function suggestion(folder) {
  const x = state.sugg.items?.[folder];
  if (!x) return null;
  if (x.status === "waiting") return null;
  if (x.status === "searching") return h("span.mb-best.dim", h("span.spinner"), "Finding a match…");
  if (x.status === "error" && untaggable(x.error)) return h("span.mb-best.dim", "Tags not editable in this format");
  if (x.status === "error")
    return unreachable(x.error) ? null : h("span.mb-best.dim", { title: x.error }, "Couldn't search");
  if (!x.best) return null; // the bar says "No close matches found" once
  const b = x.best;
  return h(
    "span.mb-best",
    { title: (b.reasons || []).join("\n") },
    h("span.chip.good", "Best match"),
    h("span.ellipsis", h("b", b.title), " ", h("span.dim", [b.artist, releaseLine(b)].filter(Boolean).join(" · "))),
    h("span.score", { title: "Match on songs, lengths and names" }, `${Math.round(b.score * 100)}%`),
  );
}

function matchActions(a, m) {
  if (m) return h("button.btn.secondary.sm", { type: "button", onclick: () => closeMatch(a.folder) }, "Close");
  const b = best(a.folder);
  if (!b && untaggable(state.sugg.items?.[a.folder]?.error)) return null;
  if (!b) {
    return h(
      "button.btn.secondary.sm",
      { type: "button", onclick: () => startMatch(a.folder) },
      "Match on MusicBrainz",
    );
  }
  return h(
    "span.row.suggest-actions",
    h(
      "button.btn.secondary.sm",
      { type: "button", onclick: () => startMatch(a.folder), disabled: !!state.saving },
      "Other matches",
    ),
    h(
      "button.btn.primary.sm",
      {
        type: "button",
        onclick: () => confirmOne(a.folder, b),
        disabled: !!state.saving,
        title: "Preview the changes",
      },
      icon("check"),
      "Review",
    ),
  );
}

// the best match, opened as its review under the row: nothing is written until Save tags
async function confirmOne(folder, b) {
  const found = state.sugg.items?.[folder];
  const m = (state.match[folder] = {
    busy: "preview",
    matches: found?.matches?.length ? found.matches : [b],
    picked: b,
    preview: null,
    error: "",
    kept: new Set(),
    onlyEmpty: false,
  });
  renderReport();
  try {
    m.meta = (await api("/library/tags", { query: { folder } })).meta;
  } catch (e) {
    Object.assign(m, { busy: "", picked: null, error: errorText(e) });
    renderReport();
    return;
  }
  await pick(folder, b);
}

async function reviewAll(albums) {
  state.bulk = { busy: "preview", items: null, skip: new Set(), error: "" };
  renderReport();
  try {
    const items = albums.map((a) => ({ folder: a.folder, release_id: best(a.folder).release_id }));
    const { job_id } = await api("/health-check/confirm/preview", { method: "POST", body: { items } });
    const r = await waitJob(job_id);
    if (!state.bulk) return;
    state.bulk.items = r.items || [];
    for (const it of state.bulk.items)
      if (it.error || !(it.diff?.length || it.ids_added)) state.bulk.skip.add(it.folder);
  } catch (e) {
    if (state.bulk) state.bulk.error = `MusicBrainz: ${errorText(e)}`;
  }
  if (state.bulk) state.bulk.busy = "";
  renderReport();
}

// Confirm all's review: each album with what would change, ticked to be saved (untick to leave one as it is)
function bulkPanel() {
  const b = state.bulk;
  if (b.busy === "preview" || !b.items) {
    return h(
      "div.match-panel",
      b.error ? h("div.match-status", b.error) : h("div.match-status", h("span.spinner"), "Comparing tags…"),
      h(
        "div.row.match-buttons",
        h("span.grow"),
        h(
          "button.btn.ghost.sm",
          {
            type: "button",
            onclick: () => {
              state.bulk = null;
              renderReport();
            },
          },
          "Cancel",
        ),
      ),
    );
  }
  const LABELS = {
    albumartist: "artist",
    album: "title",
    date: "date",
    genre: "genre",
    label: "label",
    catalog: "catalogue no.",
    track_artists: "every track's artist",
  };
  const line = (it) => {
    if (it.error) return h("span.dim.small", it.error);
    const album = it.diff.filter((x) => x.scope === "album"),
      tracks = new Set(it.diff.filter((x) => x.scope === "track").map((x) => x.source));
    const parts = album.map(
      (x) => `${x.label || LABELS[x.field] || x.field} ${x.old || "empty"} → ${x.new || "empty"}`,
    );
    if (tracks.size) parts.push(`${plural(tracks.size, "song")} change`);
    if (it.ids_added) parts.push("MusicBrainz IDs added");
    return h("span.dim.small", parts.join(" · ") || "nothing would change");
  };
  const n = b.items.filter((it) => !b.skip.has(it.folder)).length;
  return h(
    "div.match-panel.bulk-review",
    h("div.dim.small", "Untick an album to skip it."),
    h(
      "ul.bulk-list",
      ...b.items.map((it) =>
        h(
          "li",
          h(
            "label.check",
            h("input", {
              type: "checkbox",
              checked: !b.skip.has(it.folder),
              disabled: !!it.error || b.busy === "save",
              onchange: (e) => {
                e.target.checked ? b.skip.delete(it.folder) : b.skip.add(it.folder);
                renderReport();
              },
            }),
            h("span.list-main", h("b.ellipsis", it.meta?.album || it.folder), line(it)),
          ),
        ),
      ),
    ),
    h(
      "div.row.match-buttons",
      h("span.grow"),
      h(
        "button.btn.secondary.sm",
        {
          type: "button",
          onclick: () => {
            state.bulk = null;
            renderReport();
          },
          disabled: b.busy === "save",
        },
        "Cancel",
      ),
      h(
        "button.btn.primary.sm",
        { type: "button", onclick: saveAll, disabled: !n || !!b.busy },
        b.busy === "save" ? h("span.spinner") : icon("check"),
        `Save ${plural(n, "album")}`,
      ),
    ),
  );
}

async function saveAll() {
  const b = state.bulk;
  b.busy = "save";
  state.saving = "all";
  renderReport();
  try {
    const items = b.items
      .filter((it) => !b.skip.has(it.folder) && !it.error)
      .map((it) => ({ folder: it.folder, meta: it.meta }));
    const { job_id } = await api("/health-check/confirm", { method: "POST", body: { items } });
    const r = await waitJob(job_id);
    const undo = r.undo.filter((x) => x.undo);
    toast(
      `Matched ${plural(r.saved.length, "album")} on MusicBrainz`,
      "good",
      15000,
      undo.length
        ? {
            label: "Undo all",
            fn: async () => {
              try {
                const u = await api("/health-check/confirm/undo", { method: "POST", body: { items: undo } });
                toast(`Undone: ${plural(u.undone.length, "album")}`, "good");
                for (const f of u.failed || []) toast(f, "bad", 8000);
              } catch (e) {
                toast(`Couldn't undo: ${errorText(e)}`, "bad", 8000);
              }
              hooks.libraryChanged && hooks.libraryChanged();
              await load();
            },
          }
        : null,
    );
    for (const f of r.failed || []) toast(f, "bad", 8000);
    hooks.libraryChanged && hooks.libraryChanged();
  } catch (e) {
    toast(`Couldn't save the matches: ${errorText(e)}`, "bad", 8000);
  }
  state.bulk = null;
  state.saving = "";
  await load();
}

// ---- Match on MusicBrainz, in the report: the album's releases (as found already, or searched now), one to review and save ----
async function startMatch(folder) {
  const found = state.sugg.items?.[folder];
  const m = (state.match[folder] = {
    busy: "tags",
    matches: null,
    picked: null,
    preview: null,
    error: "",
    kept: new Set(),
    onlyEmpty: false,
  });
  renderReport();
  try {
    m.meta = (await api("/library/tags", { query: { folder } })).meta;
    if (found?.status === "done" && found.matches?.length) {
      m.matches = found.matches;
      m.busy = "";
      renderReport();
    } else {
      await search(folder);
    }
  } catch (e) {
    Object.assign(m, { busy: "", error: errorText(e) });
    renderReport();
  }
}

function closeMatch(folder) {
  delete state.match[folder];
  renderReport();
}

async function search(folder) {
  const m = state.match[folder];
  if (!m) return;
  Object.assign(m, { busy: "search", matches: null, picked: null, preview: null, error: "" });
  renderReport();
  try {
    const { job_id } = await api("/library/tags/musicbrainz", {
      method: "POST",
      body: { folder, artist: m.meta.albumartist || "", album: m.meta.album || "" },
    });
    const r = await waitJob(job_id);
    if (state.match[folder] !== m) return;
    m.matches = r.matches || [];
  } catch (e) {
    m.error = `MusicBrainz: ${errorText(e)}`;
  }
  m.busy = "";
  renderReport();
}

async function pick(folder, x) {
  const m = state.match[folder];
  Object.assign(m, { busy: "preview", picked: x, preview: null, error: "", kept: new Set() });
  renderReport();
  try {
    m.preview = await api("/library/tags/preview", {
      method: "POST",
      body: { folder, meta: m.meta, release_id: x.release_id, only_empty: !!m.onlyEmpty },
    });
  } catch (e) {
    Object.assign(m, { picked: null, error: `MusicBrainz: ${errorText(e)}` });
  }
  m.busy = "";
  renderReport();
}

async function saveMatch(folder) {
  const m = state.match[folder];
  m.busy = "save";
  renderReport();
  try {
    const r = await api("/library/tags", {
      method: "PUT",
      body: {
        folder,
        meta: m.preview.meta,
        rename: false,
        kept: keptFor(m.kept || [], m.preview.diff),
        label: "MusicBrainz match",
      },
    });
    saved(
      folder,
      r,
      `Matched ${m.preview.meta.album || folder} on MusicBrainz: tags saved in ${plural(r.written.length, "file")}`,
      () => {
        hooks.libraryChanged && hooks.libraryChanged();
        load();
      },
    );
    for (const f of r.failures || []) toast(f, "bad", 8000);
    delete state.match[folder];
    hooks.libraryChanged && hooks.libraryChanged();
    await load();
  } catch (e) {
    Object.assign(m, { busy: "", error: `Couldn't save the tags: ${errorText(e)}` });
    renderReport();
  }
}

function advanced(folder) {
  const m = state.match[folder];
  hooks.matchTags && hooks.matchTags(folder, { matches: m?.matches || null, release: m?.picked || null });
}

const releaseLine = (x) =>
  [x.date, x.country, x.formats, x.discs?.length ? `${x.discs.length > 1 ? x.discs.join("+") : x.discs[0]} tracks` : ""]
    .filter(Boolean)
    .join(" · ");

function matchPanel(a, m) {
  const head = h(
    "div.match-head",
    h("span.grow.dim.small", "MusicBrainz releases, best first"),
    h(
      "button.btn.ghost.sm",
      { type: "button", onclick: () => search(a.folder), disabled: !!m.busy || !m.meta },
      "Search again",
    ),
    h(
      "button.btn.ghost.sm",
      { type: "button", onclick: () => advanced(a.folder), disabled: m.busy === "save" },
      "Open in Edit tags",
    ),
  );
  let body;
  if (m.busy === "tags" || m.busy === "search") {
    body = h("div.match-status", h("span.spinner"), m.busy === "tags" ? "Reading the tags…" : "Searching MusicBrainz…");
  } else if (m.preview && m.picked) {
    const p = m.preview,
      album = p.diff.filter((x) => x.scope === "album"),
      tracks = p.diff.filter((x) => x.scope === "track");
    const LABELS = {
      albumartist: "Album artist",
      album: "Album",
      date: "Date",
      originaldate: "Original date",
      genre: "Genre",
      label: "Label",
      catalog: "Catalogue no.",
      track_artists: "Artist (every track)",
    };
    const row = (k, o, n, key) => {
      const keep = key && m.kept.has(key);
      return h(
        "div.rv-row" + (keep ? ".kept" : ""),
        h("span.rv-label", k),
        h("span.rv-val.old", o || h("i", "empty")),
        h("span.rv-arrow", "→"),
        h("span.rv-val.new", (keep ? o : n) || h("i", "empty")),
        key
          ? h(
              "label.check.small.rv-keep",
              { title: "Leave this one as it is" },
              h("input", {
                type: "checkbox",
                checked: keep,
                disabled: m.busy === "save",
                onchange: (e) => {
                  e.target.checked ? m.kept.add(key) : m.kept.delete(key);
                  renderReport();
                },
              }),
              key.startsWith("files:") ? "Leave as it is" : "Keep mine",
            )
          : null,
      );
    };
    body = h(
      "div.match-review",
      h("b", `${m.picked.title} · ${releaseLine(m.picked)}`),
      ...album.map((x) => row(x.label || LABELS[x.field] || x.field, x.old, x.new, x.field)),
      tracks.length ? h("div.dim.small", `+ ${tracks.length} song change${tracks.length === 1 ? "" : "s"}`) : null,
      p.ids_added ? row("MusicBrainz", "", "album and song IDs") : null,
      ...(p.warnings || []).map((w) => h("div.dim.small", icon("alert"), " ", w)),
      h("div.dim.small", "Saves can be undone."),
      h(
        "div.row.match-buttons",
        h(
          "label.check.small",
          { title: "Fill empty tags only" },
          h("input", {
            type: "checkbox",
            checked: !!m.onlyEmpty,
            disabled: !!m.busy,
            onchange: (e) => {
              m.onlyEmpty = e.target.checked;
              pick(a.folder, m.picked);
            },
          }),
          "Only fill what's empty",
        ),
        h("span.grow"),
        h(
          "button.btn.secondary.sm",
          {
            type: "button",
            onclick: () => {
              m.picked = m.preview = null;
              renderReport();
            },
            disabled: m.busy === "save",
          },
          "Other results",
        ),
        h(
          "button.btn.secondary.sm",
          { type: "button", onclick: () => advanced(a.folder), disabled: m.busy === "save" },
          "Review in Edit tags",
        ),
        h(
          "button.btn.primary.sm",
          { type: "button", onclick: () => saveMatch(a.folder), disabled: !!m.busy || !(p.diff.length || p.ids_added) },
          m.busy === "save" ? h("span.spinner") : icon("check"),
          "Save tags",
        ),
      ),
    );
  } else if (m.matches?.length) {
    body = h(
      "ul.match-list",
      ...m.matches.slice(0, 5).map((x) =>
        h(
          "li",
          h(
            "button.match-row",
            {
              type: "button",
              disabled: !!m.busy,
              onclick: () => pick(a.folder, x),
              title: (x.reasons || []).join("\n"),
            },
            h("span.score", { title: "Match on songs, lengths and names" }, `${Math.round(x.score * 100)}%`),
            h(
              "span.list-main",
              h("span.ellipsis", h("b", x.title), " ", h("span.dim", x.artist)),
              h("span.list-sub.ellipsis", releaseLine(x)),
            ),
            m.busy === "preview" && m.picked === x ? h("span.spinner") : h("span.btn.secondary.sm", "Use"),
          ),
        ),
      ),
    );
  } else {
    body = h("div.match-status", m.error || "No releases found.");
  }
  return h("div.match-panel", head, m.error && m.matches ? h("div.match-status", m.error) : null, body);
}

// ---- duplicates: plan, then merge, under the album's row in the report --------------------------------------------
function mergePanel(p) {
  const rows = p.songs.map((s) =>
    h(
      "tr",
      h("td.strong", h("span.ellipsis", s.title)),
      h(
        "td",
        h("span.qual" + (s.keep.quality[0] === 2 ? ".good" : ""), h("span.dot"), s.keep.format),
        s.action === "move" ? h("span.dim.small", ` from ${s.keep.folder}`) : null,
      ),
      h(
        "td.dim.small",
        s.drop.length
          ? s.drop.map((d) => `${d.format}${d.folder !== p.target ? ` (${d.folder})` : ""}`).join(", ")
          : "None",
      ),
    ),
  );
  return h(
    "div.match-panel.merge-panel",
    h(
      "div.small",
      "Best copy of each song kept in ",
      h("b", p.target),
      p.target_new ? " (made)" : "",
      "; the rest to the Trash.",
    ),
    h(
      "table.grid.static",
      { style: { margin: "8px 0" } },
      h("thead", h("tr", h("th", "Song"), h("th", "Keep"), h("th", "Trash"))),
      h("tbody", ...rows),
    ),
    mergeFiles(p, true),
    h(
      "div.row",
      h("div.grow"),
      h(
        "button.btn.secondary.sm",
        {
          type: "button",
          onclick: () => {
            state.plan = null;
            renderReport();
          },
        },
        "Cancel",
      ),
      h(
        "button.btn.primary.sm",
        { type: "button", onclick: () => merge(p), disabled: !!state.busy || !(p.moves.length || p.trash.length) },
        state.busy === "merge" ? h("span.spinner") : icon("check"),
        "Merge",
      ),
    ),
  );
}

// every file a merge moves, sends to the Trash or leaves, and the folders it empties
function mergeFiles(p, open = false) {
  const name = (f) => f.split("/").pop();
  const list = (title, items) =>
    items.length
      ? h(
          "div.merge-files",
          h("b.small", `${title} (${items.length})`),
          h("ul.small.merge-file-list", ...items.map((x) => h("li", x))),
        )
      : null;
  const n = p.moves.length + p.trash.length;
  return h(
    "details.merge-detail",
    { open },
    h(
      "summary.small",
      `${plural(p.moves.length, "file")} moved, ${plural(p.trash.length, "file")} to the Trash` +
        (p.left.length ? `, ${p.left.length} left` : ""),
    ),
    n || p.left.length ? null : h("p.small.dim", "Nothing to do."),
    list(
      `Into ${p.target}`,
      p.moves.map((m) => {
        const r = p.renames.find((x) => x.from === m.from);
        return `${m.from}${r ? ` (${r.real} data: renamed .${r.real.toLowerCase()})` : ""} → ${name(m.to)}`;
      }),
    ),
    list("To the Trash", p.trash),
    list("Left where they are (not the album's)", p.left),
    list("Folders taken away, once empty", p.emptied || []),
  );
}

async function undoMerges(journals) {
  let back = 0;
  for (const j of [...journals].reverse()) {
    try {
      back += (await api("/organize/undo", { method: "POST", body: { journal: j } })).moved.length;
    } catch (e) {
      toast(`Couldn't undo: ${errorText(e)}`, "bad", 8000);
    }
  }
  if (back) toast(`Put back ${plural(back, "file")}`, "good");
  hooks.libraryChanged && hooks.libraryChanged();
  await load();
}

async function loadPlan(folders, from) {
  state.busy = "plan";
  renderReport();
  try {
    state.plan = { ...(await api("/health-check/merge-plan", { method: "POST", body: { folders } })), from };
  } catch (e) {
    toast(`Couldn't plan the merge: ${errorText(e)}`, "bad");
  } finally {
    state.busy = "";
    renderReport();
  }
}

async function merge(p) {
  state.busy = "merge";
  renderReport();
  try {
    const { job_id } = await api("/health-check/merge", {
      method: "POST",
      body: { folders: p.folders, token: p.token },
    });
    const r = await waitJob(job_id);
    toast(
      `Merged into ${r.target}: ${plural(r.moved.length, "file")} moved` +
        (r.trashed.length ? `, ${plural(r.trashed.length, "file")} to the Trash` : ""),
      "good",
      15000,
      { label: "Undo", fn: () => undoMerges([r.journal]) },
    );
    for (const n of r.notes || []) toast(n, "bad", 8000);
    state.plan = null;
    hooks.libraryChanged && hooks.libraryChanged();
    await load();
  } catch (e) {
    toast(`Merge failed: ${errorText(e)}`, "bad", 8000);
    state.plan = null;
  } finally {
    state.busy = "";
    renderReport();
  }
}
