// Connections: the desktop's Connections tab and the standalone Connections app (libmn/connectionslab, page.js there).
// Your albums on the left, plain rows (cover, title, artist, the number of connections on the right). The album picked
// fills the rest with one of two tabs: Shared Credits (the albums it shares people with, by category, as a list or as
// nodes) and Discover (albums you don't own, near by who made them but sharing no one: Through People or Similar
// Circles), which starts looking as soon as the album opens. Its API is connectionslab/routes.py. Never on the phone.

import { api, on, waitJob, cancelJob } from "./api.js";
import { h, clear, toast, errorText, noFolder } from "./ui.js";

const ROLES = [
  ["", "All"],
  ["artist", "Artist"],
  ["producer", "Producer"],
  ["writer", "Writer"],
  ["musician", "Musician"],
  ["engineer", "Engineer"],
  ["label", "Label"],
];
const S = {
  owned: [],
  a: -1,
  role: "",
  view: "list",
  filter: "",
  data: null,
  proxKind: "rows",
  connShown: 10,
  prox: null,
  proxJobs: {},
  proxBusy: {},
  proxState: "",
  proxProgress: {},
  proxError: "",
  open: new Set(),
  emb: "none",
  seq: 0,
  tab: "connections",
  credits: false,
};

let ownedEl,
  mainEl,
  statusEl,
  started = false;

/** Builds Connections in `root` (your albums' column, a status line over it, the album picked beside them). It reads
 *  nothing until show(): the credit embeddings are large, and only Connections needs them. */
export function mount(root) {
  clear(
    root,
    h(
      "div.cl",
      h(
        "aside.cl-side",
        { "aria-label": "Your albums" },
        (statusEl = h("div.cl-folder")),
        (ownedEl = h("ul.cl-owned")),
      ),
      (mainEl = h("section.cl-main", { "aria-live": "polite" })),
    ),
  );
}
/** The tab opened: read your albums the first time. */
export function show() {
  if (started) {
    syncFolder();
    return;
  }
  started = true;
  start().then(syncFolder);
}
/** The top bar's search: your albums by title or artist. */
export function setFilter(q) {
  S.filter = (q || "").trim().toLowerCase();
  if (ownedEl) renderOwned();
}

on("connlab", (e) => {
  S.emb = e.embeddings;
  if (started && S.a >= 0) select(S.a, { keep: true });
});

try {
  const t = localStorage.getItem("connlab.tab");
  if (["connections", "proximity", "nodes"].includes(t)) S.tab = t;
} catch {}
try {
  S.credits = localStorage.getItem("connlab.credits") === "1";
} catch {}
try {
  if (localStorage.getItem("connlab.prox") === "deep") S.proxKind = "deep";
} catch {}

async function start() {
  let st;
  clear(mainEl, h("p.cl-empty", h("span.spinner.cl-spin", { "aria-hidden": "true" }), "Reading your albums…"));
  try {
    st = await api("/connlab/state");
  } catch (e) {
    clear(mainEl, h("p.cl-empty", errorText(e)));
    return;
  }
  S.emb = st.embeddings;
  if (!st.matrix) {
    // nothing matched yet: a library without MusicBrainz IDs stops here, so say how many and where to match them
    const sync = await api("/connlab/sync").catch(() => null);
    // no music folder: nothing is being looked up, so the one "Where's your music?"
    if (sync && !sync.folder && !sync.job) {
      clear(mainEl, noFolder("div.cl-empty"));
      return;
    }
    const none = sync && !sync.job && !sync.new && sync.unmatched;
    // no music folder: the one "Where's your music?"
    if (sync && !sync.folder && inApp()) {
      clear(mainEl, noFolder("div.cl-empty"));
      return;
    }
    // the first lookup is the screen's subject while it runs: how many, a bar and the time left
    if (sync && (sync.job || sync.new) && !none) {
      F.first = true;
      drawFirst();
      return;
    }
    clear(
      mainEl,
      h(
        "div.cl-empty",
        h("h1", "No Connections yet"),
        none
          ? h(
              "p",
              `${sync.unmatched} ${sync.unmatched === 1 ? "album has" : "albums have"} no MusicBrainz IDs, which Connections needs.`,
            )
          : sync && !sync.job && !sync.new
            ? h("p", "No albums in your music folder yet.")
            : h("p", "Your music folder's albums are being looked up on MusicBrainz with their credits."),
        none ? matchButton() : null,
      ),
    );
    return;
  }
  S.owned = st.owned;
  renderOwned();
  const first = [...S.owned].sort((x, y) => y.n - x.n)[0];
  if (first) select(first.a);
  else clear(mainEl, h("p.cl-empty", "None of your albums is in this matrix."));
  if (S.emb === "loading") waitEmbeddings();
}

// the embeddings arrive by event; this asks too, in case the event came before the socket opened
async function waitEmbeddings() {
  while (S.emb === "loading") {
    await new Promise((r) => setTimeout(r, 4000));
    try {
      const st = await api("/connlab/state");
      if (st.embeddings !== S.emb) {
        S.emb = st.embeddings;
        if (S.a >= 0) select(S.a, { keep: true });
      }
    } catch {}
  }
}

// Shared Credits or Discover, filling the space beside your albums
function showTab(tab) {
  S.tab = tab;
  try {
    localStorage.setItem("connlab.tab", tab);
  } catch {}
  if (S.data) render();
}
function tabs() {
  return h(
    "div.cl-tabs",
    { role: "tablist", "aria-label": "Credits" },
    // Nodes is a tab of its own
    [
      ["connections", "Shared Credits"],
      ["proximity", "Discover"],
      ["nodes", "Nodes"],
    ].map(([t, label]) =>
      h(
        "button.cl-tab" + (S.tab === t ? ".on" : ""),
        { type: "button", role: "tab", "aria-selected": S.tab === t ? "true" : "false", onclick: () => showTab(t) },
        label,
      ),
    ),
  );
}

