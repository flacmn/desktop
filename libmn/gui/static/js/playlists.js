// Playlists, as in flacmn on the phone (its cover: the first four albums' covers tiled, one album's cover, or a picture
// you upload, chosen by clicking the cover), laid out as Albums is: your playlists as cards in a grid filling the
// window; one opened fills the window (play it, rename it, put its songs in order, take songs out, delete it). Liked
// songs is always first: songs liked with their heart, newest first; it can't be renamed or deleted, and taking a song
// out of it unlikes it. "← Playlists", Escape and the Playlists tab go back to the grid. Songs are added from Albums
// with Add to playlist (an album) or a track's + (one song): addToPlaylist below. Kept by the app (playlists.py), by
// each song's path in the music folder.

import { api, url, on } from "./api.js";
import { paintPage, repaint } from "./wash.js";
import { h, clear, icon, fmtTime, toast, errorText, plural } from "./ui.js";
import { now, onChange, playAlbum, toggle, playingPath } from "./player.js";
import { LIKED } from "./liked.js";

const state = { lists: null, selected: null, pl: null, renaming: false, creating: false, confirm: false };
let list = null,
  pane = null,
  view = null,
  last = null;
const els = {};

export function mountPlaylists(listCard, paneEl) {
  list = listCard;
  pane = paneEl;
  view = list.closest(".view");
  list.classList.add("grid-card");
  // the grid and an open playlist on the playing album's wash, paper when nothing plays
  paintPage("view-playlists", () => null); // on the paper
  document.addEventListener("keydown", (e) => {
    if (
      e.key !== "Escape" ||
      e.defaultPrevented ||
      !state.selected ||
      state.renaming ||
      !view.classList.contains("active")
    )
      return;
    if (document.querySelector("dialog[open], .pick-pop") || !document.getElementById("np-pop")?.hidden) return;
    back();
  });
  on("playlists", () => load());
  onChange(renderTracks);
  load();
}

export async function load() {
  try {
    state.lists = (await api("/playlists")).playlists;
  } catch (e) {
    state.lists = [];
    toast(`Couldn't read the playlists: ${errorText(e)}`, "bad");
  }
  renderList();
  if (state.selected && !state.lists.some((p) => p.id === state.selected)) {
    state.selected = null;
    state.pl = null;
  }
  view?.classList.toggle("page-open", !!state.selected);
  if (state.selected) await select(state.selected, true);
  else renderPlaylist();
}

// ---- the list ------------------------------------------------------------------------------------------------------
function renderList() {
  if (!list) return;
  const lists = state.lists || [];
  const create = state.creating
    ? nameForm(
        "",
        async (name) => {
          const p = await api("/playlists", { method: "POST", body: { name } });
          state.creating = false;
          state.selected = p.id;
          await load();
        },
        () => {
          state.creating = false;
          renderList();
        },
      )
    : null;
  const top = els.grid?.isConnected ? els.grid.scrollTop : 0;
  els.grid = h(
    "ul.album-grid.scroll",
    { "aria-label": "Playlists" },
    !lists.length && !state.creating
      ? h(
          "li.empty",
          icon("music"),
          h("b", "No playlists yet"),
          h("span", "Or use Add to Playlist… on an album or song."),
        )
      : null,
    // each a card, as Albums: its cover full width, its name and how many songs
    ...lists.map((p) =>
      h(
        "li",
        h(
          "button.album-card" + (p.id === last ? ".on" : ""),
          {
            type: "button",
            onclick: () => select(p.id),
          },
          coverArt(p, "card-cover"),
          h(
            "span.card-text",
            h(
              "span.card-names",
              h("span.card-title", h("b", p.name)),
              h("span.card-sub", p.count === 1 ? "1 song" : `${p.count} songs`),
            ),
          ),
        ),
      ),
    ),
  );
  clear(
    list,
    h(
      "div.grid-head",
      create || h("h2.list-count", `${plural(lists.length, "playlist")}`),
      create
        ? null
        : h(
            "div.row",
            { style: { gap: "var(--sp-2)" } },
            h("button.btn.secondary.sm", { type: "button", onclick: importM3u }, icon("upload"), "Import…"),
            h(
              "button.btn.secondary.sm",
              {
                type: "button",
                onclick: () => {
                  state.creating = true;
                  renderList();
                },
              },
              icon("plus"),
              "New playlist",
            ),
          ),
    ),
    els.grid,
  );
  els.grid.scrollTop = top;
}

/** Back to the grid. */
export function back() {
  if (!state.selected) return;
  state.selected = null;
  state.pl = null;
  state.renaming = state.confirm = false;
  view?.classList.toggle("page-open", false);
  repaint();
  renderPlaylist();
  els.grid?.querySelector(".album-card.on")?.focus({ preventScroll: true });
}

