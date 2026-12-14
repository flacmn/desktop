// Library → Edit tags: change an album's tags by hand, or from a MusicBrainz release, in the album's own card.
// Nothing is written until the changes have been reviewed: "Review changes" lists every value that would change
// (old → new), and only "Save tags" writes them. Only the tags shown here change in the files (retag.py).
// A release used fills in the album only, never that one pressing's label, catalogue number or release IDs (Add pressing
// info, on the album, does that when asked).

import { api, waitJob } from "./api.js";
import { h, clear, icon, chip, fmtTime, toast, errorText, plural } from "./ui.js";
import { loadingBox } from "./library.js";
import { saved, keptFor } from "./tagundo.js";

// several genres are typed "Jazz; Soul" and saved as separate values
const FIELDS = [
  ["albumartist", "Album artist"],
  ["album", "Album"],
  ["date", "Date"],
  ["originaldate", "Original date"],
  ["genre", "Genre", "e.g. Jazz; Soul"],
  ["label", "Label"],
  ["catalog", "Catalogue no."],
  ["comment", "Comment"],
];
const LABEL = {
  albumartist: "Album artist",
  album: "Album",
  date: "Date",
  originaldate: "Original date",
  genre: "Genre",
  compilation: "Compilation",
  label: "Label",
  catalog: "Catalogue no.",
  comment: "Comment",
  title: "Title",
  track: "Track",
  disc: "Disc",
  artist: "Artist",
  composer: "Composer",
  track_artists: "Artist (every track)",
};
// Compilation is a tick: "1" or "" in the tags, Yes or No in the review
const shownValue = (field, v) =>
  field === "compilation" || field === "files:COMPILATION" ? (v === "1" ? "Yes" : "No") : v;

let card = null,
  onDone = () => {},
  back = null,
  pressing = null;
let st = null; // {folder, orig, draft, skipped, matches, mbState, release, warnings, review, rename, saving}

/* * Open the editor for one album in `el` (the Library's album card). `done(saved)` is called when it closes.
 *  opts.musicbrainz: look the album up on MusicBrainz straight away (Match on MusicBrainz); opts.matches:
 *  a search already made (from Health check), opts.release: one of them to review straight away; opts.back: {label, go}
 *  a way back to where the editor was opened from; opts.pressing: Add pressing info, offered here. */
export async function openTagEditor(el, folder, done, opts = {}) {
  card = el;
  onDone = done || (() => {});
  back = opts.back || null;
  pressing = opts.pressing || null;
  st = {
    folder,
    orig: null,
    draft: null,
    skipped: [],
    matches: opts.matches || null,
    mbState: "",
    release: null,
    releaseInfo: null,
    warnings: [],
    review: null,
    rename: false,
    saving: false,
    onlyEmpty: false,
    kept: new Set(),
    mbRef: "",
  };
  clear(card, loadingBox("Reading the tags…"));
  if (!card.dataset.tagEditor) {
    // any typing in the form after a release was used: "with your edits"
    card.dataset.tagEditor = "1";
    card.addEventListener("input", (e) => {
      if (st && !st.review && e.target.closest(".tag-fields, .tagedit-table")) st.touched = true;
    });
  }
  try {
    const r = await api("/library/tags", { query: { folder } });
    st.orig = r.meta;
    st.draft = structuredClone(r.meta);
    st.skipped = r.skipped || [];
    st.customTags = r.custom_tags || [];
    render();
    if (opts.release) useRelease(opts.release);
    else if (opts.musicbrainz && !st.matches) lookup();
  } catch (e) {
    clear(
      card,
      h(
        "div.empty",
        icon("alert"),
        h("b", "Couldn't read the tags"),
        errorText(e),
        h("button.btn.secondary.sm", { onclick: () => onDone(false) }, "Back"),
      ),
    );
  }
}

function backButton() {
  return back ? h("button.btn.ghost.sm.back-btn", { type: "button", onclick: back.go }, "\u2190 ", back.label) : null;
}

