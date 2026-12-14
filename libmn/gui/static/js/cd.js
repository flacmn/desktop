// CD: rip the disc in the drive into the library, or burn an album or playlist to a CD.
// Two screens in two places: Rip is Add Music's CD (mountCd, show),
// Burn is Send Music's Burn a CD (mountBurn, showBurn). They share the drive's state.
//   Rip   the disc and its MusicBrainz match on the left; its tracks with their lengths and flags, where it will be
//         saved, the read offset and Rip on the right; then each track's progress and re-reads, the verdict and the log.
//   Burn  albums and playlists to choose from on the left; on the right the fit bar, one gap between songs for the whole
//         disc, the songs as a CD player will show them (their CD-Text), Burn, and the read-back check.

import { api, on, waitJob } from "./api.js";
import { h, clear, icon, chip, fmtTime, toast, errorText, albumQualityChip, plural } from "./ui.js";
import { albums, coverThumb } from "./library.js";
import { coverArt } from "./playlists.js";
import { parseQuery, matchAlbum } from "./tagsearch.js";

const state = {
  status: null, // GET /api/cd
  disc: null, // GET /api/cd/disc
  discError: "",
  lookup: null, // {disc_id, matches, error, submit_url} once MusicBrainz has answered
  looking: false,
  pick: null, // index into lookup.matches, or "manual"
  meta: null, // the tags the rip will use (RipMeta dict), editable
  dest: null, // {folder, exists}
  offset: 0,
  ripping: null, // {job, tracks: {n: {step, fraction, attempt}}}
  results: {}, // track number -> TrackRip dict
  ripped: null, // the finished rip
  // burn
  source: null, // {album: folder} | {playlist: id}
  sourceKind: "albums", // albums | playlists
  filter: "",
  playlists: null,
  plan: null,
  planError: "",
  gap: null,
  minutes: 80, // gap: seconds between songs for the whole disc, null for the plan's own (gapless or as ripped)
  burning: null, // {text, pct}
  burned: null, // the finished burn (its verify)
};
let view = null,
  left = null,
  right = null,
  header = () => null;
let burnView = null,
  bleft = null,
  bright = null;

/** Burn a CD (Send Music): albums and playlists on the left, the plan and Burn on the right. */
export function mountBurn(viewEl) {
  burnView = viewEl;
  bleft = h("div.card.list-card.cd-left");
  bright = h("div.pane.cd-pane");
  burnView.append(bleft, bright);
}

/** Burn a CD was opened. */
export async function showBurn() {
  try {
    state.status = await api("/cd");
  } catch (e) {
    state.status = { present: false, error: errorText(e) };
  }
  if (!state.playlists) await loadSources();
  renderSources();
  renderBurn();
}

/** Rip (Add Music's CD). `opts.header`: a function giving what goes first in the left card's head. */
export function mountCd(viewEl, opts = {}) {
  view = viewEl;
  header = opts.header || header;
  left = h("div.card.list-card.cd-left");
  right = h("div.pane.cd-pane");
  view.append(left, right);
  on("progress", (e) => {
    if (!state.ripping || e.job_id !== state.ripping.job || e.stage !== "rip") return;
    state.ripping.tracks[e.track] = { step: e.step, fraction: e.fraction, attempt: e.attempt };
    state.ripping.current = e.track;
    renderTracks();
  });
  on("cd", (e) => {
    if (e.event === "track" && state.ripping && e.job_id === state.ripping.job) {
      state.results[e.track.number] = e.track;
      renderTracks();
    }
    if (e.event === "ejected") {
      state.disc = null;
      state.lookup = null;
      render();
    }
  });
}

