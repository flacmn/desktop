// Wires the screens together: Albums (home), Artists and Playlists as on the phone, Add Music (files and CDs), Send
// Music (phone, flacmn deck, a CD, a folder) and Settings; the top bar's playing display and Now playing. Connections
// (connections.js) is back, the standalone Connections app folded into its tab.

import { api, connect, on } from "./api.js";
import { startTrace } from "./trace.js";
startTrace(); // the test trace: nothing unless the app runs with LIBMN_TRACE (trace.py)
import { hydrateIcons, h, toast, noFolder } from "./ui.js";
import { repaint, paintPage } from "./wash.js";
import { onChange as onPlay } from "./player.js";
onPlay(repaint); // Albums, Artists and Playlists sit on the playing album's wash: follow the song
import { mountTopbar } from "./topbar.js";
import { mountActivity } from "./activity.js";
// Add Music, Send Music and Settings on the paper
for (const v of ["view-add", "view-send", "view-settings", "view-connections"]) paintPage(v, () => null);
import {
  mountLibrary,
  load as loadLibrary,
  albums as libraryAlbums,
  openAlbum,
  openAlbumReport,
  openReport,
  closeReport,
  setFilter as filterAlbums,
  back as albumsGrid,
  refreshPage,
  hasFolder,
  setHealthCount,
} from "./library.js";
import {
  mountArtists,
  render as renderArtists,
  setFilter as filterArtists,
  back as artistsGrid,
  openArtist,
} from "./artists.js";
import { mount as mountConnections, show as showConnections, setFilter as filterConnections } from "./connections.js";
import { mountPlaylists, load as loadPlaylists, back as playlistsGrid } from "./playlists.js";
import { mountSendMusic, show as showSendMusic, setDeck, openPhone } from "./sendmusic.js";
import { mountAddMusic, show as showAddMusic, discChanged, openFiles } from "./addmusic.js";
import {
  load as loadHealth,
  resetCovers,
  openOrganize,
  openCleanup,
  openLoudness,
  openScan,
  openChecks,
  openNotMatched,
} from "./health.js";
import { forget as forgetSave } from "./tagundo.js";
import { mountNowPlaying } from "./nowplaying.js";
import { likedCount, onLiked } from "./liked.js";
import { mountSettings, showSettings, loadSettings } from "./settings.js";

hydrateIcons();
mountTopbar();

let current = "albums",
  before = "albums";