// ---- the editor ---------------------------------------------------------------------------------------------------
const els = {};

function render() {
  if (st.review) return renderReview();
  const d = st.draft,
    o = st.orig;
  els.mb = h("div.mb-bar.tagedit-mb");
  const fields = h(
    "div.tag-fields",
    ...FIELDS.map(([k, label, hint]) =>
      h(
        "label",
        label,
        h(
          "div.field" + ((d[k] || "") !== (o[k] || "") ? ".changed" : ""),
          h("input", {
            value: d[k] || "",
            placeholder: hint || null,
            oninput: (e) => {
              d[k] = e.target.value;
              mark(e.target, (o[k] || "") !== e.target.value);
            },
          }),
        ),
      ),
    ),
    // Settings › Custom tags: a box each, its options in a dropdown (owner, 2026-12-09); a value the files have that
    // isn't one of them stays offered, so opening the editor never changes it
    ...(st.customTags || []).map((c) => {
      d.custom ||= {};
      const was = (o.custom || {})[c.key] || "",
        now = d.custom[c.key] ?? was;
      const opts = [...c.options, ...[was, now].filter((v) => v && !c.options.includes(v))];
      return h(
        "label",
        c.name,
        h(
          "div.field.custom-tag" + (now !== was ? ".changed" : ""),
          h(
            "select",
            {
              "aria-label": c.name,
              onchange: (e) => {
                d.custom[c.key] = e.target.value;
                e.target.closest(".field").classList.toggle("changed", e.target.value !== was);
              },
            },
            h("option", { value: "", selected: !now }, "None"),
            ...[...new Set(opts)].map((v) => h("option", { value: v, selected: v === now }, v)),
          ),
        ),
      );
    }),
    h(
      "label.check.tag-tick" + ((d.compilation || "") !== (o.compilation || "") ? ".changed" : ""),
      h("input", {
        type: "checkbox",
        checked: d.compilation === "1",
        onchange: (e) => {
          d.compilation = e.target.checked ? "1" : "";
          e.target.closest("label").classList.toggle("changed", (d.compilation || "") !== (o.compilation || ""));
        },
      }),
      "Compilation",
    ),
  );
  const before = Object.fromEntries((o.tracks || []).map((t) => [t.source, t]));
  const rows = d.tracks.map((t) => {
    const was = before[t.source] || {};
    const name = t.source.split("/").pop();
    const LABELS = { disc: "Disc", track: "Track number", title: "Title", composer: "Composer" };
    const cell = (k, w) =>
      h("input", {
        "aria-label": `${LABELS[k]} of ${name}`,
        value: t[k] ?? "",
        style: w ? { width: w } : null,
        class: String(t[k] ?? "") !== String(was[k] ?? "") ? "changed" : null,
        oninput: (e) => {
          t[k] = k === "track" || k === "disc" ? parseInt(e.target.value, 10) || 0 : e.target.value;
          e.target.classList.toggle("changed", String(t[k] ?? "") !== String(was[k] ?? ""));
        },
      });
    return h(
      "tr",
      { title: t.source },
      // wide enough for "10" with the field's padding (owner, 2026-12-09: "box cut off in disk number field")
      h("td.num", cell("disc", "56px")),
      h("td.num", cell("track", "56px")),
      h("td", cell("title")),
      h(
        "td",
        h("input", {
          "aria-label": `Track artist of ${name}`,
          value: t.artist || "",
          placeholder: d.albumartist || "",
          class: (t.artist || "") !== (was.artist || "") ? "changed" : null,
          oninput: (e) => {
            t.artist = e.target.value;
            e.target.classList.toggle("changed", (t.artist || "") !== (was.artist || ""));
          },
        }),
      ),
      h("td", cell("composer")),
      h("td.dim.ellipsis", t.source.split("/").pop()),
      h("td.r.num", fmtTime(t.length)),
    );
  });
  const table = h(
    "div.tag-tracks.scroll.grow",
    h(
      "table.grid.static.tagedit-table",
      h(
        "thead",
        h(
          "tr",
          h("th", "Disc"),
          h("th", "#"),
          h("th", "Title"),
          h("th", "Track artist"),
          h("th", "Composer"),
          h("th", "File"),
          h("th.r", "Length"),
        ),
      ),
      h("tbody", ...rows),
    ),
  );
  clear(
    card,
    h(
      "div.card-head",
      backButton(),
      h("span.card-title", "Edit tags"),
      h(
        "span.card-sub.grow.ellipsis",
        { title: st.folder },
        // the album as its tags name it, not its folder's path; the path as its description
        [st.orig.album, st.orig.albumartist].filter(Boolean).join(" · ") || st.folder,
      ),
      h("button.btn.secondary.sm", { onclick: () => onDone(false) }, "Cancel"),
      h("button.btn.primary.sm", { onclick: review }, icon("check"), "Review changes"),
    ),
    els.mb,
    fields,
    st.warnings.length ? h("div.issue-line", ...st.warnings.map((w) => chip(w, "warn", { icon: "alert" }))) : null,
    table,
    st.skipped.length
      ? h(
          "div.folder-line",
          icon("info"),
          h("span.ellipsis", `Can't edit (unreadable or unsupported): ${st.skipped.join(", ")}`),
        )
      : null,
  );
  renderMB();
}