// a cover's <img> is kept and moved into each new render, so a redraw doesn't load and flash it again
const COVERS = new Map(),
  usedNow = new Set(),
  NO_COVER = new Set();
function cover(a, cls = "cl-cover") {
  const big = cls === "cl-head-cover" ? "&px=520" : ""; // the head's cover: the cards' size, sharp at 2x
  const src = a.folder
    ? `/api/library/cover?folder=${encodeURIComponent(a.folder)}&thumb=1${big}`
    : `/api/connlab/cover?rg=${encodeURIComponent(a.rg)}`; // kept on disk by the server
  if (NO_COVER.has(src)) return h(`div.${cls}`, { "aria-hidden": "true" });
  let img = COVERS.get(src);
  if (!img || usedNow.has(src)) {
    img = h("img", { alt: "", decoding: "async" }); // fetched ahead by the server (covers.py): no lazy wait
    img.src = src;
    img.onerror = () => {
      NO_COVER.add(src);
      COVERS.delete(src);
      img.remove();
    };
    if (!COVERS.has(src)) COVERS.set(src, img);
  }
  if (!usedNow.size) queueMicrotask(() => usedNow.clear());
  usedNow.add(src);
  return h(`div.${cls}`, { "aria-hidden": "true" }, img);
}

const line = (a) => [a.artist, a.year || ""].filter(Boolean).join(" · ");

// ---- your albums: plain rows, the count on the right ---------------------------------------------------------------
function renderOwned() {
  const list = S.owned.filter((a) => !S.filter || `${a.title} ${a.artist}`.toLowerCase().includes(S.filter));
  clear(
    ownedEl,
    list.map((a) =>
      h(
        "li",
        h(
          "button.cl-band" + (a.a === S.a ? ".on" : ""),
          {
            type: "button",
            "aria-current": a.a === S.a ? "true" : null,
            onclick: () => select(a.a),
          },
          cover(a, "cl-band-cover"),
          // a plain list: no box, no count
          h("span.cl-band-text", h("span.cl-band-title", a.title), h("span.cl-band-artist", line(a))),
        ),
      ),
    ),
  );
  if (!list.length) ownedEl.append(h("li.cl-note.cl-side-note", "No album found"));
}

async function select(a, { keep = false } = {}) {
  const changed = a !== S.a;
  S.a = a;
  if (changed) {
    S.open.clear();
    S.connShown = 10;
    shopQueue.length = 0; // links for the album left aren't wanted any more
    for (const [k, v] of SHOPS) if (v === "queued") SHOPS.delete(k);
    S.prox = null;
    S.proxState = "";
    renderOwned();
    findProximity(); // as soon as the album opens, alongside its connections
  }
  const seq = ++S.seq;
  try {
    S.data = await api("/connlab/album", { query: { a, role: S.role } });
  } catch (e) {
    toast(errorText(e), "bad");
    return;
  }
  if (seq !== S.seq) return;
  wantAllShops(S.data.rows, PRIO.connections);
  if (!S.prox && !S.proxJobs.rows && S.proxState !== "running") findProximity();
  render();
}

// ---- the categories: in line with Proximity's Close / Far / Farther, the same kind of switch ---- the roles as one
// menu
function categories() {
  const c = S.data ? S.data.counts : {};
  const sel = h(
    "select.cl-roles",
    {
      "aria-label": "Role",
      onchange: () => {
        S.role = sel.value;
        S.connShown = 10;
        select(S.a, { keep: true });
      },
    },
    ROLES.filter(([r]) => !r || c[r] || S.role === r).map(([r, label]) =>
      h("option", { value: r, selected: S.role === r }, r ? `${label} (${c[r] || 0})` : `All roles (${c[""] || 0})`),
    ),
  );
  return sel;
}

function render() {
  const d = S.data,
    al = d.album;
  const keep = [...mainEl.querySelectorAll(".cl-scroll")].map((el) => el.scrollTop);
  clear(
    mainEl,
    h(
      "header.cl-head",
      cover(al, "cl-head-cover"), // which album is chosen, at a glance
      h("div.cl-head-text", h("h1.cl-title", al.title), h("span.cl-sub", line(al))),
      h("div.cl-head-end", creditsButton()),
    ),
    S.credits ? creditsList() : null,
    tabs(),
    S.tab === "proximity" ? proximityPanel() : connectionsPanel(),
  );
  mainEl.querySelectorAll(".cl-scroll").forEach((el, i) => {
    el.scrollTop = keep[i] || 0;
  });
}

// the album's own credits, as the matrix keeps them once it's matched to MusicBrainz, on a button
function creditsButton() {
  const n = (S.data.credits || []).reduce((t, c) => t + c.names.length, 0);
  return h(
    "button.cl-btn" + (S.credits ? ".on" : ""),
    {
      type: "button",
      "aria-expanded": S.credits ? "true" : "false",
      disabled: !n,
      onclick: () => {
        S.credits = !S.credits;
        try {
          localStorage.setItem("connlab.credits", S.credits ? "1" : "0");
        } catch {}
        render();
      },
    },
    "Credits",
    h("span.cl-mono.cl-chip-n", String(n)),
  );
}
const ROLE_WORDS = {
  artist: "Artist",
  producer: "Producer",
  writer: "Writer",
  musician: "Musician",
  engineer: "Engineer",
  label: "Label",
};
function creditsList() {
  const c = S.data.credits || [];
  return h(
    "dl.cl-credits",
    { "aria-label": "Credits" },
    c.map((x) => [h("dt.cl-mono", ROLE_WORDS[x.role] || x.role), h("dd", x.names.join(", "))]).flat(),
  );
}