/** The disc changed (main.js polls /api/cd): forget the old one, and open on what the new one is for. */
export function discChanged(status) {
  if (state.ripping || state.burning) return;
  const before = state.status?.disc_kind;
  state.status = status;
  if (status.disc_kind === before) return;
  Object.assign(state, { disc: null, discError: "", lookup: null, pick: null, meta: null, results: {}, ripped: null });
  if (view && !view.hidden && view.closest(".view")?.classList.contains("active")) show(); // the CD screen is showing
  if (burnView && !burnView.hidden && burnView.closest(".view")?.classList.contains("active") && state.plan)
    renderBurnGo();
}

/** The tab was opened. */
export async function show() {
  try {
    state.status = await api("/cd");
  } catch (e) {
    state.status = { present: false, error: errorText(e) };
  }
  if (!state.disc && !state.ripping) await readDisc();
  render();
}

function render() {
  if (!view) return;
  // no drive: one pane and one line (two empty panes said nearly the same twice)
  const none = !state.disc?.toc && !(state.status || {}).drive;
  view.classList.toggle("single", none);
  right.hidden = none;
  renderDiscCard();
  renderRip();
}

// ---- Rip: the disc and its match ---------------------------------------------------------------------------------------
async function readDisc() {
  state.discError = "";
  try {
    state.disc = await api("/cd/disc");
    state.meta = state.meta || structuredClone(state.disc.draft);
    destination();
    if (!state.lookup && !state.looking) lookUp();
  } catch (e) {
    state.disc = null;
    state.discError = errorText(e);
  }
  try {
    state.offset = (await api("/settings")).cd_offset || 0;
  } catch {
    /* the default */
  }
}

async function lookUp() {
  state.looking = true;
  renderDiscCard();
  try {
    const { job_id } = await api("/cd/lookup", { method: "POST" });
    state.lookup = await waitJob(job_id);
    if (state.lookup.matches.length) choose(0);
    else choose("manual");
  } catch (e) {
    state.lookup = { matches: [], error: errorText(e) };
    choose("manual");
  } finally {
    state.looking = false;
    render();
  }
}

function choose(pick) {
  state.pick = pick;
  state.meta = structuredClone(pick === "manual" ? state.disc.draft : state.lookup.matches[pick].meta);
  destination();
  render();
}

let destTimer = 0;
function destination() {
  clearTimeout(destTimer);
  destTimer = setTimeout(async () => {
    try {
      state.dest = await api("/cd/destination", { method: "POST", body: { meta: state.meta } });
    } catch {
      state.dest = null;
    }
    renderGo();
  }, 250);
}