function mark(input, changed) {
  input.closest(".field").classList.toggle("changed", changed);
}

// ---- MusicBrainz ----------------------------------------------------------------------------------------------------
function renderMB() {
  const artist = h("input", {
    value: st.mbArtist ?? st.draft.albumartist ?? "",
    placeholder: "Artist",
    "aria-label": "Artist to look up on MusicBrainz",
    oninput: (e) => {
      st.mbArtist = e.target.value;
    },
  });
  const album = h("input", {
    value: st.mbAlbum ?? st.draft.album ?? "",
    placeholder: "Album",
    "aria-label": "Album to look up on MusicBrainz",
    oninput: (e) => {
      st.mbAlbum = e.target.value;
    },
  });
  for (const i of [artist, album])
    i.addEventListener("keydown", (e) => {
      if (e.key === "Enter") lookup();
    });
  const head = h(
    "div.row",
    { style: { width: "100%" } },
    h("span.src", "MusicBrainz"),
    h("label.field.sm.grow", artist),
    h("label.field.sm.grow", album),
    h(
      "button.btn.secondary.sm",
      { onclick: lookup, disabled: st.mbState === "searching" },
      st.mbState === "searching" ? h("span.spinner") : icon("search"),
      "Search",
    ),
    // which pressing this is (label, catalogue number, release IDs): here with the tags, not on the album's page
    pressing && !st.orig.mb_release_id
      ? h(
          "button.btn.secondary.sm",
          { type: "button", onclick: () => pressing(), title: "Label, catalogue no. and release IDs from MusicBrainz" },
          "Add pressing info",
        )
      : null,
  );
  // "I have this album": a release typed in as its link or ID, used as it is, without a search
  const ref = h("input", {
    value: st.mbRef,
    placeholder: "musicbrainz.org/release/…",
    "aria-label": "MusicBrainz release link or ID",
    oninput: (e) => {
      st.mbRef = e.target.value;
    },
  });
  ref.addEventListener("keydown", (e) => {
    if (e.key === "Enter") useRef();
  });
  const have = h(
    "div.row",
    { style: { width: "100%" } },
    h("span.src", { title: "Paste a musicbrainz.org release link" }, "I have this album"),
    h("label.field.sm.grow", ref),
    h("button.btn.secondary.sm", { onclick: useRef }, "Use"),
    h(
      "label.check.small",
      { title: "Fill empty tags only" },
      h("input", {
        type: "checkbox",
        checked: st.onlyEmpty,
        onchange: (e) => {
          st.onlyEmpty = e.target.checked;
        },
      }),
      "Only fill what's empty",
    ),
  );
  let body = null;
  const note = null;
  if (st.mbState === "searching") body = h("div.dim.small", "Searching MusicBrainz…");
  else if (st.mbState) body = h("div.small", { style: { color: "var(--bad-text)" } }, st.mbState);
  else if (st.matches && !st.matches.length) body = h("div.dim.small", "Nothing found. Try a shorter name.");
  else if (st.matches) {
    body = h(
      "div.tagedit-matches",
      ...st.matches.map((x) =>
        h(
          "div.tagedit-match" + (st.release === x.release_id ? ".on" : ""),
          { title: (x.reasons || []).join("\n") },
          h(
            "span.score",
            { title: "How closely it matches: songs, lengths and names" },
            `${Math.round(x.score * 100)}%`,
          ),
          h(
            "div.grow",
            { style: { minWidth: 0 } },
            h("div.ellipsis", h("b", x.title), " ", h("span.dim", x.artist)),
            h(
              "div.dim.small.ellipsis",
              [
                x.date,
                x.country,
                x.formats,
                x.label,
                x.catalog,
                `${x.discs.length > 1 ? x.discs.join("+") : x.discs[0]} tracks`,
                x.length_delta != null ? `lengths ±${x.length_delta.toFixed(1)} s` : "",
              ]
                .filter(Boolean)
                .join(" · "),
            ),
          ),
          // the release in use says so in an outlined label in the ink, not a filled button: filled, it took the album's
          // wash for its words and couldn't be read
          st.release === x.release_id
            ? h("span.in-use", icon("check"), "In use")
            : h("button.btn.sm.secondary", { onclick: () => useRelease(x) }, "Use"),
        ),
      ),
    );
  } else if (st.orig.mb_release_id) {
    body = h("div.dim.small", "Matched on MusicBrainz.");
  }
  clear(
    els.mb,
    h(
      "div",
      { style: { display: "flex", flexDirection: "column", gap: "8px", width: "100%" } },
      head,
      have,
      body,
      note,
    ),
  );
}

