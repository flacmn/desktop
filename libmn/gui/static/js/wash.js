// The watercolour washes, as on the phone (flacmn-mobile, lib/app/watercolor.dart): an album's band and its page are
// washed in the album's colour, taken from its cover on the computer (library_index.cover_colour); everything that
// isn't an album (the top bar, list heads, Health check) stays paper and charcoal. The wash itself is CSS (.wash in
// app.css): the colour, two faint blooms and the paper's grain.

// an album without a cover: off-white in light mode, charcoal in dark mode (was indigo); the system's setting, followed
// as it changes Settings › Appearance picks light, dark or the system's; in dark mode a screen with no album's colour
// is charcoal with off-white words (the same wash as an album's page), in light mode off-white paper
const darkQuery = typeof matchMedia === "function" ? matchMedia("(prefers-color-scheme: dark)") : null;
let appearance = "system";
export const isDark = () => (appearance === "system" ? !!darkQuery?.matches : appearance === "dark");
const plain = () => (isDark() ? "#2E2E33" : "#F6F4EE");
export let NO_COVER = plain();
/** Light, dark or "system": the album without a cover and every screen without a colour follow it. */
export function setAppearance(mode) {
  appearance = ["light", "dark"].includes(mode) ? mode : "system";
  NO_COVER = plain();
  document.documentElement.dataset.theme = isDark() ? "dark" : "light";
  repaint();
}
darkQuery?.addEventListener?.("change", () => setAppearance(appearance));

// The wash's two blooms (a 6 % white, a 5 % black) were CSS radial gradients: the window's web view drew them coarsely
// and in about a dozen shades, so they showed as pixelated rings. Each is drawn here instead, once, as an image of just
// the bloom (a round with a soft edge) whose every pixel's opacity is dithered, at about one image pixel to a screen
// pixel. Every album places them its own way: where each bloom sits and how big it is come from the album's colour
// (bloomStyle), the same album always the same, as background-size and -position (app.css). Softer, smaller and more of
// them: six rounds to an album, three light and three dark, each a few % strong. Then: light rounds only, fainter,
// fading away with no edge to see. Then back to the first blooms' size, about half the window across: three large light
// rounds, faint. Words on a wash pass 4.5:1 where all three light blooms overlap, too. For about one colour in
// twenty-five (a mid tone, luminance about 0.15 to 0.2) no ink reaches 4.5:1 over the full blooms, so that album's
// blooms are the faint ones: a pixel at most 1/255 white, still dithered, still there.
const BLOOMS = { light: { rgb: 255, alpha: 0.025 }, faint: { rgb: 255, alpha: 0.0039 } };
// the lightest a wash gets under its blooms: three overlapping, each at its densest dithered pixel (ceil(alpha * 255))
const stacked = ({ alpha }) => 1 - (1 - Math.ceil(alpha * 255) / 255) ** 3;
function bloom({ rgb, alpha }, prop) {
  const N = 2048; // a round, as large as a bloom gets on a Retina screen
  const c = document.createElement("canvas");
  c.width = c.height = N;
  const x = c.getContext("2d"),
    im = x.createImageData(N, N),
    d = im.data;
  for (let j = 0, i = 0; j < N; j++) {
    const dy = ((j + 0.5) / N - 0.5) * 2;
    for (let k = 0; k < N; k++, i += 4) {
      const dx = ((k + 0.5) / N - 0.5) * 2,
        r = Math.sqrt(dx * dx + dy * dy);
      if (r >= 1) continue;
      const t = Math.exp(-4.5 * r * r) * (1 - r * r); // gaussian, nothing at its edge
      d[i] = rgb;
      d[i + 1] = rgb;
      d[i + 2] = rgb;
      d[i + 3] = Math.floor(alpha * 255 * t + Math.random()); // dithered: no rings
    }
  }
  x.putImageData(im, 0, 0);
  // no bloom until the image is ready (a few milliseconds)
  c.toBlob((b) => {
    if (b) document.documentElement.style.setProperty(prop, `url(${URL.createObjectURL(b)})`);
  }, "image/png");
}
function makeBlooms() {
  if (typeof document === "undefined") return;
  bloom(BLOOMS.light, "--bloom-light");
  bloom(BLOOMS.faint, "--bloom-faint");
}
makeBlooms();