// Health check is a tab of its own, shown in Albums' right half
const sectionOf = (view) => (view === "health" ? "albums" : view);
function markTabs(view) {
  for (const t of document.querySelectorAll("#tabs .tab")) t.classList.toggle("active", t.dataset.view === view);
  // Health check fills the window: no albums column beside it
  document.getElementById("view-albums").classList.toggle("report-only", view === "health");
}
// No music folder yet: Artists and Add Music show Albums' "Where's your music?" in place of what they'd show
const NEEDS_FOLDER = ["artists", "add"];
function markNoFolder() {
  for (const v of NEEDS_FOLDER) {
    const el = document.getElementById(`view-${v}`);
    if (!el.querySelector(":scope > .no-folder-box")) el.append(noFolder("div.empty.no-folder-box"));
    el.classList.toggle("no-folder", !hasFolder());
  }
}
function show(view) {
  if (view !== current) {
    // leaving resets a cover search, and the album's Undo tag changes
    before = current;
    current = view;
    resetCovers();
    if (sectionOf(view) !== "albums") forgetSave();
  }
  for (const v of document.querySelectorAll(".view")) v.classList.toggle("active", v.id === `view-${sectionOf(view)}`);
  markTabs(view);
  document.getElementById("settings-btn").classList.toggle("active", view === "settings");
  if (view === "settings") showSettings();
  showSearch();
  // the Albums tab goes back to the grid from an open album
  if (view === "albums") {
    closeReport();
    albumsGrid();
    loadLibrary();
  }
  if (view === "health") {
    loadLibrary();
    openReport();
  }
  // each tab goes back to its grid from what it had open
  if (view === "artists") {
    artistsGrid();
    renderArtists();
  }
  if (view === "playlists") {
    playlistsGrid();
    loadPlaylists();
  }
  if (view === "send") showSendMusic();
  if (view === "add") showAddMusic();
  if (view === "connections") showConnections();
  markNoFolder();
  repaint(); // the top bar is on an open album's or artist's wash only while its tab shows it
}
// an album's Send to Phone with no phone paired yet: Send Music › Phone, to pair one (owner, 2026-12-09)
window.addEventListener("flacmn:open-send", () => show("send"));
// albums ticked on Albums: Send Music › Phone with those chosen
window.addEventListener("flacmn:send-albums", (e) => {
  openPhone(e.detail.folders);
  show("send");
});
// albums waiting to be filed are Add Music › Files' second step
window.addEventListener("flacmn:inbox", () => {
  openFiles();
  show("add");
});
// a job's row in the activity strip opens the screen it runs from (activity.js SCREEN)
window.addEventListener("flacmn:job-open", (e) => {
  const k = e.detail?.kind;
  show("health");
  if (k === "tidy") openCleanup();
  else if (k === "loudness") openLoudness();
  else if (k === "scan" || k === "integrity") openScan();
  else if (k === "organize") openOrganize();
  else openChecks();
});
// Tools › Scan audio's list: the album's Audio report, on its page
window.addEventListener("flacmn:audio-report", (e) => {
  show("albums");
  openAlbumReport(e.detail.folder).then(refreshPage);
});
// Connections' "Match them": Tools › Health check › Not matched to MusicBrainz
window.addEventListener("flacmn:not-matched", () => {
  show("health");
  openNotMatched();
});
// albums filed (Add Music › Files): the library and Health check read again
document.addEventListener("flacmn:library-changed", () => {
  loadLibrary();
  loadHealth();
});
for (const b of document.querySelectorAll("[data-view]"))
  b.addEventListener("click", () =>
    show(b.dataset.view === "settings" && current === "settings" ? before : b.dataset.view),
  );
// Escape leaves Settings for the screen you came from
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape" && !e.defaultPrevented && current === "settings" && !document.querySelector("dialog[open]"))
    show(before);
});

// ---- the search, in the top bar: Albums' tag search, or Artists' names when Artists is open; typed anywhere else, it
// searches Albums. Each keeps its own words.
const search = document.getElementById("top-search");
const words = { albums: "", artists: "", connections: "" };
const searching = () => (["artists", "connections"].includes(current) ? current : "albums");
function showSearch() {
  const s = searching();
  search.value = words[s];
  // one short word that fits whenever the field shows (it read "Search ar" at 1440 px); the name says what it searches
  search.placeholder = "Search";
  search.setAttribute(
    "aria-label",
    s === "artists"
      ? "Search artists"
      : s === "connections"
        ? "Search your albums in Connections"
        : "Search albums by any tag",
  );
}
search.addEventListener("input", () => {
  if (!["albums", "health", "artists", "connections"].includes(current)) show("albums");
  const s = searching();
  words[s] = search.value;
  (s === "artists" ? filterArtists : s === "connections" ? filterConnections : filterAlbums)(search.value);
});

// Send Music and Playlists: each a tab only while Settings has it on
function optionalTab(view, on) {
  document.querySelector(`#tabs .tab[data-view="${view}"]`).hidden = !on;
  if (!on && current === view) show("albums");
}
const sendTab = (on) => optionalTab("send", on);