function nameForm(value, save, cancel) {
  const input = h("input", { value, placeholder: "Playlist name", "aria-label": "Playlist name", maxlength: 120 });
  const go = async (e) => {
    e.preventDefault();
    const name = input.value.trim();
    if (!name) return input.focus();
    try {
      await save(name);
    } catch (err) {
      toast(`Couldn't save the playlist: ${errorText(err)}`, "bad");
    }
  };
  const form = h(
    "form.row",
    {
      onsubmit: go,
      onkeydown: (e) => {
        if (e.key === "Escape") cancel();
      },
    },
    h("label.field.grow", input),
    h("button.btn.primary.sm", { type: "submit" }, "Save"),
    h("button.btn.ghost.sm", { type: "button", onclick: cancel }, "Cancel"),
  );
  setTimeout(() => {
    input.focus();
    input.select();
  });
  return form;
}

// ---- one playlist ----------------------------------------------------------------------------------------------------
async function select(id, keep = false) {
  if (!keep) {
    state.renaming = false;
    state.confirm = false;
  }
  state.selected = last = id;
  view?.classList.toggle("page-open", true);
  repaint();
  renderList();
  try {
    state.pl = await api(`/playlists/${id}`);
  } catch (e) {
    state.pl = null;
    clear(
      pane,
      h("button.back-link", { type: "button", onclick: back }, "← Playlists"),
      h("div.empty", icon("alert"), h("b", "Couldn't read the playlist"), errorText(e)),
    );
    return;
  }
  renderPlaylist();
}

const playable = (pl) => pl.tracks.filter((t) => !t.missing && !t.error);

// a playlist plays like an album whose songs come from anywhere: each song brings its own cover and names (player.js)
function play(index, { shuffle = false } = {}) {
  const pl = state.pl,
    songs = playable(pl),
    t = pl.tracks[index];
  const at = songs.indexOf(t);
  if (at < 0) return;
  if (!shuffle && now.album?.folder === `playlist:${pl.id}` && now.index === at) {
    toggle();
    return;
  }
  playAlbum(
    { folder: `playlist:${pl.id}`, playlist: true, cover: t.cover, tracks: songs },
    { artist: t.artist || "", album: pl.name },
    at,
    { shuffle },
  );
}

async function saveTracks(tracks) {
  try {
    await api(`/playlists/${state.pl.id}`, { method: "PUT", body: { tracks: tracks.map((t) => t.path) } });
    state.pl.tracks = tracks;
    renderPlaylist();
    load();
  } catch (e) {
    toast(`Couldn't change the playlist: ${errorText(e)}`, "bad");
  }
}

function renderPlaylist() {
  if (!pane) return;
  const pl = state.pl;
  if (!pl) {
    clear(pane);
    return;
  }
  const total = pl.tracks.reduce((s, t) => s + (t.length || 0), 0);
  const missing = pl.tracks.filter((t) => t.missing).length;
  const title = state.renaming
    ? nameForm(
        pl.name,
        async (name) => {
          await api(`/playlists/${pl.id}`, { method: "PUT", body: { name } });
          state.renaming = false;
          await load();
        },
        () => {
          state.renaming = false;
          renderPlaylist();
        },
      )
    : h("h1", pl.name);
  els.tracks = h("ol.track-list.scroll", { "aria-label": "Songs" });
  clear(
    pane,
    h("button.back-link", { type: "button", onclick: back }, "← Playlists"),
    h(
      "div.up-row",
      h(
        "div.up-head",
        h(
          "button.up-cover.pl-cover-btn",
          {
            type: "button",
            title: "Change the cover",
            "aria-label": "Change the playlist's cover",
            onclick: (e) => coverMenu(e.currentTarget),
          },
          coverArt(pl, "pl-cover"),
          h("span.pl-cover-edit", icon("edit")),
        ),
        h(
          "div.up-info",
          h(
            "div.up-names",
            title,
            h(
              "p.up-facts",
              `${pl.tracks.length === 1 ? "1 song" : `${pl.tracks.length} songs`} · ${fmtTime(total)}` +
                (missing ? ` · ${missing} not found` : ""),
            ),
          ),
          h(
            "div.row",
            { style: { gap: "var(--sp-2)", flexWrap: "wrap" } },
            h(
              "button.btn.primary.lg",
              {
                type: "button",
                disabled: !playable(pl).length,
                onclick: () => play(pl.tracks.indexOf(playable(pl)[0])),
              },
              icon("play"),
              "Play",
            ),
            playable(pl).length > 1
              ? h(
                  "button.btn.secondary.lg",
                  { type: "button", onclick: () => play(pl.tracks.indexOf(playable(pl)[0]), { shuffle: true }) },
                  icon("shuffle"),
                  "Shuffle",
                )
              : null,
            pl.id === LIKED
              ? null
              : h(
                  "button.btn.secondary.lg",
                  {
                    type: "button",
                    onclick: () => {
                      state.renaming = true;
                      renderPlaylist();
                    },
                  },
                  icon("edit"),
                  "Rename",
                ),
            h(
              "button.btn.secondary.lg",
              { type: "button", "aria-haspopup": "menu", onclick: (e) => exportMenu(e.currentTarget) },
              icon("download"),
              "Export",
            ),
            pl.id === LIKED
              ? null
              : h(
                  "button.btn.lg" + (state.confirm ? ".danger" : ".secondary"),
                  { type: "button", onclick: remove },
                  icon("trash"),
                  state.confirm ? "Yes, delete it" : "Delete",
                ),
            state.confirm
              ? h(
                  "button.btn.ghost.lg",
                  {
                    type: "button",
                    onclick: () => {
                      state.confirm = false;
                      renderPlaylist();
                    },
                  },
                  "Cancel",
                )
              : null,
          ),
        ),
      ),
    ),
    h(
      "div.album-body",
      h("section.tracks-section", { "aria-label": "Songs" }, h("div.section-head", h("h2", "Songs")), els.tracks),
    ),
  );
  renderTracks();
}