// ---- Connections --------------------------------------------------------------------------------------------------
function connectionsPanel() {
  const rows = S.data.rows;
  // the categories alone on the first line, in line with Proximity's distances; "All n" says how many
  const head = h("div.cl-panel-head", h("h2.cl-sr", S.tab === "nodes" ? "Nodes" : "Shared Credits"), categories());
  let body;
  if (!rows.length) body = h("p.cl-note.cl-pad", "No connections.");
  else if (S.tab === "nodes") body = nodeView(rows);
  // the top 10 of the category, then "Show more" for 10 more
  else
    body = [
      h("ol.cl-rows", rows.slice(0, S.connShown).map(row)),
      rows.length > S.connShown
        ? h(
            "p.cl-more",
            h(
              "button.cl-btn",
              {
                type: "button",
                onclick: () => {
                  S.connShown += 10;
                  render();
                },
              },
              `Show more (${rows.length - S.connShown})`,
            ),
          )
        : null,
    ];
  return h(
    "section.cl-panel.cl-conn",
    { "aria-label": S.tab === "nodes" ? "Nodes" : "Shared Credits" },
    head,
    body.classList?.contains("cl-nodes-wrap") ? h("div.cl-nodes-fit", body) : h("div.cl-scroll.scroll", body),
  );
}

// where to get an album you don't own: the shops MusicBrainz lists for it, else a Bandcamp search (shops.py), on every
// result as it shows, asked one at a time in the order shown
const SHOPS = new Map(); // rg -> "queued" | "loading" | {links, search}
const shopQueue = [];
let shopBusy = false;
function bandcampSearch(r) {
  // built here, so it shows before MusicBrainz answers
  const q = encodeURIComponent(`${r.artist || ""} ${r.title || ""}`.trim()).replace(/%20/g, "+");
  return { site: "Bandcamp", url: `https://bandcamp.com/search?q=${q}&item_type=a` };
}
// every result's links are asked in the background, not only those shown, Discover's Through People first, then Shared
// Credits, then Similar Circles (PRIO); one shown first goes first
const PRIO = { rows: 0, connections: 1, deep: 2 };
function wantShops(r, prio = PRIO.connections) {
  if (r.own || !r.rg) return;
  if (SHOPS.get(r.rg)?.problem && !shopQueue.some((x) => x.r.rg === r.rg)) SHOPS.delete(r.rg); // busy before: again
  if (SHOPS.has(r.rg)) {
    // already waiting: move it up if this list comes first
    const q = shopQueue.find((x) => x.r.rg === r.rg);
    if (q && prio < q.prio) {
      q.prio = prio;
      shopQueue.sort((x, y) => x.prio - y.prio);
    }
    return;
  }
  SHOPS.set(r.rg, "queued");
  const at = shopQueue.findIndex((x) => x.prio > prio);
  shopQueue.splice(at < 0 ? shopQueue.length : at, 0, { r, prio });
  if (!shopBusy) setTimeout(nextShops, 0);
}
function wantAllShops(rows, prio) {
  for (const r of rows || []) wantShops(r, prio);
}
function busyWords(at) {
  const n = at ? Math.round((at - Date.now()) / 1000) : 0;
  return n > 0
    ? `MusicBrainz busy · trying again in ${n} s`
    : at
      ? "MusicBrainz busy · trying again"
      : "MusicBrainz busy";
}
setInterval(() => {
  // the countdowns tick
  if (!mainEl || Date.now() > shopPause + 1000) return;
  for (const el of mainEl.querySelectorAll("[data-retry]")) el.textContent = busyWords(Number(el.dataset.retry));
}, 1000);
// MusicBrainz busy: the album goes back to the front of the queue and the whole queue waits, 30 s, then 1, 2, 4 and 5
// min (COOLDOWN), the row saying when; Try again asks at once
const COOLDOWN = [30, 60, 120, 240, 300];
let shopPause = 0,
  shopTimer = 0,
  shopFails = 0;
