// The Now playing card, opened from the top bar's playing display, from the Pi library player
// (SPC3MN-archive/piplayer): the cover large, with the track, album and artist beside it (wrapped and shrunk to fit:
// never cut off), a progress bar you can click to seek, and previous / play-pause / next. Up Next is an icon in its
// corner: the songs to come, as on the phone: click one to play it, drag to reorder, × to remove, Clear. The colour
// picked from a cover (traceColour) is also Check quality's.

import { url } from "./api.js";
import { heart, onLiked } from "./liked.js";
import { h, clear, icon, fmtTime, albumQualityChip, toast } from "./ui.js";
import {
  audio,
  players,
  now,
  track,
  onChange,
  toggle,
  next,
  prev,
  hasNext,
  seekTo,
  upNext,
  removeUpNext,
  shuffle,
  setShuffle,
  insertUpNext,
  moveUpNext,
  clearUpNext,
  restoreUpNext,
  skipTo,
  stopNow,
  restoreNow,
} from "./player.js";

let card = null,
  tab = "art",
  els = {};
const colours = new Map(); // cover URL -> trace colour

export function mountNowPlaying(el) {
  card = el;
  onChange(render);
  onLiked(render);
  for (const a of players)
    a.addEventListener("timeupdate", () => {
      if (a === audio) progress();
    });
  new ResizeObserver(() => fitInfo()).observe(card);
  render();
}

// the colour as it is, unless it is too light to read on the off-white card: then only its lightness is lowered
function readable([r, g, b]) {
  [r, g, b] = [r / 255, g / 255, b / 255];
  const mx = Math.max(r, g, b),
    mn = Math.min(r, g, b),
    dd = mx - mn,
    l = (mx + mn) / 2;
  if (l <= 0.55) return `rgb(${Math.round(r * 255)} ${Math.round(g * 255)} ${Math.round(b * 255)})`;
  let hue = 0;
  if (dd) hue = mx === r ? ((g - b) / dd) % 6 : mx === g ? (b - r) / dd + 2 : (r - g) / dd + 4;
  const sat = dd ? dd / (1 - Math.abs(mx + mn - 1)) : 0;
  return `hsl(${Math.round(hue * 60 + 360) % 360} ${Math.round(sat * 100)}% 50%)`;
}

function coverUrl() {
  const al = now.album;
  return al && al.cover ? url("/library/cover", { path: al.cover }) : null;
}

// a colour taken from the cover itself, not an average of it: the cover's pixels are sorted into small colour boxes and
// the box that is both common and colourful wins; the trace is that box's colour (a light one is only darkened enough
// to read on the off-white card). A black-and-white cover gives its most common dark shade.
export function traceColour(src) {
  if (!src) return Promise.resolve("");
  if (colours.has(src)) return Promise.resolve(colours.get(src));
  return new Promise((ok) => {
    const im = new Image();
    im.onload = () => {
      const c = document.createElement("canvas");
      c.width = c.height = 64;
      const x = c.getContext("2d", { willReadFrequently: true });
      x.drawImage(im, 0, 0, 64, 64);
      const d = x.getImageData(0, 0, 64, 64).data;
      const boxes = new Map(); // 8 levels a channel: [count, r, g, b]
      for (let i = 0; i < d.length; i += 4) {
        const k = (d[i] >> 5) * 64 + (d[i + 1] >> 5) * 8 + (d[i + 2] >> 5);
        const e = boxes.get(k) || [0, 0, 0, 0];
        e[0]++;
        e[1] += d[i];
        e[2] += d[i + 1];
        e[3] += d[i + 2];
        boxes.set(k, e);
      }
      let best = null,
        bestScore = -1,
        grey = null,
        greyCount = 0;
      for (const [n, r, g, b] of boxes.values()) {
        const rgb = [r / n, g / n, b / n],
          mx = Math.max(...rgb),
          mn = Math.min(...rgb);
        const sat = mx ? (mx - mn) / mx : 0;
        if (sat < 0.25 || mx < 60) {
          if (mx <= 150 && n > greyCount) {
            grey = rgb;
            greyCount = n;
          }
          continue;
        }
        const score = n * sat * sat * (mx / 255);
        if (score > bestScore) {
          bestScore = score;
          best = rgb;
        }
      }
      // a colourful box has to cover a little of the cover (0.5 %) to count; otherwise the cover is black and white
      const pick = best && bestScore >= 64 * 64 * 0.005 * 0.25 * 0.4 ? best : grey;
      const col = pick ? readable(pick) : "";
      colours.set(src, col);
      ok(col);
    };
    im.onerror = () => {
      colours.set(src, "");
      ok("");
    };
    im.src = src;
  });
}