// a small seeded random (mulberry32) from a string, so an album's blooms stay where they are
function seeded(key) {
  let h = 2166136261;
  for (const ch of String(key)) {
    h ^= ch.charCodeAt(0);
    h = Math.imul(h, 16777619);
  }
  return () => {
    h = (h + 0x6d2b79f5) | 0;
    let t = Math.imul(h ^ (h >>> 15), 1 | h);
    t = (t + Math.imul(t ^ (t >>> 7), 61 | t)) ^ t;
    return ((t ^ (t >>> 14)) >>> 0) / 4294967296;
  };
}
// one round's size and position in its box: centre (cx, cy) and width, height as fractions of the box
function place(cx, cy, w, hgt) {
  const px = ((cx - w / 2) / (1 - w)) * 100,
    py = ((cy - hgt / 2) / (1 - hgt)) * 100;
  return [`${(w * 100).toFixed(2)}% ${(hgt * 100).toFixed(2)}%`, `${px.toFixed(2)}% ${py.toFixed(2)}%`];
}
/** An album's blooms (by its colour, or any key): three large soft light rounds, each somewhere of its own
 * and of its own size (about half the box across, as the first blooms). CSS custom properties. */
export function bloomVars(key, colour = key) {
  const r = seeded(key || "paper"),
    images = [],
    sizes = [],
    places = [];
  const image =
    /^#[0-9a-f]{6}$/i.test(colour || "") && bloomsOf(colour) === BLOOMS.faint
      ? "var(--bloom-faint)"
      : "var(--bloom-light)";
  for (let n = 0; n < 3; n++) {
    const w = 0.42 + r() * 0.16,
      hgt = Math.min(0.96, w * (1.5 + r() * 0.4)); // boxes are wider than tall: rounder
    const [sz, pos] = place(0.05 + r() * 0.9, 0.05 + r() * 0.9, w, hgt);
    images.push(image);
    sizes.push(sz);
    places.push(pos);
  }
  return { "--blooms": images.join(", "), "--bloom-size": sizes.join(", "), "--bloom-pos": places.join(", ") };
}
const bloomStyle = (key, colour) =>
  Object.entries(bloomVars(key, colour))
    .map(([k, v]) => `${k}: ${v}`)
    .join("; ");

/** WCAG 2's relative luminance of "#rrggbb". */
export function luminance(hex) {
  const n = parseInt((hex || NO_COVER).slice(1), 16);
  const lin = (v) => {
    v /= 255;
    return v <= 0.04045 ? v / 12.92 : ((v + 0.055) / 1.055) ** 2.4;
  };
  return 0.2126 * lin(n >> 16) + 0.7152 * lin((n >> 8) & 255) + 0.0722 * lin(n & 255);
}
/** WCAG 2's contrast ratio between two "#rrggbb" colours, 1 to 21. */
export const contrast = (a, b) => {
  const x = luminance(a),
    y = luminance(b);
  return (Math.max(x, y) + 0.05) / (Math.min(x, y) + 0.05);
};

/* * Words on a wash: near-black or paper, whichever stands out more by WCAG's contrast ratio; where neither reaches
 *  AA's 4.5:1 (luminance about 0.16 to 0.20), pure black or white, whichever reads better (4.58:1 or more on every
 *  colour). The phone's `inkOn` (watercolor.dart), the same rule. A fixed luminance cut-off
 *  would put paper words on mid-tone washes at as little as 2.5:1. */