async function nextShops() {
  if (shopBusy) return;
  if (Date.now() < shopPause) {
    clearTimeout(shopTimer);
    shopTimer = setTimeout(nextShops, shopPause - Date.now());
    return;
  }
  const next = shopQueue.shift();
  if (!next) return;
  const r = next.r;
  shopBusy = true;
  try {
    await findShops(r);
  } catch (e) {
    if (SHOPS.get(r.rg) === "loading") SHOPS.set(r.rg, { links: [], search: bandcampSearch(r) });
  } finally {
    shopBusy = false;
  } // nothing may leave the queue stuck
  nextShops();
}
async function findShops(r) {
  SHOPS.set(r.rg, "loading");
  refreshShops(r);
  let got;
  try {
    got = await api("/connlab/links", { query: { rg: r.rg || "", artist: r.artist || "", title: r.title || "" } });
  } catch (e) {
    got = { links: [], search: bandcampSearch(r), problem: "musicbrainz" };
  } // the search still works
  if (!got || typeof got !== "object") got = { links: [], search: bandcampSearch(r) };
  got = { ...got, links: Array.isArray(got.links) ? got.links : [] };
  if (got.problem) {
    const wait = COOLDOWN[Math.min(shopFails, COOLDOWN.length - 1)];
    shopFails += 1;
    shopPause = Date.now() + wait * 1000;
    got = { ...got, retryAt: shopPause };
    shopQueue.unshift({ r, prio: -1 }); // asked again first once the cooldown ends
  } else shopFails = 0;
  SHOPS.set(r.rg, got);
  refreshShops(r);
}
// only the row's links line is redrawn: a whole render redrew every cover at each answer
function refreshShops(r) {
  if (!mainEl) return;
  for (const el of mainEl.querySelectorAll(`.cl-shops[data-rg="${CSS.escape(r.rg)}"]`)) el.replaceWith(shopsLine(r));
}
// "Find" beside the title opens a small menu of the shops MusicBrainz lists, best first, else a Bandcamp search; one
// open at a time
let findOpen = null;
const FIND_ROWS = new Map(); // rg -> the row, to redraw its Find when another opens
function shopsLine(r) {
  if (r.own) return null;
  wantShops(r);
  FIND_ROWS.set(r.rg, r);
  const got = SHOPS.get(r.rg) || { links: [], search: bandcampSearch(r) }; // no MusicBrainz ID: the search alone
  const open = findOpen === r.rg;
  const btn = h(
    "button.cl-find",
    {
      type: "button",
      "aria-haspopup": "menu",
      "aria-expanded": open ? "true" : "false",
      "aria-label": `Find ${r.title}`,
      onclick: () => setFind(open ? null : r.rg, !open),
    },
    "Find",
  );
  let menu = null;
  if (open) {
    const a = (l, words) =>
      h(
        "li",
        { role: "none" },
        h(
          "a.cl-shop",
          { href: l.url, target: "_blank", rel: "noopener", role: "menuitem", onclick: () => setFind(null) },
          words,
        ),
      );
    let items;
    // the Bandcamp search works at once, while MusicBrainz is asked
    if (got === "loading" || got === "queued")
      items = [
        a(bandcampSearch(r), "Search Bandcamp"),
        h(
          "li.cl-find-note",
          { role: "none" },
          got === "queued" && Date.now() < shopPause // the queue waits out a MusicBrainz cooldown: say so, with the count
            ? h("span", { "data-retry": String(shopPause) }, busyWords(shopPause))
            : [h("span.spinner.cl-spin", { "aria-hidden": "true" }), "Loading shop links"],
        ),
      ];
    else {
      items = got.links.map((l) => a(l, l.site));
      if (got.search) items.push(a(got.search, "Search Bandcamp"));
      if (got.problem)
        items.push(
          h(
            "li.cl-find-note",
            { role: "none" },
            h("span", got.retryAt ? { "data-retry": String(got.retryAt) } : {}, busyWords(got.retryAt)),
            " ",
            h(
              "button.cl-nope",
              {
                type: "button",
                onclick: () => {
                  shopPause = 0;
                  const i = shopQueue.findIndex((x) => x.r.rg === r.rg);
                  if (i >= 0) shopQueue.splice(i, 1);
                  SHOPS.delete(r.rg);
                  wantShops(r, -1);
                },
              },
              "Try again",
            ),
          ),
        );
    }
    menu = h(
      "ul.cl-find-menu",
      {
        role: "menu",
        "aria-label": `Find ${r.title}`,
        onkeydown: (e) => {
          if (e.key === "Escape") {
            e.stopPropagation();
            setFind(null);
          }
        },
      },
      items,
    );
  }
  return h("span.cl-shops", { "data-rg": r.rg }, btn, menu);
}
function setFind(rg, focusFirst = false) {
  const was = findOpen;
  findOpen = rg;
  if (was && FIND_ROWS.has(was)) refreshShops(FIND_ROWS.get(was));
  if (rg && FIND_ROWS.has(rg)) {
    // an opened Find is asked next, ahead of every other result's
    if (SHOPS.get(rg) === "queued") {
      const i = shopQueue.findIndex((x) => x.r.rg === rg);
      if (i > 0) shopQueue.unshift({ ...shopQueue.splice(i, 1)[0], prio: -1 });
      if (!shopBusy) nextShops();
    }
    refreshShops(FIND_ROWS.get(rg));
    if (focusFirst) mainEl.querySelector(`.cl-shops[data-rg="${CSS.escape(rg)}"] .cl-find-menu a`)?.focus();
  } else if (was && !rg)
    mainEl.querySelector(`.cl-shops[data-rg="${CSS.escape(was)}"] .cl-find`)?.focus({ preventScroll: true });
}
document.addEventListener("click", (e) => {
  if (findOpen && !e.target.closest?.(".cl-shops")) setFind(null);
});
document.addEventListener("keydown", (e) => {
  if (findOpen && e.key === "Escape") setFind(null);
});
function rerender() {
  if (S.data) render();
}

// the title row: the title, then where to get it, small; in Shared Credits the title is the button that opens the
// people
function row(r) {
  const open = S.open.has(r.rg);
  const toggle = () => {
    open ? S.open.delete(r.rg) : S.open.add(r.rg);
    render();
  };
  return h(
    "li.cl-row",
    h(
      "div.cl-row-main",
      // no "Yours" tag or outline; "(yours)" for screen readers; no "n people" (the reason says who)
      cover(r),
      h(
        "span.cl-row-text",
        h(
          "span.cl-row-head",
          h(
            "button.cl-row-title",
            { type: "button", "aria-expanded": open ? "true" : "false", onclick: toggle },
            r.title,
            r.own ? h("span.cl-sr", " (yours)") : null,
          ),
          shopsLine(r),
        ),
        h("span.cl-row-sub", line(r)),
        h("span.cl-reason", r.reason),
      ),
    ),
    open
      ? h(
          "ul.cl-people-list",
          r.people.map((p) =>
            h(
              "li",
              wikiLink(p.name),
              h(
                "span.cl-person-roles",
                p.here.join() === p.there.join()
                  ? `${p.here.join(", ")} on both`
                  : `${p.here.join(", ")} here · ${p.there.join(", ")} there`,
              ),
            ),
          ),
        )
      : null,
  );
}

