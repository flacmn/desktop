"""Playlists: named lists of songs, as in flacmn on the phone, kept in one JSON file in the app's data folder.

A song is its path relative to the music folder, so a playlist keeps working when the library's drive is mounted
somewhere else. A song that is no longer there (moved, renamed, deleted) stays in its playlist, shown as missing.

Its cover: by default the covers of its first four albums, tiled (worked out when shown, so it follows the songs);
or one album's cover, chosen by its folder; or an image you uploaded, kept beside the file as covers/<id>.<ext>.

    {"version": 1, "playlists": [{"id": "3f9c0a1b", "name": "Late night", "tracks": ["Artist/Album/01 - Song.flac"],
                                  "cover": {"album": "Artist/Album"}}]}

Liked songs is a playlist like the others, kept in the same file under the fixed id "liked" so
it syncs with the phone: always there and always first, never renamed or deleted, newest liked first. A heart on a
song adds it (like) or takes it out (unlike). Each like and unlike is kept with its time (`marks`: song -> [1 liked or
0 unliked, seconds]), so a sync merges song by song, the later of the two sides' marks winning (merge_liked): liking
songs on the phone and here between two syncs keeps both, and an unlike sticks. Unlikes are forgotten after 180 days.
"""

from __future__ import annotations

import json
import os
import re
import secrets
import threading
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath
from collections.abc import Callable
from urllib.parse import unquote, urlparse

from . import paths

_lock = threading.Lock()


class PlaylistError(ValueError):
    pass


LIKED_ID, LIKED_NAME = "liked", "Liked songs"


@dataclass
class Playlist:
    id: str
    name: str
    tracks: list = field(default_factory=list)  # paths relative to the music folder, "/" separators
    cover: dict = field(default_factory=dict)  # {} tiles of the first four albums, {"album": folder} or {"image": file}
    updated: float = 0.0  # when it last changed (seconds since 1970), for syncing with the phone
    marks: dict = field(default_factory=dict)  # Liked songs only: song -> [1 liked / 0 unliked, when]

    def to_dict(self) -> dict:
        d = asdict(self)
        if not d["marks"]:
            del d["marks"]
        return d


def store_path() -> Path:
    return paths.data_dir() / "playlists.json"


def load(path: Path | None = None) -> list:
    """The playlists, Liked songs first (made empty, as never changed, when it isn't in the file yet)."""
    try:
        data = json.loads((path or store_path()).read_text(encoding="utf-8"))
        lists = [
            Playlist(
                str(p["id"]),
                str(p["name"]),
                [str(t) for t in p.get("tracks", [])],
                p.get("cover") if isinstance(p.get("cover"), dict) else {},
                float(p.get("updated") or 0),
                {str(k): [int(bool(v[0])), float(v[1])] for k, v in (p.get("marks") or {}).items()},
            )
            for p in data.get("playlists", [])
        ]
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        lists = []  # none made yet, or a file that can't be read
    liked = next((p for p in lists if p.id == LIKED_ID), None) or Playlist(LIKED_ID, LIKED_NAME)
    liked.name = LIKED_NAME
    return [liked] + [p for p in lists if p.id != LIKED_ID]


def save(lists: list, path: Path | None = None) -> None:
    path = path or store_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps({"version": 1, "playlists": [p.to_dict() for p in lists]}, indent=1), encoding="utf-8")
    os.replace(tmp, path)


KEEP_UNLIKED = 180 * 86400


def _marked(p: Playlist, before: list, at: float) -> None:
    """Liked songs' marks after its songs changed from `before` to p.tracks: those added liked, those gone unliked;
    old unlikes forgotten."""
    now, had = set(p.tracks), set(before)
    for t in now - had:
        p.marks[t] = [1, at]
    for t in had - now:
        p.marks[t] = [0, at]
    p.marks = {
        k: v
        for k, v in p.marks.items()
        if (v[0] and k in now) or (not v[0] and k not in now and at - v[1] < KEEP_UNLIKED)
    }


def clean_name(name: str) -> str:
    name = " ".join(str(name or "").split())
    if not name:
        raise PlaylistError("a playlist needs a name")
    return name[:120]


def clean_track(rel: str) -> str:
    """A song's path inside the music folder; anything absolute or climbing out of it is refused."""
    p = PurePosixPath(str(rel).replace("\\", "/"))
    if p.is_absolute() or not p.parts or ".." in p.parts:
        raise PlaylistError(f"{rel!r} is not a song in the music folder")
    return p.as_posix()


