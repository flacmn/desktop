// Small DOM helpers, icons, formatting and the chips used on every screen.

import { NOT_ANSWERING, notAnswering, isStopping, stopJob } from "./api.js";

export function h(tag, attrs, ...children) {
  const [name, ...classes] = tag.split(".");
  const el = document.createElement(name || "div");
  if (classes.length) el.className = classes.join(" ");
  if (attrs && (typeof attrs !== "object" || attrs instanceof Node || Array.isArray(attrs))) {
    children.unshift(attrs);
    attrs = null;
  }
  let hint = null;
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v === undefined || v === null || v === false) continue;
    if (k === "class") el.className += (el.className ? " " : "") + v;
    else if (k === "style" && typeof v === "object") Object.assign(el.style, v);
    else if (k.startsWith("on") && typeof v === "function") el.addEventListener(k.slice(2), v);
    else if (k === "html") el.innerHTML = v;
    // no hover hints anywhere: a title is kept for screen readers only, decided once the children are in (below)
    else if (k === "title") hint = v;
    else if (k in el && typeof v !== "string") el[k] = v;
    else el.setAttribute(k, v === true ? "" : v);
  }
  append(el, children);
  // an element with words of its own is named by them (WCAG 2.5.3: voice control says what it sees), the hint only
  // describing it; an icon with none is named by the hint
  if (hint != null && !el.hasAttribute("aria-label"))
    el.setAttribute(
      el.textContent.trim() || el.hasAttribute("aria-labelledby") ? "aria-description" : "aria-label",
      hint,
    );
  return el;
}