// a person's name: a Wikipedia search in the user's own browser, nothing looked up here
const wikiSearch = (name) => `https://en.wikipedia.org/w/index.php?search=${encodeURIComponent(name)}`;
const wikiLink = (name) =>
  h(
    "a.cl-person.cl-wiki",
    {
      href: wikiSearch(name),
      target: "_blank",
      rel: "noopener",
      "data-hint": "Search on Wikipedia",
      "aria-label": `${name}: search on Wikipedia`,
    },
    name,
  );
function openOut(url) {
  const a = h("a", { href: url, target: "_blank", rel: "noopener" });
  document.body.append(a);
  a.click();
  a.remove();
}

// ---- the nodes: the album in the middle, the people it shares around it, the albums they lead to outside ----------
const NODE_ALBUMS = 24,
  NODE_PEOPLE = 28;
function nodeView(all) {
  const rows = all.slice(0, NODE_ALBUMS);
  const by = new Map();
  for (const r of rows)
    for (const p of r.people) {
      const e = by.get(p.p) || { p: p.p, name: p.name, albums: [] };
      e.albums.push(r.rg);
      by.set(p.p, e);
    }
  const people = [...by.values()]
    .sort((x, y) => y.albums.length - x.albums.length || x.name.localeCompare(y.name))
    .slice(0, NODE_PEOPLE);
  const kept = new Set(people.map((p) => p.p));
  // laid out in columns so nothing overlaps: the album in the middle, the people it shares in a column either side of
  // it, the albums they lead to in a column outside them, each column evenly spaced and ordered to cross as few lines
  // as it can. Drawn at the panel's own size.
  const W = Math.max(760, (mainEl.clientWidth || 1100) - 48);
  const H = Math.max(460, window.innerHeight - (mainEl.getBoundingClientRect().top || 72) - 230);
  const cx = W / 2,
    cy = H / 2,
    PX = Math.min(W * 0.18, 220),
    AX = W / 2 - 200;
  const pos = new Map();
  const sideOf = new Map();
  people.forEach((p, i) => sideOf.set("p" + p.p, i % 2 ? -1 : 1));
  // each album on the side most of its people are, the two sides kept even
  const per = Math.ceil(rows.length / 2),
    count = { 1: 0, "-1": 0 };
  const leaning = rows
    .map((r) => ({ r, lean: r.people.filter((p) => kept.has(p.p)).reduce((n, p) => n + sideOf.get("p" + p.p), 0) }))
    .sort((x, y) => Math.abs(y.lean) - Math.abs(x.lean));
  for (const x of leaning) {
    let side = x.lean < 0 ? -1 : 1;
    if (count[side] >= per) side = -side;
    count[side]++;
    sideOf.set("a" + x.r.rg, side);
  }
  const column = (keys) => {
    // evenly spaced down the middle of the height
    const step = Math.min(44, (H - 40) / Math.max(keys.length, 1)),
      top = cy - (step * (keys.length - 1)) / 2;
    keys.forEach((k, i) => {
      const p = pos.get(k) || {};
      p.y = top + i * step;
      pos.set(k, p);
    });
  };
  const keysOn = (prefix, side, list) => list.filter((k) => k.startsWith(prefix) && sideOf.get(k) === side);
  const allKeys = [...people.map((p) => "p" + p.p), ...rows.map((r) => "a" + r.rg)];
  const links = new Map(allKeys.map((k) => [k, []]));
  for (const r of rows)
    for (const p of r.people)
      if (kept.has(p.p)) {
        links.get("a" + r.rg).push("p" + p.p);
        links.get("p" + p.p).push("a" + r.rg);
      }
  let order = {
    p: { 1: keysOn("p", 1, allKeys), "-1": keysOn("p", -1, allKeys) },
    a: { 1: keysOn("a", 1, allKeys), "-1": keysOn("a", -1, allKeys) },
  };
  for (const side of [1, -1]) {
    column(order.p[side]);
    column(order.a[side]);
  }
  const mean = (k) => {
    const ys = links
      .get(k)
      .filter((o) => sideOf.get(o) === sideOf.get(k))
      .map((o) => pos.get(o).y);
    return ys.length ? ys.reduce((a, b) => a + b, 0) / ys.length : pos.get(k).y;
  };
  for (let pass = 0; pass < 4; pass++)
    for (const kind of ["a", "p"])
      for (const side of [1, -1]) {
        order[kind][side] = [...order[kind][side]].sort((x, y) => mean(x) - mean(y));
        column(order[kind][side]);
      }
  for (const k of allKeys) {
    const side = sideOf.get(k),
      p = pos.get(k);
    p.x = cx + side * (k[0] === "p" ? PX : AX);
    p.side = side;
  }
  const placed = rows.map((r) => ({ r }));
  // a person's circle by how many of these albums they're on: area in proportion, from 3 px to as big as the column's
  // spacing allows
  const most = Math.max(1, ...people.map((p) => p.albums.length));
  const fewest = Math.min(most, ...people.map((p) => p.albums.length));
  const rows2 = Math.max(order.p[1].length, order.p[-1].length, 1);
  const biggest = Math.max(8, Math.min(22, Math.min(44, (H - 40) / rows2) / 2 - 2));
  const radius = (n) =>
    most === fewest ? Math.min(8, biggest) : 3 + (biggest - 3) * Math.sqrt((n - fewest) / (most - fewest));

  const NS = "http://www.w3.org/2000/svg";
  const el = (tag, attrs, text) => {
    const e = document.createElementNS(NS, tag);
    for (const [k, v] of Object.entries(attrs)) e.setAttribute(k, v);
    if (text != null) e.textContent = text;
    return e;
  };
  const svg = el("svg", {
    viewBox: `0 0 ${W} ${H}`,
    class: "cl-nodes",
    role: "img",
    "aria-label": `${S.data.album.title} and the ${rows.length} albums it shares people with`,
  });
  const edges = el("g", { class: "cl-edges" }),
    nodes = el("g", {});
  svg.append(edges, nodes);
  for (const p of people) {
    const pp = pos.get("p" + p.p);
    edges.append(el("line", { x1: cx, y1: cy, x2: pp.x, y2: pp.y, "data-p": p.p }));
    for (const rg of p.albums) {
      const ap = pos.get("a" + rg);
      edges.append(el("line", { x1: pp.x, y1: pp.y, x2: ap.x, y2: ap.y, "data-p": p.p, "data-a": rg }));
    }
  }
  const light = (attr, val) => {
    svg.classList.toggle("lit", val != null);
    for (const l of edges.children) l.classList.toggle("on", val != null && l.getAttribute(attr) === String(val));
    for (const n of nodes.children)
      n.classList.toggle(
        "on",
        val != null &&
          (n.dataset.key === attr + val ||
            (attr === "data-p" && by.get(+val)?.albums.some((rg) => n.dataset.key === "data-a" + rg)) ||
            (attr === "data-a" &&
              rows.find((r) => r.rg === val)?.people.some((p) => n.dataset.key === "data-p" + p.p))),
      );
  };
  const hover = (g, attr, val) => {
    g.addEventListener("pointerenter", () => light(attr, val));
    g.addEventListener("focus", () => light(attr, val));
    g.addEventListener("pointerleave", () => light("", null));
    g.addEventListener("blur", () => light("", null));
  };
  const c = el("g", { class: "cl-node centre", transform: `translate(${cx},${cy})` });
  c.append(
    el("circle", { r: 28 }),
    el("text", { y: 46, "text-anchor": "middle", class: "cl-node-title" }, clip(S.data.album.title, 28)),
  );
  nodes.append(c);
  for (const p of people) {
    const pp = pos.get("p" + p.p);
    const g = el("g", {
      class: "cl-node person",
      transform: `translate(${pp.x},${pp.y})`,
      tabindex: 0,
      role: "link",
      "aria-label": `${p.name}: search on Wikipedia`,
    });
    g.dataset.key = "data-p" + p.p;
    const rad = radius(p.albums.length); // the name beside its circle, towards the middle
    g.append(
      el("circle", { r: rad }),
      el(
        "text",
        { x: -pp.side * (rad + 6), y: 4, "text-anchor": pp.side > 0 ? "end" : "start", class: "cl-node-person" },
        clip(p.name, 22),
      ),
    );
    g.append(el("title", {}, `Search on Wikipedia · on ${p.albums.length} of these albums`));
    g.addEventListener("click", () => openOut(wikiSearch(p.name)));
    g.addEventListener("keydown", (e) => {
      if (e.key === "Enter") {
        e.preventDefault();
        openOut(wikiSearch(p.name));
      }
    });
    hover(g, "data-p", p.p);
    nodes.append(g);
  }
  for (const { r } of placed) {
    const ap = pos.get("a" + r.rg);
    const right = ap.side > 0;
    const g = el("g", {
      class: "cl-node album" + (r.own ? " own" : ""),
      transform: `translate(${ap.x},${ap.y})`,
      tabindex: 0,
      role: "button",
    });
    g.dataset.key = "data-a" + r.rg;
    g.append(
      el("rect", { x: -9, y: -9, width: 18, height: 18 }),
      el(
        "text",
        { x: right ? 16 : -16, y: -1, "text-anchor": right ? "start" : "end", class: "cl-node-title" },
        clip(r.title, 26),
      ),
      el(
        "text",
        { x: right ? 16 : -16, y: 13, "text-anchor": right ? "start" : "end", class: "cl-node-sub" },
        clip(r.artist, 28),
      ),
    );
    const openIt = () => {
      if (r.own && r.a != null) select(r.a);
      else {
        S.open.add(r.rg);
        S.tab = "connections";
        render();
      }
    };
    g.addEventListener("click", openIt);
    g.addEventListener("keydown", (e) => {
      if (e.key === "Enter" || e.key === " ") {
        e.preventDefault();
        openIt();
      }
    });
    hover(g, "data-a", r.rg);
    nodes.append(g);
  }
  return h(
    "div.cl-nodes-wrap",
    svg,
    h(
      "p.cl-note.cl-pad",
      "Lines are people credited on both. Filled square: yours. Choose one of yours to go to it. A name searches Wikipedia.",
    ),
  );
}