class Store:
    """The playlists file, read and written whole under a lock (it is small: names and paths)."""

    def __init__(self, path: Path | None = None):
        self.path = path

    def all(self) -> list:
        return load(self.path)

    def get(self, pid: str) -> Playlist:
        p = next((p for p in self.all() if p.id == pid), None)
        if p is None:
            raise LookupError(f"no playlist {pid}")
        return p

    def _change(self, fn):
        with _lock:
            lists = load(self.path)
            out = fn(lists)
            save(lists, self.path)
            return out

    def create(self, name: str, tracks: list | None = None) -> Playlist:
        name, tracks = clean_name(name), [clean_track(t) for t in tracks or []]

        def go(lists):
            p = Playlist(secrets.token_hex(4), name, tracks, updated=time.time())
            lists.append(p)
            return p

        return self._change(go)

    def update(
        self, pid: str, name: str | None = None, tracks: list | None = None, cover: dict | None = None
    ) -> Playlist:
        """Rename, set the whole song list (the order, a song removed), and/or choose the cover: {} for tiles of the
        first four albums, {"album": folder} for one album's cover. An uploaded image is set with set_image."""
        name = clean_name(name) if name is not None else None
        tracks = [clean_track(t) for t in tracks] if tracks is not None else None
        if cover is not None:
            if cover and set(cover) != {"album"}:
                raise PlaylistError("a playlist cover is the album tiles, one album's cover, or an uploaded image")
            cover = {"album": clean_track(cover["album"])} if cover else {}

        if pid == LIKED_ID and name is not None and name != LIKED_NAME:
            raise PlaylistError("Liked songs can't be renamed")

        def go(lists):
            p = next((p for p in lists if p.id == pid), None)
            if p is None:
                raise LookupError(f"no playlist {pid}")
            if name is not None:
                p.name = name
            if tracks is not None:
                before, p.tracks = p.tracks, tracks
                if p.id == LIKED_ID:
                    _marked(p, before, time.time())
            if cover is not None:
                self._drop_image(p)
                p.cover = cover
            p.updated = time.time()
            return p

        return self._change(go)

    def add(self, pid: str, tracks: list) -> Playlist:
        tracks = [clean_track(t) for t in tracks]
        p = self.get(pid)
        return self.update(pid, tracks=p.tracks + tracks)

    def liked(self) -> list:
        return self.get(LIKED_ID).tracks

    def like(self, rel: str, liked: bool = True) -> Playlist:
        """Like a song (it goes first in Liked songs) or unlike it."""
        rel = clean_track(rel)

        def go(lists):
            p = next(p for p in lists if p.id == LIKED_ID)
            before = p.tracks
            p.tracks = ([rel] if liked else []) + [t for t in p.tracks if t != rel]
            p.updated = time.time()
            _marked(p, before, p.updated)
            if liked:
                p.marks[rel] = [1, p.updated]  # liked again: a newer mark
            return p

        return self._change(go)

    def merge_liked(self, incoming: list, marks: dict, on_phone: set, newer: bool) -> Playlist:
        """Bring the phone's Liked songs in: `incoming` its liked songs that are on offer here, `marks` its likes and
        unlikes of them (song -> [1/0, when]), `on_phone` every song on offer, `newer` whether its list changed after
        this one. Song by song, the later mark wins (a song in a list with no mark counts as liked long ago); newest
        liked first."""
        from .phonesync import merge_tracks

        def go(lists):
            p = next(p for p in lists if p.id == LIKED_ID)

            def opinion(s, songs, m):
                if s in m:
                    return bool(m[s][0]), float(m[s][1])
                return (True, 0.0) if s in songs else None

            here, there = set(p.tracks), set(incoming)
            won = {}
            for s in here | there | set(p.marks) | set(marks):
                a, b = opinion(s, here, p.marks), opinion(s, there, marks)
                won[s] = b if a is None else a if b is None else b if (b[1], newer) > (a[1], not newer) else a
            liked = {s for s, w in won.items() if w and w[0]}
            order = merge_tracks(p.tracks, incoming, on_phone) if newer else list(p.tracks)
            first = [s for s in (incoming if not newer else p.tracks) if s in liked and s not in order]
            tracks = [s for s in dict.fromkeys(first + order) if s in liked]
            tracks.sort(key=lambda s: -won[s][1])  # newest liked first (stable: unmarked ones keep their order)
            if tracks != p.tracks or any(p.marks.get(s) != [int(w[0]), w[1]] for s, w in won.items() if w and w[1]):
                p.updated = time.time()
            p.tracks = tracks
            p.marks = {
                s: [int(w[0]), w[1]] for s, w in won.items() if w and w[1] and (w[0] or p.updated - w[1] < KEEP_UNLIKED)
            }
            return p

        return self._change(go)

    def delete(self, pid: str) -> None:
        if pid == LIKED_ID:
            raise PlaylistError("Liked songs can't be deleted: unlike its songs instead")

        def go(lists):
            gone = [p for p in lists if p.id == pid]
            if not gone:
                raise LookupError(f"no playlist {pid}")
            self._drop_image(gone[0])
            lists[:] = [p for p in lists if p.id != pid]

        self._change(go)

    # ---- an uploaded cover image ------------------------------------------------------------------------------
    def images_dir(self) -> Path:
        return (Path(self.path).parent if self.path else store_path().parent) / "playlist-covers"

    def image_path(self, p: Playlist) -> Path | None:
        name = p.cover.get("image")
        return self.images_dir() / name if name else None

    def _drop_image(self, p: Playlist) -> None:
        old = self.image_path(p)
        if old is not None:
            old.unlink(missing_ok=True)

    def set_image(self, pid: str, data: bytes) -> Playlist:
        """Keep an uploaded picture (PNG, JPEG, WebP or GIF, up to 15 MB) as the playlist's cover."""
        ext = image_ext(data)
        if not ext:
            raise PlaylistError("that file is not a PNG, JPEG, WebP or GIF picture")
        if len(data) > MAX_IMAGE:
            raise PlaylistError("that picture is over 15 MB")

        def go(lists):
            p = next((p for p in lists if p.id == pid), None)
            if p is None:
                raise LookupError(f"no playlist {pid}")
            self._drop_image(p)
            name = f"{p.id}-{secrets.token_hex(3)}.{ext}"  # a new name each time: no stale cached picture
            self.images_dir().mkdir(parents=True, exist_ok=True)
            tmp = self.images_dir() / f".{name}.tmp"
            tmp.write_bytes(data)
            os.replace(tmp, self.images_dir() / name)
            p.cover = {"image": name}
            return p

        return self._change(go)