function renderDiscCard() {
  const d = state.disc,
    toc = d?.toc,
    s = state.status || {};
  const audio = toc ? toc.tracks.filter((t) => t.audio) : [];
  const head = h(
    "div.list-head",
    header(),
    h(
      "div.cd-drive",
      icon("disc"),
      h(
        "div.grow",
        h("b", toc ? `Audio CD · ${audio.length} tracks · ${fmtTime(toc.seconds)}` : "No disc"),
        h("span.muted.small.ellipsis", s.drive?.name || "CD drive"),
      ),
      toc ? h("button.btn.secondary.sm", { type: "button", disabled: !!state.ripping, onclick: eject }, "Eject") : null,
    ),
  );
  if (!toc && !s.drive)
    return clear(
      left,
      h(
        "div.empty",
        icon("disc"),
        h("b", "Connect a CD drive to rip a CD."),
        h("span", "Read twice, checked, tagged from MusicBrainz."),
      ),
    );
  if (!toc) {
    clear(
      left,
      head,
      h(
        "div.empty",
        icon("disc"),
        h("b", state.discError || "Put a CD in the drive"),
        h(
          "button.btn.secondary.sm",
          {
            type: "button",
            onclick: async () => {
              await readDisc();
              render();
            },
          },
          icon("refresh"),
          "Read the disc",
        ),
      ),
    );
    return;
  }
  const lk = state.lookup;
  const rows = [];
  if (state.looking) rows.push(h("div.row.muted.small", h("span.spinner"), "Looking the disc up on MusicBrainz…"));
  for (const [i, m] of (lk?.matches || []).entries()) {
    rows.push(
      h(
        "label.format-row.cd-match" + (state.pick === i ? ".on" : ""),
        h("input", { type: "radio", name: "cd-match", checked: state.pick === i, onchange: () => choose(i) }),
        h(
          "span.format-main",
          h("b", m.title),
          h("span", [m.artist, m.date, m.country].filter(Boolean).join(" · ")),
          h(
            "span",
            [m.label, m.catalog, m.formats, m.discs > 1 ? `disc ${m.disc} of ${m.discs}` : ""]
              .filter(Boolean)
              .join(" · "),
          ),
        ),
        chip(m.exact ? "This disc" : "Same lengths", m.exact ? "good" : "warn", {
          title: m.exact
            ? "MusicBrainz knows this disc by its ID"
            : "MusicBrainz doesn't know this disc's ID; this release has the same track lengths",
        }),
      ),
    );
  }
  if (lk) {
    rows.push(
      h(
        "label.format-row.cd-match" + (state.pick === "manual" ? ".on" : ""),
        h("input", {
          type: "radio",
          name: "cd-match",
          checked: state.pick === "manual",
          onchange: () => choose("manual"),
        }),
        h(
          "span.format-main",
          h("b", "Type it in"),
          h("span", toc.title ? "Starts from the disc's CD-Text" : "Artist, album and track titles"),
        ),
      ),
    );
  }
  clear(
    left,
    head,
    h(
      "div.cd-matches.scroll",
      h("div.section-head", h("h2", "MusicBrainz"), h("span.muted.small", toc.disc_id)),
      lk?.error ? h("p.small.cd-error", `MusicBrainz didn't answer: ${lk.error}`) : null,
      lk && !lk.matches.length && !lk.error ? h("p.small.muted", "MusicBrainz doesn't know this disc yet.") : null,
      ...rows,
      lk
        ? h(
            "p.small.muted",
            "Not listed? ",
            h("a.link-out", { href: d.submit_url, target: "_blank", rel: "noopener" }, "Add it on MusicBrainz"),
            ", then ",
            h(
              "button.link",
              {
                type: "button",
                onclick: () => {
                  state.lookup = null;
                  lookUp();
                },
              },
              "Look up again",
            ),
          )
        : null,
    ),
  );
}

async function eject() {
  try {
    await api("/cd/eject", { method: "POST" });
    toast("Ejected");
  } catch (e) {
    toast(errorText(e), "bad");
  }
  Object.assign(state, { disc: null, lookup: null, meta: null, results: {}, ripped: null });
  render();
}

// ---- Rip: the tracks, where they go, and Rip ------------------------------------------------------------------------------
const els = {};

function renderRip() {
  const toc = state.disc?.toc;
  if (!toc || !state.meta) {
    clear(
      right,
      h(
        "div.empty",
        icon("disc"),
        h("b", "Rip a CD"),
        h("span", "Read twice, checked, tagged from MusicBrainz, saved to your library."),
      ),
    );
    return;
  }
  const m = state.meta;
  const field = (label, key, attrs = {}) =>
    h(
      "label",
      label,
      h(
        "span.field",
        h("input", {
          value: m[key] || "",
          disabled: !!state.ripping,
          ...attrs,
          oninput: (e) => {
            m[key] = e.target.value;
            destination();
          },
        }),
      ),
    );
  els.tracks = h("div.cd-tracks.scroll");
  els.go = h("div.send-go.cd-go");
  els.verdict = h("div.cd-verdict");
  clear(
    right,
    h(
      "section.cd-tags",
      { "aria-label": "Tags" },
      h(
        "div.tag-fields.cd-fields",
        field("Artist", "albumartist"),
        field("Album", "album"),
        field("Year", "date", { inputmode: "numeric" }),
      ),
    ),
    els.tracks,
    els.go,
    els.verdict,
  );
  renderTracks();
  renderGo();
  renderVerdict();
}

