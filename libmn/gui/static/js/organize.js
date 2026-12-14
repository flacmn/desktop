// Organize files (Tools › Organize files; libmn/organize.py), one list of moves. It
// opens on how many songs aren't in <Artist>/<Album> folders and a **Sort by tags** button: nothing is sorted until
// it's pressed, so the user sees it done. Then one row per album songs go to, ticked, with Details for its songs (the
// name each gets ← the file it comes from), and under it what stays where it is, each with "Put in an album…". **Move n
// songs** moves the ticked albums' songs; nothing moves before. The last organize can be undone. The Albums tab lists
// only albums in <Artist>/<Album> folders, so what's sorted here appears there.

import { getSettings } from "./settings.js";
import { api, waitJob } from "./api.js";
import { h, clear, icon, toast, errorText, working, plural } from "./ui.js";

const STAY_SHOWN = 8; // rows of "Stays where it is" before Show all

const st = {
  el: null,
  back: null,
  changed: null,
  pool: null,
  reading: false,
  progress: null,
  error: "",
  sorted: false, // Sort by tags pressed
  placed: new Map(), // song path -> album folder ("Artist/Album") it will go to
  made: [], // albums made here, not on disk yet: [{folder, artist}]
  skip: new Set(), // album folders unticked: their songs don't move
  details: new Set(), // album folders whose songs are shown
  plan: null,
  planning: false,
  putting: "", // the song whose "Put in an album…" is open
  allStay: false, // every row of "Stays where it is" shown
  busy: false,
  history: [],
  undoAsk: false, // Undo the last sort asked once: the second click puts the files back
  rename: true, // the songs moved are named "01 - Title.flac" from their tags (Settings' sort_names)
};

/** Show Organize files in `el`; back() returns to Tools, changed() after files moved. */
export function showOrganize(el, { back, changed } = {}) {
  st.el = el;
  api("/settings")
    .then((d) => {
      st.rename = d.sort_names !== false;
    })
    .catch(() => {});
  st.back = back;
  st.changed = changed;
  if (!st.pool && !st.reading) read();
  loadHistory();
  render();
}

function reset() {
  st.sorted = false;
  st.placed.clear();
  st.made = [];
  st.skip.clear();
  st.details.clear();
  st.plan = null;
  st.putting = "";
  st.allStay = false;
}

async function read() {
  st.reading = true;
  st.error = "";
  st.progress = null;
  reset();
  render();
  try {
    const { job_id } = await api("/organize/read", { method: "POST" });
    st.pool = await waitJob(job_id, (p) => {
      st.progress = p;
      render();
    });
  } catch (e) {
    st.error = errorText(e);
  }
  st.reading = false;
  render();
}

async function loadHistory() {
  try {
    st.history = (await api("/organize/history")).organizes || [];
  } catch {
    st.history = [];
  }
  render();
}

// ---- the model -------------------------------------------------------------------------------------------------------
const allSongs = () => (st.pool?.sources || []).flatMap((s) => s.songs);
const sourceName = (folder) => (folder === "." ? "In the music folder itself" : folder);