async function lookup() {
  st.mbState = "searching";
  renderMB();
  try {
    const { job_id } = await api("/library/tags/musicbrainz", {
      method: "POST",
      body: {
        folder: st.folder,
        artist: st.mbArtist ?? st.draft.albumartist ?? "",
        album: st.mbAlbum ?? st.draft.album ?? "",
      },
    });
    const r = await waitJob(job_id);
    st.matches = r.matches || [];
    st.mbState = "";
  } catch (e) {
    st.mbState = `MusicBrainz: ${errorText(e)}`;
  }
  if (!st.review) renderMB();
}

function useRef() {
  const text = st.mbRef.trim();
  if (text) useRelease({ release_id: text, title: "The release you have", typed: true });
}

// Use: fill the tags from the release and go straight to the review (Back to editing leaves them filled in)
async function useRelease(x) {
  try {
    const r = await api("/library/tags/preview", {
      method: "POST",
      body: { folder: st.folder, meta: st.draft, release_id: x.release_id, only_empty: st.onlyEmpty },
    });
    st.draft = r.meta;
    st.release = x.release_id;
    st.releaseInfo = x;
    st.touched = false;
    st.warnings = r.warnings || [];
    st.kept = new Set();
    if (x.typed) st.releaseInfo = { ...x, title: r.meta.album || x.title, date: r.meta.date };
    if (!r.diff.length && !r.ids_added) {
      render();
      toast("Tags already match this release", "", 5000);
      return;
    }
    st.review = r;
    render();
  } catch (e) {
    toast(`MusicBrainz: ${errorText(e)}`, "bad");
  }
}

// ---- review, then save ----------------------------------------------------------------------------------------------
async function review() {
  try {
    const r = await api("/library/tags/preview", { method: "POST", body: { folder: st.folder, meta: st.draft } });
    if (!r.diff.length && !r.ids_added && !r.renames.length) {
      toast("Nothing has changed yet");
      return;
    }
    if (!r.diff.length && !r.ids_added) st.rename = true; // the tags are right, only file names differ: that is the change
    r.warnings = st.warnings;
    st.kept = new Set();
    st.review = r;
    render();
  } catch (e) {
    toast(`Couldn't check the changes: ${errorText(e)}`, "bad");
  }
}

