"""Playlists (playlists.py), liked songs, and M3U export and import: songs by their path in the music folder."""

from __future__ import annotations

from pathlib import Path, PurePosixPath

from .. import folders as music_folders
from .. import (
    library_index,
    matching,
    playlists,
    tagging,
)
from ..names import file_component
from . import audio
from .errors import NotFound


class PlaylistApp:
    """Mixed into App (service.py): playlists; uses its settings, jobs, lock and broadcast."""

    def _song(self, root: Path, rel: str) -> dict:
        path = music_folders.join(root, rel)
        if not path.is_file() or not audio.inside(path, [music_folders.locate(root, rel)[0]]):
            return {
                "path": rel,
                "missing": True,
                "title": PurePosixPath(rel).stem,
                "folder": str(PurePosixPath(rel).parent),
            }
        try:
            t = tagging.read_track(path)
        except Exception:  # one unreadable file must not hide the playlist
            t = {"format": path.suffix[1:].upper(), "error": "unreadable"}
        t["path"], t["folder"] = rel, str(PurePosixPath(rel).parent)
        cover = tagging.folder_cover(path.parent)
        t["cover"] = music_folders.key_of(root, cover) if cover else (rel if t.get("has_art") else None)
        return t

    def _albums_of(self, root: Path, p: playlists.Playlist, limit: int = 0) -> list:
        """[{"folder", "cover"}]: the playlist's albums in song order, each once (only those with a cover)."""
        out, seen = [], set()
        for rel in p.tracks:
            folder = str(PurePosixPath(rel).parent)
            if folder in seen:
                continue
            seen.add(folder)
            cover = self._folder_cover(root, folder)
            if cover:
                out.append({"folder": folder, "cover": cover})
                if limit and len(out) >= limit:
                    break
        return out

    def _cover_of(self, root: Path | None, p: playlists.Playlist) -> dict:
        """What the playlist's cover shows: {"kind": "image"} an uploaded picture, {"kind": "album", "cover"} one album's
        cover, or {"kind": "tiles", "tiles": [up to four album covers]} (the default, and the fallback when the chosen
        album's cover is gone)."""
        if p.cover.get("image") and (path := self.playlists.image_path(p)) is not None and path.is_file():
            return {"kind": "image", "version": p.cover["image"]}
        if root is None:
            return {"kind": "tiles", "tiles": []}
        if p.cover.get("album"):
            cover = self._folder_cover(root, p.cover["album"])
            if cover:
                return {"kind": "album", "album": p.cover["album"], "cover": cover}
        return {"kind": "tiles", "tiles": [a["cover"] for a in self._albums_of(root, p, limit=4)]}

    def _root_or_none(self) -> Path | None:
        lib = self.settings.library_path
        return lib if lib and lib.is_dir() else None

    def playlists_all(self) -> dict:
        root = self._root_or_none()
        return {
            "playlists": [
                {"id": p.id, "name": p.name, "count": len(p.tracks), "cover": self._cover_of(root, p)}
                for p in self.playlists.all()
            ]
        }

    def playlist(self, pid: str) -> dict:
        try:
            p = self.playlists.get(pid)
        except LookupError as exc:
            raise NotFound(str(exc)) from exc
        root = self._library()
        return {
            "id": p.id,
            "name": p.name,
            "tracks": [self._song(root, rel) for rel in p.tracks],
            "cover": self._cover_of(root, p),
            "albums": self._albums_of(root, p),
        }

    def playlist_change(
        self,
        action: str,
        pid: str = "",
        name: str | None = None,
        tracks: list | None = None,
        cover: dict | None = None,
        image: bytes = b"",
    ) -> dict:
        try:
            if action == "create":
                p = self.playlists.create(name or "", tracks)
            elif action == "update":
                p = self.playlists.update(pid, name=name, tracks=tracks, cover=cover)
            elif action == "image":
                p = self.playlists.set_image(pid, image)
            elif action == "add":
                p = self.playlists.add(pid, tracks or [])
            elif action == "delete":
                self.playlists.delete(pid)
                self.broadcast({"type": "playlists"})
                return {"deleted": pid}
            else:
                raise ValueError(f"unknown playlist action {action!r}")
        except LookupError as exc:
            raise NotFound(str(exc)) from exc
        self.broadcast({"type": "playlists"})
        return {"id": p.id, "name": p.name, "count": len(p.tracks), "cover": self._cover_of(self._root_or_none(), p)}

    def liked(self) -> dict:
        """The songs in Liked songs, by their path in the music folder, newest liked first."""
        return {"tracks": self.playlists.liked()}

    def like(self, rel: str, liked: bool = True) -> dict:
        """The heart on a song: like it (first in Liked songs) or unlike it."""
        p = self.playlists.like(rel, liked)
        self.broadcast({"type": "playlists"})
        return {"tracks": p.tracks}

    def playlist_export(self, pid: str, dest: str = "", music_folder: bool = False) -> dict:
        """Write the playlist (or Liked songs) as an extended M3U8: to `dest`, a path from the window's save picker,
        or with `music_folder` to Playlists/<name>.m3u8 in the music folder. Songs not found are left out."""
        try:
            p = self.playlists.get(pid)
        except LookupError as exc:
            raise NotFound(str(exc)) from exc
        root = self._library()
        if music_folder:
            name = file_component(p.name) or "Playlist"
            out = root / playlists.MUSIC_FOLDER_PLAYLISTS / f"{name}.m3u8"
        elif dest:
            out = Path(dest).expanduser()
            if not out.is_absolute():
                raise ValueError("choose where to save the playlist")
            if out.suffix.lower() not in playlists.M3U_EXTS:
                out = out.with_name(out.name + ".m3u8")
        else:
            raise ValueError("choose where to save the playlist")
        entries, left_out = [], 0
        for rel in p.tracks:
            song = self._song(root, rel)
            if song.get("missing"):
                left_out += 1
                continue
            entries.append(
                {
                    "location": playlists.m3u_location(root / rel, out.parent, root if music_folder else None),
                    "length": song.get("length") or 0,
                    "artist": song.get("artist") or "",
                    "title": song.get("title") or PurePosixPath(rel).stem,
                }
            )
        try:
            playlists.write_m3u(out, playlists.m3u_text(entries))
        except OSError as exc:
            raise ValueError(f"couldn't write {out.name}: {exc.strerror or exc}") from exc
        return {"path": str(out), "count": len(entries), "left_out": left_out}

    def _song_by_tags(self, root: Path):
        """artist, title -> a song's path in the music folder, by the library's albums (their songs' titles), then
        that album's files' own tags. None when nothing matches."""
        self._ensure_library()
        albums = self.library.albums if self.library is not None else []
        by_title: dict = {}
        for a in albums:
            for t in set(a.songs):
                by_title.setdefault(matching.normalize(t), []).append(a)

        def find(artist: str, title: str) -> str | None:
            nt, na = matching.normalize(title), matching.normalize(artist)
            for a in by_title.get(nt, []):
                if na and na not in {matching.normalize(a.artist)} | {matching.normalize(g) for g in a.guests}:
                    continue
                for f in library_index.album_files(root / a.folder, root):
                    t = tagging.read_track(f)
                    if matching.normalize(t.get("title") or "") == nt and (
                        not na
                        or na
                        in {matching.normalize(t.get("artist") or ""), matching.normalize(t.get("albumartist") or "")}
                    ):
                        return f.relative_to(root).as_posix()
            return None

        return find

    def playlist_import(self, path: str = "", text: str = "", name: str = "") -> dict:
        """A new playlist from an M3U or M3U8: `path` from the window's picker (relative lines are from its folder),
        or its `text` (a browser's upload: relative lines are from the music folder). Says how many weren't found;
        they stay in the playlist as missing songs."""
        root = self._library()
        if path:
            f = Path(path).expanduser()
            if f.suffix.lower() not in playlists.M3U_EXTS:
                raise ValueError("choose an .m3u or .m3u8 file")
            try:
                data = f.read_bytes()
            except OSError as exc:
                raise ValueError(f"couldn't read {f.name}: {exc.strerror or exc}") from exc
            folder, name = f.parent, name or playlists.m3u_name(f)
        else:
            data, folder, name = text.encode("utf-8"), None, name or "Imported playlist"
        entries = playlists.parse_m3u(data)
        if not entries:
            raise ValueError("no songs in that playlist file")
        songs = [
            f.relative_to(root).as_posix()
            for _folder, files in library_index.album_folders(root)
            for f in files
            if f.suffix.lower() in library_index.AUDIO
        ]
        tracks, missing = playlists.match_m3u(entries, folder, root, songs, self._song_by_tags(root))
        p = self.playlists.create(name, tracks)
        self.broadcast({"type": "playlists"})
        return {"id": p.id, "name": p.name, "count": len(p.tracks), "missing": missing}

    def playlist_image(self, pid: str) -> Path:
        try:
            path = self.playlists.image_path(self.playlists.get(pid))
        except LookupError as exc:
            raise NotFound(str(exc)) from exc
        if path is None or not path.is_file():
            raise NotFound(f"playlist {pid} has no picture of its own")
        return path