// ---- Albums (home): the card grid, or one album filling the window (page-open); Health check's report shares it ---
const twoUp = (id, paneCls = "") => {
  const view = document.getElementById(id),
    left = h("div.card.list-card"),
    right = h("div.pane" + paneCls);
  view.append(left, right);
  return [left, right];
};
const [libList, libPane] = twoUp("view-albums", ".album-pane");
// the music folder: the system's folder picker in the app's window, Settings' field in a browser
async function useFolder(path) {
  try {
    const r = await api("/settings", { method: "PUT", body: { library: path } });
    if (r.rejected?.length) throw new Error("not saved");
    loadLibrary();
    loadHealth();
    show("albums");
  } catch (e) {
    toast(`Couldn't use ${path}`, "bad");
  }
}
document.addEventListener("flacmn:choose-folder", () => chooseFolder());
async function chooseFolder() {
  const pick = window.pywebview?.api?.choose_folder;
  if (!pick) return show("settings");
  const p = await pick("");
  if (p) useFolder(p);
}
mountLibrary(libList, libPane, {
  openSettings: () => show("settings"),
  chooseFolder,
  useFolder,
  openHealth: () => show("health"),
  count: () => {
    renderArtists();
    markNoFolder();
  },
  // the report opened or left from inside Albums (its link in the list, or an album chosen): the tabs follow
  report: (on) => {
    if (sectionOf(current) !== "albums") return;
    current = on ? "health" : "albums";
    markTabs(current);
  },
  // how many albums need attention: on Check library's tab in Tools, not on the top bar
  health: (n, busy) => setHealthCount(n, busy),
});

// ---- Artists and Playlists -------------------------------------------------------------------------------------------
mountArtists(...twoUp("view-artists", ".album-pane"), {
  openAlbum: (folder) => {
    show("albums");
    openAlbum(folder).then(refreshPage);
  },
});
mountPlaylists(...twoUp("view-playlists", ".album-pane"));
mountConnections(document.getElementById("view-connections"));
mountSendMusic(document.getElementById("view-send"));
mountAddMusic(document.getElementById("view-add"));

// ---- Add Music: a CD going in or coming out (or a disc image standing in for one) opens on the CD screen -------------
async function watchDrive() {
  let status = { present: false };
  try {
    status = await api("/cd");
  } catch {
    /* no drive */
  }
  discChanged(status);
}
watchDrive();
setInterval(watchDrive, 4000);

// the Now playing card (art, scope, XY) opens from the top bar's playing display
mountNowPlaying(document.getElementById("np-pop"));
// its cover and album open the album, its artist the artist's page (owner, 2026-12-09). A playlist's song is found by
// its path: the album whose folder holds it (the longest, for an album inside another's folder)
const folderOf = ({ folder, path }) =>
  folder ||
  libraryAlbums()
    .filter((a) => path && path.startsWith(`${a.folder}/`))
    .sort((a, b) => b.folder.length - a.folder.length)[0]?.folder ||
  "";
const closeNow = () => {
  document.getElementById("np-pop").hidden = true;
};
window.addEventListener("flacmn:open-album", (e) => {
  const folder = folderOf(e.detail);
  if (!folder) return toast("That album isn't in the library");
  closeNow();
  show("albums");
  openAlbum(folder).then(refreshPage);
});
window.addEventListener("flacmn:open-artist", (e) => {
  closeNow();
  show("artists");
  if (!openArtist({ folder: folderOf(e.detail), name: e.detail.name }))
    toast(`${e.detail.name || "That artist"} isn't in the library`);
});
// the long library jobs, under the top bar on every page (activity.js)
mountActivity(document.getElementById("activity"));

// ---- Settings --------------------------------------------------------------------------------------------------------
mountSettings(document.getElementById("view-settings"), {
  changed: (s, values, was) => {
    if ("library" in values) {
      loadLibrary();
      loadHealth();
    }
    if ("quality_check" in values) {
      loadLibrary(); // the albums' verdicts and Health check's quality line follow the switch
      loadHealth();
    }
    if ("library" in values && s.library && s.library !== was?.library) show("albums"); // a new music folder: see what's in it
    if ("send_to_phone" in values) sendTab(s.send_to_phone);
    if ("show_playlists" in values) {
      playlistsOn = !!s.show_playlists;
      playlistsTab();
    }
    if ("show_deck" in values) setDeck(s.show_deck);
  },
});

