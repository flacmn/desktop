// Liked songs: a heart on a song likes it, and Liked songs is the first playlist (playlists.py, id "liked"), synced
// with the phone as any playlist is. This keeps the set of liked songs (by path in the music folder) for every heart on
// the screen, read again whenever the playlists change (here, or from the phone).

import { api, on } from "./api.js";
import { h, icon, toast, errorText } from "./ui.js";

export const LIKED = "liked";
let songs = new Set();
const listeners = new Set();
const tell = () => {
  for (const fn of listeners) {
    try {
      fn();
    } catch (e) {
      console.error(e);
    }
  }
};

export async function loadLiked() {
  try {
    songs = new Set((await api("/liked")).tracks);
  } catch (e) {
    return;
  }
  tell();
}
on("playlists", () => loadLiked());
loadLiked();

export const isLiked = (path) => songs.has(path);
export const likedCount = () => songs.size;

/** Call fn whenever a song is liked or unliked. */
export function onLiked(fn) {
  listeners.add(fn);
  return () => listeners.delete(fn);
}

export async function setLiked(path, yes) {
  const before = new Set(songs);
  if (yes) songs.add(path);
  else songs.delete(path);
  tell(); // the heart fills at once
  try {
    songs = new Set((await api("/liked", { method: "POST", body: { path, liked: yes } })).tracks);
  } catch (e) {
    songs = before;
    toast(`Couldn't ${yes ? "like" : "unlike"} the song: ${errorText(e)}`, "bad");
  }
  tell();
}

export const toggleLiked = (path) => setLiked(path, !isLiked(path));

/* * The heart for one song: an outline, filled when it's liked. A button of its own; with `inRow`, a span inside a
 * song's row (a button already), hidden from screen readers as the row's + is: the row's menu says Like. */
export function heart(path, { inRow = false } = {}) {
  const yes = isLiked(path);
  const click = (e) => {
    e.stopPropagation();
    toggleLiked(path);
  };
  if (inRow)
    return h(
      `span.btn.ghost.sm.icon-only.row-act.heart${yes ? ".liked" : ""}`,
      { "aria-hidden": "true", onclick: click },
      icon("heart"),
    );
  return h(
    `button.btn.ghost.sm.icon-only.heart${yes ? ".liked" : ""}`,
    { type: "button", title: yes ? "Unlike" : "Like", "aria-pressed": yes ? "true" : "false", onclick: click },
    icon("heart"),
  );
}