MAX_IMAGE = 15 << 20


def image_ext(data: bytes) -> str:
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "png"
    if data[:3] == b"\xff\xd8\xff":
        return "jpg"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "webp"
    if data[:4] == b"GIF8":
        return "gif"
    return ""


# ---- M3U: a playlist as a file other players read ------------------------------------------
# Export writes extended M3U8: UTF-8, #EXTM3U, then for each song "#EXTINF:<seconds>,Artist - Title" and its path:
# relative to the file's folder when the song is under it (so the folder can move with the music), else absolute.
# Saved into the music folder, it is Playlists/<name>.m3u8 with paths relative to it ("../Artist/Album/01 - Song.flac");
# library_index.NOT_ARTISTS keeps that folder out of Albums. Import reads M3U and M3U8 (relative, absolute, file://
# URLs, Windows separators) and matches each line to a song in the music folder by its path, then by the end of its
# path (the same Artist/Album/file on another computer), then by artist and title; a line that matches nothing stays
# in the playlist as a missing song.

M3U_EXTS = (".m3u", ".m3u8")
MUSIC_FOLDER_PLAYLISTS = "Playlists"
_WIN_ABS = re.compile(r"^(?:[A-Za-z]:[\\/]|\\\\|//)")


def m3u_location(song: Path, base: Path, within: Path | None = None) -> str:
    """Where an M3U in `base` points at `song`: "/"-separated and relative when the song is under `base` (or under
    `within`, as "../…", for a file inside the music folder), else the song's absolute path as this system writes it."""
    for top in [base] + ([within] if within is not None else []):
        try:
            song.relative_to(top)
        except ValueError:
            continue
        return Path(os.path.relpath(song, base)).as_posix()
    return str(song)


def m3u_text(entries: list) -> str:
    """Extended M3U from [{"location", "length" (seconds), "artist", "title"}]."""
    lines = ["#EXTM3U"]
    for e in entries:
        length = int(round(float(e.get("length") or 0))) or -1
        label = " - ".join(x for x in (str(e.get("artist") or "").strip(), str(e.get("title") or "").strip()) if x)
        label = label or PurePosixPath(str(e["location"]).replace("\\", "/")).stem
        lines += [f"#EXTINF:{length},{' '.join(label.split())}", str(e["location"])]
    return "\n".join(lines) + "\n"


def write_m3u(dest: Path, text: str) -> None:
    dest = Path(dest)
    if dest.suffix.lower() not in M3U_EXTS:
        raise PlaylistError("a playlist file ends in .m3u8 or .m3u")
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_name(f".{dest.name}.tmp")
    tmp.write_text(text, encoding="utf-8", newline="\n")
    os.replace(tmp, dest)


