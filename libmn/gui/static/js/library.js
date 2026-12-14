// Library, the home screen: every album in the library folder as a cover card in a grid filling the window, most
// listened first. A card opens the album across the whole window, washed in its colour edge to edge, the top bar
// included (body.wash): its facts, its tracks (click one to play the album from there), its cover (health.js) and its
// quality check (quality.js). "← Albums", Escape and the Albums tab go back to the grid where it was. Health check puts
// the library's report in the same view (report-only).

import { api, url, on, jobs, waitJob } from "./api.js";
import {
  h,
  clear,
  icon,
  fmtTime,
  fmtBytes,
  errorText,
  withUnits,
  qualityOf,
  qualityWord,
  KEPT_VERDICTS,
  toast,
  dismissOnOutside,
  noFolder,
  typeJump,
  plural,
  partTabs,
  markPart,
} from "./ui.js";
import { wash, washStyle, inkOn, palette, nearColour, NO_COVER, paintPage, repaint } from "./wash.js";
import { now, audio, onChange, playAlbum, playNext, addToQueue, toggle, track } from "./player.js";
import { MiniScope } from "./scope.js";
import { openTagEditor } from "./tagedit.js";
import { lastSave, onSaveChange, forget as forgetSave, undo as undoSave, ask as askUndo } from "./tagundo.js";
import { parseQuery, matchAlbum } from "./tagsearch.js";
import { compareTitleOrder } from "./rules.js";
import { addToPlaylist } from "./playlists.js";
import { heart, isLiked, toggleLiked, onLiked } from "./liked.js";
import { openAudioReport } from "./quality.js";
import { openPressings } from "./pressing.js";
import {
  mountHealth,
  onHealth,
  select as selectHealth,
  resetCovers,
  load as loadHealth,
  showReport,
  hideReport,
  healthData,
  checking,
  openOrganize,
  openCleanup,
  openChecks,
  openScan,
  openLoudness,
  progressText,
  TOOLS,
  onToolChange,
  currentTool,
} from "./health.js";

let added = []; // new albums with something to fix, said once (service.py library_added)
let gridScroll = 0; // where the grid was when an album was opened

const state = {
  data: null,
  filter: "",
  selected: null,
  album: null,
  scanning: false,
  editing: false,
  progress: null,
  report: false,
  page: null,
  ticked: new Set(), // album folders ticked on the grid, for Send…
}; // page: the album whose page (or editor) fills the window      // report: the right shows Health check's report, not an album
let list = null,
  pane = null,
  hooks = {};
const els = {};

export function mountLibrary(listCard, paneEl, opts) {
  list = listCard;
  pane = paneEl;
  hooks = opts;
  paintPage("view-albums", pageColour);
  // the playing song's and album's scopes follow the player; the list is drawn again only when the album changes
  let playingAlbum = null,
    washed = null;
  onChange(() => {
    renderTracks();
    if (now.album?.folder !== playingAlbum) {
      playingAlbum = now.album?.folder;
      renderRows();
    }
    if (playingColour() !== washed) {
      washed = playingColour();
      repaint();
    } // every window follows Now playing's song
  });
  onLiked(() => renderTracks()); // a heart filled here, in Now playing or by the phone
  onSaveChange(() => renderAlbum()); // the album's Undo tag changes button comes and goes
  on("library", () => load());
  on("drive", () => load());
  // Check quality found something (or no longer does): the card's dot and word and the page's Quality follow
  on("quality", (e) => {
    const a = albums().find((x) => x.folder === e.folder);
    if (!a || !e.quality?.verdict) return;
    a.verdict = KEPT_VERDICTS.has(e.quality.verdict) ? e.quality.verdict : "";
    a.verdict_detail = a.verdict ? e.quality.detail || "" : "";
    a.verdict_cutoff_hz = a.verdict ? e.quality.cutoff_hz || null : null;
    a.verdict_codec = a.verdict ? e.quality.codec || null : null;
    renderRows();
    if (state.selected === e.folder) renderAlbum();
  });
  on("added", () => loadAdded());
  on("progress", (e) => {
    if (e.stage === "library" && e.job_id === state.data?.scanning) {
      state.progress = e;
      renderScan();
    }
  });
  mountHealth({
    libraryChanged: () => {
      load();
      opts.libraryChanged && opts.libraryChanged();
    },
    editTags: (folder) => editTags(folder),
    matchTags: (folder, opts) => editTags(folder, { musicbrainz: true, ...opts }),
    openAlbum: (folder) => select(folder),
    thumb: (folder) =>
      coverThumb(albums().find((a) => a.folder === folder) || { folder, has_cover: false }, "thumb.lg"),
    preview: (folder, found) => previewCover(folder, found),
    coverOf: (folder) =>
      folder === state.album?.folder && state.album.cover
        ? { src: coverSrc(state.album), embedded: !/\.(jpe?g|png)$/i.test(state.album.cover) }
        : null,
    analyse: (folder) => audioReport(folder),
  });
  onHealth(() => {
    renderRows();
    renderHealthButton();
    // the open album's state follows the check (only that part is drawn again)
    // (the album's page no longer shows Health check's findings: nothing to redraw)
  });
  renderList();
  renderAlbum();
  loadHealth();
  // Escape leaves an album for the grid (not while a menu, a dialog or an editor has it)
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !state.page || state.editing || menu || !shown()) return;
    if (document.querySelector("dialog[open], .pick-pop") || !document.getElementById("np-pop")?.hidden) return;
    back();
  });
  // Escape clears the ticks (not while an album, a menu or a dialog has it)
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !state.ticked.size || state.page || menu || !shown()) return;
    if (document.querySelector("dialog[open], .pick-pop") || !document.getElementById("np-pop")?.hidden) return;
    clearTicks();
  });
  loadAdded();
}

// ---- new albums: what needs fixing, said once ----------------------------------------------------------------------
async function loadAdded() {
  try {
    added = (await api("/library/added")).albums || [];
  } catch {
    added = [];
  }
  renderAdded();
}

function dismissAdded(folders) {
  added = folders ? added.filter((x) => !folders.includes(x.folder)) : [];
  renderAdded();
  api("/library/added/dismiss", { method: "POST", body: folders ? { folders } : {} }).catch(() => {});
}

function renderAdded() {
  if (!els.added) return;
  if (!added.length) return clear(els.added);
  const shown = added.slice(0, 3);
  clear(
    els.added,
    h(
      "div.added-note",
      { role: "status" },
      h(
        "div.added-rows",
        ...shown.map((x) =>
          h(
            "button.added-row",
            {
              type: "button",
              onclick: () => {
                dismissAdded([x.folder]);
                select(x.folder);
              },
            },
            h("b.ellipsis", "New: ", x.album || x.folder),
            h("span.ellipsis", x.problems.join(" · ")),
          ),
        ),
        added.length > shown.length
          ? h("span.small", `and ${added.length - shown.length} more in Check library`)
          : null,
      ),
      h(
        "button.added-x",
        { type: "button", title: "Dismiss", "aria-label": "Dismiss", onclick: () => dismissAdded() },
        icon("x"),
      ),
    ),
  );
}