function trackStatus(n) {
  const done = state.results[n];
  if (done) {
    const kind = { ok: "good", fixed: "warn", uncertain: "bad" }[done.verdict];
    const label = {
      ok: "Read the same twice",
      fixed: `Re-read ${plural(done.reread_sectors, "sector")}`,
      uncertain: `${done.uncertain.length} uncertain`,
    }[done.verdict];
    return h(
      "span.cd-status",
      chip(label, kind, { dot: true, title: `Test CRC ${done.test_crc} · Copy CRC ${done.copy_crc}` }),
    );
  }
  const p = state.ripping?.tracks[n];
  if (!p) return h("span.cd-status.muted", state.ripping ? "Waiting" : "");
  const text =
    p.step === "reread"
      ? `Re-reading (${p.attempt})`
      : p.step === "encode"
        ? "Saving"
        : p.step === "test"
          ? "Reading"
          : "Reading again";
  return h(
    "span.cd-status",
    h("span.small", text),
    h("div.progress.busy", h("i", { style: { width: `${Math.round(100 * (p.fraction || 0))}%` } })),
  );
}

function renderTracks() {
  if (!els.tracks || !view || !state.disc) return;
  const toc = state.disc.toc,
    m = state.meta;
  const byNumber = Object.fromEntries(m.tracks.map((t) => [Number(t.source.replace("track", "")), t]));
  const rows = [];
  if (toc.hidden_sectors >= 300) {
    rows.push(
      h(
        "tr.cd-hidden",
        h("td.num.muted", "0"),
        h("td.muted", "Before track 1 (saved as track 0 unless silent)"),
        h("td.r.num", fmtTime(toc.hidden_sectors / 75)),
        h("td", chip("Hidden track?", "mono")),
        h("td", trackStatus(0)),
      ),
    );
  }
  for (const t of toc.tracks) {
    const mt = byNumber[t.number];
    const flags = [
      !t.audio ? chip("Data track: skipped", "mono") : null,
      t.pre_emphasis ? chip("Pre-emphasis", "warn", { title: "Flagged on the disc; tagged PRE_EMPHASIS=1" }) : null,
      t.isrc ? chip(t.isrc, "mono", { title: "ISRC" }) : null,
    ];
    rows.push(
      h(
        "tr" + (t.audio ? "" : ".muted"),
        h("td.num", t.number),
        h(
          "td",
          mt
            ? h("input.cd-title", {
                value: mt.title,
                disabled: !!state.ripping,
                "aria-label": `Title of track ${t.number}`,
                oninput: (e) => {
                  mt.title = e.target.value;
                },
              })
            : h("span.muted", "Data"),
        ),
        h("td.r.num", fmtTime(t.seconds)),
        h("td", h("span.row.cd-flags", ...flags)),
        h("td", t.audio ? trackStatus(t.number) : null),
      ),
    );
  }
  clear(
    els.tracks,
    h(
      "table.grid.static.cd-table",
      h("thead", h("tr", h("th", "#"), h("th", "Title"), h("th.r", "Length"), h("th", "Flags"), h("th", "Status"))),
      h("tbody", ...rows),
    ),
  );
}

function renderGo() {
  if (!els.go) return;
  const d = state.dest;
  const where = d?.folder
    ? h("span", "Saved to ", h("b", d.folder), d.exists ? h("span.muted", " (beside what is there)") : null)
    : h("span.muted", d?.error || "Type the artist and album");
  const offset = h(
    "label.row.small.cd-offset",
    { title: "Your drive's read offset, from the published list of drives (AccurateRip's)" },
    "Read offset",
    h(
      "span.field.sm",
      h("input.num", {
        type: "number",
        value: state.offset,
        step: 1,
        min: -3000,
        max: 3000,
        disabled: !!state.ripping,
        style: { width: "64px" },
        oninput: (e) => {
          state.offset = parseInt(e.target.value || "0", 10) || 0;
        },
      }),
    ),
    h("span.muted", "samples"),
  );
  clear(
    els.go,
    h("div.grow.small", where),
    offset,
    state.ripping
      ? h("button.btn.secondary", { type: "button", onclick: cancelRip }, "Stop")
      : h(
          "button.btn.primary.lg",
          { type: "button", disabled: !d?.folder, onclick: startRip },
          icon("download"),
          "Rip",
        ),
  );
}