def parse_m3u(data: bytes) -> list:
    """[{"location", "length", "artist", "title"}] from an M3U or M3U8's bytes: UTF-8 (with or without a BOM), else
    Windows-1252, as older .m3u files are."""
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252", errors="replace")
    out, info = [], {}
    for raw in text.splitlines():
        line = raw.strip()
        if not line:
            continue
        if line.upper().startswith("#EXTINF:"):
            head, _, label = line[8:].partition(",")
            try:
                length = float(head.split()[0]) if head.split() else 0.0
            except ValueError:
                length = 0.0
            artist, sep, title = label.strip().partition(" - ")
            info = {
                "length": max(length, 0.0),
                "artist": artist.strip() if sep else "",
                "title": (title if sep else artist).strip(),
            }
            continue
        if line.startswith("#"):
            continue
        out.append({"location": line, **({"length": 0.0, "artist": "", "title": ""} | info)})
        info = {}
    return out


def m3u_target(location: str, folder: Path | None) -> str | None:
    """The absolute path a line points at, "/"-separated ("C:/Music/…" for a Windows path, "//server/share/…" for a
    network one); a relative line is taken from `folder` (the M3U's own). None for a web address."""
    loc = location.strip()
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]+://", loc):
        if not loc.lower().startswith("file:"):
            return None
        parsed = urlparse(loc)
        path = unquote(parsed.path)
        if re.match(r"^/[A-Za-z]:/", path):
            path = path[1:]  # file:///C:/Music/… is C:/Music/…
        elif parsed.netloc and parsed.netloc.lower() != "localhost":
            path = f"//{parsed.netloc}{path}"
        return path
    loc = loc.replace("\\", "/")
    if loc.startswith("/") or _WIN_ABS.match(loc):
        return loc
    if folder is None:
        return loc
    return (Path(folder) / loc).as_posix()


def _parts(path: str) -> list:
    return [p for p in path.replace("\\", "/").split("/") if p and p != "."]


def match_m3u(
    entries: list, folder: Path | None, root: Path, songs: list, by_tags: Callable[[str, str], str | None] | None = None
) -> tuple:
    """(tracks, missing): each entry as a song's path in the music folder `root`, in order. `songs` is every song's
    path in the music folder ("Artist/Album/01 - Song.flac"); `by_tags(artist, title)` finds one by its tags. An entry
    found nowhere keeps the end of its path (Artist/Album/file) as a missing song."""
    root = Path(root)
    rootp = _parts(root.as_posix())
    have = {s.casefold(): s for s in songs}
    ends: dict = {}
    for s in songs:
        p = _parts(s)
        for n in (3, 2):
            if len(p) >= n:
                ends.setdefault((n, "/".join(p[-n:]).casefold()), []).append(s)
    tracks, missing = [], 0
    for e in entries:
        target = m3u_target(e["location"], folder)
        hit, inside = None, ""
        parts = _parts(target) if target else []
        if target and (target.startswith("/") or _WIN_ABS.match(target)) and os.path.exists(target):
            parts = _parts(Path(target).resolve().as_posix())  # macOS's /var is /private/var, a link's own place
        if target:
            # inside the music folder, by its path ("../" taken as a folder up)
            norm: list = []
            for p in parts:
                if p == "..":
                    if norm:
                        norm.pop()
                else:
                    norm.append(p)
            parts = norm
            low = [p.casefold() for p in parts]
            if len(parts) > len(rootp) and low[: len(rootp)] == [p.casefold() for p in rootp]:
                inside = "/".join(parts[len(rootp) :])
                hit = have.get(inside.casefold())
            if hit is None and not (target.startswith("/") or _WIN_ABS.match(target)) and folder is None:
                hit = have.get("/".join(parts).casefold())
            # the same Artist/Album/file (or Album/file) on another computer's music folder
            for n in (3, 2):
                if hit is None and len(parts) >= n:
                    found = ends.get((n, "/".join(parts[-n:]).casefold()), [])
                    hit = found[0] if len(found) == 1 else None
        if hit is None and by_tags is not None and e.get("title"):
            artist = e.get("artist") or ""
            hit = by_tags(artist, e["title"])
        if hit is None:
            missing += 1
            keep = inside or ("/".join(parts[-3:]) if parts else "")
            try:
                hit = clean_track(keep) if keep else None
            except PlaylistError:
                hit = None
            if hit is None:
                continue
        tracks.append(hit)
    return tracks, missing


def m3u_name(path: Path) -> str:
    """A playlist's name from its file's: "Road trip.m3u8" -> "Road trip"."""
    return " ".join(Path(path).stem.replace("_", " ").split()) or "Imported playlist"