let scanPoll = 0;
export async function load() {
  try {
    state.data = await api("/library");
    // A to Z, with no rank; folders opened on their own aren't the library
    state.data.albums = (state.data.albums || []).filter((a) => !a.opened).sort(compareTitleOrder);
  } catch (e) {
    state.data = { error: errorText(e), albums: [] };
  }
  if (state.progress?.job_id !== state.data.scanning) state.progress = jobs.get(state.data.scanning)?.progress || null;
  // while the server reads the folder, ask again each second too: a read that ends before the page's event socket is
  // open sends its "library" event to no one, and Albums stayed on "Reading the library…"
  clearTimeout(scanPoll);
  if (state.data.scanning) scanPoll = setTimeout(load, 1000);
  hooks.count && hooks.count(state.data.albums?.length || 0);
  renderRows();
  if (!state.selected) renderAlbum(); // the empty right says the right thing once the library is known
  // an album is gone only once the folder has been read again: while it is being read (after a fix) the list is empty
  if (state.selected && state.data.scanned && !state.data.albums.some((a) => a.folder === state.selected)) {
    back();
  } else if (state.selected && state.data.albums.length && !state.editing) {
    // the open album may have changed (a cover or tracks added by a fix): show it as it is now
    api("/library/album", { query: { folder: state.selected } })
      .then((al) => {
        if (al.folder === state.selected) {
          state.album = al;
          renderAlbum();
        }
      })
      .catch(() => {});
  }
}

export function albums() {
  return state.data?.albums || [];
}
/** Whether a music folder is set (true until the library has been read, so nothing flashes "Where's your music?"). */
export function hasFolder() {
  return state.data ? !!state.data.root : true;
}

/** Songs played on the phone, by album folder. */
export function plays() {
  return state.data?.plays || {};
}

/* * The colour of the song in Now playing: its album's, as its band is washed ("" when nothing is). When the queue has
 *  played to its end, Now playing still shows the last song's album, and so does every window, until Now playing is emptied. */
let lastPath = "";
export function playingColour() {
  const t = track();
  if (t?.path) lastPath = t.path;
  const path = t?.path || (now.album ? lastPath : "");
  if (!path) return "";
  const folder = path.includes("/") ? path.slice(0, path.lastIndexOf("/")) : "";
  return albums().find((a) => a.folder === folder)?.colour || "";
}

/* * The grids' colour: none, off-white (light) or charcoal (dark): only an album's own page is washed in its colour
 * */
export function gridColour() {
  return "";
}

/** A loading screen in between (an album, its tags, its pressings, a spectrogram being read), on the paper. */
export function loadingBox(...words) {
  return h("div.empty", h("span.spinner"), ...words);
}

// ---- the grid or one album, and the window's wash -------------------------------------------------------------------
// Albums is showing (its view is the active one, not Health check's report)
const shown = () => !!list?.closest(".view")?.classList.contains("active") && !state.report;

/* * The grid, or an album filling the window; the whole window, top bar included, on that album's wash while it's
 *  open. Called again by main.js as the tabs change: any other tab is paper. */
export function refreshPage() {
  const view = list?.closest(".view");
  if (!view) return;
  view.classList.toggle("page-open", !!state.page && !state.report);
  repaint();
}

// the window's colour while Albums shows: the open album's page only (wash.js repaint); the grid, Health check and the
// album's Edit tags, Check quality and Add pressing info are on the paper
function pageColour() {
  if (state.report || !state.page || state.editing) return null;
  return albums().find((a) => a.folder === state.page)?.colour || NO_COVER;
}

/** Back to the grid, scrolled to where it was. */
export function back() {
  if (!state.page && !state.selected) return;
  if (state.selected) resetCovers();
  state.selected = state.album = state.page = null;
  state.editing = false;
  renderAlbum();
  refreshPage();
  renderRows();
  if (els.rows) els.rows.scrollTop = gridScroll;
  els.rows?.querySelector(".album-card.on")?.focus({ preventScroll: true });
}

// covers come from /library/cover: a cover file, or the picture embedded in the tracks when there is no file
export function coverUrl(folder) {
  return url("/library/cover", { folder });
}
// lists use a 128 px copy made once on the computer, not the whole cover file
export function coverThumbUrl(folder, px = 0) {
  return url("/library/cover", { folder, thumb: "1", ...(px ? { px: String(px) } : {}) });
}
const coverSrc = (al) => url("/library/cover", { path: al.cover, v: String(Date.now()).slice(0, -4) });