function renderVerdict() {
  if (!els.verdict) return;
  const r = state.ripped;
  if (!r) return clear(els.verdict);
  const n = r.tracks.length;
  const [kind, text] = {
    ok: ["good", `All ${n} tracks read the same twice.`],
    fixed: ["warn", "Some sectors re-read until they matched."],
    uncertain: ["bad", "Some sectors unreadable: clean the disc and rip again."],
  }[r.verdict];
  clear(
    els.verdict,
    h(
      "div.finding." + (kind === "good" ? "good" : kind),
      icon(kind === "good" ? "check" : "alert"),
      h("div.grow", h("b", text), h("div.small", `Saved to ${r.folder}, with rip.log beside the tracks.`)),
    ),
    r.problems?.length ? h("ul.small", ...r.problems.map((p) => h("li", p))) : null,
    h("details.cd-log", h("summary", "The rip log"), h("pre", r.log)),
  );
}

let ripJob = null;
async function startRip() {
  state.results = {};
  state.ripped = null;
  const release = typeof state.pick === "number" ? state.lookup.matches[state.pick] : null;
  try {
    const { job_id } = await api("/cd/rip", {
      method: "POST",
      body: {
        meta: state.meta,
        offset: state.offset,
        release: release
          ? {
              release_id: release.release_id,
              title: release.title,
              artist: release.artist,
              date: release.date,
              country: release.country,
            }
          : null,
      },
    });
    ripJob = job_id;
    state.ripping = { job: job_id, tracks: {} };
    renderRip();
    const r = await waitJob(job_id);
    state.ripped = r;
    for (const t of r.tracks) state.results[t.number] = t;
    toast(`Ripped into ${r.folder}`, r.verdict === "uncertain" ? "bad" : "good", 8000);
  } catch (e) {
    toast(`The rip stopped: ${errorText(e)}`, "bad", 8000);
  } finally {
    state.ripping = null;
    renderRip();
  }
}

async function cancelRip() {
  if (ripJob) await api(`/jobs/${ripJob}/cancel`, { method: "POST" }).catch(() => {});
}

// ---- Burn: what to burn ------------------------------------------------------------------------------------------------------
async function loadSources() {
  try {
    state.playlists = (await api("/playlists")).playlists;
  } catch {
    state.playlists = [];
  }
  renderSources();
}

function renderSources() {
  if (!bleft) return;
  const input = h("input", {
    type: "search",
    placeholder: state.sourceKind === "albums" ? "Search tags: artist, album, song…" : "Search playlists",
    value: state.filter,
    "aria-label": "Search",
    oninput: (e) => {
      state.filter = e.target.value;
      renderSourceRows();
    },
  });
  els.sourceRows = h("ul.list.scroll", { "aria-label": "Albums and playlists to burn" });
  clear(
    bleft,
    h(
      "div.list-head",
      h(
        "div.segmented",
        ...[
          ["albums", "Albums"],
          ["playlists", "Playlists"],
        ].map(([k, label]) =>
          h(
            "button" + (state.sourceKind === k ? ".on" : ""),
            {
              type: "button",
              "aria-pressed": String(state.sourceKind === k),
              onclick: () => {
                state.sourceKind = k;
                state.filter = "";
                renderSources();
              },
            },
            label,
          ),
        ),
      ),
      h("span.field", icon("search"), input),
    ),
    els.sourceRows,
  );
  renderSourceRows();
}