// Through People | Similar Circles; each count is how many are shown
function proxSwitch() {
  const n = (k) => (S.prox && (S.prox[k].length || !S.proxBusy[k]) ? S.prox[k].length : null);
  return h(
    "div.cl-seg.cl-prox-seg",
    { role: "radiogroup", "aria-label": "Discover" },
    [
      ["rows", "Through People", "A path of people within 2 albums"],
      ["deep", "Similar Circles", "No path through people"],
    ].map(([k, label, what]) =>
      h(
        "button" + (S.proxKind === k ? ".on" : ""),
        {
          type: "button",
          role: "radio",
          "aria-checked": S.proxKind === k ? "true" : "false",
          "aria-description": what,
          onclick: () => {
            S.proxKind = k;
            try {
              localStorage.setItem("connlab.prox", k);
            } catch {}
            render();
          },
        },
        label,
        n(k) != null ? h("span.cl-mono.cl-chip-n", String(n(k))) : null,
      ),
    ),
  );
}

function clip(s, n) {
  return s.length > n ? s.slice(0, n - 1) + "…" : s;
}

// ---- Proximity ------------------------------------------------------------------------------------------------------
function proximityPanel() {
  const d = S.data;
  const head = h("div.cl-panel-head", h("h2.cl-sr", "Discover"), proxSwitch());
  let body;
  if (d.embeddings === "loading")
    body = h(
      "p.cl-note.cl-pad",
      h("span.spinner.cl-spin", { "aria-hidden": "true" }),
      "Reading the credit embeddings…",
    );
  else if (d.embeddings !== "ready")
    body = h("p.cl-note.cl-pad", "Needs the credit embeddings (credit-embeddings.npz).");
  else if (!d.in_embeddings) body = h("p.cl-note.cl-pad", "This album isn't in the credit embeddings.");
  else if (S.proxState === "error") body = h("p.cl-note.cl-pad", S.proxError || "Couldn't look these up.");
  else if (!S.prox)
    body = h(
      "p.cl-note.cl-pad.cl-prox-wait",
      h("span.spinner.cl-spin", { "aria-hidden": "true" }),
      h("span", S.proxProgress.rows || "Looking…"),
    );
  else if (!S.prox.rows.length && !S.prox.deep.length && !S.proxBusy.deep && S.prox.next.rows == null)
    body = h("p.cl-note.cl-pad", "None found.");
  // Through People (a path of people within two albums) or Deep cuts (no path), one at a time
  else if (S.proxKind === "deep")
    body = [
      S.prox.deep.length
        ? h("ol.cl-rows", S.prox.deep.map(proxRow))
        : S.proxBusy.deep
          ? null
          : h("p.cl-note.cl-pad", "None within the nearest checked."),
      moreButton("deep"),
    ];
  else
    body = [
      S.prox.rows.length
        ? h("ol.cl-rows", S.prox.rows.map(proxRow))
        : h("p.cl-note.cl-pad", "None within the nearest checked."),
      moreButton("rows"),
    ];
  return h("section.cl-panel.cl-prox", { "aria-label": "Discover" }, head, h("div.cl-scroll.scroll", body));
}