export function coverThumb(entry, cls = "thumb", px = 0) {
  if (!entry.has_cover) return h("div." + cls, icon("image"));
  const img = h("img." + cls, { src: coverThumbUrl(entry.folder, px), alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(h("div." + cls, icon("image"))));
  return img;
}

// ---- the list ----------------------------------------------------------------------------------------------------
// the grid: cover cards, the search in the top bar, what needs fixing said on Health check's tab
function renderList() {
  els.rows = h("ul.album-grid.scroll", { "aria-label": "Albums", onkeydown: gridKeys });
  els.bar = h("div.pick-bar", { role: "region", "aria-label": "Selected albums", hidden: true });
  clear(list, els.rows, els.bar);
  renderRows();
  renderHealthButton();
}

/** The top bar's search, for Albums: any tag (tagsearch.js). */
export function setFilter(text) {
  state.filter = text;
  renderRows();
}

// Health check: how many albums need attention (the red and amber lines; the notes aren't counted), on its tab and
// the top bar's (main.js)
function renderHealthButton() {
  const d = healthData(),
    c = d?.counts;
  // albums as Albums lists them, as Health check's summary counts them (folders to sort apart)
  const n =
    c && d?.checked ? (d.albums || []).filter((a) => a.group && a.track_count && a.in_layout !== false).length : 0;
  hooks.health && hooks.health(n, checking());
  hooks.report && hooks.report(state.report);
}

/** Health check (the top bar's tab): the library's report on the right, in the album's place. */
export function openReport() {
  state.report = true;
  state.editing = false;
  state.selected = null;
  state.album = null;
  state.page = null;
  refreshPage();
  renderRows();
  renderHealthButton();
  const box = h("div.card.report-card");
  wash(pane, null);
  clear(pane, h("div.tools-page", toolsCards(), h("div.tools-main", box)));
  showReport(box);
}

// the Tools tab: the tools as text tabs, the one chosen under them. Check library (tags, covers, duplicates: quick), Scan
// audio (every song decoded: damage, and with Settings' Quality check on, upscaled from 16-bit or made from a compressed file), Clean tags and Even loudness each a card
const OPEN_TOOL = {
  false: openChecks,
  scan: openScan,
  cleanup: openCleanup,
  loudness: openLoudness,
  organize: openOrganize,
};
let healthCount = { n: 0, busy: false };
const countWords = () => (healthCount.busy ? "…" : healthCount.n ? String(healthCount.n) : "");
export function setHealthCount(n, busy) {
  healthCount = { n, busy };
  for (const el of document.querySelectorAll("[data-health-count]")) el.textContent = countWords();
}
function toolsCards() {
  const now = currentTool();
  const root = partTabs(
    "Tools",
    TOOLS.map(([key, label]) => [String(key), label, ""]),
    String(now),
    (key) => OPEN_TOOL[key](),
  );
  // Check library says how many albums need attention, whichever tool is open
  const first = root.querySelector('.part-tab[data-part="false"]');
  first?.append(
    " ",
    h("span.part-count", { "data-health-count": "", "aria-label": "albums need attention" }, countWords()),
  );
  return root;
}
onToolChange((name) => {
  for (const root of document.querySelectorAll(".part-head:has([aria-label=Tools])")) {
    markPart(root, String(name));
  }
});

// reading a newly chosen library: how many albums the walk has found, then a bar as each one is read
function renderScan() {
  if (!els.scanBar?.isConnected) return;
  const p = state.progress;
  const reading = p?.step === "reading" && p.total;
  els.scanBar.parentNode.classList.toggle("indeterminate", !reading);
  els.scanBar.style.width = reading ? `${Math.round((100 * p.index) / p.total)}%` : "";
  els.scanText.textContent = reading
    ? `${p.index.toLocaleString()} of ${p.total.toLocaleString()} albums`
    : p?.found
      ? `Finding albums: ${p.found.toLocaleString()}`
      : "Finding albums…";
}

// the albums shown, A to Z as on the phone (rules.js), narrowed by the tag search (tagsearch.js); `found` remembers the
// song a search hit
const found = new Map();
function visible() {
  const terms = parseQuery(state.filter);
  found.clear();
  return albums().filter((a) => {
    if (!terms.length) return true;
    const m = matchAlbum(a, terms);
    if (m?.song) found.set(a.folder, m.song);
    return !!m;
  });
}

function renderRows() {
  if (!els.rows) return;
  const d = state.data;
  if (!d) return clear(els.rows, h("li.empty", h("span.spinner"), "Reading the library…"));
  if (d.error) return clear(els.rows, h("li.empty", icon("alert"), h("b", "Couldn't read the library"), d.error));
  if (!d.root) {
    return clear(els.rows, noFolder("li.empty"));
  }
  if (d.scanning && !d.albums.length) {
    els.scanBar = h("i");
    els.scanText = h("span.small");
    clear(
      els.rows,
      h("li.empty.scan", h("b", "Reading the library…"), h("div.progress.scan-bar", els.scanBar), els.scanText),
    );
    return renderScan();
  }
  if (!d.albums.length && d.library_ok === false) {
    // a drive or a network share that isn't there, or just a folder that doesn't exist (a typo)
    const drive = /^\/Volumes\/|^\/media\/|^\/mnt\/|^\\\\|^[D-Zd-z]:/.test(d.root);
    return clear(
      els.rows,
      h(
        "li.empty",
        icon("alert"),
        h("b", drive ? "Drive not connected" : "Folder not found"),
        h("span", drive ? `Connect ${d.root}.` : d.root),
        h(
          "button.btn.secondary.sm",
          { type: "button", onclick: () => hooks.chooseFolder && hooks.chooseFolder() },
          "Choose another folder",
        ),
      ),
    );
  }
  if (d.better_root) return clear(els.rows, betterRootNote(d), unreadableNote(d.unreadable));
  if (!d.albums.length) {
    // an empty folder says so and the ways on
    return clear(
      els.rows,
      d.unsorted?.length
        ? null
        : h(
            "li.empty",
            icon("library"),
            h("b", "This folder is empty"),
            h("span", { style: { fontFamily: "var(--mono)" } }, d.root),
            h(
              "div.row",
              h(
                "button.btn.primary.sm",
                { type: "button", onclick: () => document.querySelector('[data-view="add"]')?.click() },
                "Add Music",
              ),
              h(
                "button.btn.secondary.sm",
                { type: "button", onclick: () => hooks.chooseFolder && hooks.chooseFolder() },
                "Choose another folder",
              ),
            ),
          ),
      unsortedNote(d.unsorted, true),
      unreadableNote(d.unreadable),
    );
  }
  const rows = visible();
  // how many albums, by the search: "25 albums", or "3 of 25" while it narrows them
  const count = document.getElementById("top-count");
  if (count)
    count.textContent = state.filter.trim()
      ? `${rows.length} of ${d.albums.length}`
      : `${plural(d.albums.length, "album")}`;
  if (!rows.length)
    return clear(
      els.rows,
      h(
        "li.empty",
        icon("search"),
        h("b", "Nothing matches"),
        h("span", `No title, artist, label or song has “${state.filter.trim()}”.`),
        h(
          "button.btn.secondary.sm",
          {
            type: "button",
            onclick: () => {
              const box = document.getElementById("top-search");
              box.value = "";
              box.dispatchEvent(new Event("input", { bubbles: true }));
              box.focus();
            },
          },
          "Clear search",
        ),
      ),
    );
  // each album a card: the cover full width, then its title (with the live scope while it plays), artist and year, and
  // its quality as a dot and one word
  const last = state.selected || state.lastOpened;
  clear(
    els.rows,
    ...rows.map((a) => {
      const q = qualityOf(a);
      return h(
        "li.card-item",
        h(
          "button.card-tick",
          {
            type: "button",
            "data-folder": a.folder,
            "aria-pressed": "false",
            "aria-label": `Select ${a.album || a.folder}`,
            onclick: () => tick(a.folder),
          },
          icon("check"),
        ),
        h(
          "button.album-card" + (a.folder === last ? ".on" : ""),
          {
            type: "button",
            onclick: () => select(a.folder),
          }, // named by its words (title, artist, year), not its folder
          cardCover(a),
          h(
            "span.card-text",
            h(
              "span.card-names",
              h(
                "span.card-title",
                h("b", a.album || a.folder),
                // the album's own colour's ink, as the scope on its page; the grid is on the playing album's wash, so it's
                // the words' ink too
                now.album?.folder === a.folder ? nowMark(a.colour || NO_COVER) : null,
              ),
              h("span.card-sub", [a.artist, a.year].filter(Boolean).join(" · ")),
              found.has(a.folder) ? h("span.card-sub.ellipsis", icon("music"), " ", found.get(a.folder)) : null,
              q.word ? h("span.card-fmt", h("span.state-dot." + q.dot), q.word) : null,
            ),
          ),
        ),
      );
    }),
    unsortedNote(d.unsorted),
    unreadableNote(d.unreadable),
  );
  paintTicks();
}

// ---- ticking albums to send: a tick on each card, and a bar with Send… and Clear while any is ticked ---------------
function tick(folder) {
  state.ticked.has(folder) ? state.ticked.delete(folder) : state.ticked.add(folder);
  paintTicks();
}

function clearTicks() {
  state.ticked.clear();
  paintTicks();
}

// updated in place, so the focus stays on the tick that was pressed
function paintTicks() {
  if (!els.rows || !els.bar) return;
  const here = new Set((state.data?.albums || []).map((a) => a.folder));
  for (const f of [...state.ticked]) if (!here.has(f)) state.ticked.delete(f);
  const n = state.ticked.size;
  els.rows.classList.toggle("ticking", n > 0);
  for (const b of els.rows.querySelectorAll(".card-tick")) {
    const on = state.ticked.has(b.dataset.folder);
    b.classList.toggle("on", on);
    b.setAttribute("aria-pressed", String(on));
  }
  els.bar.hidden = !n;
  if (!n) return clear(els.bar);
  clear(
    els.bar,
    h("span.pick-count", { role: "status" }, `${plural(n, "album")} selected`),
    h(
      "button.btn.primary.sm",
      {
        type: "button",
        onclick: () =>
          window.dispatchEvent(new CustomEvent("flacmn:send-albums", { detail: { folders: [...state.ticked] } })),
      },
      "Send…",
    ),
    h("button.btn.ghost.sm", { type: "button", onclick: clearTicks }, "Clear"),
  );
}

// a card's cover: square, full width; none: the album's colour with the image icon
function cardCover(a) {
  const blank = () =>
    h("div.card-cover.blank.wash", { style: washStyle(a.colour, a.colour || a.folder) }, icon("image"));
  if (!a.has_cover) return blank();
  const img = h("img.card-cover", { src: coverThumbUrl(a.folder, 520), alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(blank()));
  return img;
}

// arrow keys move between cards, a row up or down by where they sit on screen; Enter opens (they are buttons)
function gridKeys(e) {
  if (
    document.activeElement?.matches?.(".album-card") &&
    typeJump(e, [...els.rows.querySelectorAll(".album-card")], (c) => c.querySelector(".card-title b, b")?.textContent)
  )
    return;
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
  const cards = [...els.rows.querySelectorAll(".album-card")],
    i = cards.indexOf(document.activeElement);
  if (i < 0 || !cards.length) return;
  e.preventDefault();
  const top = (c) => c.getBoundingClientRect().top;
  const next = cards.findIndex((c) => top(c) > top(cards[0]) + 1),
    cols = next < 0 ? cards.length : next;
  const to = {
    ArrowLeft: i - 1,
    ArrowRight: i + 1,
    ArrowUp: i - cols,
    ArrowDown: i + cols,
    Home: 0,
    End: cards.length - 1,
  }[e.key];
  cards[Math.max(0, Math.min(cards.length - 1, to))].focus();
}

// the music folder chosen is one above the albums (~/Music, with Apple Music's albums in Media.localized/Music):
// offered before Organize files, which would move them out of the app's folder
function betterRootNote(d) {
  const b = d.better_root,
    sep = d.root.includes("\\") && !d.root.includes("/") ? "\\" : "/";
  return h(
    "li.empty",
    icon("folder"),
    h("b", `Your ${b.albums} albums are in a folder inside this one`),
    h("span", { style: { fontFamily: "var(--mono)" } }, b.folder),
    h(
      "button.btn.primary.sm",
      {
        type: "button",
        onclick: () =>
          hooks.useFolder && hooks.useFolder(d.root.replace(/[\\/]+$/, "") + sep + b.folder.split("/").join(sep)),
      },
      "Use that folder",
    ),
  );
}

// albums not in <Artist>/<Album> folders aren't listed: said under the list, with the way to sort them
function unsortedNote(list, alone = false) {
  if (!list?.length) return null;
  const songs = list.reduce((n, u) => n + u.files, 0);
  const sort = () => {
    hooks.openHealth ? hooks.openHealth() : openReport();
    openOrganize();
  };
  const title = list.map((u) => (u.folder === "." ? "(the music folder itself)" : u.folder)).join("\n");
  // nothing listed yet: this is the way in, said plainly; under a list, a small note
  if (alone) {
    return h(
      "li.empty",
      { title },
      icon("folder"),
      h("b", `${plural(songs, "song")} not in Artist/Album folders`),
      h(
        "div.row",
        h("button.btn.primary.sm", { type: "button", onclick: sort }, "Organize files"),
        h(
          "button.btn.secondary.sm",
          { type: "button", onclick: () => hooks.chooseFolder && hooks.chooseFolder() },
          "Choose another folder",
        ),
      ),
    );
  }
  return h(
    "li.empty.small",
    { title },
    icon("folder"),
    h("span", `${songs} more song${songs === 1 ? "" : "s"} to sort`),
    h("button.btn.secondary.sm", { type: "button", onclick: sort }, "Organize files"),
  );
}

// folders the read couldn't open (no permission, a broken drive): said under the list, so they aren't silently missing
function unreadableNote(list) {
  if (!list?.length) return null;
  const first = list[0];
  return h(
    "li.empty.small",
    { title: list.map((u) => `${u.folder}: ${u.reason}`).join("\n") },
    icon("alert"),
    h(
      "span",
      `Couldn't open ${list.length === 1 ? "a folder" : `${list.length} folders`}: ${first.folder} (${first.reason})` +
        (list.length > 1 ? ` and ${list.length - 1} more` : ""),
    ),
  );
}

/* * The small live scope beside the song playing and its album's title (a dot while paused), in the wash's ink, as on
 * the phone. */
function nowMark(colour) {
  const canvas = h("canvas.now-mark", { "aria-label": audio.paused ? "Paused" : "Playing", role: "img" });
  new MiniScope(canvas, () => audio, inkOn(colour));
  return canvas;
}

// each album's thumbnail is made once and moved into the row each time the list is drawn again (every key typed in
// the search), so its cover isn't asked for again; a new album list from the server makes new ones
const thumbs = new WeakMap();
function listThumb(a) {
  let el = thumbs.get(a);
  if (!el) {
    el = coverThumb(a, "thumb.lg");
    el.addEventListener("error", () => thumbs.delete(a)); // a cover that didn't load is asked for again next time
    thumbs.set(a, el);
  }
  return el;
}

// ---- one album -------------------------------------------------------------------------------------------------------
/** Show one album (from another screen). The list is loaded first if it isn't yet. */
export async function openAlbum(folder) {
  if (!state.data) await load();
  await select(folder);
}

/** An album's Audio report (from Tools › Scan audio's list). */
export async function openAlbumReport(folder) {
  if (!state.data) await load();
  await audioReport(folder);
}

// Edit tags: the album's page becomes the editor; when it closes, the album is read again if anything was saved
// opened from Health check's report: a way back to it, and Cancel or Save go back to it too
function editTags(folder, opts = {}) {
  const fromReport = state.report;
  leaveReport();
  state.editing = true;
  const box = h("div.card.tag-edit-card");
  albumWash(folder);
  clear(pane, box); // one way back: the page's own (← the album, Cancel), not "← Albums" too
  const toReport = () => {
    state.editing = false;
    openReport();
  };
  if (fromReport) opts = { ...opts, back: { label: "Check library", go: toReport } };
  opts = { pressing: () => addPressing(folder), ...opts }; // Add pressing info is in Edit tags
  openTagEditor(
    box,
    folder,
    async (saved) => {
      if (fromReport) {
        toReport();
        if (saved) load();
        return;
      }
      state.editing = false;
      if (saved || state.album?.folder !== folder) {
        await select(folder);
        if (saved) load();
      } else renderAlbum();
    },
    opts,
  );
}

// Edit tags, Check quality and Add pressing info are on the paper, not the album's wash
function albumWash(folder) {
  wash(pane, null);
  state.page = folder;
  refreshPage();
}

// An album without a cover: the empty tile, the biggest thing on its page, is the way to find one: it presses the
// page's Find covers (health.js keeps the search), whose own button stands aside until a search runs
function blankCover() {
  return h(
    "button.up-cover.cover-blank",
    { type: "button", onclick: () => pane.querySelector(".cover-find")?.click() },
    icon("search"),
    h("span", "Find covers"),
  );
}

// a cover found (Find more covers) shows in the big cover's place; null: the album's own again
function previewCover(folder, found) {
  if (!els.bigCover?.isConnected || state.album?.folder !== folder) return;
  const want = found ? `${found.src}|${!!found.prev}|${!!found.next}` : "";
  if ((els.bigCover.dataset.preview || "") === want) return;
  const al = state.album;
  // a found cover, with its previous and next on it
  const arrow = (dir, fn) =>
    h(
      `button.cover-arrow.${dir}`,
      {
        type: "button",
        disabled: !fn,
        "aria-label": dir === "prev" ? "Previous cover" : "Next cover",
        onclick: () => fn && fn(),
      },
      icon(dir === "prev" ? "back" : "forward"),
    );
  const next = found
    ? h(
        "div.up-cover.cover-preview",
        { title: found.title },
        h("img", { src: found.src, alt: found.alt }),
        arrow("prev", found.prev),
        arrow("next", found.next),
        h(
          "button.cover-arrow.close",
          { type: "button", "aria-label": "Close the cover search", title: "Close", onclick: () => found.close() },
          icon("x"),
        ),
      )
    : al.cover
      ? h("img.up-cover", { src: coverSrc(al), alt: "" })
      : blankCover();
  next.dataset.preview = want;
  els.bigCover.replaceWith(next);
  els.bigCover = next;
}

// "← Albums", at the page's top left: back to the grid
function backLink() {
  return h("button.back-link", { type: "button", onclick: () => back() }, "← Albums");
}

// Add pressing info: the album's page becomes the list of its pressings (pressing.js) until one is used or Cancel
function addPressing(folder) {
  state.editing = true;
  const box = h("div.card.tag-edit-card");
  albumWash(folder);
  clear(pane, box); // one way back: the page's own (← the album, Cancel), not "← Albums" too
  openPressings(
    box,
    folder,
    async (saved) => {
      state.editing = false;
      if (saved) {
        await select(folder);
        load();
      } else renderAlbum();
    },
    () => editTags(folder, { musicbrainz: true }),
  );
}

// the Audio report: the album's page becomes its last Scan audio report (quality.js) until Back
async function audioReport(folder) {
  if (state.album?.folder !== folder) await select(folder);
  if (!state.album) return;
  state.editing = true; // keeps the page from being redrawn underneath
  const box = h("div.card.tag-edit-card.quality-card");
  albumWash(folder);
  clear(pane, box); // one way back: the page's own (← the album, Cancel), not "← Albums" too
  openAudioReport(box, state.album, () => {
    state.editing = false;
    renderAlbum();
  });
}

/** Albums (the top bar's tab): an album's place again, if Health check's report was there. */
export function closeReport() {
  if (!state.report) return;
  leaveReport();
  renderAlbum();
}

function leaveReport() {
  if (!state.report) return;
  state.report = false;
  hideReport();
  renderHealthButton();
}

async function select(folder) {
  if (folder !== state.selected) {
    resetCovers();
    if (lastSave.folder !== folder) forgetSave();
    state.credits = false;
  }
  leaveReport();
  if (!state.page && els.rows) gridScroll = els.rows.scrollTop; // the grid, to come back to where it was
  state.editing = false;
  state.selected = state.page = state.lastOpened = folder;
  refreshPage(); // the window takes the album's wash at once, before its page is read
  wash(pane, albums().find((a) => a.folder === folder)?.colour || NO_COVER);
  // the title, its facts and the cover from the library's entry at once; the songs when they're read
  if (albums().some((a) => a.folder === folder)) renderAlbum({ folder, tracks: [], cover: null, provisional: true });
  else clear(pane, backLink(), h("div.empty", h("span.spinner"), "Reading the album…"));
  // the keyboard lands on the album's title, not the page's top
  const heading = pane.querySelector(".up-names h1");
  const was = document.activeElement;
  if (heading && (!was || was === document.body || !was.isConnected || els.rows?.contains(was))) {
    heading.tabIndex = -1;
    heading.focus({ preventScroll: true });
  }
  try {
    const album = await api("/library/album", { query: { folder } });
    if (state.selected !== folder) return; // another album was opened meanwhile
    state.album = album;
    renderAlbum();
    if (state.selected === folder) askUndo(folder); // Undo tag changes while the server keeps a save of it
  } catch (e) {
    clear(pane, backLink(), h("div.empty", icon("alert"), h("b", "Couldn't read the album"), errorText(e)));
  }
}

// Play next / Add to queue, said in a toast (the queue shows in the Now playing card's Up Next)
function queued(fn, al, entry, indices, said) {
  const playing = !!now.album;
  fn(al, entry, indices);
  if (playing) toast(said);
}

// a track's menu, from its "…", a right-click or the keyboard: Play next, Add to queue, Add to playlist
let menu = null,
  menuFrom = null;
function closeMenu() {
  const back = menu?.contains(document.activeElement) ? menuFrom : null;
  menuFrom?.removeAttribute?.("aria-expanded");
  menu?.remove();
  menu = null;
  menuFrom = null;
  back?.isConnected && back.focus({ preventScroll: true });
}
function songMenu(e, al, i, anchor = null) {
  closeMenu();
  menuFrom = anchor || e.currentTarget;
  anchor?.setAttribute("aria-expanded", "true");
  const entry = entryOf(al),
    t = al.tracks[i];
  const item = (label, fn) =>
    h(
      "button",
      {
        type: "button",
        role: "menuitem",
        onclick: () => {
          closeMenu();
          fn();
        },
      },
      label,
    );
  menu = h(
    "div.pick-pop",
    { role: "menu", "aria-label": t.title || t.path },
    item("Play Next", () => queued(playNext, al, entry, [i], "Playing Next")),
    item("Add to Queue", () => queued(addToQueue, al, entry, [i], "Added to Queue")),
    item("Add to Playlist…", () => addToPlaylist(e.target.closest("li") || e.target, [t.path])),
    item(isLiked(t.path) ? "Unlike" : "Like", () => toggleLiked(t.path)),
  );
  document.body.append(menu);
  // under the "…", its right edge at the button's; from the keyboard under the row; else where the click was
  const r = anchor
    ? anchor.getBoundingClientRect()
    : e.type === "keydown"
      ? e.currentTarget.getBoundingClientRect()
      : null;
  const x = anchor ? r.right - menu.offsetWidth : r ? r.left + 40 : e.clientX,
    y = r ? r.bottom + (anchor ? 4 : 0) : e.clientY;
  const below = y + menu.offsetHeight + 8 <= window.innerHeight;
  menu.style.left = `${Math.max(8, Math.min(window.innerWidth - menu.offsetWidth - 8, x))}px`;
  menu.style.top = `${below || !r ? Math.min(window.innerHeight - menu.offsetHeight - 8, y) : Math.max(8, r.top - menu.offsetHeight - 4)}px`;
  dismissOnOutside(menu, anchor, closeMenu);
  if (e.type === "keydown" || e.detail === 0) menu.querySelector("[role=menuitem]")?.focus(); // opened from the keyboard
}
// Escape closes an open menu, and only that (it used to go back to the grid as well), the focus back on its "…"
document.addEventListener(
  "keydown",
  (e) => {
    if (e.key !== "Escape" || !menu) return;
    e.stopImmediatePropagation();
    e.preventDefault();
    closeMenu();
  },
  true,
);

// a click: the track plays, and the album plays on from it; clicking the playing track pauses it
function play(index) {
  if (now.album && now.album.folder === state.album.folder && now.index === index) {
    toggle();
    return;
  }
  playAlbum(state.album, entryOf(state.album), index);
}

function entryOf(al) {
  return (
    albums().find((a) => a.folder === al.folder) || {
      folder: al.folder,
      has_cover: !!al.cover,
      artist: "",
      album: al.folder,
    }
  );
}

// the most common non-empty value
function majority(values) {
  const n = new Map();
  for (const v of values) if (v) n.set(String(v), (n.get(String(v)) || 0) + 1);
  return [...n].sort((a, b) => b[1] - a[1])[0]?.[0] || "";
}

function renderAlbum(fromEntry = null) {
  if (!pane || state.editing || state.report) return;
  const al = fromEntry || state.album;
  if (!al) {
    // no album open: the grid fills the window (the empty states are said in the grid's place)
    if (!state.selected) {
      wash(pane, null);
      clear(pane);
    }
    return;
  }
  const entry = entryOf(al),
    tracks = al.tracks;
  wash(pane, entry.colour || NO_COVER, entry.colour || entry.folder); // the album's page is a wash of its colour, as on the phone
  // the window (top bar included) takes the album's colour again: coming back from Check quality, Edit tags or Add
  // pressing info, which are on the paper, left it on the paper
  if (state.page === al.folder) refreshPage();
  const early = !!al.provisional; // drawn from the library's entry while the songs are read
  const unreadable = !!al.tracks?.length && al.tracks.every((t) => t.error);
  const onHeading = !!document.activeElement?.matches?.(".up-names h1");
  const total = early ? entry.seconds || 0 : tracks.reduce((s, t) => s + (t.length || 0), 0);
  const songCount = early ? entry.tracks || 0 : tracks.length;
  const cover = al.cover
    ? h("img.up-cover", { src: coverSrc(al), alt: "" })
    : early && entry.has_cover
      ? h("img.up-cover", { src: coverUrl(al.folder), alt: "" })
      : blankCover();
  // the album's tags not already beside the cover (title, artist, year, tracks, format), as most of its tracks say;
  // only the ones it has
  const tag = (els.tag = (k) => majority(tracks.map((t) => t[k])));
  // everything under the title and artist as details, each a small label over its value, in rows filling the space: the
  // quality, the format, the source, the size, the release year, label and catalogue number, each when it's there.
  // Quality is the card's word and what Check quality found; the source (CD, Vinyl) is a fact of its own, no longer
  // standing in for the word
  const facts = [
    ["Year", (tag("date") || entry.year || "").slice(0, 4)],
    ["Songs", songCount ? String(songCount) : ""],
    ["Length", total ? fmtTime(total) : ""],
    ["Size", entry.size ? fmtBytes(entry.size) : ""],
    ["Format", withUnits(entry.format_label === "?" ? "" : entry.format_label)],
    ["Quality", qualityWord(entry)],
    ["Source", entry.source?.label || ""],
    ["Label", tag("label")],
    ["Catalogue no.", tag("catalog")],
  ].filter(([, v]) => v);
  const all = al.tracks.map((_, i) => i);
  const more = (e) => {
    closeMenu();
    const r = e.currentTarget.getBoundingClientRect();
    const item = (label, fn) =>
      h(
        "button",
        {
          type: "button",
          role: "menuitem",
          onclick: () => {
            closeMenu();
            fn();
          },
        },
        label,
      );
    menu = h(
      "div.pick-pop",
      { role: "menu", "aria-label": `More for ${entry.album || al.folder}` },
      item("Play Next", () => queued(playNext, al, entry, all, "Playing Next")),
      item("Add to Queue", () => queued(addToQueue, al, entry, all, "Added to Queue")),
      item("Add to Playlist…", () =>
        addToPlaylist(
          e.target,
          al.tracks.map((t) => t.path),
        ),
      ),
    );
    document.body.append(menu);
    menu.style.left = `${Math.min(window.innerWidth - menu.offsetWidth - 8, r.left)}px`;
    menu.style.top = `${r.bottom + 4}px`;
    dismissOnOutside(menu, e.currentTarget, closeMenu);
  };
  els.tracks = h("ol.track-list.scroll", { "aria-label": "Tracks" });
  els.cover = h("section.cover-section", { "aria-label": "Cover" });
  if (entry.source?.pending) checkSource(entry);
  // the spread: the left half is the cover, its colours, This album and finding another cover; the right half the
  // title, the tools, its state and the songs
  clear(
    pane,
    backLink(),
    h(
      "div.album-spread",
      h("div.spread-left", (els.bigCover = cover)),
      h(
        "div.spread-right",
        // the colours a column at the title's left; the title, the album's details as a row under it, and Play and More
        // under those, at their left; the other buttons a column at the right from the top, all outlined and one width
        h(
          "div.spread-head",
          colourPicker(al, entry),
          h(
            "div.spread-title",
            h("div.up-names", h("h1", entry.album || al.folder), h("p.up-artist", entry.artist)),
            facts.length
              ? h(
                  "dl.facts.facts-row",
                  { "aria-label": "About this album" },
                  ...facts.map(([k, v]) => h("div", h("dt", k), h("dd.ellipsis", { title: v }, v))),
                )
              : null,
            h(
              "div.play-more",
              // Play says so and is the page's one filled button; the curation buttons stay first, at the right
              h(
                "button.btn.primary.lg.album-play",
                {
                  type: "button",
                  "aria-label": `Play ${entry.album || al.folder}`,
                  disabled: al.provisional || unreadable || null,
                  title: unreadable ? UNREADABLE : null,
                  onclick: () => playAlbum(al, entry, 0),
                },
                icon("play"),
                h("span.btn-label", "Play"),
              ),
              // Shuffle beside Play (owner, 2026-12-09: "shuffle should be added outside of the queue")
              al.tracks?.length > 1
                ? h(
                    "button.btn.secondary.lg.album-shuffle",
                    {
                      type: "button",
                      "aria-label": `Shuffle ${entry.album || al.folder}`,
                      disabled: al.provisional || unreadable || null,
                      title: unreadable ? UNREADABLE : null,
                      onclick: () => playAlbum(al, entry, 0, { shuffle: true }),
                    },
                    icon("shuffle"),
                    h("span.btn-label", "Shuffle"),
                  )
                : null,
              h(
                "button.btn.secondary.lg.icon-only",
                {
                  type: "button",
                  "aria-label": `More for ${entry.album || al.folder}`,
                  "aria-haspopup": "menu",
                  title: "More",
                  disabled: early || null,
                  onclick: more,
                },
                icon("more"),
              ),
              // Credits beside Play and More
              (els.creditsBtn = early ? null : creditsButton(al.folder)),
            ),
          ),
          h(
            "div.up-actions.spread-buttons",
            h("button.btn.secondary.lg", { type: "button", onclick: () => editTags(al.folder) }, "Edit tags"),
            h("button.btn.secondary.lg", { type: "button", onclick: () => audioReport(al.folder) }, "Audio report"),
            // straight to the phone from the album (owner, 2026-12-09: "Send to phone in album view")
            early ? null : sendToPhone(al.folder, entry, unreadable),
            // the tags just saved can be put back, until another album or tab is opened
            lastSave.folder === al.folder
              ? h(
                  "button.btn.secondary.lg",
                  {
                    type: "button",
                    title: "Undo the last tag save",
                    onclick: () =>
                      undoSave(al.folder, lastSave.id, async () => {
                        await select(al.folder);
                        load();
                      }),
                  },
                  "Undo tag changes",
                )
              : null,
            els.cover,
          ),
        ),
        // no quality or tags warnings here: those are Health check's a long album's songs scroll inside their list,
        // with a scroll bar always shown
        (els.songs = h(
          "section.tracks-section",
          { "aria-label": state.credits ? "Credits" : "Tracks" },
          state.credits ? creditsList(al.folder) : els.tracks,
        )),
      ),
    ),
  );
  // the left column only as wide as the cover, as big as it was: the height there is, or 1.15 parts of 2.15 of the
  // width, so the colours sit by it and the right side takes the rest
  const spread = pane.querySelector(".album-spread");
  const side = () => {
    const w = spread.clientWidth,
      hgt = spread.clientHeight;
    if (w < 100 || hgt < 100) return;
    spread.style.setProperty("--cover-side", `${Math.floor(Math.min(hgt - 24, ((w - 32) * 1.15) / 2.15))}px`);
  };
  els.spreadWatch?.disconnect();
  els.spreadWatch = new ResizeObserver(side);
  els.spreadWatch.observe(spread);
  side();
  if (onHeading) {
    const h1 = pane.querySelector(".up-names h1");
    if (h1) {
      h1.tabIndex = -1;
      h1.focus({ preventScroll: true });
    }
  }
  if (early) {
    clear(els.tracks, h("li.empty.tracks-reading", { role: "status" }, h("span.spinner"), "Reading the songs…"));
    return;
  }
  renderTracks();
  selectHealth(al.folder, els.cover);
}

// Send to Phone on the album's page (owner, 2026-12-09): the album goes on On my phone at Medium, as Send Music ›
// Phone's size to start with, and is made ready; a paired phone on this Wi-Fi takes it by itself, with no Receive to
// tap there (flacmn-mobile picks up new albums while it's open). With no phone paired yet, Send Music › Phone pairs one.
const sending = new Set();
// an album none of whose songs can be read: nothing to play or send (Copy to a folder says the same)
const UNREADABLE = "None of its songs can be read";
function sendToPhone(folder, entry, unreadable = false) {
  const b = h(
    "button.btn.secondary.lg.busy-words",
    {
      type: "button",
      disabled: sending.has(folder) || unreadable || null,
      title: unreadable ? UNREADABLE : null,
      onclick: async () => {
        let link;
        try {
          link = await api("/phone");
        } catch (e) {
          return toast(errorText(e), "bad");
        }
        if (!link.phones?.length) {
          return toast("No phone paired", "", 8000, {
            label: "Pair a phone",
            fn: () => window.dispatchEvent(new CustomEvent("flacmn:open-send")),
          });
        }
        sending.add(folder);
        b.disabled = true;
        b.replaceChildren(h("span.spinner"), "Sending…");
        const name = entry.album || folder;
        try {
          if (!link.running) await api("/phone/start", { method: "POST" });
          const { job_id } = await api("/phone/send", {
            method: "POST",
            body: { folders: [folder], format: "medium" },
          });
          const r = await waitJob(job_id);
          const failed = (r.failed || []).find((x) => x.folder === folder);
          if (failed) toast(`Couldn't send ${name}: ${failed.reason}`, "bad", 8000);
          else toast(`${name} is on its way to your phone`, "good", 6000);
        } catch (e) {
          toast(`Couldn't send ${name}: ${errorText(e)}`, "bad", 8000);
        } finally {
          sending.delete(folder);
          if (b.isConnected) {
            b.disabled = false;
            b.replaceChildren("Send to Phone");
          }
        }
      },
    },
    sending.has(folder) ? [h("span.spinner"), "Sending…"] : "Send to Phone",
  );
  return b;
}

// The album's colour, chosen under its cover: the cover's own colour first, then the other colours the cover offers;
// the album's band and page are washed in the one chosen. Kept on this computer (/library/colour, colours.json), over
// the cover's, and sent to the phone with the albums.
const MAX_COLOURS = 4;
function colourPicker(al, entry) {
  const auto = entry.colour_auto || NO_COVER,
    current = entry.colour || auto;
  const choose = async (c) => {
    try {
      await api("/library/colour", { method: "POST", body: { folder: al.folder, colour: c === auto ? "" : c } });
      await load(); // the card, the page and the window take it
      refreshPage();
    } catch (e) {
      toast(errorText(e), "bad");
    }
  };
  const swatch = (c, label) =>
    h("button.colour-swatch" + (c.toLowerCase() === current.toLowerCase() ? ".on" : ""), {
      type: "button",
      style: `--c: ${c}`,
      "aria-label": label,
      "aria-pressed": String(c.toLowerCase() === current.toLowerCase()),
      onclick: () => choose(c),
    });
  // a visible "Colour" over the swatches: without hover hints nothing said they were colours to choose
  const box = h(
    "div.swatches",
    { role: "group", "aria-label": "The album's colour" },
    h("span.swatch-cap", { "aria-hidden": "true" }, "Colour"),
    swatch(auto, "Colour from the cover"),
  );
  const named = () => `Colour ${box.querySelectorAll(".colour-swatch").length + 1}`; // a number, not its hex code
  // nothing to choose from: the cover's own colour alone, as with no cover at all
  const hideIfAlone = () => {
    box.hidden = box.querySelectorAll(".colour-swatch").length < 2;
  };
  if (!al.cover) {
    if (current !== auto) box.append(swatch(current, named()));
    hideIfAlone();
  } else {
    box.hidden = true; // shown once the cover offers more than its own colour
    palette(coverSrc(al), 8).then((cols) => {
      // more than needed: some may be near the cover's own
      // four colours at most, all different: the cover's own and up to three others
      const seen = [auto];
      for (const c of cols) {
        if (seen.length >= MAX_COLOURS) break;
        if (seen.some((x) => nearColour(x, c))) continue;
        seen.push(c);
        box.append(swatch(c, named()));
      }
      // one chosen before that the cover no longer offers (a new cover) still shows, so it can be seen and changed:
      // in the last place, so there are still four
      if (current !== auto && !box.querySelector(".colour-swatch.on")) {
        if (box.querySelectorAll(".colour-swatch").length >= MAX_COLOURS) box.lastElementChild.remove(); // the caption is a child too
        box.append(swatch(current, named()));
      }
      hideIfAlone();
    });
  }
  return box;
}

// The album's credits, kept beside it once it's matched to MusicBrainz (.flacmn-credits.json, creditsfile.py): a
// Credits button, only when there are some, shows them in the songs' place, by role
const creditsKept = new Map(); // folder -> [{role, people}]
const CREDIT_ROLES = {
  artist: "Artist",
  producer: "Producer",
  writer: "Writer",
  musician: "Musician",
  engineer: "Engineer",
  label: "Label",
};
function creditsButton(folder) {
  // Songs | Credits, both words shown, the one showing chosen
  const pick = (on) => {
    if (state.credits === on) return;
    state.credits = on;
    for (const x of b.children) x.setAttribute("aria-pressed", String((x.dataset.k === "credits") === on));
    if (els.songs) {
      els.songs.setAttribute("aria-label", state.credits ? "Credits" : "Tracks");
      clear(els.songs, state.credits ? creditsList(folder) : els.tracks);
      if (!state.credits) renderTracks();
    }
  };
  const b = h(
    "div.segmented.songs-credits",
    { role: "group", "aria-label": "Show", hidden: true },
    h(
      "button",
      { type: "button", "data-k": "songs", "aria-pressed": String(!state.credits), onclick: () => pick(false) },
      "Songs",
    ),
    h(
      "button",
      { type: "button", "data-k": "credits", "aria-pressed": String(!!state.credits), onclick: () => pick(true) },
      "Credits",
    ),
  );
  const show = (c) => {
    if (c && c.length) b.hidden = false;
  };
  if (creditsKept.has(folder)) show(creditsKept.get(folder));
  else
    api("/library/credits", { query: { folder } })
      .then((r) => {
        creditsKept.set(folder, r.credits || []);
        if (b.isConnected) show(r.credits);
      })
      .catch(() => {});
  return b;
}
function creditsList(folder) {
  const c = creditsKept.get(folder) || [];
  return h(
    "dl.album-credits.scroll",
    c.flatMap((x) => [h("dt", CREDIT_ROLES[x.role] || x.role), h("dd", x.people.map((p) => p.name).join(", "))]),
  );
}

function renderTracks() {
  if (!els.tracks || !els.tracks.isConnected || !state.album) return;
  const al = state.album;
  const albumArtist = majority(al.tracks.map((t) => t.albumartist)) || entryOf(al).artist || "";
  // the list is redrawn as songs change: the row that had the focus keeps it (else the keyboard is back at the page's top)
  const had = els.tracks.contains(document.activeElement)
    ? [...els.tracks.querySelectorAll(".track-row")].indexOf(document.activeElement)
    : -1;
  // and the list stays where it was scrolled: emptied and filled again, it went back to the top whenever a song
  // started (owner, 2026-12-09: "clicking a song in an album scrolls back to the top")
  const scrolled = els.tracks.scrollTop,
    paneScrolled = pane?.scrollTop || 0; // a short window scrolls the page as one
  clear(
    els.tracks,
    ...al.tracks.map((t, i) => {
      const flag = t.error ? "Unreadable" : !t.title ? "No title" : !t.track ? "No track number" : "";
      const playing = now.album?.folder === al.folder && now.index === i;
      const name = t.title || t.path.split("/").pop();
      return h(
        "li.track-item",
        h(
          "button.track-row" + (playing ? ".on" : ""),
          {
            type: "button",
            onclick: () => play(i), // named by its title and length, not its file (aria-keyshortcuts below)
            oncontextmenu: (e) => {
              e.preventDefault();
              songMenu(e, al, i);
            },
            // the menu from the keyboard on the row too (Play next, Add to queue, Add to playlist), as well as its "…"
            onkeydown: (e) => {
              if (e.key === "ContextMenu" || (e.shiftKey && e.key === "F10")) {
                e.preventDefault();
                songMenu(e, al, i);
              }
            },
            "aria-keyshortcuts": "Shift+F10",
            "aria-current": playing ? "true" : null,
          },
          h(
            "span.ellipsis.grow",
            name,
            // the song's own artist when it isn't the album's ("Kendrick Lamar feat. Drake"): features were in the tags but
            // never shown
            guestOf(t, albumArtist) ? h("span.track-artist", ` · ${guestOf(t, albumArtist)}`) : null,
          ),
          flag ? h("span.chip.warn", flag) : null,
          playing ? nowMark(state.album === al ? entryOf(al).colour || NO_COVER : NO_COVER) : null,
          heart(t.path, { inRow: true }),
          h("span.track-len", fmtTime(t.length)),
          h("span.row-more-room", { "aria-hidden": "true" }),
        ),
        // the song's "…" where its + was, shown on hover and focus: Play Next, Add to Queue, Add to Playlist. Beside the
        // row, not in it (a button can't hold one), over the room the row keeps for it
        h(
          "button.btn.ghost.sm.icon-only.row-more",
          {
            type: "button",
            "aria-label": `More for ${name}`,
            title: "More",
            "aria-haspopup": "menu",
            onclick: (e) => {
              e.stopPropagation();
              if (menu && menuFrom === e.currentTarget)
                closeMenu(); // a second click closes it
              else songMenu(e, al, i, e.currentTarget);
            },
          },
          icon("more"),
        ),
      );
    }),
  );
  els.tracks.scrollTop = scrolled;
  if (pane && paneScrolled) pane.scrollTop = paneScrolled;
  if (had >= 0) els.tracks.querySelectorAll(".track-row")[had]?.focus({ preventScroll: true });
}

// a song's artist, said only when it isn't just the album's
function guestOf(t, albumArtist) {
  const a = (t.artist || "").trim();
  return a && a.toLowerCase() !== albumArtist.trim().toLowerCase() ? a : "";
}

// another ripper's log: its checksums are compared with the audio (provenance.py), and CD shown when they all match;
// a log that doesn't match is said once
const mismatchSaid = new Set();
async function checkSource(entry) {
  try {
    const source = await api("/library/source", { query: { folder: entry.folder } });
    entry.source = source;
    if (state.album?.folder === entry.folder) renderAlbum(); // its Quality row says the source now
    if (source.mismatch && !mismatchSaid.has(entry.folder)) {
      mismatchSaid.add(entry.folder);
      toast(`Rip log doesn't match: ${source.mismatch}`);
    }
  } catch {
    /* the label stays as it was */
  }
}