// deleting asks first; the songs themselves are never touched
async function remove() {
  if (!state.confirm) {
    state.confirm = true;
    renderPlaylist();
    return;
  }
  const pl = state.pl;
  try {
    await api(`/playlists/${pl.id}`, { method: "DELETE" });
    toast(`Deleted ${pl.name}`);
    state.selected = null;
    state.pl = null;
    state.confirm = false;
    await load();
  } catch (e) {
    toast(`Couldn't delete the playlist: ${errorText(e)}`, "bad");
  }
}

function renderTracks() {
  if (!els.tracks?.isConnected || !state.pl) return;
  const tracks = state.pl.tracks;
  const liked = state.pl.id === LIKED;
  if (!tracks.length)
    return clear(
      els.tracks,
      liked
        ? h("li.empty", icon("heart"), h("b", "No liked songs yet"), "Click ♡ on a song to like it.")
        : h("li.empty", icon("plus"), h("b", "No songs yet"), "Use Add to Playlist… in a song's … menu."),
    );
  const filled = (el) => {
    el.classList.add("heart", "liked");
    return el;
  };
  const move = (i, d) => {
    const t = [...tracks];
    [t[i], t[i + d]] = [t[i + d], t[i]];
    saveTracks(t);
  };
  // each song's own buttons beside its row, not inside it (a button can't hold buttons), shown on hover and focus as an
  // album's "…"; Liked songs' heart always shows
  const act = (label, ic, fn, disabled) =>
    h(
      "button.btn.ghost.sm.icon-only.row-act",
      {
        type: "button",
        title: label,
        "aria-label": label,
        disabled: disabled || null,
        onclick: (e) => {
          e.stopPropagation();
          fn();
        },
      },
      icon(ic),
    );
  clear(
    els.tracks,
    ...tracks.map((t, i) => {
      const on = playingPath() === t.path && now.album?.folder === `playlist:${state.pl.id}`;
      const name = t.title || t.path.split("/").pop();
      return h(
        "li.pl-track",
        h(
          "button.track-row" + (on ? ".on" : "") + (t.missing ? ".missing" : ""),
          { type: "button", onclick: () => play(i), "aria-current": on ? "true" : null },
          h("span.track-n", on ? "▶" : String(i + 1)),
          h("span.ellipsis.grow", name, h("span.dim.small", " · " + [t.artist, t.album].filter(Boolean).join(" · "))),
          t.missing ? h("span.chip.warn", "Not found") : null,
          h("span.track-len", fmtTime(t.length)),
        ),
        h(
          "span.pl-acts",
          liked ? null : act(`Move ${name} up`, "up", () => move(i, -1), i === 0), // Liked songs: newest liked first
          liked ? null : act(`Move ${name} down`, "chevron", () => move(i, 1), i === tracks.length - 1),
          liked
            ? filled(act(`Unlike ${name}`, "heart", () => saveTracks(tracks.filter((_, j) => j !== i))))
            : act(`Remove ${name} from the playlist`, "minus", () => saveTracks(tracks.filter((_, j) => j !== i))),
        ),
      );
    }),
  );
}

