// Playback: a queue of songs, as on the phone. Playing an album (or a playlist) makes its songs the queue, from the
// chosen one; Play Next puts songs straight after the one playing and Add to Queue at the end (Up Next, in the Now
// playing card). From the Pi library player (SPC3MN-archive/piplayer): keyboard control (Space, ←/→, +/-), and an idle
// timer the Now playing card uses to show the oscilloscope when nobody has touched anything for a while.
//
// Gapless (2026-12-09): one engine (engine.js) plays the song and has the next read and waiting, and its first sample
// follows this one's last. Shuffle (`shuffle`, and
// `playAlbum(..., {shuffle: true})` from an album's, a playlist's or the songs' Shuffle) plays the songs after the one
// playing in a random order, Play Next's still next; switched off, the order comes back. The system's media keys,
// headphone buttons and Now Playing controls drive it through the Media Session API.

import { api, url } from "./api.js";
import { toast, errorText } from "./ui.js";
import { wireAudio } from "./scope.js";
import { setPlaying } from "./topbar.js";
import { makeEngine } from "./engine.js";

export const audio = makeEngine(); // the player: the face of an <audio> element (engine.js)
export const players = [audio]; // kept for the views that listen to "every" player

// what is playing: the album (or playlist) as /api/library/album returned it, its library entry, and the track's index
// in it; the queue is the songs in order, each {album, entry, i}, and `at` is the one playing
export const now = { album: null, entry: null, index: -1 };
let queue = [],
  at = -1;

const listeners = new Set();
export function onChange(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}
const changed = () => {
  for (const fn of listeners) fn();
};
for (const ev of ["play", "pause", "ended", "loadedmetadata"]) audio.addEventListener(ev, changed);

export const track = () => (now.album && now.index >= 0 ? now.album.tracks[now.index] : null);
export const playingPath = () => (track() && !audio.paused ? track().path : null);

/** The songs after the one playing: [{track, album, entry}], for Up Next. */
export const upNext = () => queue.slice(at + 1).map((q) => ({ ...q, track: q.album.tracks[q.i] }));

const songsOf = (album, entry, indices) => indices.map((i) => ({ album, entry, i }));
let keys = 0;
// what the engine plays: the song's path, its length and a key for this place in the queue
const item = (q) =>
  q ? { src: q.album.tracks[q.i].path, duration: q.album.tracks[q.i].length || 0, key: (q.key ||= ++keys) } : null;

// ---- shuffle ---------------------------------------------------------------------------------------------------------
export let shuffle = false;
let unshuffled = null; // the queue's order before shuffling, to put back
function mix(list) {
  for (let i = list.length - 1; i > 0; i--) {
    const j = Math.floor(Math.random() * (i + 1));
    [list[i], list[j]] = [list[j], list[i]];
  }
  return list;
}
/** Shuffle on or off. On: the songs after the one playing in a random order; off: the order they were in. */
export function setShuffle(on) {
  if (on === shuffle) return;
  shuffle = on;
  if (on) {
    unshuffled = queue.slice();
    queue = [...queue.slice(0, at + 1), ...mix(queue.slice(at + 1))];
  } else if (unshuffled) {
    const here = queue[at],
      kept = new Set(queue);
    const back = unshuffled.filter((q) => kept.has(q));
    for (const q of queue) if (!back.includes(q)) back.push(q); // added while shuffled: at the end
    queue = back;
    at = Math.max(0, queue.indexOf(here));
    unshuffled = null;
  }
  queueChanged();
}

// Call from a click or key press: browsers only start audio, and the scope's tap, from a user gesture.
/** Play an album's (or a playlist's) songs from `index`; with {shuffle: true} all of them in a random order. */
export function playAlbum(album, entry, index = 0, { shuffle: mixed = false } = {}) {
  queue = songsOf(
    album,
    entry,
    album.tracks.map((_, i) => i),
  );
  unshuffled = null;
  if (mixed) {
    unshuffled = queue.slice();
    queue = mix(queue);
    shuffle = true;
    start(0);
  } else {
    if (shuffle) {
      unshuffled = queue.slice();
      queue = [queue[index], ...mix(queue.filter((_, k) => k !== index))];
      index = 0;
    }
    start(index);
  }
  changed();
}