// a folder name as names.folder_component writes it: "AC/DC" -> "AC-DC", "Live: At Donington?" -> "Live - At Donington"
const clean = (s) =>
  String(s || "")
    .replace(/[/\\|]/g, "-")
    .replace(/:/g, " - ")
    .replace(/"/g, "'")
    .replace(/[\x00-\x1f<>?*]/g, "")
    .replace(/\s+/g, " ")
    .trim()
    .replace(/\.+$/, "")
    .replace(/^[. ]+/, "")
    .trim()
    .slice(0, 150);
// Settings › Naming's song layouts (naming.SONGS)
const SONG_NAMES = { "nn-title": "01 - Title", nn: "01 Title", artist: "Artist - 01 - Title" };
function folderFor(artist, album, year) {
  const known = (st.pool?.artists || []).map((a) => a.name).concat(st.made.map((m) => m.artist));
  const a = known.find((n) => n.toLowerCase() === clean(artist).toLowerCase()) || clean(artist);
  year = /^\d{4}$/.test(String(year || "").trim()) ? String(year).trim() : ""; // "92" or "soon" is no year
  // the year where Settings › Naming puts it (naming.place_year): "Album (2022)", "2022 - Album" or none
  const layout = getSettings().folder_layout || "album-year";
  const dated =
    year && !/\((19|20)\d\d\)$/.test(album) && layout !== "album"
      ? layout === "year-album"
        ? `${year} - ${album}`
        : `${album} (${year})`
      : album;
  const name = clean(dated);
  return a && name ? `${a}/${name}` : "";
}

/** "Artist / Album (2022)", as typed in Put in an album…, to its folder; an album in the library as it's spelled there. */
function folderOfText(text) {
  const [artist, ...rest] = String(text || "").split("/");
  const album = rest.join("/").trim();
  const year = (album.match(/\((\d{4})\)\s*$/) || [])[1] || "";
  return folderFor(artist.trim(), year ? album.replace(/\s*\(\d{4}\)\s*$/, "") : album, year);
}

const libraryAlbums = () =>
  (st.pool?.artists || []).flatMap((a) => a.albums.map((n) => `${a.name}/${n}`)).concat(st.made.map((m) => m.folder));

function ensureAlbum(folder) {
  if (!folder) return;
  const [artist, name] = folder.split("/");
  const there = (st.pool?.artists || []).some((a) => a.name === artist && a.albums.includes(name));
  if (!there && !st.made.some((m) => m.folder === folder)) st.made.push({ folder, artist });
}

/** Sort by tags: every song the tags or the folder's name place. */
function sortAll() {
  for (const s of st.pool?.sources || []) {
    for (const g of s.suggest) {
      ensureAlbum(g.folder);
      for (const p of g.paths) if (!st.placed.has(p)) st.placed.set(p, g.folder);
    }
  }
  st.sorted = true;
  replan();
}

function place(path, folder) {
  ensureAlbum(folder);
  st.placed.set(path, folder);
  st.skip.delete(folder);
  st.putting = "";
  replan();
}

const assignments = (only = null) => {
  const by = new Map();
  for (const [p, f] of st.placed) {
    if (only && !only.has(f)) continue;
    if (!by.has(f)) by.set(f, []);
    by.get(f).push(p);
  }
  return [...by].map(([folder, paths]) => ({ folder, paths }));
};
const ticked = () => new Set([...st.placed.values()].filter((f) => !st.skip.has(f)));

/** Every move and each song's new name (organize.plan), for the list; asked again when a placement changes. */
async function replan() {
  st.planning = true;
  render();
  try {
    st.plan = st.placed.size
      ? await api("/organize/plan", { method: "POST", body: { assignments: assignments(), rename: st.rename } })
      : null;
  } catch (e) {
    toast(`Couldn't work out the moves: ${errorText(e)}`, "bad");
  }
  st.planning = false;
  render();
}

/** The albums songs go to: [{folder, isNew, songs: [{from, to}], others}], in the order of their folders. */
function albumRows() {
  const p = st.plan;
  if (!p) return [];
  const by = new Map();
  for (const m of p.moves) {
    const folder = m.to.split("/").slice(0, 2).join("/");
    if (!by.has(folder)) by.set(folder, { folder, songs: [], others: 0 });
    const a = by.get(folder);
    if (m.with) a.others++;
    else a.songs.push({ from: m.from, to: m.to.split("/").slice(2).join("/") });
  }
  for (const a of by.values()) {
    a.isNew = !!p.albums.find((x) => x.folder === a.folder)?.new;
    a.songs.sort((x, y) => x.to.localeCompare(y.to, undefined, { numeric: true }));
  }
  return [...by.values()].sort((x, y) => x.folder.localeCompare(y.folder));
}

/** What stays where it is: songs nothing placed, files that can't be sorted, and moves organize.plan refused. */
function stayRows() {
  const rows = [];
  for (const s of st.pool?.sources || []) {
    const double = s.doubles?.[0];
    for (const x of s.songs) {
      if (st.placed.has(x.path)) continue;
      const why =
        x.error ||
        (x.already ? `Already in ${x.already}` : "") ||
        (double ? `Copy of ${double.folder}` : "") ||
        (x.artist || x.album ? `Tags: ${[x.artist, x.album].filter(Boolean).join(" · ")}` : "No tags");
      rows.push({ path: x.path, name: x.name.split("/").pop(), where: sourceName(s.folder), why, canPlace: !x.error });
    }
  }
  for (const x of st.pool?.cannot || []) {
    rows.push({
      path: x.path,
      name: x.path.split("/").pop(),
      where: sourceName(x.path.split("/").slice(0, -1).join("/") || "."),
      why: x.reason,
      canPlace: false,
    });
  }
  for (const x of st.plan?.problems || []) {
    rows.push({ path: x.path, name: x.path.split("/").pop(), where: "Won't move", why: x.reason, canPlace: false });
  }
  return rows;
}

// ---- drawing ---------------------------------------------------------------------------------------------------------
function render() {
  const el = st.el;
  if (!el || !el.isConnected || el.dataset.organize !== "organize") return; // Tools shows another page now
  const list = el.querySelector(".org-moves-list");
  const at = list?.scrollTop || 0;
  draw(el);
  const again = el.querySelector(".org-moves-list");
  if (again && at) again.scrollTop = at;
}

function draw(el) {
  // moving or putting back: only that, plainly, until it's done
  if (st.working)
    return clear(el, h("div.card-head.report-head", h("h1.report-title", "Organize files")), working(st.working));
  const songs = allSongs();
  const last = st.history.find((x) => !x.undone && x.kind !== "merge"); // a merge has its own Undo (health.js)
  const placed = st.placed.size;
  const head = h(
    "div.card-head.report-head",
    h("h1.report-title", "Organize files"),
    h(
      "span.card-sub.grow.ellipsis",
      st.sorted && st.pool
        ? `Sorted by tags: ${plural(placed, "song")} of ${songs.length.toLocaleString()} have a place`
        : "",
    ),
    last
      ? h(
          "button.btn.sm" + (st.undoAsk ? ".danger" : ".secondary"),
          {
            type: "button",
            disabled: st.busy,
            onclick: () => undo(last),
            title: `Put back the ${plural(last.moves, "file")} moved ${new Date(last.at * 1000).toLocaleString([], { dateStyle: "medium", timeStyle: "short" })}`,
          },
          st.undoAsk ? `Put back ${plural(last.moves, "file")}?` : "Undo the last sort",
        )
      : null,
    st.sorted
      ? h("button.btn.secondary.sm", { type: "button", disabled: st.busy || st.reading, onclick: read }, "Start over")
      : null,
  );
  if (st.error)
    return clear(el, head, h("div.empty", icon("alert"), h("b", "Couldn't read the music folder"), st.error));
  if (!st.pool) {
    const p = st.progress;
    return clear(
      el,
      head,
      h(
        "div.empty.report-wait",
        h("b", p?.total ? `Reading songs… ${p.index} of ${p.total}` : "Reading songs…"),
        h(
          "div.progress" + (p?.total ? "" : ".indeterminate"),
          h("i", { style: { width: p?.total ? `${Math.round((100 * p.index) / p.total)}%` : "" } }),
        ),
      ),
    );
  }
  if (!st.sorted) return clear(el, head, startCard());
  if (st.planning && !st.plan)
    return clear(
      el,
      head,
      h("div.empty.report-wait", h("span.spinner.spinner-lg"), h("b", "Working out where each song goes…")),
    );
  clear(el, head, movesList(), foot());
}

// before Sort by tags: how many songs, in which folders, and the one button
function startCard() {
  const sources = (st.pool.sources || []).filter((s) => s.songs.length);
  const songs = sources.reduce((n, s) => n + s.songs.length, 0);
  if (!songs) {
    // the files left that can't be sorted (archives, empty folders) stay listed, as they were beside the moves
    const stay = stayRows();
    const done = h("div.empty", icon("check"), h("b", "Nothing to sort"), "Every song is in an Artist/Album folder.");
    if (!stay.length) return done;
    const shownStay = st.allStay ? stay : stay.slice(0, STAY_SHOWN);
    return h(
      "div.org-moves-list.scroll",
      { tabindex: "-1" },
      done,
      stayHead(stay),
      h("ul.org-stay", ...shownStay.map(stayRow)),
    );
  }
  const top = [...sources].sort((a, b) => b.songs.length - a.songs.length);
  const shown = top.slice(0, 3),
    rest = top.slice(3);
  return h(
    "section.org-start",
    h("div.mono-label", "Not in Artist/Album folders"),
    h("div.org-start-count", plural(songs, "song"), h("span", ` in ${plural(sources.length, "folder")}`)),
    h(
      "ul.org-start-folders",
      ...shown.map((s) => h("li", `${sourceName(s.folder)} · ${plural(s.songs.length, "song")}`)),
      rest.length
        ? h(
            "li",
            `${plural(rest.length, "more folder")} · ${plural(
              rest.reduce((n, s) => n + s.songs.length, 0),
              "song",
            )}`,
          )
        : null,
    ),
    h(
      "div.row.org-start-go",
      h("button.btn.primary.lg", { type: "button", onclick: sortAll }, "Sort by tags"),
      h("span.small", "Shows where each song would go. Nothing moves yet."),
    ),
  );
}

function movesList() {
  const albums = albumRows(),
    stay = stayRows();
  const moving = albums.reduce((n, a) => n + a.songs.length, 0);
  const shownStay = st.allStay ? stay : stay.slice(0, STAY_SHOWN);
  return h(
    "div.org-moves-list.scroll",
    { tabindex: "-1" },
    albums.length
      ? h(
          "div.mono-label.org-group",
          h("span.issue-dot.good"),
          `Will move · ${plural(moving, "song")} into ${plural(albums.length, "album")}${st.rename ? " · named from their tags" : ""}`,
        )
      : null,
    albums.length
      ? h("ul.org-albums-list", ...albums.map(albumRow))
      : h(
          "p.small",
          st.planning
            ? [h("span.spinner"), " Working out the moves…"]
            : "No song has a place by its tags. Put them in albums below.",
        ),
    stay.length ? stayHead(stay) : null,
    stay.length ? h("ul.org-stay", ...shownStay.map(stayRow)) : null,
  );
}

function stayHead(stay) {
  return h(
    "div.mono-label.org-group",
    h("span.issue-dot.warn"),
    `Stays where it is · ${plural(stay.length, "file")}`,
    stay.length > STAY_SHOWN
      ? h(
          "button.link.org-all",
          {
            type: "button",
            onclick: () => {
              st.allStay = !st.allStay;
              render();
            },
          },
          st.allStay ? "Show fewer" : "Show all",
        )
      : null,
  );
}

function albumRow(a) {
  const on = !st.skip.has(a.folder),
    open = st.details.has(a.folder);
  const [artist, ...rest] = a.folder.split("/");
  const toggle = () => {
    open ? st.details.delete(a.folder) : st.details.add(a.folder);
    render();
  };
  return h(
    "li.org-alb",
    h(
      "div.org-alb-row",
      h("input", {
        type: "checkbox",
        checked: on,
        "aria-label": `Move the songs for ${a.folder}`,
        onchange: () => {
          on ? st.skip.add(a.folder) : st.skip.delete(a.folder);
          render();
        },
      }),
      h("b.grow.ellipsis", { title: a.folder }, `${artist} / ${rest.join("/")}`),
      h(
        "span.small.org-count",
        plural(a.songs.length, "song") + (a.others ? ` · ${plural(a.others, "other file")}` : ""),
      ),
      h("span.mono-label.org-kind", a.isNew ? "New album" : "Into your album"),
      h(
        "button.btn.secondary.sm.org-details",
        { type: "button", "aria-expanded": String(open), onclick: toggle },
        open ? "Hide" : "Details",
      ),
    ),
    open
      ? h(
          "ul.org-alb-songs",
          ...a.songs.map((s) =>
            h(
              "li",
              h(
                "b",
                s.to
                  .split("/")
                  .pop()
                  .replace(/\.[^.]+$/, ""),
              ),
              h("span.org-from", { title: s.from }, ` ← ${s.from}`),
            ),
          ),
        )
      : null,
  );
}

function stayRow(r) {
  const open = st.putting === r.path;
  return h(
    "li.org-stay-row",
    h(
      "div.row",
      h("span.grow.ellipsis", { title: r.path }, h("b", r.name), h("span.small", ` · ${r.where} · ${r.why}`)),
      r.canPlace && !open
        ? h(
            "button.btn.secondary.sm",
            {
              type: "button",
              onclick: () => {
                st.putting = r.path;
                render();
                st.el.querySelector(".org-put input")?.focus();
              },
            },
            "Put in an album…",
          )
        : null,
    ),
    open ? putForm(r) : null,
  );
}

function putForm(r) {
  const go = (e) => {
    e.preventDefault();
    const folder = folderOfText(e.currentTarget.querySelector("input").value);
    if (!folder) {
      toast("Type the artist and the album: Artist / Album (2022)", "bad");
      return;
    }
    place(r.path, folder);
  };
  return h(
    "form.org-put.row",
    { onsubmit: go },
    h(
      "span.field.sm.grow",
      h("input", {
        type: "text",
        list: "org-albums",
        placeholder: "Artist / Album (2022)",
        "aria-label": `Album for ${r.name}`,
        onkeydown: (e) => {
          if (e.key === "Escape") {
            st.putting = "";
            render();
          }
        },
      }),
    ),
    h("datalist", { id: "org-albums" }, ...libraryAlbums().map((f) => h("option", { value: f.replace("/", " / ") }))),
    h("button.btn.primary.sm", { type: "submit" }, "Put here"),
    h(
      "button.btn.ghost.sm",
      {
        type: "button",
        onclick: () => {
          st.putting = "";
          render();
        },
      },
      "Cancel",
    ),
  );
}

function foot() {
  const albums = albumRows().filter((a) => !st.skip.has(a.folder));
  const n = albums.reduce((m, a) => m + a.songs.length, 0);
  return h(
    "div.org-foot.row",
    h(
      "span.grow.org-foot-text",
      h("b", n ? `${plural(n, "song")} into ${plural(albums.length, "album")}` : "Nothing ticked"),
      h("span.small", " · nothing has moved yet"),
    ),
    h(
      "label.row.small.org-rename",
      { title: "Named from their tags as they move" },
      h("input", {
        type: "checkbox",
        checked: st.rename,
        disabled: st.busy,
        onchange: (e) => {
          st.rename = e.target.checked;
          api("/settings", { method: "PUT", body: { sort_names: st.rename } }).catch(() => {});
          replan();
        },
      }),
      `Name songs “${SONG_NAMES[getSettings().song_layout] || SONG_NAMES["nn-title"]}”`,
    ),
    h(
      "button.btn.primary",
      { type: "button", disabled: !n || st.busy || st.planning, onclick: move },
      st.busy ? h("span.spinner") : null,
      `Move ${plural(n, "song")}`,
    ),
  );
}

// ---- move, undo ------------------------------------------------------------------------------------------------------
async function move() {
  const only = ticked();
  const body = { assignments: assignments(only), rename: st.rename };
  st.busy = true;
  render();
  let plan;
  try {
    plan = await api("/organize/plan", { method: "POST", body }); // the ticked albums alone, and its token
  } catch (e) {
    st.busy = false;
    toast(`Nothing was moved: ${errorText(e)}`, "bad");
    return render();
  }
  st.working = `Moving ${plural(plan.moves.length, "file")}…`;
  render();
  try {
    const r = await api("/organize/apply", { method: "POST", body: { ...body, token: plan.token } });
    toast(`Moved ${plural(r.moved.length, "file")}${r.problems.length ? ` (${r.problems.length} not moved)` : ""}`);
    st.pool = null;
    st.changed?.();
  } catch (e) {
    toast(`Nothing was moved: ${errorText(e)}`, "bad");
  }
  st.busy = false;
  st.working = "";
  await Promise.all([read(), loadHistory()]);
}

async function undo(last) {
  if (!st.undoAsk) {
    st.undoAsk = true;
    render();
    setTimeout(() => {
      st.undoAsk = false;
      render();
    }, 5000);
    return;
  }
  st.undoAsk = false;
  st.busy = true;
  st.working = `Putting back ${plural(last.moves, "file")}…`;
  render();
  try {
    const r = await api("/organize/undo", { method: "POST", body: { journal: last.journal } });
    toast(
      `Put back ${plural(r.moved.length, "file")}${r.problems.length ? ` (${r.problems.length} couldn't be)` : ""}`,
      r.problems.length ? "bad" : "",
    );
    st.pool = null;
    st.changed?.();
  } catch (e) {
    toast(`Couldn't undo: ${errorText(e)}`, "bad");
  }
  st.busy = false;
  st.working = "";
  await Promise.all([read(), loadHistory()]);
}
