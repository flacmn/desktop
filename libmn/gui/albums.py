"""The music folder's albums: reading it, albums found new, colours chosen by hand, albums opened on their own, editing an album's tags and the "Also read" folders."""

from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from pathlib import Path, PurePosixPath

from .. import folders as music_folders
from .. import (
    health,
    library_index,
    paths,
    phonesync,
    retag,
    tagging,
    volumes,
)
from . import audio
from .errors import NotFound
from .jobs import Job

COLOUR = re.compile(r"#[0-9a-f]{6}")


_MBID = re.compile(r"[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}", re.I)


def mb_release_ref(text: str) -> str:
    """A MusicBrainz release ID from what was typed: the ID itself or a release's link
    (https://musicbrainz.org/release/<id>). A link to anything else is refused in words."""
    text = (text or "").strip()
    if "/" not in text and " " not in text and text:
        return text
    m = _MBID.search(text.split("/release/", 1)[1]) if "/release/" in text else None
    if not m:
        raise retag.RetagError(
            "that isn't a MusicBrainz release link or ID (a link looks like musicbrainz.org/release/…)"
        )
    return m.group(0).lower()


def _folder_id_of(key: str) -> str:
    """The "Also read" folder an album key is in ("@1a2b3c4d"), "" for the main folder's."""
    return music_folders.split(key)[0]


