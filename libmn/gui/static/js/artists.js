// Artists, laid out as Albums is: every artist a card in a grid filling the window (Bjork and Björk are one, named as
// most of the albums spell it: rules.js), most listened first, each shown by the cover of their most played album. A
// card opens the artist across the whole window, top bar included, on that album's wash, their albums as cards; an
// album opens in Albums. "← Artists", Escape and the Artists tab go back to the grid where it was.

import { h, clear, icon, qualityOf, typeJump } from "./ui.js";
import { artistsOf, plainName } from "./rules.js";
import { albums, plays, coverThumbUrl } from "./library.js";
import { wash, washStyle, paintPage, repaint } from "./wash.js";

const state = { filter: "", selected: null, last: null };
let gridScroll = 0;
let list = null,
  pane = null,
  view = null,
  hooks = {};
const els = {};

/** hooks: openAlbum(folder) */
export function mountArtists(listCard, paneEl, opts) {
  list = listCard;
  pane = paneEl;
  view = list.closest(".view");
  hooks = opts || {};
  els.rows = h("ul.album-grid.scroll", { "aria-label": "Artists", onkeydown: gridKeys });
  clear(list, els.rows); // the search is the top bar's (main.js)
  paintPage("view-artists", () => null); // on the paper
  document.addEventListener("keydown", (e) => {
    if (e.key !== "Escape" || e.defaultPrevented || !state.selected || !view.classList.contains("active")) return;
    if (document.querySelector("dialog[open], .pick-pop") || !document.getElementById("np-pop")?.hidden) return;
    back();
  });
  render();
}

/** The top bar's search, for Artists: their names. */
export function setFilter(text) {
  state.filter = text;
  renderRows();
}

/** Draw again from the library's albums (after it is read, or a fix changed it). */
export function render() {
  if (state.selected && !current()) state.selected = null; // the artist is gone (a retag)
  renderRows();
  renderArtist();
}

/** Back to the grid, scrolled to where it was. */
export function back() {
  if (!state.selected) return;
  state.selected = null;
  renderArtist();
  if (els.rows) els.rows.scrollTop = gridScroll;
  els.rows?.querySelector(".album-card.on")?.focus({ preventScroll: true });
}

/** Open the artist whose albums hold `folder`, else the one called `name` (Now playing's artist, owner 2026-12-09).
 *  False when neither is in the library. */
export function openArtist({ folder = "", name = "" } = {}) {
  const list = all();
  const a =
    (folder && list.find((x) => x.albums.some((al) => al.folder === folder))) ||
    (name && list.find((x) => plainName(x.name) === plainName(name))) ||
    null;
  if (!a) return false;
  open(plainName(a.name));
  return true;
}

function all() {
  return artistsOf(albums());
}
const current = () => all().find((x) => plainName(x.name) === state.selected) || null;

/** The album an artist is shown by: their most played, else their first. */
function mostPlayed(a) {
  const p = plays();
  return a.albums.reduce((best, al) => ((p[al.folder] || 0) > (p[best.folder] || 0) ? al : best), a.albums[0]);
}

function open(name) {
  if (els.rows) gridScroll = els.rows.scrollTop;
  state.selected = state.last = name;
  renderRows();
  renderArtist();
}

// a card's cover: square, full width; none: the album's colour with the image icon
function cover(al) {
  const blank = () =>
    h("div.card-cover.blank.wash", { style: washStyle(al.colour, al.colour || al.folder) }, icon("image"));
  if (!al.has_cover) return blank();
  const img = h("img.card-cover", { src: coverThumbUrl(al.folder, 520), alt: "", loading: "lazy" });
  img.addEventListener("error", () => img.replaceWith(blank()));
  return img;
}

function renderRows() {
  if (!els.rows) return;
  const q = plainName(state.filter);
  if (!albums().length)
    return clear(
      els.rows,
      h("li.empty", icon("library"), h("b", "No albums yet"), "Choose the music folder in Settings."),
    );
  // A to Z, with no rank, as Albums
  const ranked = all();
  const shown = ranked.filter((a) => !q || plainName(a.name).includes(q));
  if (!shown.length) return clear(els.rows, h("li.empty", icon("search"), h("b", "No artist by that name")));
  clear(
    els.rows,
    ...shown.map((a) =>
      h(
        "li",
        h(
          "button.album-card" + (plainName(a.name) === state.last ? ".on" : ""),
          {
            type: "button",
            onclick: () => open(plainName(a.name)),
          },
          cover(mostPlayed(a)),
          h(
            "span.card-text",
            h(
              "span.card-names",
              h("span.card-title", h("b", a.name)),
              h("span.card-sub", a.albums.length === 1 ? "1 album" : `${a.albums.length} albums`),
              h("span.card-albums", a.albums.map((al) => al.album || al.folder).join(", ")),
            ),
          ),
        ),
      ),
    ),
  );
}

function renderArtist() {
  if (!pane) return;
  const a = current();
  view?.classList.toggle("page-open", !!a);
  repaint();
  if (!a) {
    wash(pane, null);
    clear(pane);
    return;
  }
  // the artist's page on the wash of their most played album; their albums as cards, as in Albums
  wash(pane, null);
  // how many in each quality word, as their cards say it ("2 lossless · 1 hi-res · 1 compressed")
  const count = (w) => a.albums.filter((al) => qualityOf(al).word === w).length;
  const sums = [
    a.albums.length === 1 ? "1 album" : `${a.albums.length} albums`,
    ...["Lossless", "Hi-res", "Compressed", "Mixed"].map((w) => count(w) && `${count(w)} ${w.toLowerCase()}`),
  ]
    .filter(Boolean)
    .join(" · ");
  clear(
    pane,
    h("button.back-link", { type: "button", onclick: back }, "← Artists"),
    h("div.section-head.artist-head", h("h1", a.name), h("span.side-label", sums)),
    h(
      "ul.artist-albums.album-grid.scroll",
      { "aria-label": `${a.name}'s albums`, onkeydown: gridKeys },
      ...a.albums.map((al) =>
        h(
          "li",
          h(
            "button.album-card.on-wash",
            {
              type: "button", // named by its words, not its folder
              onclick: () => hooks.openAlbum && hooks.openAlbum(al.folder),
            },
            cover(al),
            h(
              "span.card-text",
              h(
                "span.card-names",
                h("span.card-title", h("b", al.album || al.folder)),
                al.year ? h("span.card-sub", al.year) : null,
                // its quality as a dot and one word, as Albums' cards (qualityOf in ui.js)
                qualityOf(al).word
                  ? h("span.card-fmt", h("span.state-dot." + qualityOf(al).dot), qualityOf(al).word)
                  : null,
              ),
            ),
          ),
        ),
      ),
    ),
  );
}

// arrow keys move between cards, a row up or down by where they sit on screen; Enter opens (they are buttons)
function gridKeys(e) {
  if (
    document.activeElement?.matches?.(".album-card") &&
    typeJump(
      e,
      [...e.currentTarget.querySelectorAll(".album-card")],
      (c) => c.querySelector(".card-title b, b")?.textContent,
    )
  )
    return;
  if (!["ArrowLeft", "ArrowRight", "ArrowUp", "ArrowDown", "Home", "End"].includes(e.key)) return;
  const cards = [...e.currentTarget.querySelectorAll(".album-card")],
    i = cards.indexOf(document.activeElement);
  if (i < 0) return;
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