export function inkOn(hex) {
  const c = hex || NO_COVER,
    under = [c, bloomed(c)];
  // the worst an ink does anywhere on the wash: on its flat colour or where its blooms overlap
  const worst = (ink) => Math.min(...under.map((bg) => contrast(ink, bg)));
  const dark = worst("#0F0D1A"),
    light = worst("#F6F4EE");
  if (Math.max(dark, light) >= 4.5) return dark >= light ? "#0F0D1A" : "#F6F4EE";
  return worst("#000000") >= worst("#FFFFFF") ? "#000000" : "#FFFFFF";
}

// `top` at alpha a over `under`, as "#rrggbb"
function mix(top, under, a) {
  const x = parseInt(top.slice(1), 16),
    y = parseInt(under.slice(1), 16);
  const ch = (s) => Math.round(((x >> s) & 255) * a + ((y >> s) & 255) * (1 - a));
  return "#" + [16, 8, 0].map((s) => ch(s).toString(16).padStart(2, "0")).join("");
}
const pure = (c, bg) =>
  Math.max(...["#000000", "#FFFFFF", "#0F0D1A", "#F6F4EE"].map((i) => Math.min(contrast(i, c), contrast(i, bg))));
/** Which blooms a colour's wash gets: the full ones where an ink reaches 4.5:1 over them, else the faint ones. */
function bloomsOf(c) {
  return pure(c, mix("#ffffff", c, stacked(BLOOMS.light))) >= 4.5 ? BLOOMS.light : BLOOMS.faint;
}
/** The lightest a colour's wash gets, where its blooms overlap. */
const bloomed = (c) => mix("#ffffff", c, stacked(bloomsOf(c)));

/** Details on a wash (--on-2): the ink at 82 %, or stronger where 82 % would fall under AA's 4.5:1 for small text
 *  (the ink itself at most). The phone's `detailOn`. */
export function detailOn(hex) {
  const c = hex || NO_COVER,
    ink = inkOn(c);
  // 4.5:1 on the flat wash and where its blooms overlap
  const light = bloomed(c);
  const ok = (a) => [c, light].every((bg) => contrast(mix(ink, bg, a), bg) >= 4.5);
  for (const a of [0.82, 0.85, 0.9, 0.95])
    if (ok(a)) return `color-mix(in srgb, ${ink} ${Math.round(a * 100)}%, transparent)`;
  return ink;
}

/** Wash an element in a colour (null: take it off). */
export function wash(el, colour, key) {
  el.classList.toggle("wash", !!colour);
  // dark mode's plain charcoal: fields on it are charcoal too (app.css, --fbg)
  el.classList.toggle("wash-dark-plain", !!colour && isDark() && colour.toUpperCase() === "#2E2E33");
  if (!colour) {
    el.style.removeProperty("--wash");
    el.style.removeProperty("--on");
    el.style.removeProperty("--on-2");
    return el;
  }
  el.style.setProperty("--wash", colour);
  el.style.setProperty("--on", inkOn(colour));
  el.style.setProperty("--on-2", detailOn(colour));
  for (const [k, v] of Object.entries(bloomVars(key || colour, colour))) el.style.setProperty(k, v);
  return el;
}

/** The style for an element made washed (for h(): { style: washStyle(c), class wash }). */
export function washStyle(colour, key) {
  const c = colour || NO_COVER;
  return `--wash: ${c}; --on: ${inkOn(c)}; --on-2: ${detailOn(c)}; ${bloomStyle(key || c, c)}`;
}

/** The colours a cover offers (up to `n`, "#rrggbb"), most telling first: its pixels sorted into small colour boxes,
 * the boxes both common and colourful first (as the album's own colour is picked, library_index.cover_colour), each
 * a light one darkened to 50 % lightness so words read on it, and none too near another. */