// ---- start -----------------------------------------------------------------------------------------------------------
let wasDown = false;
on("disconnected", () => {
  if (!wasDown) {
    wasDown = true;
  }
});
on("connected", () => {
  if (wasDown) {
    wasDown = false;
    toast("Reconnected");
  }
});
connect();
// Playlists shows when it's switched on, or once a song is liked (here or on the phone), so Liked songs can be found
let playlistsOn = false;
const playlistsTab = () => optionalTab("playlists", playlistsOn || likedCount() > 0);
onLiked(playlistsTab);
loadSettings()
  .then((s) => {
    sendTab(!!s.send_to_phone);
    playlistsOn = !!s.show_playlists;
    playlistsTab();
    setDeck(s.show_deck);
  })
  .catch(() => {});
loadLibrary();

// No hover hints anywhere: any title that still lands on the page (a library's markup, an icon) is taken off, so
// hovering shows nothing. An icon with no words of its own is named by it; anything with visible words keeps them as
// its name (WCAG 2.5.3: a voice-control user says what they see), the title only describing it.
const hasWords = (el) => !!el.textContent.trim() || el.hasAttribute("aria-labelledby") || !!el.labels?.length;
function noHints(root) {
  for (const el of root.querySelectorAll ? root.querySelectorAll("[title]") : []) {
    const t = el.getAttribute("title");
    if (el.hasAttribute("aria-label")) {
      /* named already */
    } else if (hasWords(el)) {
      if (!el.hasAttribute("aria-description")) el.setAttribute("aria-description", t);
    } else el.setAttribute("aria-label", t);
    el.removeAttribute("title");
  }
}
noHints(document.body);
new MutationObserver((list) => {
  for (const m of list) {
    if (m.type === "attributes" && m.target.hasAttribute?.("title")) noHints(m.target.parentNode || document.body);
    for (const n of m.addedNodes)
      if (n.nodeType === 1) {
        noHints(n);
        if (n.hasAttribute("title")) noHints(n.parentNode);
      }
  }
}).observe(document.body, { subtree: true, childList: true, attributes: true, attributeFilter: ["title"] });

// Text size in the app's window: ⌘+ / ⌘− / ⌘0 (Ctrl on Windows) set the web view's own page zoom (app.py
// Bridge.set_zoom), kept for the next start; pinch and Ctrl+wheel work too (`zoomable`). In a browser its own zoom does
// this, so the keys are left to it.
const ZOOMS = [0.8, 0.9, 1, 1.1, 1.25, 1.5, 1.75, 2, 2.5, 3];
let zoom = Number(localStorage.getItem("flacmn.zoom")) || 1;
const setZoom = (z) => {
  const api = window.pywebview?.api;
  if (!api?.set_zoom) return false;
  zoom = z;
  localStorage.setItem("flacmn.zoom", String(z));
  api.set_zoom(z);
  return true;
};
window.addEventListener("pywebviewready", () => {
  if (zoom !== 1) setZoom(zoom);
});
document.addEventListener("keydown", (e) => {
  if (!(e.metaKey || e.ctrlKey) || e.altKey) return;
  const i = ZOOMS.findIndex((z) => z >= zoom - 1e-6);
  const next =
    e.key === "=" || e.key === "+"
      ? ZOOMS[Math.min(ZOOMS.length - 1, ZOOMS[i] > zoom + 1e-6 ? i : i + 1)]
      : e.key === "-"
        ? ZOOMS[Math.max(0, i - 1)]
        : e.key === "0"
          ? 1
          : null;
  if (next != null && setZoom(next)) e.preventDefault();
});