function render() {
  if (!card) return;
  const t = track(),
    al = now.album,
    e = now.entry || {};
  // Up Next: an icon in the card's corner, and back again
  const upNextBtn =
    tab === "next"
      ? h(
          "button.btn.ghost.sm.icon-only",
          {
            type: "button",
            title: "Back to Now playing",
            "aria-label": "Back to Now playing",
            onclick: () => {
              tab = "art";
              render();
            },
          },
          icon("x"),
        )
      : h(
          "button.btn.ghost.sm.icon-only",
          {
            type: "button",
            title: "Queue",
            "aria-label": `Queue, ${upNext().length}`,
            onclick: () => {
              tab = "next";
              render();
            },
          },
          icon("upnext"),
        );
  // the song's heart beside the queue's icon × at the end: stop and empty Now playing; not on the Queue, whose × goes
  // back here
  const stopBtn =
    t && tab !== "next"
      ? h(
          "button.btn.ghost.sm.icon-only",
          {
            type: "button",
            title: "Stop and clear Now playing",
            "aria-label": "Stop",
            onclick: () => {
              // with Undo, as Clear and Remove in the Queue
              const was = stopNow();
              if (was) toast("Stopped", "", 6000, { label: "Undo", fn: () => restoreNow(was) });
            },
          },
          icon("x"),
        )
      : null;
  const head = h(
    "div.card-head",
    h("span.card-title.grow", tab === "next" ? "Queue" : "Now playing"),
    t && tab !== "next" ? heart(t.path) : null,
    upNextBtn,
    stopBtn,
  );
  if (!t) {
    clear(
      card,
      head,
      h(
        "div.empty",
        icon("playcircle"),
        h("b", "Nothing playing"),
        "Space play/pause · ←/→ seek · +/− volume · Shift+F10 a song's menu",
      ),
    );
    return;
  }
  if (tab === "next") {
    renderUpNext(head);
    return;
  }
  // the cover and the album's name open the album, the artist their page (owner, 2026-12-09: "clicking a now playing
  // card should go to that album as well as clicking the album under the title and clicking the artist should take
  // you to the artist page"); main.js finds them (flacmn:open-album, flacmn:open-artist)
  const folder = al.playlist ? "" : al.folder;
  const albumName = al.playlist ? t.album || "" : e.album || al.folder;
  const artistName = al.playlist ? t.artist || "" : e.artist || t.artist || "";
  const go = (kind) => () => {
    window.dispatchEvent(
      new CustomEvent(`flacmn:open-${kind}`, { detail: { folder, path: t.path, name: artistName } }),
    );
  };
  const cover = h(
    "button.np-cover-btn",
    { type: "button", "aria-label": `Open ${albumName || "the album"}`, onclick: go("album") },
    coverUrl() ? h("img.np-cover", { src: coverUrl(), alt: "" }) : h("div.np-cover.thumb", icon("image")),
  );
  els.info = h(
    "div.np-info",
    h("div.np-track", { "data-size": 26 }, t.title || t.path.split("/").pop()),
    h(
      "div.np-album",
      { "data-size": 16 },
      albumName ? h("button.np-link", { type: "button", onclick: go("album") }, albumName) : null,
    ),
    h(
      "div.np-artist",
      { "data-size": 16 },
      artistName ? h("button.np-link", { type: "button", onclick: go("artist") }, artistName) : null,
      e.year && !al.playlist ? `${artistName ? " · " : ""}${e.year}` : null,
    ),
    h("div.np-chips", albumQualityChip(e.quality, e.format_label, false, e.source)),
  );
  els.bar = h("div.np-bar-fill");
  els.el = h("span");
  els.dur = h("span");
  const bar = h(
    "div.np-bar",
    {
      "aria-hidden": "true",
      onclick: (ev) => {
        const r = bar.getBoundingClientRect();
        seekTo(Math.max(0, Math.min(1, (ev.clientX - r.left) / r.width)));
      },
    },
    els.bar,
  );
  const btn = (name, fn, title, off = false) =>
    h(
      "button.icon-btn",
      { type: "button", onclick: fn, title, "aria-label": title, disabled: off || null },
      icon(name),
    );
  clear(
    card,
    head,
    h("div.np-art", cover, els.info),
    h(
      "div.np-foot",
      bar,
      h(
        "div.np-times",
        els.el,
        h(
          "div.np-buttons",
          btn("prev", prev, "Previous"),
          btn(audio.paused ? "play" : "pause", toggle, audio.paused ? "Play" : "Pause"),
          btn("next", next, "Next", !hasNext()),
        ),
        els.dur,
      ),
    ),
  );
  progress();
  fitInfo(); // now (the card is in the page), and again once it's laid out
  requestAnimationFrame(fitInfo);
}