function append(el, children) {
  for (const c of children) {
    if (c === null || c === undefined || c === false) continue;
    if (Array.isArray(c)) append(el, c);
    else el.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
}

export function clear(el, ...children) {
  el.replaceChildren();
  append(el, children);
  return el;
}

// ---- icons (24x24 stroke paths) ------------------------------------------------------------------------------------
const PATHS = {
  search: '<circle cx="11" cy="11" r="7"/><path d="m20 20-4-4"/>',
  disc: '<circle cx="12" cy="12" r="9"/><circle cx="12" cy="12" r="2.5"/>',
  library: '<path d="M5 4v16M10 4v16M15 5l4 15"/>',
  sliders: '<path d="M4 7h10M18 7h2M4 17h4M12 17h8"/><circle cx="16" cy="7" r="2"/><circle cx="10" cy="17" r="2"/>',
  check: '<path d="m5 12.5 4.5 4.5L19 7.5"/>',
  x: '<path d="M6 6l12 12M18 6 6 18"/>',
  clock: '<circle cx="12" cy="12" r="8.5"/><path d="M12 7.5V12l3 2"/>',
  alert: '<path d="M12 4 2.8 20h18.4z"/><path d="M12 10v4.5M12 17.6v.1"/>',
  info: '<circle cx="12" cy="12" r="9"/><path d="M12 11v5.5M12 7.6v.1"/>',
  download: '<path d="M12 4v11M7 10.5l5 5 5-5M5 20h14"/>',
  upload: '<path d="M12 15.5V4.5M7 9l5-5 5 5M5 20h14"/>',
  refresh: '<path d="M19.5 12a7.5 7.5 0 1 1-2.2-5.3M19.5 4.5v4h-4"/>',
  play: '<path d="M7 4.5v15l12.5-7.5z"/>',
  pause: '<rect x="6" y="4.5" width="4" height="15" rx="1"/><rect x="14" y="4.5" width="4" height="15" rx="1"/>',
  music: '<path d="M9 18V6l11-2v12"/><circle cx="6.5" cy="18" r="2.5"/><circle cx="17.5" cy="16" r="2.5"/>',
  chevron: '<path d="m7 10 5 5 5-5"/>',
  up: '<path d="m7 14 5-5 5 5"/>',
  tag: '<path d="M3.5 12.5V4.5a1 1 0 0 1 1-1h8l8 8-9 9z"/><circle cx="8.5" cy="8.5" r="1.5"/>',
  folder: '<path d="M3.5 6.5a1 1 0 0 1 1-1h5l2 2.5h8a1 1 0 0 1 1 1v9.5a1 1 0 0 1-1 1h-15a1 1 0 0 1-1-1z"/>',
  printer:
    '<path d="M7 9V3.5h10V9M7 17H4.5V10a1 1 0 0 1 1-1h13a1 1 0 0 1 1 1v7H17"/><rect x="7" y="14" width="10" height="6.5"/>',
  external: '<path d="M14 4h6v6M20 4l-9 9M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/>',
  image:
    '<rect x="3.5" y="4.5" width="17" height="15" rx="1.5"/><circle cx="9" cy="10" r="1.6"/><path d="m4 18 5-5 4 4 3-3 4.5 4.5"/>',
  trash: '<path d="M4.5 7h15M9.5 7V4.5h5V7M6.5 7l1 13h9l1-13"/>',
  minus: '<path d="M6 12h12"/>',
  plus: '<path d="M12 6v12M6 12h12"/>',
  heart:
    '<path d="M12 20 4.3 12.6C2.2 10.5 2.3 7.2 4.6 5.5 6.8 3.9 9.9 4.4 12 7c2.1-2.6 5.2-3.1 7.4-1.5 2.3 1.7 2.4 5 .3 7.1z"/>',
  pausecircle: '<circle cx="12" cy="12" r="9"/><path d="M10 9v6M14 9v6"/>',
  playcircle: '<circle cx="12" cy="12" r="9"/><path d="m10 8.5 5.5 3.5-5.5 3.5z"/>',
  edit: '<path d="M4 20h4L19 9l-4-4L4 16z"/>',
  prev: '<path d="M19 5v14L9 12z"/><path d="M6 5v14"/>',
  next: '<path d="M5 5v14l10-7z"/><path d="M18 5v14"/>',
  more: '<circle cx="5" cy="12" r="1"/><circle cx="12" cy="12" r="1"/><circle cx="19" cy="12" r="1"/>',
  bars: '<path d="M6 19v-6M12 19V6M18 19v-9"/>',
  upnext: '<path d="M4 6.5h12M4 11.5h12M4 16.5h7"/><path d="m15 14 5 3-5 3z"/>',
  pulse: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>',
  sparkle: '<path d="M12 4v4M12 16v4M4 12h4M16 12h4M6.5 6.5l2 2M15.5 15.5l2 2M6.5 17.5l2-2M15.5 8.5l2-2"/>',
  back: '<path d="m14.5 6-6 6 6 6"/>',
  forward: '<path d="m9.5 6 6 6-6 6"/>',
  copy: '<rect x="8.5" y="8.5" width="11" height="11" rx="1"/><path d="M15.5 8.5V5.5a1 1 0 0 0-1-1h-9a1 1 0 0 0-1 1v9a1 1 0 0 0 1 1h3"/>',
  deck: '<rect x="3.5" y="6.5" width="17" height="11" rx="1"/><circle cx="16" cy="12" r="2.5"/><path d="M7 10h4M7 13h4"/>',
  shuffle: '<path d="M3.5 7h3.5l9 10h4.5M3.5 17h3.5l9-10h4.5"/><path d="m18 4.5 2.5 2.5-2.5 2.5M18 14.5l2.5 2.5-2.5 2.5"/>',
  phone: '<rect x="7" y="3.5" width="10" height="17" rx="1.5"/><path d="M11 17.5h2"/>',
};

export function icon(name, cls = "") {
  const span = document.createElement("span");
  span.innerHTML = `<svg class="icon ${cls}" viewBox="0 0 24 24" aria-hidden="true">${PATHS[name] || ""}</svg>`;
  return span.firstChild;
}

export function hydrateIcons(root = document) {
  for (const el of root.querySelectorAll("[data-icon]")) el.replaceWith(icon(el.dataset.icon));
}

// ---- formatting ----------------------------------------------------------------------------------------------------
export function fmtTime(s) {
  if (s === null || s === undefined || !isFinite(s)) return "—";
  s = Math.round(s);
  const hh = Math.floor(s / 3600),
    mm = Math.floor((s % 3600) / 60),
    ss = s % 60;
  return (hh ? `${hh}:${String(mm).padStart(2, "0")}` : `${mm}`) + ":" + String(ss).padStart(2, "0");
}

export function fmtBytes(b) {
  if (!b) return "—";
  const units = ["B", "KB", "MB", "GB", "TB"];
  let i = 0;
  while (b >= 1000 && i < units.length - 1) {
    b /= 1000;
    i++;
  }
  return `${b >= 100 || i === 0 ? Math.round(b) : b.toFixed(1)} ${units[i]}`;
}

export const kHz = (hz) => (hz / 1000).toFixed(1);
export const kHzText = (hz) => `${kHz(hz)} kHz`;

/** "1 album", "2 albums"; `many` for an irregular plural. */
export const plural = (n, one, many = `${one}s`) => `${Number(n).toLocaleString()} ${n === 1 ? one : many}`;

// ---- chips -----------------------------------------------------------------------------------------------------------
export function chip(text, kind = "", opts = {}) {
  const c = h("span.chip" + (kind ? "." + kind.split(" ").join(".") : ""), { title: opts.title });
  if (opts.icon) c.append(icon(opts.icon));
  if (opts.dot) c.append(h("span.dot"));
  c.append(text);
  return c;
}

/** A format with its units, as spcmn's design language has every number: "FLAC 16/44.1" → "FLAC 16 bit 44.1 kHz",
 * "24/96" → "24 bit 96 kHz", "AAC 256" → "AAC 256 kbps". */
export function withUnits(format) {
  return String(format || "")
    .replace(/\b(\d{1,2})\/(\d{2,3}(?:\.\d)?)\b/g, "$1 bit $2 kHz")
    .replace(/\b(AAC|MP3|OGG|OPUS|Vorbis|Opus) (\d{2,3})\b/g, "$1 $2 kbps");
}

/** An album's quality, from its format, as a dot and a word (and the format when given): green for lossless and
 * hi-res, grey for compressed. Quiet on purpose: a compressed album isn't a fault. An album whose source is known (a
 * CD rip, a record or tape recorded here: libmn/provenance.py) shows that in place of Lossless or Hi-res, with how
 * it's known in the tooltip; compressed files stay Compressed whatever their source. */
export function albumQualityChip(q, format = "", short = false, source = null) {
  format = withUnits(format);
  if (q === "unreadable") return h("span.qual.bad", h("span.dot"), "Can't be read"); // nothing to send or burn
  const word = q === "lossy" ? "Compressed" : source?.label || { hires: "Hi-res", lossless: "Lossless" }[q];
  if (!word) return format ? h("span.qual", format) : null;
  const how = q !== "lossy" && source?.label ? [source.how, source.date].filter(Boolean).join(", ") : "";
  // each part whole on its line: a narrow card breaks after "·", never inside "16 bit 44.1 kHz"
  const parts = short && format ? (how ? [word, format] : [format]) : [word, format].filter(Boolean);
  return h(
    "span.qual." + (q === "lossy" ? "lossy" : "good"),
    { title: how || (short ? word : null) },
    h("span.dot"),
    parts.flatMap((p, i) => [i ? " · " : null, h("span.qual-part", p)]),
  );
}

/** The calls of the quality check the server gives an album (`verdict` in /api/library): only the two it is sure of. */
export const KEPT_VERDICTS = new Set(["lossy_source", "padded"]);

/* * An album's quality in one word, with its dot, from its format and the quality check's call when that is on. Hi-res
 * found padded is Lossless; a lossless file made from an MP3 is Compressed; lossless and compressed songs in
 * one album are Mixed. A source (CD, Vinyl) never stands in for the word. The album's cards and its page's Quality
 * say it; codec and bit depth are only on the page. {word: "", dot: ""} when the format isn't known. */
export function qualityOf(a) {
  if (a.quality === "unreadable") return { word: "Can't be read", dot: "bad" };
  if (a.mixed) return { word: "Mixed", dot: "grey" };
  if (a.quality === "lossy" || a.verdict === "lossy_source") return { word: "Compressed", dot: "grey" };
  if (a.quality === "hires") {
    return { word: a.verdict === "padded" ? "Lossless" : "Hi-res", dot: "good" };
  }
  if (a.quality === "lossless") return { word: "Lossless", dot: "good" };
  return { word: "", dot: "" };
}

const CODEC_WORDS = {
  aac: "Made from an AAC file",
  vorbis: "Made from an Ogg Vorbis file",
  mp3: "Made from an MP3 file",
}; // decide.CODEC_WORDS

/* * What the quality check found, in the words every screen uses: the album page's Quality and Health check. `q`:
 * {verdict, cutoff_hz, codec, compressed, lossless (songs, for a mixed album)}. "" when there's nothing to say. */
export function qualityNote(q) {
  const { verdict, cutoff_hz: fc, compressed = 0, lossless = 0, codec } = q || {};
  if (compressed && lossless)
    return `Mixed: ${compressed} compressed and ${lossless} lossless song${lossless === 1 ? "" : "s"}`;
  const stops = fc ? `: sound stops at ${kHzText(fc)}` : "";
  switch (verdict) {
    case "lossy":
      return "Compressed";
    case "lossy_source":
      return (CODEC_WORDS[codec] || "Made from a compressed file") + stops;
    case "padded":
      return "Upscaled from 16-bit";
    default:
      return "";
  }
}

/** The album page's Quality: what the quality check found (qualityNote), else the word (qualityOf). */
export function qualityWord(a) {
  const { word } = qualityOf(a);
  if (!word) return "";
  const fmts = Object.entries(a.formats || {});
  const lossy = (f) => !/^(FLAC|ALAC|WAV|AIFF|AIF|APE|WV)\b/i.test(f);
  if (a.mixed) {
    const n = (keep) => fmts.filter(([f]) => keep(f)).reduce((t, [, c]) => t + c, 0);
    return qualityNote({ compressed: n(lossy), lossless: n((f) => !lossy(f)) }) || word;
  }
  if (a.quality === "lossy") return word;
  return (
    qualityNote({
      verdict: a.verdict,
      cutoff_hz: a.verdict_cutoff_hz,
      codec: a.verdict_codec,
      hires: a.quality === "hires",
    }) || word
  );
}

// ---- toasts --------------------------------------------------------------------------------------------------------
export function toast(text, kind = "", ms = 4500, action = null) {
  const t = h(
    "div.toast" + (kind ? "." + kind : ""),
    text,
    action
      ? h(
          "button.toast-act",
          {
            type: "button",
            onclick: () => {
              t.remove();
              action.fn();
            },
          },
          action.label,
        )
      : null,
  );
  document.getElementById("toasts").append(t);
  setTimeout(() => t.remove(), ms);
  return t; // to take it away sooner
}

/* * While files are being changed (Rename, Move, Undo): a clear banner in the list's place, so it's plain that it's
 *  working and must be left to finish. */
export function working(text, note = "Keep the drive plugged in and flacmn open.") {
  return h(
    "div.working-box",
    { role: "status", "aria-live": "polite" },
    h("span.spinner.spinner-lg"),
    h("div", h("b", text), note ? h("p.small", note) : null),
  );
}

export function errorText(e) {
  if (notAnswering(e)) return NOT_ANSWERING;
  return e && e.message ? e.message : String(e);
}

/** Close a popup when clicking anywhere outside `el` (and outside `anchor`). Returns a function that unhooks it. */
export function dismissOnOutside(el, anchor, close) {
  const fn = (ev) => {
    if (!el.contains(ev.target) && !(anchor && anchor.contains(ev.target))) {
      close();
      off();
    }
  };
  const off = () => document.removeEventListener("mousedown", fn, true);
  setTimeout(() => document.addEventListener("mousedown", fn, true), 0);
  return off;
}

// ---- drop-down menus ----------------------------------------------------------------------------------------------
// Every <select> opens the app's own menu (charcoal, off-white lettering, like the album picker) instead of the
// system's: the select stays in the page and keeps its value, keyboard and change events; only the pop-up is ours.
let openMenu = null;

function closeMenu() {
  if (!openMenu) return;
  openMenu.menu.remove();
  openMenu.select.closest(".field")?.classList.remove("open");
  openMenu = null;
}

function showMenu(select) {
  closeMenu();
  const anchor = select.closest(".field") || select;
  const r = anchor.getBoundingClientRect();
  const pick = (opt) => {
    closeMenu();
    if (select.value !== opt.value) {
      select.value = opt.value;
      select.dispatchEvent(new Event("change", { bubbles: true }));
    }
    select.focus({ preventScroll: true });
  };
  const items = [...select.options].map((opt) =>
    h(
      "button.dd-item" + (opt.selected ? ".on" : ""),
      {
        type: "button",
        role: "option",
        "aria-selected": String(opt.selected),
        disabled: opt.disabled,
        onclick: () => pick(opt),
      },
      h("span.ellipsis", opt.textContent),
      opt.selected ? icon("check") : null,
    ),
  );
  const menu = h("div.dd-menu", { role: "listbox", "aria-label": select.getAttribute("aria-label") || null }, ...items);
  document.body.append(menu);
  const below = window.innerHeight - r.bottom - 12,
    above = r.top - 12;
  const up = below < Math.min(menu.scrollHeight, 320) && above > below;
  Object.assign(menu.style, {
    left: `${Math.max(8, Math.min(r.left, window.innerWidth - Math.max(r.width, 180) - 8))}px`,
    minWidth: `${r.width}px`,
    maxHeight: `${Math.max(120, Math.min(360, up ? above : below))}px`,
    ...(up ? { bottom: `${window.innerHeight - r.top + 4}px` } : { top: `${r.bottom + 4}px` }),
  });
  anchor.classList.add("open");
  openMenu = { select, menu, items };
  const on = items[select.selectedIndex];
  if (on) {
    on.scrollIntoView({ block: "nearest" });
    on.focus({ preventScroll: true });
  }
}

document.addEventListener(
  "mousedown",
  (e) => {
    const select = e.target.closest?.("select");
    if (select && !select.disabled && !select.multiple) {
      e.preventDefault(); // no system pop-up
      if (openMenu && openMenu.select === select) closeMenu();
      else showMenu(select);
      return;
    }
    if (openMenu && !openMenu.menu.contains(e.target)) closeMenu();
  },
  true,
);
document.addEventListener(
  "keydown",
  (e) => {
    if (!openMenu) {
      const select = e.target.closest?.("select");
      if (select && (e.key === " " || e.key === "Enter" || (e.altKey && e.key === "ArrowDown"))) {
        e.preventDefault();
        showMenu(select);
      }
      return;
    }
    const { items } = openMenu,
      i = items.indexOf(document.activeElement);
    if (e.key === "Escape") {
      e.preventDefault();
      const s = openMenu.select;
      closeMenu();
      s.focus();
    } else if (e.key === "ArrowDown" || e.key === "ArrowUp") {
      e.preventDefault();
      const n =
        items[
          Math.max(
            0,
            Math.min(items.length - 1, (i < 0 ? openMenu.select.selectedIndex : i) + (e.key === "ArrowDown" ? 1 : -1)),
          )
        ];
      n?.focus();
    } else if (e.key === "Tab") closeMenu();
  },
  true,
);
window.addEventListener("resize", closeMenu);
document.addEventListener(
  "scroll",
  (e) => {
    if (openMenu && !openMenu.menu.contains(e.target)) closeMenu();
  },
  true,
);

// ---- pop-up menus from the keyboard ----------------------------------------------------------------------------------
// A menu (role="menu": a track's, More, Add to playlist) opened from the keyboard takes the focus, the arrow keys move
// through it, and the focus goes back to what opened it when it closes. Opened with the mouse, nothing changes.
let lastKey = 0,
  opener = null;
document.addEventListener(
  "keydown",
  () => {
    lastKey = Date.now();
  },
  true,
);
document.addEventListener(
  "pointerdown",
  () => {
    lastKey = 0;
  },
  true,
);
const isMenu = (n) => n.nodeType === 1 && n.getAttribute("role") === "menu";
new MutationObserver((records) => {
  for (const r of records) {
    for (const n of r.removedNodes) {
      if (isMenu(n) && opener?.isConnected && (!document.activeElement || document.activeElement === document.body))
        opener.focus();
    }
    for (const n of r.addedNodes) {
      if (isMenu(n) && Date.now() - lastKey < 1500) {
        if (document.activeElement && document.activeElement !== document.body) opener = document.activeElement;
        n.querySelector("button:not([disabled]), input")?.focus();
      }
    }
  }
}).observe(document.body, { childList: true });
document.addEventListener("keydown", (e) => {
  const menu = e.target.closest?.('[role="menu"]');
  if (!menu || (e.key !== "ArrowDown" && e.key !== "ArrowUp")) return;
  e.preventDefault();
  const items = [...menu.querySelectorAll("button:not([disabled])")],
    i = items.indexOf(e.target);
  items[(i + (e.key === "ArrowDown" ? 1 : -1) + items.length) % items.length]?.focus();
});

/* * No music folder yet: the same words and button wherever there's nothing to show without one. main.js answers the
 *  button with the window's folder picker. */
export function noFolder(tag = "div.empty") {
  return h(
    tag,
    icon("folder"),
    h("b", "Where's your music?"),
    h("span", "A folder, a USB drive or a network share."),
    h(
      "button.btn.primary.sm",
      { type: "button", onclick: () => document.dispatchEvent(new CustomEvent("flacmn:choose-folder")) },
      "Choose music folder",
    ),
  );
}

/* * Type-to-jump on a grid of cards: letters typed while a card has the focus move it to the first
 *  card whose name starts with them ("t", "ti", "tim m"…; a leading "The " is skipped as well), as a list in Finder.
 *  Space only counts once something has been typed. Returns true when it took the key. */
let jumpText = "",
  jumpAt = 0;
export function typeJump(e, cards, nameOf) {
  if (e.metaKey || e.ctrlKey || e.altKey || e.key.length !== 1) return false;
  const now = Date.now();
  if (now - jumpAt > 900) jumpText = "";
  if (e.key === " " && !jumpText) return false;
  if (!/[\p{L}\p{N} '&.-]/u.test(e.key)) return false;
  jumpAt = now;
  jumpText += e.key;
  const fold = (t) =>
    (t || "")
      .normalize("NFD")
      .replace(/[\u0300-\u036f]/g, "")
      .toLowerCase();
  const want = fold(jumpText);
  const hit = cards.find((c) => {
    const n = fold(nameOf(c));
    return n.startsWith(want) || n.replace(/^the /, "").startsWith(want);
  });
  if (hit) {
    hit.focus();
    hit.scrollIntoView({ block: "nearest" });
  }
  e.preventDefault();
  e.stopPropagation();
  return true;
}

/* * Text tabs across the top of a tab's pane for its parts, as Tools': the one shown bold with a 2 px ink underline, and
 *  under the row what it does. Add Music and Send Music use it too. items: [key, name, what]. */
export function partTabs(label, items, current, pick) {
  const what = h("span.part-what-text", items.find(([k]) => k === current)?.[2] || "");
  const root = h(
    "div.part-head",
    h(
      "nav.part-tabs",
      { "aria-label": label },
      items.map(([key, name]) =>
        h(
          "button.part-tab" + (key === current ? ".on" : ""),
          {
            type: "button",
            "data-part": key,
            "aria-current": key === current ? "page" : null,
            onclick: () => pick(key),
          },
          name,
        ),
      ),
    ),
    h("p.part-what", what),
  );
  root._what = Object.fromEntries(items.map(([k, , w]) => [k, w]));
  return root;
}

/* * The part chosen changed elsewhere (the hash): mark its tab and say what it does. */
export function markPart(root, key) {
  for (const b of root.querySelectorAll(".part-tab")) {
    const on = b.dataset.part === String(key);
    b.classList.toggle("on", on);
    if (on) b.setAttribute("aria-current", "page");
    else b.removeAttribute("aria-current");
  }
  const w = root.querySelector(".part-what-text");
  if (w) w.textContent = root._what[key] ?? root._what[String(key)] ?? "";
}

/* * Stop for a job that keeps what it has done: "Stop", then a spinner and "Stopping…" until the job ends. `stopping` is the server's word (a job's `stopping`), for a screen that didn't press it; `onStop` stands
 * in for stopJob(jobId) where a screen keeps its own state. */
export function stopButton(jobId, { cls = "secondary.sm", stopping = false, onStop = null } = {}) {
  const busy = () => [h("span.spinner"), "Stopping…"];
  const now = stopping || isStopping(jobId);
  const b = h(
    `button.btn.${cls}.stop-btn`,
    { type: "button", title: "Stops it and keeps what's done", disabled: now },
    ...(now ? busy() : ["Stop"]),
  );
  b.addEventListener("click", () => {
    if (!jobId || b.disabled) return;
    b.disabled = true;
    b.replaceChildren(...busy());
    (onStop ? onStop() : stopJob(jobId)).catch((e) => {
      toast(errorText(e), "bad");
      b.disabled = false;
      b.replaceChildren("Stop");
    });
  });
  return b;
}