function renderSourceRows() {
  if (!els.sourceRows) return;
  const on = (src) => JSON.stringify(src) === JSON.stringify(state.source);
  if (state.sourceKind === "albums") {
    const terms = parseQuery(state.filter);
    const list = albums().filter((a) => !terms.length || matchAlbum(a, terms));
    clear(
      els.sourceRows,
      ...list.map((a) =>
        h(
          "li",
          h(
            "button.list-row" + (on({ album: a.folder }) ? ".on" : ""),
            {
              type: "button",
              onclick: () => pickSource({ album: a.folder }),
              disabled: a.quality === "unreadable",
            },
            coverThumb(a, "thumb.lg"),
            h(
              "span.list-main",
              h("b.ellipsis", a.album || a.folder),
              h(
                "span.list-sub.ellipsis",
                [a.artist, a.year, a.seconds ? fmtTime(a.seconds) : ""].filter(Boolean).join(" · "),
              ),
            ),
            h("span.list-side", albumQualityChip(a.quality)),
          ),
        ),
      ),
    );
    if (!list.length)
      els.sourceRows.append(h("li.empty", h("b", "No albums"), h("span", "Read your library in Albums first")));
  } else {
    const word = state.filter.trim().toLowerCase();
    const list = (state.playlists || []).filter((p) => !word || p.name.toLowerCase().includes(word));
    clear(
      els.sourceRows,
      ...list.map((p) =>
        h(
          "li",
          h(
            "button.list-row" + (on({ playlist: p.id }) ? ".on" : ""),
            {
              type: "button",
              onclick: () => pickSource({ playlist: p.id }),
            },
            coverArt(p, "thumb.lg"),
            h("span.list-main", h("b.ellipsis", p.name), h("span.list-sub", `${plural(p.count, "song")}`)),
          ),
        ),
      ),
    );
    if (!list.length) els.sourceRows.append(h("li.empty", h("b", "No playlists"), h("span", "Make one in Playlists")));
  }
}

function pickSource(src) {
  state.source = src;
  state.gap = null;
  state.burned = null;
  renderSourceRows();
  replan();
}

let planning = 0;
async function replan() {
  const n = ++planning;
  try {
    const plan = await api("/cd/burn/plan", { method: "POST", body: burnBody() });
    if (n !== planning) return;
    state.plan = plan;
    state.planError = "";
  } catch (e) {
    if (n !== planning) return;
    state.plan = null;
    state.planError = errorText(e);
  }
  renderBurn();
}

const burnBody = () => ({
  source: state.source,
  minutes: state.minutes,
  ...(state.gap == null ? {} : { gap: state.gap }),
});