export function palette(src, n = 5) {
  return new Promise((ok) => {
    const im = new Image();
    im.onload = () => {
      const c = document.createElement("canvas");
      c.width = c.height = 64;
      const x = c.getContext("2d", { willReadFrequently: true });
      x.drawImage(im, 0, 0, 64, 64);
      const d = x.getImageData(0, 0, 64, 64).data,
        boxes = new Map();
      for (let i = 0; i < d.length; i += 4) {
        const k = (d[i] >> 5) * 64 + (d[i + 1] >> 5) * 8 + (d[i + 2] >> 5);
        const e = boxes.get(k) || [0, 0, 0, 0];
        e[0]++;
        e[1] += d[i];
        e[2] += d[i + 1];
        e[3] += d[i + 2];
        boxes.set(k, e);
      }
      const scored = [...boxes.values()]
        .map(([m, r, g, b]) => {
          const rgb = [r / m, g / m, b / m],
            mx = Math.max(...rgb),
            mn = Math.min(...rgb),
            sat = mx ? (mx - mn) / mx : 0;
          return { rgb, score: m * (0.15 + sat * sat) * (0.3 + mx / 255) };
        })
        .filter((b) => b.score > 4)
        .sort((a, b) => b.score - a.score);
      const out = [];
      for (const { rgb } of scored) {
        const hex = readableHex(rgb);
        if (out.every((o) => distance(o, hex) > 60)) out.push(hex);
        if (out.length === n) break;
      }
      ok(out);
    };
    im.onerror = () => ok([]);
    im.src = src;
  });
}

const rgbOf = (hex) => [1, 3, 5].map((i) => parseInt(hex.slice(i, i + 2), 16));
const distance = (a, b) => Math.hypot(...rgbOf(a).map((v, i) => v - rgbOf(b)[i]));

/** Two colours too close to tell apart as choices (as palette() keeps its own apart). */
export const nearColour = (a, b) => distance(a.toLowerCase(), b.toLowerCase()) <= 60;

// as the album's colour is made readable: a light colour keeps its hue and saturation at 50 % lightness
function readableHex([r, g, b]) {
  [r, g, b] = [r / 255, g / 255, b / 255];
  const mx = Math.max(r, g, b),
    mn = Math.min(r, g, b),
    l = (mx + mn) / 2,
    dd = mx - mn;
  if (l > 0.55) {
    const s = dd / (1 - Math.abs(mx + mn - 1));
    let h = mx === r ? ((g - b) / dd) % 6 : mx === g ? (b - r) / dd + 2 : (r - g) / dd + 4;
    h = (h * 60 + 360) % 360;
    const C = s,
      X = C * (1 - Math.abs(((h / 60) % 2) - 1)),
      m = 0.5 - C / 2;
    [r, g, b] =
      h < 60
        ? [C, X, 0]
        : h < 120
          ? [X, C, 0]
          : h < 180
            ? [0, C, X]
            : h < 240
              ? [0, X, C]
              : h < 300
                ? [X, 0, C]
                : [C, 0, X];
    [r, g, b] = [r + m, g + m, b + m];
  }
  return (
    "#" +
    [r, g, b]
      .map((v) =>
        Math.round(Math.max(0, Math.min(1, v)) * 255)
          .toString(16)
          .padStart(2, "0"),
      )
      .join("")
  );
}

// ---- the window's wash: while an album or an artist fills the window, the whole window, top bar included, takes its
// colour. Each tab says what its colour is now (null: paper); repaint asks the tab showing.
const painters = new Map();

/** A tab's colour for the whole window: fn() gives a colour or null. */
export function paintPage(viewId, fn) {
  painters.set(viewId, fn);
}

/** Wash the window in the showing tab's colour, or take it off. */
export function repaint() {
  const view = document.querySelector(".view.active");
  const c = (view && painters.get(view.id)?.()) || (isDark() ? NO_COVER : null);
  wash(document.body, c);
  document.body.classList.toggle("page-wash", !!c);
}