// Up Next: the songs after this one. Removing one, or Clear, can be undone for a few seconds.
function renderUpNext(head) {
  const songs = upNext();
  const clearBtn = h(
    "button.btn.ghost.sm",
    {
      type: "button",
      disabled: songs.length ? null : true,
      onclick: () => {
        const gone = clearUpNext();
        toast("Cleared the queue", "", 5000, { label: "Undo", fn: () => restoreUpNext(gone) });
      },
    },
    "Clear",
  );
  if (!songs.length) {
    clear(
      card,
      head,
      shuffle ? h("div.row.up-next-head", h("span.grow"), shuffleBtn()) : null,
      h("div.empty", icon("music"), h("b", "Nothing queued after this song"), "Use Play Next or Add to Queue."),
    );
    return;
  }
  let dragged = -1;
  const rows = songs.map((s, i) =>
    h(
      "li.up-next-row",
      {
        draggable: "true",
        ondragstart: (e) => {
          dragged = i;
          e.dataTransfer.effectAllowed = "move";
        },
        ondragover: (e) => e.preventDefault(),
        ondrop: (e) => {
          e.preventDefault();
          if (dragged >= 0 && dragged !== i) moveUpNext(dragged, i);
          dragged = -1;
        },
      },
      h(
        "button.up-next-play",
        { type: "button", title: "Play this now", onclick: () => skipTo(i) },
        h("span.ellipsis", h("b", s.track.title || s.track.path.split("/").pop())),
        h(
          "span.ellipsis.muted",
          [s.track.artist || s.entry?.artist, s.album.playlist ? s.track.album : s.entry?.album]
            .filter(Boolean)
            .join(" · "),
        ),
      ),
      // reordered from the keyboard too: Move up / Move down, shown on hover and focus, and Alt+↑ / Alt+↓ on the row
      h(
        "button.btn.ghost.sm.icon-only.up-next-move",
        {
          type: "button",
          "aria-label": "Move up",
          title: "Move up",
          disabled: i === 0 || null,
          onclick: () => move(i, i - 1, "up"),
        },
        icon("up"),
      ),
      h(
        "button.btn.ghost.sm.icon-only.up-next-move",
        {
          type: "button",
          "aria-label": "Move down",
          title: "Move down",
          disabled: i === songs.length - 1 || null,
          onclick: () => move(i, i + 1, "down"),
        },
        icon("chevron"),
      ),
      h(
        "button.btn.ghost.sm.icon-only",
        {
          type: "button",
          title: "Remove",
          "aria-label": "Remove from the queue",
          onclick: () => {
            const gone = removeUpNext(i);
            toast("Removed from the queue", "", 5000, { label: "Undo", fn: () => insertUpNext(i, gone) });
          },
        },
        icon("x"),
      ),
    ),
  );
  rows.forEach((row, i) =>
    row.addEventListener("keydown", (e) => {
      if (!e.altKey || (e.key !== "ArrowUp" && e.key !== "ArrowDown")) return;
      const to = i + (e.key === "ArrowUp" ? -1 : 1);
      if (to < 0 || to >= songs.length) return;
      e.preventDefault();
      move(i, to, "play");
    }),
  );
  clear(
    card,
    head,
    h(
      "div.row.up-next-head",
      h("span.muted.grow", songs.length === 1 ? "1 song" : `${songs.length} songs`),
      shuffleBtn(),
      clearBtn,
    ),
    h("ol.up-next.scroll", ...rows),
  );
  if (refocus) {
    // the moved song keeps the focus where it went
    const row = card.querySelectorAll(".up-next-row")[refocus.i];
    const at =
      refocus.k === "play"
        ? row?.querySelector(".up-next-play")
        : row?.querySelector(`.up-next-move[aria-label="Move ${refocus.k}"]:not(:disabled)`) ||
          row?.querySelector(".up-next-play");
    refocus = null;
    at?.focus();
  }
}
// Shuffle in the Queue: the songs after this one in a random order, or back in theirs
const shuffleBtn = () =>
  h(
    "button.btn.ghost.sm.up-next-shuffle" + (shuffle ? ".on" : ""),
    { type: "button", role: "switch", "aria-checked": String(shuffle), onclick: () => setShuffle(!shuffle) },
    icon("shuffle"),
    "Shuffle",
  );

let refocus = null;
function move(from, to, k) {
  refocus = { i: to, k };
  moveUpNext(from, to);
}

function progress() {
  if (!els.bar || !els.bar.isConnected) return;
  const d = isFinite(audio.duration) ? audio.duration : track()?.length || 0;
  els.bar.style.width = (d ? (audio.currentTime / d) * 100 : 0) + "%";
  els.el.textContent = fmtTime(audio.currentTime);
  els.dur.textContent = fmtTime(d);
}

// no clipped titles: the track, album and artist wrap, and shrink together until they fit beside the cover
function fitInfo() {
  const box = els.info;
  if (!box || !box.isConnected) return;
  const parts = [...box.querySelectorAll("[data-size]")];
  for (let s = 1; s >= 0.45; s -= 0.04) {
    parts.forEach((el) => (el.style.fontSize = (+el.dataset.size * s).toFixed(1) + "px"));
    if (box.scrollHeight <= box.clientHeight + 1) return;
  }
}