// ---- Burn: the plan and Burn ---------------------------------------------------------------------------------------------------
function renderBurn() {
  if (!bright) return;
  const p = state.plan;
  if (!state.source || !p) {
    clear(
      bright,
      h(
        "div.empty",
        icon("disc"),
        h("b", state.planError || "Burn a CD"),
        h("span", state.planError ? "" : "Pick an album or playlist. Albums gapless; playlists 2 s gaps."),
      ),
    );
    return;
  }
  const pct = Math.min(100, (100 * p.used) / p.capacity);
  const mins = (sec) => {
    sec = Math.round(Math.abs(sec));
    return `${Math.floor(sec / 60)}:${String(sec % 60).padStart(2, "0")}`;
  };
  // the songs are named as CD-Text writes them, so what's on the screen is what a CD player shows
  const text = p.cdtext || { disc: {}, tracks: [] };
  const fit = h(
    "section.cd-fit",
    { "aria-label": "Fit" },
    h(
      "div.section-head",
      h(
        "div.cd-disc-name",
        h("h2", text.disc.title || p.name),
        text.disc.performer ? h("span.muted", text.disc.performer) : null,
      ),
      h(
        "div.row",
        h("span.muted", p.kind === "album" ? "Album" : p.kind === "playlist" ? "Playlist" : "Songs"),
        h(
          "div.segmented",
          ...[74, 80].map((m) =>
            h(
              "button" + (state.minutes === m ? ".on" : ""),
              {
                type: "button",
                "aria-pressed": String(state.minutes === m),
                onclick: () => {
                  state.minutes = m;
                  replan();
                },
              },
              `${m} min`,
            ),
          ),
        ),
      ),
    ),
    h("div.cd-fitbar" + (p.fit ? "" : ".over"), h("i", { style: { width: `${pct}%` } })),
    h(
      "div.row.small",
      h("b", `${mins(p.used_seconds)} of ${p.minutes}:00`),
      h(
        "span.muted",
        p.fit
          ? `${mins(p.capacity_seconds - p.used_seconds)} to spare`
          : `${mins(p.used_seconds - p.capacity_seconds)} too long`,
      ),
      h("span.grow"),
      h("span.muted", `${p.tracks.length} tracks, gaps included`),
    ),
    renderGap(p),
    text.changed ? h("p.small.muted.cd-latin", "Some letters changed: CD-Text is Western European only.") : null,
  );
  const rows = p.tracks.map((t, i) => {
    const shown = text.tracks[i] || { title: t.title, performer: t.artist };
    return h(
      "tr",
      h("td.num", t.number),
      h("td", h("div.ellipsis", h("b", shown.title)), h("div.small.muted.ellipsis", shown.performer)),
      h("td.r.num", fmtTime(t.seconds)),
      h(
        "td",
        h(
          "span.row.cd-flags",
          t.number === 1 && t.hidden_before ? chip("Hidden track before it", "mono") : null,
          t.resample
            ? chip(
                t.lossless ? `${t.bits}/${(t.rate / 1000).toFixed(1)} → CD` : t.format,
                t.lossless ? "mono" : "bad",
                {
                  title: t.lossless
                    ? "Brought to 16-bit/44.1 kHz with dither"
                    : "Compressed: the CD can't sound better",
                },
              )
            : null,
          t.pre_emphasis ? chip("Pre-emphasis", "warn") : null,
        ),
      ),
    );
  });
  els.burnGo = h("div.send-go.cd-go");
  clear(
    bright,
    fit,
    p.warnings.length
      ? h("div.findings", ...p.warnings.map((w) => h("div.finding.warn", icon("alert"), h("span", w))))
      : null,
    h(
      "div.cd-tracks.scroll",
      h(
        "table.grid.static.cd-table.cd-burn-table",
        h("thead", h("tr", h("th", "#"), h("th", "Song"), h("th.r", "Length"), h("th", ""))),
        h("tbody", ...rows),
      ),
    ),
    els.burnGo,
    renderBurned(),
  );
  renderBurnGo();
}

// One gap between songs for the whole disc: seconds of silence before every song after the first. Empty, the plan's
// own: an album gapless, or with the gaps it was ripped with (rip.json); a playlist 2 s.
function renderGap(p) {
  const later = p.tracks.slice(1);
  const ripped = later.some((t) => t.use_ripped_gap);
  const same = later.length && later.every((t) => t.gap === later[0].gap) ? later[0].gap : null;
  const value = state.gap != null ? state.gap : ripped ? "" : (same ?? "");
  return h(
    "label.row.cd-gap-row",
    h("span", "Gap between songs"),
    h(
      "span.field.sm.cd-gap",
      h("input.num", {
        type: "number",
        min: 0,
        max: 60,
        step: 1,
        value,
        placeholder: ripped ? "as ripped" : "",
        disabled: later.length === 0,
        "aria-label": "Gap between songs, in seconds",
        onchange: (e) => {
          const v = e.target.value.trim();
          state.gap = v === "" ? null : Math.min(60, Math.max(0, Math.round(Number(v)) || 0));
          replan();
        },
      }),
      h("span.prefix", "s"),
    ),
    h(
      "span.muted.small",
      ripped && state.gap == null ? "As the album was ripped" : p.kind === "album" ? "0 s is gapless" : "",
    ),
  );
}