// ---- M3U (playlists.py): export through the window's save picker or into the music folder; import a file -------------
const bridge = () => window.pywebview?.api;
const songsWord = (n) => (n === 1 ? "1 song" : `${n} songs`);

async function exportTo(body) {
  const pl = state.pl;
  try {
    const r = await api(`/playlists/${pl.id}/export`, { method: "POST", body });
    toast(
      `Saved ${r.path.split(/[\\/]/).pop()} · ${songsWord(r.count)}${r.left_out ? ` · ${r.left_out} not found, left out` : ""}`,
      "good",
    );
  } catch (e) {
    toast(`Couldn't export the playlist: ${errorText(e)}`, "bad");
  }
}

function exportMenu(anchor) {
  closePop();
  const pl = state.pl;
  const save = async () => {
    closePop();
    const path = await bridge()?.save_playlist?.(pl.name);
    if (path) exportTo({ path });
  };
  pop = h(
    "div.pick-pop",
    { role: "menu", "aria-label": "Export the playlist" },
    bridge()?.save_playlist ? h("button", { type: "button", role: "menuitem", onclick: save }, "Save as M3U8…") : null,
    h(
      "button",
      {
        type: "button",
        role: "menuitem",
        onclick: () => {
          closePop();
          exportTo({ music_folder: true });
        },
      },
      "Save into the music folder",
    ),
  );
  document.body.append(pop);
  const r = anchor.getBoundingClientRect(),
    ht = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - pop.offsetWidth - 8, r.left))}px`;
  pop.style.top = `${r.bottom + 6 + ht > window.innerHeight ? Math.max(8, r.top - ht - 6) : r.bottom + 6}px`;
  setTimeout(() => document.addEventListener("mousedown", outside, true));
}

async function imported(body) {
  try {
    const r = await api("/playlists/import", { method: "POST", body });
    toast(
      `Made ${r.name} · ${songsWord(r.count)}${r.missing ? ` · ${r.missing} not found` : ""}`,
      r.missing ? "" : "good",
    );
    state.selected = r.id;
    await load();
  } catch (e) {
    toast(`Couldn't import the playlist: ${errorText(e)}`, "bad");
  }
}

// in the window, its open picker (relative paths read from the file's folder); in a browser, the file's text
const m3uPicker = h("input", { type: "file", accept: ".m3u,.m3u8,audio/x-mpegurl,audio/mpegurl", hidden: true });
document.body.append(m3uPicker);
m3uPicker.addEventListener("change", async () => {
  const file = m3uPicker.files?.[0];
  m3uPicker.value = "";
  if (file) imported({ text: await file.text(), name: file.name.replace(/\.m3u8?$/i, "") });
});

async function importM3u() {
  if (!bridge()?.choose_playlist) {
    m3uPicker.click();
    return;
  }
  const path = await bridge().choose_playlist();
  if (path) imported({ path });
}

// ---- Add to playlist: a small menu at the button -----------------------------------------------------------------------
let pop = null;
function closePop() {
  pop?.remove();
  pop = null;
  document.removeEventListener("mousedown", outside, true);
}
function outside(e) {
  if (pop && !pop.contains(e.target)) closePop();
}