function proxRow(r) {
  return h(
    "li.cl-row",
    h(
      "div.cl-row-main",
      cover(r),
      h(
        "span.cl-row-text",
        h("span.cl-row-head", h("span.cl-row-title", r.title), shopsLine(r)),
        h("span.cl-row-sub", line(r)),
        // no rank line and no "no path" line: the path of people only, when there is one; the same card as Shared
        // Credits'
        r.chain && r.chain.lines
          ? r.chain.lines.map((l) => h("span.cl-reason", l))
          : r.chain
            ? h("span.cl-reason", r.chain.text)
            : null,
      ),
    ),
  );
}

// Discover: Through People, then Deep cuts, each 10 at first and 10 more at its own "Generate more"; "more" goes on
// down the ranking from where the last look stopped when those shown run out
function moreButton(kind) {
  if (S.prox.next[kind] == null) return null;
  const busy = S.proxBusy[kind];
  return h(
    "p.cl-more." + kind + (busy ? ".cl-prox-wait" : ""),
    busy
      ? [
          h("span.spinner.cl-spin", { "aria-hidden": "true" }),
          h("span.cl-note", S.proxProgress[kind] || "Looking further…"),
        ]
      : h("button.cl-btn", { type: "button", onclick: () => fetchKind(kind) }, "Generate more"),
  );
}
// a new album: Through People first, then Deep cuts, each its own job of 10 (Deep cuts may need hundreds checked)
async function findProximity() {
  if (S.emb !== "ready") return;
  for (const j of Object.values(S.proxJobs)) if (j) cancelJob(j).catch(() => {});
  S.proxJobs = {};
  S.proxBusy = {};
  S.proxProgress = {};
  S.prox = null;
  S.proxState = "running";
  S.proxError = "";
  if (S.data) render();
  const a = S.a;
  if ((await fetchKind("rows")) && S.a === a) fetchKind("deep");
}
async function fetchKind(kind) {
  const a = S.a,
    from = S.prox ? S.prox.next[kind] : 0;
  if (from == null || S.proxBusy[kind]) return false;
  S.proxBusy[kind] = true;
  S.proxProgress[kind] = "";
  if (S.data && S.prox) render();
  let job;
  try {
    job = (await api("/connlab/proximity", { method: "POST", body: { a, from, kind } })).job_id;
  } catch (e) {
    if (S.a !== a) return false;
    S.proxBusy[kind] = false;
    S.proxState = e.message === "no such album" ? "" : "error";
    S.proxError = errorText(e);
    if (S.data) render();
    return false;
  }
  if (S.a !== a) {
    cancelJob(job).catch(() => {});
    return false;
  }
  S.proxJobs[kind] = job;
  let ok = false;
  try {
    const result = await waitJob(job, (e) => {
      if (S.proxJobs[kind] !== job) return;
      S.proxProgress[kind] = e.local
        ? `Checked ${e.index} of at most ${e.total}…`
        : `Looking up ${e.index} of at most ${e.total} on MusicBrainz…`;
      const p = mainEl.querySelector(
        S.prox ? `.cl-prox-wait.${kind} span:last-child` : ".cl-prox-wait span:last-child",
      );
      if (p) p.textContent = S.proxProgress[kind];
    });
    if (S.proxJobs[kind] !== job) return false;
    if (!S.prox) S.prox = { rows: [], deep: [], next: { rows: 0, deep: 0 }, of: result.of };
    const seen = new Set(S.prox[kind].map((r) => r.rg));
    S.prox[kind].push(...(result[kind] || []).filter((r) => !seen.has(r.rg)));
    wantAllShops(result[kind], PRIO[kind]);
    S.prox.next[kind] = result.next;
    S.proxState = "done";
    ok = true;
  } catch (e) {
    if (S.proxJobs[kind] !== job) return false;
    S.proxState = "error";
    S.proxError = errorText(e);
  }
  S.proxJobs[kind] = null;
  S.proxBusy[kind] = false;
  if (S.data && S.data.album.a === a) render();
  return ok;
}