function renderBurnGo() {
  const p = state.plan,
    b = p.burner || {},
    s = state.status || {};
  const writer =
    { image: "Writes a disc image, then reads it back.", drutil: "Writes, then reads back to verify." }[b.kind] ||
    "Writes with cdrdao, then reads back to verify.";
  // no drive: Burn is off and says so, as Add Music › CD does
  const why = !s.present
    ? "Connect a CD drive to burn a CD."
    : !b.available
      ? "No CD writer was found."
      : s.can_burn === false
        ? "Put a blank CD-R in the drive."
        : "";
  clear(
    els.burnGo,
    state.burning
      ? h(
          "div.grow",
          h("div.small", state.burning.text),
          h("div.progress.busy", h("i", { style: { width: `${state.burning.pct}%` } })),
        )
      : h(
          "div.grow.small",
          h("div", writer, h("span.muted", " Use a CD-R (older players can't read CD-RW).")),
          why ? h("div.cd-why", icon("info"), why) : null,
        ),
    h(
      "button.btn.primary.lg",
      { type: "button", disabled: !p.fit || !!state.burning || !!why, onclick: startBurn, title: why },
      icon("disc"),
      "Burn",
    ),
  );
}

function renderBurned() {
  const r = state.burned;
  if (!r) return null;
  const v = r.verify;
  if (!v) return h("div.finding.warn", icon("info"), h("span", "Burned; not verified (no drive to read it)."));
  const [kind, text] = {
    ok: ["good", "Checked: every track reads back exactly as burned."],
    shifted: ["warn", `Verified: drive offset ${v.shift > 0 ? "+" : "−"}${Math.abs(v.shift)} samples.`],
    different: ["bad", "Some tracks read back differently: try another disc or a slower speed."],
  }[v.verdict];
  return h(
    "div.cd-verdict",
    h(
      "div.finding." + kind,
      icon(kind === "good" ? "check" : "alert"),
      h(
        "div.grow",
        h("b", text),
        h(
          "div.small",
          v.tracks
            .map(
              (t) => `${t.number}: ${t.read}${t.ok ? "" : t.read === t.expected ? " (shifted)" : ` ≠ ${t.expected}`}`,
            )
            .join(" · "),
        ),
      ),
    ),
    h("button.btn.secondary.sm", { type: "button", onclick: verifyAgain }, icon("refresh"), "Verify again"),
  );
}

async function startBurn() {
  state.burning = { text: "Preparing the songs…", pct: 0 };
  state.burned = null;
  renderBurn();
  try {
    const { job_id } = await api("/cd/burn", { method: "POST", body: burnBody() });
    state.burned = await waitJob(job_id, (e) => {
      if (e.stage !== "burn") return;
      if (e.step === "prepare")
        state.burning = { text: `Preparing ${e.index} of ${e.total}: ${e.title}`, pct: (40 * e.index) / e.total };
      if (e.step === "image") state.burning = { text: "Laying out the disc…", pct: 40 };
      if (e.step === "write") state.burning = { text: "Writing the disc…", pct: 40 + 40 * e.fraction };
      if (e.step === "verify")
        state.burning = { text: `Reading it back: track ${e.index} of ${e.total}`, pct: 80 + 20 * e.fraction };
      renderBurnGo();
    });
    toast("Burned", state.burned.verify?.verdict === "different" ? "bad" : "good");
  } catch (e) {
    toast(`The burn stopped: ${errorText(e)}`, "bad", 8000);
  } finally {
    state.burning = null;
    renderBurn();
  }
}

async function verifyAgain() {
  try {
    const { job_id } = await api("/cd/verify", { method: "POST" });
    state.burned = { ...state.burned, verify: await waitJob(job_id) };
  } catch (e) {
    toast(errorText(e), "bad");
  }
  renderBurn();
}