class Albums:
    """Mixed into App (service.py): the music folder and the albums in it; uses its settings, jobs, lock and broadcast."""

    def _ensure_library(self) -> None:
        if self.library is None and self.settings.library_path and self.settings.library_path.is_dir():
            try:
                self.library = self._scan_library(self.settings.library_path.resolve())
            except OSError:
                self.library = None

    def library_scan(self) -> dict:
        """Read the music folder again in the background (one read at a time); progress and a "library" event follow."""
        root = self._library()
        with self._lock:
            if self._scan_job:
                return {"job_id": self._scan_job}

            gen = self._library_gen

            def run(job: Job):
                try:
                    index = self._scan_library(root, progress=self.jobs.progress(job), cancel=job.cancelled)
                    with self._lock:
                        current = (
                            self.settings.library_path
                            and self.settings.library_path.resolve() == root
                            and gen == self._library_gen
                        )
                        if current:
                            self.library = index
                    if current:
                        self._note_added(root, index)
                    return {"albums": len(index.albums)}
                finally:
                    with self._lock:
                        if self._scan_job == job.id:  # not a newer read started after this one was stopped
                            self._scan_job = None
                    self.broadcast({"type": "library", "count": len(self.library.albums) if self.library else 0})

            self._scan_job = self.jobs.submit("library", f"read {root}", run).id
            return {"job_id": self._scan_job}

    ADDED_MAX = 200  # more new albums than this at once (a new drive, say) are taken as they are

    def _seen_path(self, root: Path) -> Path:
        s = self.settings
        return library_index.cache_path(
            root, (s.library_volume, s.library_volume_path) if s.library_volume else None, prefix="seen-"
        )

    def _read_seen(self, root: Path) -> dict | None:
        try:
            data = json.loads(self._seen_path(root).read_text(encoding="utf-8"))
            return {
                "folders": set(data.get("folders", [])),
                "added": list(data.get("added", [])),
                "roots": list(data.get("roots", [])),
            }
        except (OSError, ValueError, AttributeError):
            return None

    def _write_seen(self, root: Path, seen: dict) -> None:
        path = self._seen_path(root)
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_suffix(".tmp")
            tmp.write_text(
                json.dumps(
                    {"folders": sorted(seen["folders"]), "added": seen["added"], "roots": seen.get("roots", [])}
                ),
                encoding="utf-8",
            )
            tmp.replace(path)
        except OSError:
            pass

    def _note_added(self, root: Path, index) -> None:
        """Albums not in the last read of this library are checked now (offline) and, if anything needs fixing, kept
        to be said once. The first read of a library only remembers what is there."""
        folders = {a.folder for a in index.albums}
        with self._lock:
            seen = self._read_seen(root)
            if seen is None:
                self._write_seen(
                    root,
                    {
                        "folders": folders,
                        "added": [],
                        "roots": sorted({_folder_id_of(f) for f in folders if _folder_id_of(f)}),
                    },
                )
                return
            new = sorted(folders - seen["folders"])
            # an "Also read" folder seen for the first time is only remembered, as a new library is
            fresh = {f for f in new if _folder_id_of(f) and _folder_id_of(f) not in seen["roots"]}
            new = [f for f in new if f not in fresh]
            seen["roots"] = sorted({_folder_id_of(f) for f in folders if _folder_id_of(f)} | set(seen["roots"]))
            seen["folders"] = (seen["folders"] & folders) | set(new) | fresh
            seen["added"] = [x for x in seen["added"] if x["folder"] in folders]
        if not new:
            return self._write_seen(root, seen)
        entries = []
        for folder in new[: self.ADDED_MAX]:
            try:
                entries.append(health.check_one(root, folder))
            except (health.HealthError, OSError):
                pass
        with self._lock:
            if self.health_index is not None:
                done = {e.folder for e in entries}
                self.health_index.albums = [a for a in self.health_index.albums if a.folder not in done] + entries
                self.health_index.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
                health.mark_duplicates(self.health_index)
                self._save_health()
            else:
                self.album_checks.update({e.folder: e for e in entries})
            for e in entries:
                problems = health.brief(e, self.settings.quality_check)
                if problems:
                    seen["added"].append(
                        {"folder": e.folder, "album": e.album, "artist": e.artist, "problems": problems}
                    )
            self._write_seen(root, seen)
        if any(e.findings for e in entries):
            self.broadcast({"type": "added"})
            self.broadcast({"type": "health"})

    def library_added(self) -> dict:
        """New albums with something to fix, not yet dismissed: [{folder, album, artist, problems: [label]}]."""
        lib = self.settings.library_path
        seen = self._read_seen(lib.resolve()) if lib and lib.is_dir() else None
        return {"albums": seen["added"] if seen else []}

    # the one taken from its cover; "" goes back to the cover's
    def _colours_file(self) -> Path:
        return paths.data_dir() / "colours.json"

    def _chosen_colours(self) -> dict:
        try:
            data = json.loads(self._colours_file().read_text(encoding="utf-8"))
            albums = data.get("albums") if isinstance(data, dict) else None
            return {k: v for k, v in (albums or {}).items() if isinstance(v, str) and COLOUR.fullmatch(v)}
        except (OSError, ValueError):
            return {}

    def library_colour(self, folder: str, colour: str) -> dict:
        """Wash this album in `colour` ("#rrggbb"), or in its cover's again ("")."""
        colour = (colour or "").lower()
        if colour and not COLOUR.fullmatch(colour):
            raise ValueError(f"not a colour: {colour}")
        with self._lock:
            chosen = self._chosen_colours()
            if colour:
                chosen[folder] = colour
            else:
                chosen.pop(folder, None)
            path = self._colours_file()
            path.parent.mkdir(parents=True, exist_ok=True)
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(json.dumps({"version": 1, "albums": chosen}, indent=1), encoding="utf-8")
            os.replace(tmp, path)
        # a paired deck on the network learns of it now (the phone asks for its albums, colours with them, itself)
        self._colours_soon()
        return {"folder": folder, "colour": colour}

    def _colours_soon(self) -> None:
        """Send the chosen colours to the decks from one worker: clicks close together send once, and the list is read
        just before each post, so an older list never arrives last."""
        with self._colour_lock:
            self._colour_again = True
            if self._colour_worker is not None and self._colour_worker.is_alive():
                return

            def work():
                while True:
                    with self._colour_lock:
                        if not self._colour_again:
                            self._colour_worker = None
                            return
                        self._colour_again = False
                    self.deck_colours()

            self._colour_worker = threading.Thread(target=work, name="deck-colours", daemon=True)
            self._colour_worker.start()

    def _send_target(self, folder: str) -> str:
        """Where an album goes on a deck or in a copy, the same key its colour is sent under (`_colour_entries`)."""
        from .. import sendout

        e = next((a for a in (self.library.albums if self.library is not None else []) if a.folder == folder), None)
        return sendout.target(folder, e.artist, e.album) if e is not None else sendout.target(folder)

    def _colour_entries(self) -> list:
        """The colours chosen by hand, as a deck takes them (deck.py, flacmn-pi docs/receive-albums.md): the album's
        folder as it's sent to a deck, and its artist and title, which find it on the deck's own drive."""
        from .. import sendout

        known = {e.folder: e for e in (self.library.albums if self.library is not None else [])}
        out = []
        for folder, colour in self._chosen_colours().items():
            e = known.get(folder)
            artist, title = (e.artist, e.album) if e is not None else ("", "")
            out.append(
                {"album": sendout.target(folder, artist, title), "artist": artist, "title": title, "colour": colour}
            )
        return out

    def deck_colours(self, deck_id: str = "") -> dict:
        """Give the paired decks (or one) the colours chosen by hand. Never fails: a deck that's off, or too old to
        take colours, is skipped. -> {deck id: how many it kept, or None}."""
        from ..deck import client as deck

        self._ensure_library()
        entries, out = self._colour_entries(), {}
        for d in self.decks().all():
            if deck_id and d["id"] != deck_id:
                continue
            try:
                out[d["id"]] = self.decks().client(d["id"], timeout=6).colours(entries)
            except deck.DeckError:
                out[d["id"]] = None
        return out

    def library_played(self, path: str) -> dict:
        """A song played to its end on this computer, kept with the phone's plays for Most listened. `path` is the track relative to the music folder;
        a song from a folder opened on its own (an absolute path) isn't the library's and isn't kept."""
        path = (path or "").strip()
        if (
            not path
            or PurePosixPath(path).is_absolute()
            or Path(path).is_absolute()
            or ".." in PurePosixPath(path).parts
        ):
            return {"added": 0}
        return {"added": phonesync.Plays().add("this computer", [(path, int(time.time()))])}

    def library_added_dismiss(self, folders: list | None = None) -> dict:
        """Forget the notice for these albums (all when none are given): it is said only once."""
        root = self._library()
        with self._lock:
            seen = self._read_seen(root)
            if seen is not None:
                seen["added"] = [x for x in seen["added"] if folders is not None and x["folder"] not in folders]
                self._write_seen(root, seen)
        return self.library_added()

    def library_albums(self) -> dict:
        """The albums to choose from: any opened on their own first, then the music folder's. Never waits for a read
        of the music folder: the first call starts one, and a "library" event says when it is done."""
        lib = self.settings.library_path
        if self.library is None and lib and lib.is_dir() and not self._scan_job:
            self.library_scan()
        out = {
            "root": self.settings.library,
            "albums": [],
            "scanned": self.library is not None,
            "scanning": self._scan_job,
            "library_ok": bool(lib and lib.is_dir()),
        }
        if self.library is not None:
            out.update(self.library.to_dict())
        out["albums"] = [{**e.to_dict(), "opened": True} for e in self._opened_albums()] + out["albums"]
        chosen = self._chosen_colours()
        for a in out["albums"]:  # a colour chosen by hand stands over the cover's
            a["colour_auto"] = a.get("colour", "")
            a["colour"] = chosen.get(a["folder"], a["colour_auto"])
        # songs played on the phone, by album folder: an artist's row takes the colour of their most played album
        try:
            out["plays"] = phonesync.Plays().by_album()
        except (OSError, ValueError):
            out["plays"] = {}
        # what the quality check found (upscaled from 16-bit, made from an MP3...), for the album's quality word and
        # its page (qualityOf, qualityWord in ui.js)
        noted = self._noted_verdicts()
        for a in out["albums"]:
            q = noted.get(a["folder"])
            if q:
                a["verdict"], a["verdict_detail"] = q["verdict"], q.get("detail", "")
                a["verdict_cutoff_hz"] = q.get("cutoff_hz")
                a["verdict_codec"] = q.get("codec")  # "aac"/"vorbis" when its frame grid was found
        root = lib if lib and lib.is_dir() else None
        with self._lock:
            known = self._sources()
            for a in out["albums"]:
                if "pending" in (a.get("source") or {}):
                    hit = known.get(
                        a["folder"]
                        if a.get("opened") or root is None
                        else str(music_folders.join(root, a["folder"]).resolve())
                    )
                    a["source"] = hit["source"] if hit else {}
        return out

    def _opened_albums(self) -> list:
        out = []
        for path in self.settings.opened:
            folder = Path(path)
            if not folder.is_dir():
                continue
            entry = self._opened.get(path)
            if entry is None:
                files = library_index._audio_files(folder) or [
                    p
                    for p in folder.rglob("*")
                    if p.is_file() and p.suffix.lower() in library_index.AUDIO and not paths.is_hidden(p, folder)
                ]
                entry = library_index.read_album(folder.parent, folder, files)
                entry.folder = str(folder)
                self._opened[path] = entry
            out.append(entry)
        return out

    def open_album(self, path: str) -> dict:
        """Add one album folder to the list (remembered between launches), for an album outside the music folder or
        to start before the music folder has been read."""
        folder = Path(path).expanduser()
        if not folder.is_dir():
            raise ValueError(f"{path} is not a folder")
        folder = folder.resolve()
        if not any(p.suffix.lower() in library_index.AUDIO for p in folder.rglob("*") if p.is_file()):
            raise ValueError(f"{folder.name}: no audio files")
        key = str(folder)
        self.settings.opened = [key] + [p for p in self.settings.opened if p != key][:19]
        self.settings.save()
        self._opened.pop(key, None)
        entry = next(e for e in self._opened_albums() if e.folder == key)
        return {**entry.to_dict(), "opened": True}

    def _is_opened(self, folder: str) -> bool:
        return folder in self.settings.opened

    def _root_for(self, folder: str) -> Path | None:
        """The music folder an album's paths are relative to, or None for an album opened on its own."""
        return None if self._is_opened(folder) else self._library()

    def library_credits(self, folder: str) -> dict:
        """The album's credits, as kept beside it once it's matched to MusicBrainz:
        {"credits": [{"role", "people": [{"name", "mbid"}]}], "saved", "source"}, empty when there's no file."""
        root = self._library()
        path = music_folders.join(root, folder).resolve()
        if not music_folders.inside(root, folder, path) or not path.is_dir():
            raise NotFound(folder)
        from .. import creditsfile

        got = creditsfile.read(path) or {}
        return {"credits": got.get("credits") or [], "saved": got.get("saved", ""), "source": got.get("source", "")}

    def library_album(self, folder: str) -> dict:
        root = self._library()
        path = music_folders.join(root, folder).resolve()
        if not music_folders.inside(root, folder, path) or not path.is_dir():
            raise NotFound(folder)
        if not os.access(path, os.R_OK | os.X_OK):
            raise ValueError(f"{folder}: no permission to read it")
        base = music_folders.locate(root, folder)[0].resolve()
        files = library_index.album_files(path, base)  # the same songs as the list: not the albums in subfolders
        tracks = []
        for p in files:
            try:
                t = tagging.read_track(p)
            except Exception:  # one unreadable file must not hide the album
                t = {"format": p.suffix[1:].upper(), "error": "unreadable"}
            t["path"] = music_folders.key_of(root, p)
            if not t.get("title"):  # untagged (WAV, AIFF, a bare rip): "01 Song A.wav" -> "Song A"
                t["title"] = tagging.title_from_name(p.stem)
            if not t.get("track"):
                t["track"] = tagging.number_from_name(p.stem)[1] or 0
            tracks.append(t)
        # in the album's order (disc, then track number), not the files' names: "1 …", "10 …", "2 …" or names that
        # don't start with the number sort wrong as paths; songs without numbers keep their natural name order
        tracks.sort(key=lambda t: (t.get("disc") or 1, t.get("track") or 0, health.natural_key(t["path"])))
        cover = next(
            (
                music_folders.key_of(root, p)
                for p in tagging.cover_files(path)
                if p.stat().st_size and not health.image_check(p)[1]
            ),
            None,
        )  # not an empty or broken one
        return {
            "folder": folder,
            "tracks": tracks,
            "issues": tagging.validate(path, files),
            "cover": cover or next((t["path"] for t in tracks if t.get("has_art")), None),
        }

    def album_tags(self, folder: str) -> dict:
        """The album's tags as its files say, for the editor."""
        meta, skipped = retag.read_album(self._album_dir(folder))
        return {"folder": folder, "meta": meta.to_dict(), "skipped": skipped, "custom_tags": self.settings.custom_tags}

    def album_tags_musicbrainz(self, folder: str, artist: str = "", album: str = "") -> dict:
        """Search MusicBrainz for the album (a job): its releases, best first, scored on track count, lengths and names."""
        path = self._album_dir(folder)

        def run(job: Job):
            return {"folder": folder, "matches": [x.to_dict() for x in self._matches(path, artist, album)]}

        return {"job_id": self.jobs.submit("musicbrainz", f"MusicBrainz: {artist or folder} / {album}", run).id}

    def album_tags_preview(self, folder: str, draft: dict, release_id: str = "", only_empty: bool = False) -> dict:
        """What saving would change: the draft as it is, or with a MusicBrainz release applied to it first. A release
        may be typed as its link or ID ("I have this album"). With `only_empty`, every field the album's tags already
        fill is kept as it is."""
        old, _ = retag.read_album(self._album_dir(folder))
        new, warnings = retag.meta_from_dict(draft), []
        if release_id:
            new, warnings = retag.from_release(new, self.mb.release(mb_release_ref(release_id)))
        if only_empty:
            new = retag.only_empty(old, new)
        rows = retag.preview(old, new)
        rows += retag.unlisted(self._album_dir(folder), old, new, rows)  # every tag a save would write, said first
        return {
            "meta": new.to_dict(),
            "diff": rows,
            "warnings": warnings,
            "renames": retag.plan_renames(self._album_dir(folder), new),
            "ids_added": (bool(new.mb_releasegroup_id) and new.mb_releasegroup_id != old.mb_releasegroup_id)
            or (bool(new.mb_release_id) and new.mb_release_id != old.mb_release_id),
        }

    def album_tags_save(
        self, folder: str, draft: dict, rename: bool = False, kept: list | None = None, label: str = ""
    ) -> dict:
        """Write the draft (with the fields in `kept` left as the files have them), keeping what the files said before,
        so the save can be undone (`undo` in the result: its id, "" when nothing changed)."""
        self.jobs.guard("save tags")
        path = self._album_dir(folder)
        new = retag.meta_from_dict(draft)
        if kept:
            new = retag.keep_fields(retag.read_album(path)[0], new, kept)
        before, heads = {}, {}
        for t in new.tracks:
            try:
                before[t.source] = retag.snapshot(path / t.source)
            except Exception:  # write reports the file's trouble itself
                continue
            try:
                heads[t.source] = retag.head(path / t.source)  # so Undo gives the very bytes back (FLAC, MP3)
            except Exception:  # a file with no head just has no byte-exact Undo
                pass
        stood = self._verdict_standing(folder, path)
        result = retag.write(path, new, rename=rename, leave=retag.leave_from_kept(kept))
        self._resign_verdict(folder, path, stood)
        try:
            result["undo"] = retag.keep_for_undo(path, before, result, self._undo_base(), label, heads)
        except Exception as e:  # the files are written: say so, without an Undo
            print(f"couldn't keep the tags for undo in {path}: {e}", file=sys.stderr)
            result["undo"] = ""
        missed = [t.source for t in new.tracks if t.source not in before]
        if missed:
            result.setdefault("failures", []).append(
                f"{len(missed)} song{'s' if len(missed) != 1 else ''} can't be undone: {', '.join(missed[:3])}"
            )
        self._after_tags(folder, path)
        return result

    def _undo_base(self) -> Path:
        return paths.data_dir() / "tag-undo"

    def _after_tags(self, folder: str, path: Path) -> None:
        self.suggestions.pop(folder, None)
        self.library = None  # read the music folder again on next use
        self._opened.pop(str(path), None)
        if (self.health_index is not None and self.health_index.get(folder) is not None) or folder in self.album_checks:
            self._health_refresh(folder)
        self.broadcast({"type": "library", "changed": folder})

    def album_tags_last_undo(self, folder: str) -> dict:
        """The album's newest save that can be undone, if any."""
        return {"folder": folder, "undo": retag.last_undo(self._album_dir(folder), self._undo_base())}

    def album_tags_undo(self, folder: str, undo_id: str = "") -> dict:
        """Put the album's tags and file names back as they were before its newest save (or the one named)."""
        self.jobs.guard("undo tag changes")
        path = self._album_dir(folder)
        stood = self._verdict_standing(folder, path)
        out = retag.undo(path, self._undo_base(), undo_id)
        self._resign_verdict(folder, path, stood)
        self._after_tags(folder, path)
        return {**out, "undo": retag.last_undo(path, self._undo_base())}

    def library_file(self, rel: str) -> Path:
        """A file of an album (its cover, for the picker): relative to the music folder, or inside an opened album."""
        opened = [Path(p) for p in self.settings.opened]
        if Path(rel).is_absolute() and audio.inside(Path(rel), opened):
            return Path(rel).resolve()
        root = self._library()
        path = music_folders.join(root, rel)
        if not audio.inside(path, [music_folders.locate(root, rel)[0]]):
            raise NotFound(rel)
        return path.resolve()

    def _album_dir(self, folder: str) -> Path:
        if self._is_opened(folder):
            if not Path(folder).is_dir():
                raise NotFound(f"{folder} not found: drive not connected?")
            return Path(folder).resolve()
        root = self._library()
        path = music_folders.join(root, folder).resolve()
        if not music_folders.inside(root, folder, path) or not path.is_dir():
            if music_folders.is_added(folder) and not music_folders.locate(root, folder)[0].is_dir():
                raise NotFound(f"{folder}: drive not connected")
            raise NotFound(f"no album folder {folder!r} in the library")
        return path

    def _library(self) -> Path:
        lib = self.settings.library_path
        if lib is None:
            raise ValueError("choose a library folder in Settings first")
        if not lib.is_dir():
            raise ValueError(f"{lib} not found: drive or network share not connected?")
        return (
            lib.resolve()
        )  # resolved like every path compared with it (macOS /var is /private/var, symlinked folders)

    # The main folder is where filing, Organize files and Add music write; an added folder's files are never moved or renamed
    # (tags, covers and ReplayGain may be written there): its albums are
    # in Albums, Artists, search, Check library, Scan audio, playlists and Send Music, keyed "@<id>/Artist/Album".
    def _sync_added(self) -> None:
        music_folders.set_added({a["id"]: Path(a["path"]).expanduser() for a in self.settings.added_folders()})

    def _scan_library(self, root: Path, progress=None, cancel=None) -> library_index.LibraryIndex:
        """The main folder's albums, then each added folder's that is there, each read with its own cache."""
        index = library_index.scan(root, layout_only=True, progress=progress, cancel=cancel)
        unsorted = {}
        for a in self.settings.added_folders():
            base = music_folders.added().get(a["id"])
            if base is None or not base.is_dir():
                continue
            base = base.resolve()
            try:
                sub = library_index.scan(
                    base,
                    cache=library_index.cache_path(base, self._added_volume(a)),
                    layout_only=True,
                    progress=progress,
                    cancel=cancel,
                )
            except OSError:
                continue
            for e in sub.albums:
                e.folder = f"{a['id']}/{e.folder}"
            index.albums.extend(sub.albums)
            index.unreadable += [{**u, "folder": str(base / u["folder"])} for u in sub.unreadable]
            unsorted[a["id"]] = len(sub.unsorted)
        self._added_unsorted = unsorted
        index.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
        return index

    @staticmethod
    def _added_volume(a: dict) -> tuple | None:
        return (a.get("volume", ""), a.get("volume_path", "")) if a.get("volume") else None

    def _health_added(self, report, musicbrainz: bool, progress=None, cancel=None) -> None:
        """Check library over the added folders too, into the main folder's report (keys "@<id>/...")."""
        if report.stopped:
            return
        for a in self.settings.added_folders():
            base = music_folders.added().get(a["id"])
            if base is None or not base.is_dir():
                continue
            base = base.resolve()
            try:
                sub = health.scan(
                    base,
                    mb_client=self.mb,
                    search_untagged=musicbrainz,
                    progress=progress,
                    cancel=cancel,
                    cache=health.cache_path(base, self._added_volume(a)),
                )
            except OSError:
                continue
            for e in sub.albums:
                e.folder = f"{a['id']}/{e.folder}"
            report.albums.extend(sub.albums)
            report.total += sub.total
            report.stopped = report.stopped or sub.stopped
        report.albums.sort(key=lambda a: (a.artist.casefold(), a.year, a.album.casefold()))
        health.mark_duplicates(report)

    @staticmethod
    def _main_only(keys: list, what: str) -> None:
        if any(music_folders.is_added(k) for k in keys or []):
            raise ValueError(f"{what} works in the first music folder only")

    def music_folders(self) -> dict:
        """Settings › Music folders: the main folder and each "Also read" folder, whether it's there and how many of
        its folders aren't in Artist/Album (those aren't listed, and Organize files doesn't sort them)."""
        lib = self.settings.library_path
        counts: dict = {}
        for e in self.library.albums if self.library is not None else []:
            fid = _folder_id_of(e.folder)
            if fid:
                counts[fid] = counts.get(fid, 0) + 1
        also = []
        for a in self.settings.added_folders():
            path = music_folders.added().get(a["id"]) or Path(a["path"])
            also.append(
                {
                    "id": a["id"],
                    "path": str(path),
                    "connected": path.is_dir(),
                    "albums": counts.get(a["id"], 0) if self.library is not None else None,
                    "unsorted": self._added_unsorted.get(a["id"], 0),
                }
            )
        return {"main": {"path": self.settings.library, "connected": bool(lib and lib.is_dir())}, "also": also}

    def music_folder_add(self, path: str) -> dict:
        """Also read the albums in this folder (a NAS share, another drive, a second folder on this computer)."""
        p = Path(str(path or "")).expanduser()
        if not str(path or "").strip() or not p.is_dir():
            raise ValueError(f"Not a folder: {path}")
        p = p.resolve()
        lib = self.settings.library_path
        if lib is None:
            raise ValueError("Choose a music folder first")
        main = lib.resolve() if lib.is_dir() else lib
        if p == main or p.is_relative_to(main):
            raise ValueError("That folder is in your music folder already")
        if main.is_relative_to(p):
            raise ValueError("Your music folder is inside that folder")
        for a in self.settings.added_folders():
            q = music_folders.added().get(a["id"]) or Path(a["path"])
            q = q.resolve() if q.is_dir() else q
            if p == q or p.is_relative_to(q) or q.is_relative_to(p):
                raise ValueError("That folder is added already")
        vid, rel = volumes.volume_of(p)
        entry = {
            "id": music_folders.folder_id(p, (vid, rel) if vid else None),
            "path": str(p),
            "volume": vid,
            "volume_path": rel,
        }
        with self._lock:
            self.settings.also_read = [a for a in self.settings.added_folders() if a["id"] != entry["id"]] + [entry]
            self.settings.save()
            self._sync_added()
            self._added_seen.pop(entry["id"], None)
        self._library_changed()
        return self.music_folders()

    def music_folder_remove(self, folder_id: str) -> dict:
        """Stop reading an added folder. Nothing in it is touched; playlists keep its songs (shown missing) and find them
        again if it's added back (the same folder gets the same id)."""
        self._load_saved_health()  # the kept check, so its rows for this folder go too
        with self._lock:
            before = self.settings.added_folders()
            if not any(a["id"] == folder_id for a in before):
                raise NotFound(f"no added folder {folder_id!r}")
            self.settings.also_read = [a for a in before if a["id"] != folder_id]
            self.settings.save()
            self._sync_added()
            self._added_seen.pop(folder_id, None)
            self._added_content.pop(folder_id, None)
            mine = lambda f: _folder_id_of(f) == folder_id
            self.album_checks = {k: v for k, v in self.album_checks.items() if not mine(k)}
            if self.health_index is not None:
                self.health_index.albums = [a for a in self.health_index.albums if not mine(a.folder)]
                health.mark_duplicates(self.health_index)
                self._save_health()
        self._library_changed()
        self.broadcast({"type": "health"})
        return self.music_folders()

    def _library_changed(self) -> None:
        """The albums listed changed (a folder added, removed, plugged in or taken away): read them again."""
        with self._lock:
            self.library = None
            self._library_gen += 1
            if self._scan_job:
                self.jobs.cancel(self._scan_job)
                self._scan_job = None
        self.broadcast({"type": "library", "count": 0})
        self.broadcast({"type": "folders"})

    def _watch_added(self) -> None:
        """Each added folder: found again by its drive's ID at a new mount point, and read again when it comes or
        goes, or when albums are copied into it."""
        changed = False
        for a in self.settings.added_folders():
            path = Path(a["path"]).expanduser()
            present = path.is_dir()
            if not present and a.get("volume"):
                moved = volumes.find((a["volume"], a.get("volume_path", "")))
                if moved is not None and moved != path:
                    with self._lock:
                        a["path"] = str(moved)
                        self.settings.save()
                        self._sync_added()
                    path, present = moved, True
            was = self._added_seen.get(a["id"])
            self._added_seen[a["id"]] = present
            if was is not None and was != present:
                changed = True
            elif present and was:
                now = self._content(path)
                before = self._added_content.get(a["id"])
                self._added_content[a["id"]] = now
                if before is not None and before != now and now and self.library is not None:
                    changed = True
        if changed:
            self._library_changed()