// the node map is drawn at the panel's size: drawn again when the window changes size
let resizeSoon = 0;
window.addEventListener("resize", () => {
  clearTimeout(resizeSoon);
  resizeSoon = setTimeout(() => {
    if (mainEl?.isConnected && mainEl.offsetParent && S.data && S.tab === "nodes") render();
  }, 150);
});

// ---- your music folder --------------------------------
// No folder picker, Add albums or Start over: Connections is Settings' music folder. Each time the tab opens it asks
// how the folder differs from the albums it has; new or removed albums start the lookup on MusicBrainz (only what's
// new is asked: answers are kept), shown in a line over your albums.
const F = { job: null, progress: "", sync: null, first: false, at: null, began: 0 };
// the first lookup, in the middle of the page: "Looking up 149 albums", a bar, "4 of 149 · about 2 min left" (the time
// from the pace so far, once a few are done; MusicBrainz answers about once a second)
function drawFirst() {
  if (!F.first || S.owned?.length) return;
  const n = F.sync?.new || 0,
    at = F.at,
    done = at && at.total > 1 ? at.index : 0,
    total = at?.total > 1 ? at.total : n;
  const secs = F.began && done >= 3 ? ((Date.now() - F.began) / 1000 / done) * (total - done) : total;
  const left = !total
    ? ""
    : secs >= 90
      ? `about ${Math.round(secs / 60)} min left`
      : `about ${Math.max(5, Math.round(secs / 5) * 5)} s left`;
  const bar = h(
    "div.progress.cl-first-bar" + (done ? "" : ".indeterminate"),
    {
      role: "progressbar",
      "aria-label": "Looking up",
      "aria-valuemin": "0",
      "aria-valuemax": String(total || 1),
      "aria-valuenow": String(done),
    },
    h("i", { style: done ? { width: `${(100 * done) / total}%` } : null }),
  );
  clear(
    mainEl,
    h(
      "div.cl-empty.cl-first",
      { role: "status" },
      h("h1", n ? `Looking up ${n} ${n === 1 ? "album" : "albums"}` : "Matching your music folder"),
      h("p", "On MusicBrainz, with everyone credited on them."),
      bar,
      h("p.cl-first-count", [total ? `${done} of ${total}` : "", left].filter(Boolean).join(" · ")),
    ),
  );
}
async function syncFolder() {
  if (F.job) return;
  try {
    F.sync = await api("/connlab/sync");
  } catch {
    return;
  }
  drawStatus();
  if (!F.sync.folder) return;
  if (F.sync.job || F.sync.new || F.sync.gone) build(F.sync.job);
}
// albums without MusicBrainz IDs aren't in Connections: Tools › Health check › Not matched matches them. In the
// standalone window (no Tools) it says where instead.
const inApp = () => !!document.querySelector('[data-view="health"]');
function matchButton() {
  return inApp()
    ? h(
        "button.btn.cl-match",
        { type: "button", onclick: () => window.dispatchEvent(new CustomEvent("flacmn:not-matched")) },
        "Match them",
      )
    : h("span", "· Tools › Check library › Not matched in flacmn matches them");
}
function drawStatus() {
  const s = F.sync || {};
  if (F.job) {
    const what = s.new ? `Looking up ${s.new} new ${s.new === 1 ? "album" : "albums"}` : "Matching your music folder";
    clear(
      statusEl,
      h(
        "p.cl-note.cl-folder-busy",
        h("span.spinner.cl-spin", { "aria-hidden": "true" }),
        h("span", F.progress ? `${what} · ${F.progress}` : `${what}…`),
      ),
    );
  } else if (s.unmatched && S.owned?.length)
    clear(statusEl, h("p.cl-note", `${s.unmatched} not matched to MusicBrainz `, matchButton()));
  else clear(statusEl);
}
async function build(running) {
  if (F.job) return;
  try {
    F.job = running || (await api("/connlab/build", { method: "POST" })).job_id;
  } catch (e) {
    toast(errorText(e), "bad");
    return;
  }
  const steps = {
    albums: "looking up",
    people: "reading people",
    expanding: "following people",
    popularity: "finishing",
  };
  F.progress = "";
  F.at = null;
  F.began = Date.now();
  drawStatus();
  drawFirst();
  try {
    await waitJob(F.job, (e) => {
      F.progress = e.total > 1 ? `${steps[e.step] || "working"} ${e.index} of ${e.total}` : steps[e.step] || "working";
      const p = statusEl.querySelector(".cl-folder-busy span:last-child");
      if (p)
        p.textContent =
          (F.sync?.new ? `Looking up ${F.sync.new} new albums` : "Matching your music folder") + ` · ${F.progress}`;
      if (e.step === "albums" || !F.at) {
        F.at = e;
        drawFirst();
      }
    });
  } catch (e) {
    toast(errorText(e), "bad");
  }
  F.job = null;
  F.first = false;
  try {
    F.sync = await api("/connlab/sync");
  } catch {}
  drawStatus();
  await reloadOwned();
}
async function reloadOwned() {
  let st;
  try {
    st = await api("/connlab/state");
  } catch {
    return;
  }
  S.emb = st.embeddings;
  if (!st.matrix) {
    S.owned = [];
    renderOwned();
    start();
    return;
  }
  S.owned = st.owned;
  renderOwned();
  const was = S.data?.album?.rg;
  const still = was && S.owned.find((x) => x.rg === was);
  const first = still || [...S.owned].sort((x, y) => y.n - x.n)[0];
  S.a = -1;
  if (first) select(first.a);
  else
    clear(
      mainEl,
      h("p.cl-empty", F.job ? "Looking up your albums…" : "None of your albums is matched to MusicBrainz yet."),
    );
}