/** Put songs of `album` (their indices) straight after the one playing, or play them if nothing is. */
export function playNext(album, entry, indices) {
  if (!track()) {
    queue = songsOf(album, entry, indices);
    start(0);
    return;
  }
  const songs = songsOf(album, entry, indices);
  queue.splice(at + 1, 0, ...songs);
  if (unshuffled) unshuffled.splice(unshuffled.indexOf(queue[at]) + 1, 0, ...songs);
  queueChanged();
}

/** Put songs of `album` at the end of the queue, or play them if nothing is playing. */
export function addToQueue(album, entry, indices) {
  if (!track()) {
    queue = songsOf(album, entry, indices);
    start(0);
    return;
  }
  queue.push(...songsOf(album, entry, indices)); // at the end, shuffled or not
  queueChanged();
}

// Up Next edits; i counts from the song after the one playing
export function removeUpNext(i) {
  const [gone] = queue.splice(at + 1 + i, 1);
  queueChanged();
  return gone;
}
export function insertUpNext(i, song) {
  queue.splice(Math.min(at + 1 + i, queue.length), 0, song);
  queueChanged();
}
export function moveUpNext(from, to) {
  queue.splice(at + 1 + to, 0, queue.splice(at + 1 + from, 1)[0]);
  queueChanged();
}
export function clearUpNext() {
  const gone = queue.splice(at + 1);
  unshuffled = null;
  queueChanged();
  return gone;
}
export function restoreUpNext(songs) {
  queue.push(...songs);
  queueChanged();
}
export function skipTo(i) {
  start(at + 1 + i);
}

function queueChanged() {
  prepareNext();
  changed();
}

// what's playing is queue[pos]: the card, the top bar and the system's Now Playing follow it (not the sound)
function became(pos) {
  const q = queue[pos];
  at = pos;
  now.album = q.album;
  now.entry = q.entry;
  now.index = q.i;
  const t = track();
  if (now.album.playlist) {
    // a playlist: each song brings its own cover and album (playlists.js)
    now.album.cover = t.cover || null;
    now.entry = { ...now.entry, artist: t.artist || "" };
  }
  const info = {
    title: t.title || t.path.split("/").pop(),
    artist: t.artist || now.entry?.artist || "",
    album: now.album.playlist ? t.album || "" : now.entry?.album || "",
    cover: now.album.cover ? url("/library/cover", { path: now.album.cover }) : null,
  };
  setPlaying({
    audio,
    toggle,
    card: true,
    title: info.title,
    sub: [info.artist, info.album].filter(Boolean).join(" · "),
    cover: info.cover,
  });
  mediaSession(info);
}

function start(pos, { time = 0, paused = false } = {}) {
  if (!queue[pos]) return;
  became(pos);
  wireAudio(audio);
  audio.load(item(queue[pos]), { time, paused });
  if (!paused)
    audio.play().catch((e) => {
      if (e.name !== "NotSupportedError") toast(`Couldn't play: ${errorText(e)}`, "bad");
    });
  prepareNext();
  changed();
}

// the engine reads the next song while this one plays, so it follows with no gap
function prepareNext() {
  audio.setNext(item(queue[at + 1]));
}

export function toggle() {
  if (!track()) return;
  if (audio.paused) {
    wireAudio(audio);
    audio.play().catch((e) => toast(`Couldn't play: ${errorText(e)}`, "bad"));
  } else audio.pause();
}

/* * Stop and empty Now playing: nothing loaded, the queue gone, the top bar's display off, and every window back
 * on paper (charcoal in dark mode), as with nothing ever played. */