// a custom tag's row is named as Settings names it ("custom:BPM" -> "BPM")
const customName = (field) =>
  field.startsWith("custom:")
    ? (st.customTags || []).find((c) => `custom:${c.key}` === field)?.name || field.slice(7)
    : "";

const describeRelease = (x) =>
  [
    x.title,
    x.date,
    x.country,
    x.formats,
    x.discs ? `${x.discs.length > 1 ? x.discs.join("+") : x.discs[0]} tracks` : "",
  ]
    .filter(Boolean)
    .join(" · ");

// one change: what it is, the value now (struck through) and the value after saving (highlighted) With `key`, a tick:
// that value stays as the files have it (sent as `kept` with the save). "Keep mine" against what MusicBrainz offers;
// "Leave as it is" on a side change (a "files:" row) the save would make; none on the person's own edit, which Back to
// editing changes
function change(label, before, after, key, field) {
  before = shownValue(field, before);
  after = shownValue(field, after);
  const val = (v, cls) => h("span.rv-val." + cls, v === "" || v == null ? h("i", "empty") : String(v));
  const keep = key && st.kept.has(key);
  const side = key?.startsWith("files:");
  return h(
    "div.rv-row" + (keep ? ".kept" : ""),
    h("span.rv-label", label),
    val(before, "old"),
    h("span.rv-arrow", "\u2192"),
    val(keep ? before : after, "new"),
    key
      ? h(
          "label.check.small.rv-keep",
          { title: side ? "Those files keep what they have" : "Leave this one as it is" },
          h("input", {
            type: "checkbox",
            checked: keep,
            onchange: (e) => {
              e.target.checked ? st.kept.add(key) : st.kept.delete(key);
              renderReview();
            },
          }),
          side ? "Leave as it is" : "Keep mine",
        )
      : null,
  );
}