/** Offer the playlists (and a new one) for `paths`, songs by their path in the music folder. */
export async function addToPlaylist(anchor, paths) {
  closePop();
  if (!paths.length) return;
  let lists = [];
  try {
    lists = (await api("/playlists")).playlists;
  } catch (e) {
    /* offer a new one anyway */
  }
  const what = paths.length === 1 ? "1 song" : `${paths.length} songs`;
  const add = async (p) => {
    try {
      await api(`/playlists/${p.id}/add`, { method: "POST", body: { tracks: paths } });
      toast(`Added ${what} to ${p.name}`, "good");
    } catch (e) {
      toast(`Couldn't add to the playlist: ${errorText(e)}`, "bad");
    }
    closePop();
  };
  const body = h("div");
  const menu = () =>
    clear(
      body,
      h(
        "button",
        {
          type: "button",
          role: "menuitem",
          onclick: () =>
            clear(
              body,
              nameForm(
                "",
                async (name) => {
                  const p = await api("/playlists", { method: "POST", body: { name, tracks: paths } });
                  toast(`Made the playlist ${p.name} with ${what}`, "good");
                  closePop();
                },
                menu,
              ),
            ),
        },
        icon("plus"),
        "New playlist…",
      ),
      ...lists.map((p) =>
        h(
          "button",
          { type: "button", role: "menuitem", onclick: () => add(p) },
          icon("music"),
          h("span.ellipsis.grow", p.name),
          h("span.dim.small", String(p.count)),
        ),
      ),
    );
  menu();
  pop = h("div.pick-pop", { role: "menu", "aria-label": `Add ${what} to a playlist` }, body);
  document.body.append(pop);
  const r = anchor.getBoundingClientRect(),
    w = pop.offsetWidth,
    ht = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - w - 8, r.right - w))}px`;
  pop.style.top = `${r.bottom + 6 + ht > window.innerHeight ? Math.max(8, r.top - ht - 6) : r.bottom + 6}px`;
  setTimeout(() => document.addEventListener("mousedown", outside, true));
}
document.addEventListener("keydown", (e) => {
  if (e.key === "Escape") closePop();
});

// ---- the playlist's cover ---------------------------------------------------------------------------------------------
/** The cover as playlists.py describes it: a picture you uploaded, one album's cover, or up to four albums' covers tiled. */
export function coverArt(pl, cls) {
  const c = pl.cover || { kind: "tiles", tiles: [] };
  const img = (src) => h("img", { src, alt: "", loading: "lazy" });
  if (c.kind === "image") return h("div." + cls + ".pl-art", img(url(`/playlists/${pl.id}/image`, { v: c.version })));
  if (c.kind === "album") return h("div." + cls + ".pl-art", img(url("/library/cover", { path: c.cover })));
  const tiles = c.tiles || [];
  if (!tiles.length) return h("div." + cls + ".pl-art.empty-art", icon(pl.id === LIKED ? "heart" : "music"));
  if (tiles.length === 1) return h("div." + cls + ".pl-art", img(url("/library/cover", { path: tiles[0] })));
  return h(
    "div." + cls + ".pl-art.pl-tiles",
    ...[0, 1, 2, 3].map((i) => (tiles[i] ? img(url("/library/cover", { path: tiles[i] })) : h("span"))),
  );
}

const picker = h("input", { type: "file", accept: "image/png,image/jpeg,image/webp,image/gif", hidden: true });
document.body.append(picker);

function coverMenu(anchor) {
  const pl = state.pl;
  closePop();
  const kind = pl.cover?.kind || "tiles";
  const choose = async (cover) => {
    closePop();
    try {
      await api(`/playlists/${pl.id}`, { method: "PUT", body: { cover } });
      await select(pl.id, true);
      load();
    } catch (e) {
      toast(`Couldn't change the cover: ${errorText(e)}`, "bad");
    }
  };
  const tick = (on) => (on ? icon("check") : h("span", { style: { width: "16px", flex: "none" } }));
  pop = h(
    "div.pick-pop.cover-pop",
    { role: "menu", "aria-label": "Playlist cover" },
    h(
      "button",
      {
        type: "button",
        onclick: () => {
          closePop();
          picker.click();
        },
      },
      tick(kind === "image"),
      icon("image"),
      "Upload a picture…",
    ),
    h(
      "button",
      { type: "button", onclick: () => choose({}) },
      tick(kind === "tiles"),
      icon("library"),
      "First 4 covers",
    ),
    pl.albums?.length ? h("div.cover-pop-head", "Or one album's cover") : null,
    h(
      "div.cover-pop-grid",
      ...(pl.albums || []).map((a) =>
        h(
          "button.cover-pop-album" + (kind === "album" && pl.cover.album === a.folder ? ".on" : ""),
          {
            type: "button",
            onclick: () => choose({ album: a.folder }),
          },
          h("img", { src: url("/library/cover", { path: a.cover }), alt: a.folder.split("/").pop() }),
        ),
      ),
    ),
  );
  document.body.append(pop);
  const r = anchor.getBoundingClientRect(),
    ht = pop.offsetHeight;
  pop.style.left = `${Math.max(8, Math.min(window.innerWidth - pop.offsetWidth - 8, r.left))}px`;
  pop.style.top = `${r.bottom + 6 + ht > window.innerHeight ? Math.max(8, r.top - ht - 6) : r.bottom + 6}px`;
  setTimeout(() => document.addEventListener("mousedown", outside, true));
}

picker.addEventListener("change", () => {
  const file = picker.files?.[0],
    pl = state.pl;
  picker.value = "";
  if (!file || !pl) return;
  if (file.size > 15 * 1024 * 1024) {
    toast("That picture is over 15 MB", "bad");
    return;
  }
  const reader = new FileReader();
  reader.onload = async () => {
    try {
      await api(`/playlists/${pl.id}/image`, { method: "POST", body: { data: reader.result } });
      await select(pl.id, true);
      load();
    } catch (e) {
      toast(`Couldn't use that picture: ${errorText(e)}`, "bad");
    }
  };
  reader.readAsDataURL(file);
});