export function stopNow() {
  const was = track() ? { queue: queue.slice(), at, time: audio.currentTime || 0, paused: audio.paused } : null;
  audio.stop();
  queue = [];
  at = -1;
  unshuffled = null;
  now.album = now.entry = null;
  now.index = -1;
  if (navigator.mediaSession) navigator.mediaSession.metadata = null;
  setPlaying(null);
  changed();
  return was;
}

/* * Undo of stopNow: the same queue, the same song at the same second, playing or paused as it was. Not if something else has
 * started since. */
export function restoreNow(was) {
  if (!was || track()) return;
  queue = was.queue;
  start(was.at, { time: was.time, paused: was.paused });
}

export const hasNext = () => at + 1 < queue.length;
export function next() {
  if (hasNext()) start(at + 1);
}
export function prev() {
  if (!track()) return;
  if (audio.currentTime > 3 || at === 0)
    audio.currentTime = 0; // as on most players: back to the start first
  else start(at - 1);
}
export function seekBy(s) {
  if (track() && isFinite(audio.duration))
    audio.currentTime = Math.max(0, Math.min(audio.duration - 0.5, audio.currentTime + s));
}
export function seekTo(frac) {
  if (track() && isFinite(audio.duration)) audio.currentTime = frac * audio.duration;
}
export function volumeBy(d) {
  audio.volume = Math.max(0, Math.min(1, audio.volume + d));
  changed();
}

// a song played to its end counts for Most listened, as the phone's plays do
const played = (t) => {
  if (t?.path) api("/library/played", { method: "POST", body: { path: t.path } }).catch(() => {});
};
// the next song has begun, with no gap: Now playing follows the sound
audio.addEventListener("advance", () => {
  played(track());
  if (at + 1 < queue.length) {
    became(at + 1);
    prepareNext();
    changed();
  }
});
audio.addEventListener("ended", () => {
  played(track());
  if (hasNext()) start(at + 1);
  else {
    now.index = -1;
    at = -1;
    queue = [];
    unshuffled = null;
    changed();
  }
});
audio.addEventListener("error", (e) => {
  if (e.current === false) return;
  const t = track();
  if (t) toast(`Couldn't play ${t.title || t.path.split("/").pop()}`, "bad");
  if (hasNext()) start(at + 1);
});

// ---- the system's media keys, headphone buttons and Now Playing ------------------------------------------------------
function mediaSession(info) {
  const ms = navigator.mediaSession;
  if (!ms || typeof MediaMetadata === "undefined") return;
  ms.metadata = new MediaMetadata({
    title: info.title,
    artist: info.artist,
    album: info.album,
    artwork: info.cover ? [{ src: new URL(info.cover, location.href).href }] : [],
  });
}
if (navigator.mediaSession) {
  const on = (action, fn) => {
    try {
      navigator.mediaSession.setActionHandler(action, fn);
    } catch {
      /* not offered here */
    }
  };
  on("play", () => {
    if (audio.paused) toggle();
  });
  on("pause", () => {
    if (!audio.paused) toggle();
  });
  on("previoustrack", prev);
  on("nexttrack", next);
  on("seekto", (d) => {
    if (track() && isFinite(audio.duration)) audio.currentTime = d.seekTime;
  });
}

// ---- the keyboard, and how long since anyone touched anything ---------------------------------------------------------
let touched = Date.now();
export const idleFor = () => (Date.now() - touched) / 1000;
for (const ev of ["pointerdown", "keydown", "wheel"]) document.addEventListener(ev, () => (touched = Date.now()), true);

document.addEventListener("keydown", (e) => {
  const t = e.target;
  if (e.metaKey || e.ctrlKey || e.altKey || (t && (t.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(t.tagName))))
    return;
  if (!track()) return;
  if (e.key === " ") toggle();
  else if (e.key === "ArrowRight") seekBy(10);
  else if (e.key === "ArrowLeft") seekBy(-10);
  else if (e.key === "+" || e.key === "=") volumeBy(0.04);
  else if (e.key === "-") volumeBy(-0.04);
  else return;
  e.preventDefault();
});