function renderReview() {
  const r = st.review;
  const d = r.diff;
  const album = d.filter((x) => x.scope === "album");
  const byTrack = new Map();
  for (const x of d.filter((x) => x.scope === "track")) {
    if (!byTrack.has(x.source)) byTrack.set(x.source, []);
    byTrack.get(x.source).push(x);
  }
  const renames = st.rename ? new Map(r.renames.map(([o, n]) => [o, n])) : new Map();
  const tracks = [...st.draft.tracks].sort((a, b) => a.disc - b.disc || a.track - b.track);
  const changedTracks = tracks.filter((t) => byTrack.has(t.source) || renames.has(t.source));
  const unchanged = tracks.length - changedTracks.length;
  const files = album.length || r.ids_added ? tracks.length : changedTracks.length;
  const count =
    d.filter((x) => !st.kept.has(x.scope === "album" ? x.field : `${x.source}|${x.field}`)).length +
    (r.ids_added ? 1 : 0) +
    renames.size;
  const multiDisc = tracks.some((t) => t.disc > 1);
  const fromMB = st.release && st.releaseInfo;

  const summary = h(
    "div.rv-summary",
    h("span.rv-icon", icon(fromMB ? "tag" : "edit")),
    h(
      "div.grow",
      h(
        "b",
        fromMB
          ? `From MusicBrainz: ${describeRelease(st.releaseInfo)}${st.touched ? ", with your edits" : ""}`
          : "Your edits",
      ),
      h("div.dim.small", `${plural(count, "change")} in ${files} of ${plural(tracks.length, "file")} · can be undone`),
      fromMB ? h("div.dim.small", "Album only: label, catalogue no. and release ID left out.") : null,
    ),
  );

  const albumSection =
    album.length || r.ids_added
      ? h(
          "div.rv-section",
          h("div.rv-head", h("b", "Album"), h("span.dim.small", "written to every track")),
          // a "files:" row is something only some files change (a song's own album title, track totals): it can be left
          ...album.map((x) =>
            change(
              x.label || LABEL[x.field] || customName(x.field) || x.field,
              x.old,
              x.new,
              x.field.startsWith("files:") || fromMB ? x.field : undefined,
              x.field,
            ),
          ),
          r.ids_added
            ? change(
                "MusicBrainz album",
                st.orig.mb_releasegroup_id ? "another album" : "",
                fromMB ? "its album and song IDs" : "added",
              )
            : null,
        )
      : null;

  const trackSection = changedTracks.length
    ? h(
        "div.rv-section",
        h(
          "div.rv-head",
          h("b", "Tracks"),
          h("span.dim.small", unchanged ? `${unchanged} other track${unchanged === 1 ? "" : "s"} unchanged` : ""),
        ),
        ...changedTracks.map((t) =>
          h(
            "div.rv-track",
            h(
              "div.rv-track-head",
              h("span.rv-num", (multiDisc ? `${t.disc}-` : "") + String(t.track || "?").padStart(2, "0")),
              h("b.ellipsis", t.title || "(no title)"),
              h("span.dim.small.ellipsis", t.source.split("/").pop()),
            ),
            ...(byTrack.get(t.source) || []).map((x) =>
              change(LABEL[x.field] || x.field, x.old, x.new, fromMB ? `${t.source}|${x.field}` : undefined),
            ),
            renames.has(t.source)
              ? change("File name", t.source.split("/").pop(), renames.get(t.source).split("/").pop())
              : null,
          ),
        ),
      )
    : null;

  clear(
    card,
    h(
      "div.card-head",
      backButton(),
      h("span.card-title", "Review changes"),
      h("span.grow"),
      h(
        "button.btn.secondary.sm",
        {
          onclick: () => {
            st.review = null;
            render();
          },
        },
        "Back to editing",
      ),
      // while saving it says so, its spinner beside its words in the ink: hidden in the button's own (paper) colour on
      // the outlined disabled button, it read as an empty box (owner, 2026-12-09: "Save tags isn't viewable when loading")
      h(
        "button.btn.primary.sm.busy-words",
        { onclick: save, disabled: st.saving },
        st.saving ? h("span.spinner") : icon("check"),
        st.saving ? "Saving…" : "Save tags",
      ),
    ),
    summary,
    ...(r.warnings || []).map((w) => h("div.finding.warn", icon("alert"), h("span", w))),
    h("div.scroll.grow.rv-body", albumSection, trackSection),
    h(
      "label.check",
      { style: { marginTop: "10px" } },
      h("input", {
        type: "checkbox",
        checked: st.rename,
        onchange: (e) => {
          st.rename = e.target.checked;
          renderReview();
        },
      }),
      `Also rename the files to match (\u201c03 - Title.${(st.orig?.tracks?.[0]?.source || ".flac").split(".").pop()}\u201d)` +
        (r.renames.length ? `: ${plural(r.renames.length, "file")}` : ": none need it"),
    ),
  );
}

async function save() {
  st.saving = true;
  renderReview();
  try {
    const r = await api("/library/tags", {
      method: "PUT",
      body: {
        folder: st.folder,
        meta: st.draft,
        rename: st.rename,
        kept: keptFor(st.kept, st.review.diff),
        label: st.release ? "MusicBrainz" : "Edit tags",
      },
    });
    const parts = [];
    if (r.written.length) parts.push(`Saved tags in ${plural(r.written.length, "file")}`);
    if (r.renamed.length)
      parts.push(parts.length ? `renamed ${r.renamed.length}` : `Renamed ${plural(r.renamed.length, "file")}`);
    saved(st.folder, r, parts.join(", ") || "Nothing needed changing");
    for (const f of r.failures || []) toast(f, "bad", 8000);
    onDone(true);
  } catch (e) {
    st.saving = false;
    renderReview();
    toast(`Couldn't save the tags: ${errorText(e)}`, "bad", 8000);
  }
}
