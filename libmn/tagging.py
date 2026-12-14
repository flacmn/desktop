"""Album metadata: propose it, compare it, write it, check it, and lay the files out for a player such as Volumio.

Volumio (MPD underneath) groups an album by its ALBUM and ALBUMARTIST tags, orders it by DISCNUMBER and TRACKNUMBER,
and shows embedded art or a cover.jpg/folder.jpg beside the files. So a saved album gets:

    <library>/<Album Artist>/<Album> (<Year>)/01 - Title.flac           single disc
    <library>/<Album Artist>/<Album> (<Year>)/1-01 - Title.flac         multi-disc, still one folder
                                             /cover.jpg

and every track carries ARTIST, ALBUMARTIST, ALBUM, TITLE, TRACKNUMBER/TRACKTOTAL, DISCNUMBER/DISCTOTAL, DATE, GENRE
(plus MusicBrainz IDs when matched) and an embedded front cover. Rip logs and cue sheets are left out by default: MPD
reads a .cue as a playlist, which makes the album show up twice.

Only metadata blocks are rewritten. A FLAC's audio frames are untouched, which `flac -t` confirms afterwards against
the audio MD5 in STREAMINFO.
"""

from __future__ import annotations

import io
import re
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path, PurePosixPath

from . import naming, tagfile
from .paths import is_hidden
from .names import clean_album_title, derive_names, folder_component

EMBED_MAX_PX = 1000  # embedded art: big enough for any player, small enough not to bloat every track
COVER_NAMES = ("cover.jpg", "cover.png", "folder.jpg", "folder.png", "front.jpg", "albumart.jpg")
DISC_DIR = re.compile(r"(?:^|[\s_\-(\[])(?:cd|disc|disk|dvd)\s*[-_.]?\s*(\d{1,2})\b", re.I)
DISC_TRACK = re.compile(r"^\s*(\d{1,2})[-.](\d{1,3})(?=[\s._\-)])[\s._\-)]*")
PLAIN_TRACK = re.compile(r"^\s*(\d{1,3})(?=[\s._\-)])[\s._\-)]*")
NUMBER = re.compile(r"^\s*(\d+)\s*(?:/\s*(\d+))?")
AUDIO_EXTS = (".flac", ".mp3", ".m4a", ".ogg", ".opus")  # the formats whose tags are read, checked and edited
READ_EXTS = AUDIO_EXTS + (".wav", ".aiff", ".aif", ".wv", ".ape")  # read (for sorting and showing), not edited
VORBIS = (".flac", ".ogg", ".opus")  # tagged with Vorbis comments


@dataclass
class TrackMeta:
    source: str  # the archive.org file name this track comes from (the key while saving)
    title: str = ""
    track: int = 0
    disc: int = 1
    artist: str = ""  # track artist; empty means the album artist
    length: float | None = None
    mb_track_id: str = ""
    mb_recording_id: str = ""
    composer: str = ""  # COMPOSER; several as "A; B" (MULTI)


@dataclass
class AlbumMeta:
    albumartist: str = ""
    album: str = ""
    date: str = ""  # "1959" or "1959-08-17"
    genre: str = ""
    label: str = ""
    catalog: str = ""
    mb_release_id: str = ""
    mb_releasegroup_id: str = ""
    mb_albumartist_id: str = ""
    source_url: str = ""  # the archive.org item it was saved from (IAFLAC_SOURCE), for finding its scans later
    releasetype: str = ""  # "album", "single", "ep" or "compilation" (RELEASETYPE); "" is an album
    originaldate: str = ""  # ORIGINALDATE: the first release of the album, when DATE is this pressing's
    compilation: str = ""  # "1": part of a compilation (COMPILATION, ID3 TCMP, MP4 cpil); "" not
    comment: str = ""  # COMMENT (ID3: the COMM frame with no description)
    custom: dict = field(default_factory=dict)  # Settings › Custom tags' values for the album, {KEY: value}:
    # only the keys given are written ("" removes one); customtags.py
    tracks: list = field(default_factory=list)  # [TrackMeta]
    sources: dict = field(
        default_factory=dict
    )  # field -> where the value came from ("tags", "archive.org", "musicbrainz", "you")

    @property
    def year(self) -> str:
        m = re.match(r"\d{4}", self.date or "")
        return m.group(0) if m else ""

    @property
    def disctotal(self) -> int:
        return max((t.disc for t in self.tracks), default=1)

    def tracktotal(self, disc: int) -> int:
        return sum(1 for t in self.tracks if t.disc == disc)

    def to_dict(self) -> dict:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict) -> AlbumMeta:
        data = dict(data)
        tracks = [TrackMeta(**t) for t in data.pop("tracks", [])]
        known = {k: v for k, v in data.items() if k in cls.__dataclass_fields__}
        return cls(**known, tracks=tracks)


# ---- proposing tags from what archive.org and the files say ---------------------------------------------------


def parse_number(value) -> tuple:
    """'3/12' -> (3, 12), '07' -> (7, 0), anything else -> (0, 0)."""
    m = NUMBER.match(str(value or ""))
    return (int(m.group(1)), int(m.group(2) or 0)) if m else (0, 0)


def number_from_name(name: str) -> tuple:
    """(disc, track) from an archive file path: 'CD2/03 Song.flac' -> (2, 3), '1-05 Song.flac' -> (1, 5)."""
    path = PurePosixPath(name)
    disc = 0
    for part in path.parts[:-1]:
        m = DISC_DIR.search(part)
        if m:
            disc = int(m.group(1))
    m = DISC_TRACK.match(path.stem)
    if m:
        return disc or int(m.group(1)), int(m.group(2))
    m = PLAIN_TRACK.match(path.stem)
    return disc, int(m.group(1)) if m else 0


def title_from_name(name: str, artist: str = "") -> str:
    stem = PurePosixPath(name).stem
    m = DISC_TRACK.match(stem) or PLAIN_TRACK.match(stem)
    rest = stem[m.end() :] if m else stem
    rest = re.sub(r"^[\s.\-_)]+", "", rest)
    if artist and rest.casefold().startswith(f"{artist} - ".casefold()):
        rest = rest[len(artist) + 3 :]
    return re.sub(r"[_]+", " ", rest).strip() or stem


def _first(*values) -> str:
    return next((str(v).strip() for v in values if v not in (None, "") and str(v).strip()), "")


def from_candidate(cand) -> AlbumMeta:
    """The best guess at an album's tags before anything is downloaded: the FLAC tags the header probes read, then
    archive.org's per-file fields, then the file names; album-level names as `names.derive_names` files them."""
    item = cand.item
    st = cand.stats
    nm = derive_names(item.title, item.creator, st.tag_artist if st else "", st.tag_album if st else "")
    meta = AlbumMeta(albumartist=nm.artist, album=nm.album, date=str(item.year or ""), source_url=item.url)
    meta.sources = {"albumartist": nm.source, "album": nm.source, "date": "archive.org" if item.year else ""}
    probes = getattr(cand, "probes", {}) or {}
    genres, dates = [], []
    files = item.flacs
    for f in files:
        tags = getattr(probes.get(f.name), "tags", {}) or {}
        disc_n, track_n = number_from_name(f.name)
        t_track, _ = parse_number(tags.get("TRACKNUMBER") or f.tags.get("track"))
        t_disc, _ = parse_number(tags.get("DISCNUMBER") or f.tags.get("disc"))
        title = _first(tags.get("TITLE"), f.tags.get("title")) or title_from_name(f.name, meta.albumartist)
        artist = _first(tags.get("ARTIST"), f.tags.get("artist"), f.tags.get("creator"))
        meta.tracks.append(
            TrackMeta(
                source=f.name,
                title=title,
                track=t_track or track_n,
                disc=t_disc or disc_n or 1,
                artist="" if artist.casefold() == meta.albumartist.casefold() else artist,
                length=f.length,
            )
        )
        if tags.get("GENRE") or f.tags.get("genre"):
            genres.append(_first(tags.get("GENRE"), f.tags.get("genre")))
        if tags.get("DATE"):
            dates.append(tags["DATE"])
    if dates and not meta.date:
        meta.date, meta.sources["date"] = max(set(dates), key=dates.count), "tags"
    if genres:
        meta.genre, meta.sources["genre"] = max(set(genres), key=genres.count), "tags"
    renumber(meta)
    return meta


def renumber(meta: AlbumMeta) -> None:
    """Fill in missing or clashing track numbers from the file order, disc by disc; drop an empty disc 0."""
    for t in meta.tracks:
        t.disc = t.disc or 1
    for disc in sorted({t.disc for t in meta.tracks}):
        on_disc = [t for t in meta.tracks if t.disc == disc]
        numbers = [t.track for t in on_disc]
        if 0 in numbers or len(set(numbers)) != len(numbers):
            for i, t in enumerate(on_disc, 1):
                t.track = i
    discs = sorted({t.disc for t in meta.tracks})
    if discs and discs != list(range(1, len(discs) + 1)):  # e.g. only "CD2" was named: renumber 1..n
        remap = {d: i for i, d in enumerate(discs, 1)}
        for t in meta.tracks:
            t.disc = remap[t.disc]
    meta.tracks.sort(key=lambda t: (t.disc, t.track))


# ---- layout ------------------------------------------------------------------------------------------------------

FOLDER_MARK = {"single": "[Single]", "ep": "[EP]"}  # so a single never shares a folder with its album


def album_folder_name(meta: AlbumMeta) -> str:
    """The folder a rip, a transfer or a filed album goes in, in the layout chosen in Settings (naming.py): its year
    where the layout puts it (none on a compilation: it grows over the years), and always " [Single]"/" [EP]"."""
    album = clean_album_title(meta.album) or meta.album
    compilation = (meta.releasetype or "").lower() == "compilation"
    year = "" if compilation or album.endswith(f"({meta.year})") else meta.year
    name = naming.place_year(album, year)
    mark = FOLDER_MARK.get((meta.releasetype or "").lower())
    if mark and not name.endswith(mark):
        name = f"{name} {mark}"
    return folder_component(name)


def album_folder(library: Path, meta: AlbumMeta) -> Path:
    artist, album = folder_component(meta.albumartist), album_folder_name(meta)
    if not artist or not album:
        raise ValueError(f"cannot make folder names from {meta.albumartist!r} / {meta.album!r}")
    return library / artist / album


def track_filename(meta: AlbumMeta, t: TrackMeta, ext: str) -> str:
    """ "01 - Title.flac", or as the song layout chosen in Settings says (naming.py)."""
    number = f"{t.disc}-{t.track:02d}" if meta.disctotal > 1 else f"{t.track:02d}"
    title = folder_component(t.title) or "Track"
    artist = folder_component(getattr(t, "artist", "") or meta.albumartist or "")
    return naming.song_name(number, title, artist) + ext.lower()


def planned_names(meta: AlbumMeta, ext_of: dict) -> dict:
    """{source: final file name}; names are made unique so two tracks can never collide."""
    out, seen = {}, set()
    for t in meta.tracks:
        name = track_filename(meta, t, ext_of.get(t.source, PurePosixPath(t.source).suffix or ".flac"))
        base, n = name, 2
        while name.casefold() in seen:
            stem, dot, ext = base.rpartition(".")
            name = f"{stem} ({n}).{ext}"
            n += 1
        seen.add(name.casefold())
        out[t.source] = name
    return out


# ---- writing ----------------------------------------------------------------------------------------------------


def vorbis_tags(meta: AlbumMeta, t: TrackMeta) -> dict:
    tags = {
        "TITLE": t.title,
        "ARTIST": t.artist or meta.albumartist,
        "ALBUMARTIST": meta.albumartist,
        "ALBUM": meta.album,
        "TRACKNUMBER": str(t.track),
        "TRACKTOTAL": str(meta.tracktotal(t.disc)),
        "DISCNUMBER": str(t.disc),
        "DISCTOTAL": str(meta.disctotal),
        "DATE": meta.date,
        "GENRE": meta.genre,
        "LABEL": meta.label,
        "CATALOGNUMBER": meta.catalog,
        "MUSICBRAINZ_ALBUMID": meta.mb_release_id,
        "MUSICBRAINZ_RELEASEGROUPID": meta.mb_releasegroup_id,
        "MUSICBRAINZ_ALBUMARTISTID": meta.mb_albumartist_id,
        "MUSICBRAINZ_RELEASETRACKID": t.mb_track_id,
        "MUSICBRAINZ_TRACKID": t.mb_recording_id,
        "IAFLAC_SOURCE": meta.source_url,
    }
    return {k: split_values(k, v) if k in MULTI else v for k, v in tags.items() if v}


MANAGED = (
    "TITLE",
    "ARTIST",
    "ALBUMARTIST",
    "ALBUM ARTIST",
    "ALBUM",
    "TRACKNUMBER",
    "TRACKTOTAL",
    "TOTALTRACKS",
    "DISCNUMBER",
    "DISCTOTAL",
    "TOTALDISCS",
    "DATE",
    "YEAR",
    "GENRE",
    "LABEL",
    "CATALOGNUMBER",
    "MUSICBRAINZ_ALBUMID",
    "MUSICBRAINZ_RELEASEGROUPID",
    "MUSICBRAINZ_ALBUMARTISTID",
    "MUSICBRAINZ_RELEASETRACKID",
    "MUSICBRAINZ_TRACKID",
    "IAFLAC_SOURCE",
)
# what Edit tags manages (retag.py): MANAGED and the fields added to it. A writer replaces only the keys
# it is told it owns, so a rip or download written with MANAGED (`apply`) keeps a source's comment or composer.
EDITED = MANAGED + ("ORIGINALDATE", "COMPILATION", "COMMENT", "COMPOSER")
# the tags of Settings › Custom tags (customtags.py; owner, 2026-12-09), set by the app from its settings: each a
# Vorbis comment of that name, an MP3's TXXX frame and an M4A's "----:com.apple.iTunes:" item. Edit tags manages them
# with EDITED (`edited`).
CUSTOM: tuple = ()


def set_custom(keys) -> None:
    global CUSTOM
    CUSTOM = tuple(k for k in dict.fromkeys(keys or ()) if k and k not in EDITED)


def edited() -> tuple:
    """What Edit tags manages now: EDITED and the custom tags."""
    return EDITED + CUSTOM


def _id3_frame(key: str):
    """The ID3 frame a tag is written to; a custom tag's (one not in EDITED) is a TXXX of its name; None: none."""
    return ID3_KEYS.get(key) or (None if key in EDITED else f"TXXX:{key}")


def _mp4_atom(key: str):
    if key in MP4_ATOMS:
        return MP4_ATOMS[key]
    if key in MP4_FREE:
        return FREE + MP4_FREE[key]
    return None if key in EDITED else FREE + key


# tags that hold several values, shown and typed as one line, "Jazz; Soul", and written as separate values
MULTI = ("GENRE", "COMPOSER")
SEP = "; "


def split_values(key: str, value) -> list:
    """The values a field's text stands for: "Jazz; Soul" is two genres; any other field is its one value."""
    if isinstance(value, (list, tuple)):
        return [str(v) for v in value]
    value = str(value or "")
    if key.upper() in MULTI:
        return [v.strip() for v in value.split(";") if v.strip()]
    return [value] if value else []


def shown(key: str, values) -> str:
    """How a tag's values read in the editor: several genres or composers as "A; B", COMPILATION as "1" or "", any
    other tag its first value (a second ARTIST is kept by `retag` as long as the first isn't changed)."""
    values = [values] if isinstance(values, str) else list(values or [])
    key = key.upper()
    if key in MULTI:
        return SEP.join(v for v in values if v)
    if key == "COMPILATION":
        return "1" if values and values[0].strip() not in ("", "0") else ""
    return values[0] if values else ""


def _vals(value) -> list:
    """A writer's value as a list: a string (older callers, undo records) or a list of strings."""
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def _one(value) -> str:
    v = _vals(value)
    return v[0] if v else ""


# Vorbis name -> ID3 frame key: text frames, TXXX by description, UFID by owner, COMM with no description
ID3_KEYS = {
    "TITLE": "TIT2",
    "ARTIST": "TPE1",
    "ALBUMARTIST": "TPE2",
    "ALBUM": "TALB",
    "DATE": "TDRC",
    "GENRE": "TCON",
    "LABEL": "TPUB",
    "ORIGINALDATE": "TDOR",
    "COMPILATION": "TCMP",
    "COMPOSER": "TCOM",
    "COMMENT": "COMM:",
    "CATALOGNUMBER": "TXXX:CATALOGNUMBER",
    "MUSICBRAINZ_ALBUMID": "TXXX:MusicBrainz Album Id",
    "MUSICBRAINZ_RELEASEGROUPID": "TXXX:MusicBrainz Release Group Id",
    "MUSICBRAINZ_ALBUMARTISTID": "TXXX:MusicBrainz Album Artist Id",
    "MUSICBRAINZ_RELEASETRACKID": "TXXX:MusicBrainz Release Track Id",
    "MUSICBRAINZ_TRACKID": "UFID:http://musicbrainz.org",
    "IAFLAC_SOURCE": "TXXX:IAFLAC_SOURCE",
}


def prepare_cover(data: bytes, max_px: int = EMBED_MAX_PX) -> tuple:
    """(jpeg or png bytes, mime, width, height) scaled down to max_px on the long side for embedding."""
    from PIL import Image

    img = Image.open(io.BytesIO(data))
    img.load()
    if max(img.size) > max_px:
        img.thumbnail((max_px, max_px))
    else:
        mime = Image.MIME.get(img.format, "")
        if mime in ("image/jpeg", "image/png"):
            return data, mime, img.width, img.height
    out = io.BytesIO()
    img.convert("RGB").save(out, "JPEG", quality=90)
    return out.getvalue(), "image/jpeg", img.width, img.height


def write_flac(path: Path, tags: dict, cover: tuple | None = None, keys: tuple = MANAGED) -> None:
    """`tags`: {KEY: a value or a list of values}, written as they are (several values stay several comments). The
    keys in `keys` the dict hasn't are removed; every other tag is kept."""
    audio = tagfile.FlacFile(path)  # only metadata blocks change; STREAMINFO and audio frames are kept
    for key in keys:
        del audio[key]
    for k, v in tags.items():
        if _vals(v):
            audio[k] = _vals(v)
    if cover is not None:
        data, mime, width, height = cover
        audio.clear_pictures()
        audio.add_picture(tagfile.Picture(data, mime, 3, "Front cover", width, height, 24))
    audio.save()


def write_ogg(path: Path, tags: dict, cover: tuple | None = None, keys: tuple = MANAGED) -> None:
    """Ogg Vorbis (.ogg) and Opus (.opus): Vorbis comments, as FLAC's; a cover as a METADATA_BLOCK_PICTURE."""
    audio = tagfile.OggFile(path)  # only the comment header changes; the audio pages are kept
    for key in keys:
        del audio[key]
    for k, v in tags.items():
        if _vals(v):
            audio[k] = _vals(v)
    if cover is not None:
        data, mime, width, height = cover
        audio.clear_pictures()
        audio.add_picture(tagfile.Picture(data, mime, 3, "Front cover", width, height, 24))
    audio.save()


def write_mp3(path: Path, tags: dict, cover: tuple | None = None, keys: tuple = MANAGED) -> None:
    """ID3v2.4: several values of a text frame null-separated in it (two genres stay two); the comment a COMM frame with
    no description (iTunes' own COMM frames are kept); the recording ID a UFID frame, as Picard writes them."""
    id3 = tagfile.ID3(path)
    owned = {k for k in keys if _id3_frame(k)}
    for key in owned:
        id3.delall(_id3_frame(key))
    if "MUSICBRAINZ_TRACKID" in owned:
        id3.delall("TXXX:MusicBrainz Track Id")
    if "TRACKNUMBER" in keys:
        id3.delall("TRCK")
    if "DISCNUMBER" in keys:
        id3.delall("TPOS")
    for key in owned:
        values = _vals(tags.get(key))
        if not values:
            continue
        frame = _id3_frame(key)
        if frame.startswith("TXXX:"):
            id3.add(tagfile.txxx_frame(frame[5:], values))
        elif frame.startswith("UFID:"):
            id3.add(tagfile.ufid_frame(frame[5:], values[0]))
        elif frame == "COMM:":
            id3.add(tagfile.comm_frame(values[0]))
        else:
            id3.add(tagfile.text_frame(frame, values))
    if "TRACKNUMBER" in keys and _one(tags.get("TRACKNUMBER")):
        id3.add(tagfile.text_frame("TRCK", f"{_one(tags['TRACKNUMBER'])}/{_one(tags.get('TRACKTOTAL'))}".rstrip("/")))
    if "DISCNUMBER" in keys and _one(tags.get("DISCNUMBER")):
        id3.add(tagfile.text_frame("TPOS", f"{_one(tags['DISCNUMBER'])}/{_one(tags.get('DISCTOTAL'))}".rstrip("/")))
    if cover is not None:
        id3.delall("APIC")
        id3.add(tagfile.apic_frame(cover[0], cover[1]))
    id3.save(path)


# MP4 (.m4a) atoms: the plain ones iTunes uses, and freeform "----:com.apple.iTunes:..." ones for the rest (as Picard writes)
MP4_ATOMS = {
    "TITLE": "\xa9nam",
    "ARTIST": "\xa9ART",
    "ALBUMARTIST": "aART",
    "ALBUM": "\xa9alb",
    "DATE": "\xa9day",
    "GENRE": "\xa9gen",
    "COMPOSER": "\xa9wrt",
    "COMMENT": "\xa9cmt",
}
MP4_FREE = {
    "MUSICBRAINZ_ALBUMID": "MusicBrainz Album Id",
    "MUSICBRAINZ_RELEASEGROUPID": "MusicBrainz Release Group Id",
    "MUSICBRAINZ_ALBUMARTISTID": "MusicBrainz Album Artist Id",
    "MUSICBRAINZ_TRACKID": "MusicBrainz Track Id",
    "MUSICBRAINZ_RELEASETRACKID": "MusicBrainz Release Track Id",
    "LABEL": "LABEL",
    "CATALOGNUMBER": "CATALOGNUMBER",
    "IAFLAC_SOURCE": "IAFLAC_SOURCE",
    "ORIGINALDATE": "ORIGINALDATE",
}
FREE = "----:com.apple.iTunes:"


def write_m4a(path: Path, tags: dict, cover: tuple | None = None, keys: tuple = MANAGED) -> None:
    """iTunes atoms; several values of one are several data atoms in its item (two genres stay two)."""
    audio = tagfile.Mp4File(path)  # only the metadata atoms change; the audio is kept
    atoms = {k: a for k, a in MP4_ATOMS.items() if k in keys}
    free = {k: _mp4_atom(k) for k in keys if k not in MP4_ATOMS and _mp4_atom(k)}
    for atom in [*atoms.values(), *free.values()]:
        audio.remove(atom)
    if "TRACKNUMBER" in keys:
        audio.remove("trkn")
    if "DISCNUMBER" in keys:
        audio.remove("disk")
    for key, atom in {**atoms, **free}.items():
        if _vals(tags.get(key)):
            audio.set_text(atom, _vals(tags[key]))
    if "COMPILATION" in keys:
        audio.remove("cpil")
        if _vals(tags.get("COMPILATION")):
            audio.set_flag("cpil", shown("COMPILATION", tags["COMPILATION"]) == "1")
    num = lambda v: int(_one(v)) if _one(v).isdigit() else 0
    if "TRACKNUMBER" in keys and _one(tags.get("TRACKNUMBER")):
        audio.set_pair("trkn", num(tags["TRACKNUMBER"]), num(tags.get("TRACKTOTAL")))
    if "DISCNUMBER" in keys and _one(tags.get("DISCNUMBER")):
        audio.set_pair("disk", num(tags["DISCNUMBER"]), num(tags.get("DISCTOTAL")))
    if cover is not None:
        audio.set_cover(cover[0], cover[1])
    audio.save()


def file_tags(path: Path, keys: tuple = EDITED) -> dict:
    """{KEY: [values]} of the tags in `keys` one file has, by their Vorbis names, every value kept (two GENREs, an ID3
    frame's null-separated values, an MP4 item's data atoms): what `retag` writes back for a tag that isn't changed."""
    path = Path(path)
    suffix = path.suffix.lower()
    out: dict = {}
    if suffix in VORBIS:
        f = tagfile.FlacFile(path) if suffix == ".flac" else tagfile.OggFile(path)
        return {k: list(v) for k, v in f.tags.items() if k in keys and v}
    if suffix == ".mp3":
        id3 = tagfile.ID3(path)

        def texts(frame_key):
            values = []
            for fr in id3.getall(frame_key):
                vals = fr.text
                values += [_undo_mojibake(v) for v in vals] if fr.body[:1] == b"\x00" else vals
            return values

        for key, frame in [*ID3_KEYS.items(), *((k, f"TXXX:{k}") for k in keys if k not in ID3_KEYS and _id3_frame(k))]:
            if key not in keys:
                continue
            if frame.startswith("UFID:"):
                values = [_ufid(id3)] if _ufid(id3) else texts("TXXX:MusicBrainz Track Id")
            elif frame == "COMM:":
                values = [tagfile.comm_text(fr) for fr in id3.getall("COMM:")]
            else:
                values = texts(frame)
            if [v for v in values if v]:
                out[key] = values
        for frame, num_key, total_key in (("TRCK", "TRACKNUMBER", "TRACKTOTAL"), ("TPOS", "DISCNUMBER", "DISCTOTAL")):
            n, total = parse_number((texts(frame) or [""])[0])
            if n and num_key in keys:
                out[num_key] = [str(n)]
            if total and total_key in keys:
                out[total_key] = [str(total)]
        return out
    if suffix == ".m4a":
        mp4 = tagfile.Mp4File(path)
        for key, atom in [
            *MP4_ATOMS.items(),
            *((k, FREE + n) for k, n in MP4_FREE.items()),
            *((k, FREE + k) for k in keys if k not in MP4_ATOMS and k not in MP4_FREE and _mp4_atom(k)),
        ]:
            if key in keys and mp4.texts(atom):
                out[key] = mp4.texts(atom)
        for atom, num_key, total_key in (("trkn", "TRACKNUMBER", "TRACKTOTAL"), ("disk", "DISCNUMBER", "DISCTOTAL")):
            n, total = mp4.pair(atom)
            if n and num_key in keys:
                out[num_key] = [str(n)]
            if total and total_key in keys:
                out[total_key] = [str(total)]
        if "COMPILATION" in keys and mp4.flag("cpil") is not None:
            out["COMPILATION"] = ["1" if mp4.flag("cpil") else "0"]
        return out
    raise ValueError(f"cannot tag {path.name}: only FLAC, MP3, M4A, OGG and Opus")


def write_track(path: Path, meta: AlbumMeta, t: TrackMeta, cover: tuple | None = None) -> None:
    tags = vorbis_tags(meta, t)
    if path.suffix.lower() == ".flac":
        write_flac(path, tags, cover)
    elif path.suffix.lower() == ".mp3":
        write_mp3(path, tags, cover)
    elif path.suffix.lower() == ".m4a":
        write_m4a(path, tags, cover)
    elif path.suffix.lower() in (".ogg", ".opus"):
        write_ogg(path, tags, cover)
    else:
        raise ValueError(f"cannot tag {path.name}: only FLAC, MP3, M4A, OGG and Opus")


@dataclass
class ApplyResult:
    files: list = field(default_factory=list)  # final paths, in track order
    renamed: dict = field(default_factory=dict)  # old name -> new name
    cover: Path | None = None
    problems: list = field(default_factory=list)


def apply(
    folder: Path,
    meta: AlbumMeta,
    paths: dict,
    cover: bytes | None = None,
    *,
    write_cover_file: bool = True,
    embed: bool = True,
    verify=None,
) -> ApplyResult:
    """Tag every track and rename it into the layout, inside `folder`. paths: {source: current Path}.
    `verify(path) -> (ok, message)` re-checks a FLAC after tagging (download.flac_test); a failure is reported.
    Tracks move from any subfolder (Disc 1/, CD2/) into the album folder; emptied subfolders are removed."""
    res = ApplyResult()
    prepared = None
    if cover:
        try:
            prepared = prepare_cover(cover)
        except Exception as exc:  # a broken image must not stop the album
            res.problems.append(f"cover art could not be read ({type(exc).__name__}); saved without it")
    ext_of = {t.source: paths[t.source].suffix for t in meta.tracks if t.source in paths}
    finals = planned_names(meta, ext_of)
    moves = []
    for t in meta.tracks:
        src = paths.get(t.source)
        if src is None or not src.exists():
            res.problems.append(f"{t.source}: file missing, not tagged")
            continue
        write_track(src, meta, t, prepared if embed else None)
        if verify is not None and src.suffix.lower() == ".flac":
            ok, msg = verify(src)
            if ok is False:
                res.problems.append(f"{src.name}: fails flac -t after tagging ({msg})")
        moves.append((src, folder / finals[t.source]))
    # two-step rename so a track can take a name another track still has
    staged = []
    for i, (src, dst) in enumerate(moves):
        tmp = src.with_name(f".libmn-rename-{i}{src.suffix}")
        src.replace(tmp)
        staged.append((src, tmp, dst))
    for src, tmp, dst in staged:
        dst.parent.mkdir(parents=True, exist_ok=True)
        tmp.replace(dst)
        res.files.append(dst)
        if src.resolve() != dst.resolve():
            res.renamed[str(src.resolve().relative_to(folder.resolve())).replace("\\", "/")] = dst.name
    if cover and write_cover_file:
        target = folder / "cover.jpg"
        try:
            from PIL import Image

            img = Image.open(io.BytesIO(cover))
            if img.format == "JPEG":
                target.write_bytes(cover)
            else:
                buf = io.BytesIO()
                img.convert("RGB").save(buf, "JPEG", quality=92)
                target.write_bytes(buf.getvalue())
            res.cover = target
        except Exception as exc:
            res.problems.append(f"cover.jpg not written ({type(exc).__name__})")
    for d in sorted((p for p in folder.rglob("*") if p.is_dir()), key=lambda p: -len(p.parts)):
        try:
            d.rmdir()  # only succeeds when empty
        except OSError:
            pass
    return res


# ---- reading and checking ----------------------------------------------------------------------------------------

# a song has ReplayGain when it has an album gain: the test loudness.has_gain uses to skip an album, so a song with a
# track gain alone is on No ReplayGain and Even loudness fixes it
RG_KEYS = {"REPLAYGAIN_ALBUM_GAIN"}


def _replaygain(audio) -> bool | None:
    """Whether the file carries a ReplayGain album gain: Vorbis comments, an MP3's TXXX frames, an M4A's iTunes
    freeform items, in any case (Even loudness writes them, loudness.py); None for a format without tags."""
    if isinstance(audio, (tagfile.FlacFile, tagfile.OggFile)):
        return any(k.upper() in RG_KEYS for k in audio.tags)
    if isinstance(audio, tagfile.ID3):
        return any(fr.id == "TXXX" and str(getattr(fr, "desc", "")).upper() in RG_KEYS for fr in audio.frames)
    if isinstance(audio, tagfile.Mp4File):
        return any(item.key.startswith(FREE) and item.key[len(FREE) :].upper() in RG_KEYS for item in audio.items)
    return None


def _flag(value) -> bool:
    """A compilation flag's value (COMPILATION, TCMP): "1", "true" or "yes"."""
    return str(value or "").strip().lower() in ("1", "true", "yes")


_KEPT: dict = {}  # path -> ((size, mtime_ns), tags): a USB drive's files are read once a session for Send's sizes
_KEPT_LOCK = threading.Lock()


def read_track_kept(path: Path) -> dict:
    """read_track, kept while the file's size and modified time stay the same (a file it can't read isn't kept)."""
    try:
        st = path.stat()
        key = (st.st_size, st.st_mtime_ns)
    except OSError:
        key = None
    with _KEPT_LOCK:
        hit = _KEPT.get(str(path))
    if key is not None and hit and hit[0] == key:
        return dict(hit[1])
    t = read_track(path)
    if key is not None and not t.get("error"):
        with _KEPT_LOCK:
            _KEPT[str(path)] = (key, dict(t))
    return t


def read_track(path: Path) -> dict:
    """Normalised tags of one file: {"title", "artist", "albumartist", "album", "track", "tracktotal", "disc",
    "disctotal", "date", "genre", "has_art", "format", "bits", "rate", "kbps", "length"}, plus the MusicBrainz IDs
    (release, release group, recording and release track) when the file carries them, and "compilation" when a
    song is flagged as on one (COMPILATION, TCMP, cpil)."""
    out = {"path": str(path), "has_art": False, "format": path.suffix.lower().lstrip(".").upper()}
    suffix = path.suffix.lower()
    try:
        with open(path, "rb") as fh:
            head = fh.read(12)
    except OSError as exc:  # no permission, a dangling link, a drive pulled out
        out["error"] = f"can't be opened ({exc.strerror or type(exc).__name__})".lower()
        return out
    if not head:
        out["error"] = "an empty file (0 bytes)"
        return out
    try:
        if suffix == ".flac":
            audio = tagfile.FlacFile(path)
        elif suffix == ".mp3":
            audio = tagfile.ID3(path)
        elif suffix in (".m4a", ".mp4", ".m4b"):
            audio = tagfile.Mp4File(path)
        elif suffix in (".ogg", ".opus"):
            audio = tagfile.OggFile(path)
        else:
            audio = None
        info = tagfile.audio_info(path)
    except (tagfile.TagError, OSError, ValueError) as exc:  # e.g. the name says .flac, the bytes don't
        out["error"] = _unreadable(out["format"], head, exc)
        return out
    out["length"] = round(info.length or 0, 2)
    out["rate"] = info.sample_rate
    out["bits"] = info.bits
    out["kbps"] = round((info.bitrate or 0) / 1000)
    rg = _replaygain(audio)
    if rg is not None:
        out["replaygain"] = rg
    if isinstance(audio, tagfile.Mp4File):  # the codec inside: ALAC is lossless, AAC is not
        out["format"] = "ALAC" if audio.codec == "alac" else "AAC"
        if out["format"] == "AAC":
            out["bits"] = 0
        first = audio.text
        free = lambda name: audio.text(FREE + name)
        trkn, disk = audio.pair("trkn"), audio.pair("disk")
        out["has_art"] = bool(audio.covers)
        out.update(
            title=first("\xa9nam"),
            artist=first("\xa9ART"),
            albumartist=first("aART"),
            album=first("\xa9alb"),
            track=trkn[0] or 0,
            tracktotal=trkn[1],
            disc=disk[0] or 0,
            disctotal=disk[1],
            date=first("\xa9day"),
            genre=SEP.join(audio.texts("\xa9gen")),
            composer=SEP.join(audio.texts("\xa9wrt")),
            comment=first("\xa9cmt"),
            originaldate=free("ORIGINALDATE"),
            compilation="1" if audio.flag("cpil") else "",
            mb_release_id=free("MusicBrainz Album Id"),
            mb_releasegroup_id=free("MusicBrainz Release Group Id"),
            source_url=free("IAFLAC_SOURCE"),
            mb_recording_id=free("MusicBrainz Track Id"),
            mb_track_id=free("MusicBrainz Release Track Id"),
            label=free("LABEL"),
            catalog=free("CATALOGNUMBER"),
            mb_albumartist_id=free("MusicBrainz Album Artist Id"),
            releasetype=free("RELEASETYPE") or free("MusicBrainz Album Type"),
        )
        return out
    if isinstance(audio, (tagfile.FlacFile, tagfile.OggFile)):  # FLAC, Ogg Vorbis and Opus carry Vorbis comments
        tags = {k: v[0] for k, v in audio.tags.items()}  # the first value of each name
        out["has_art"] = bool(audio.pictures)
        get = tags.get
        track, ttotal = parse_number(get("TRACKNUMBER"))
        disc, dtotal = parse_number(get("DISCNUMBER"))
        out.update(
            title=get("TITLE", ""),
            artist=get("ARTIST", ""),
            albumartist=get("ALBUMARTIST") or get("ALBUM ARTIST", ""),
            album=get("ALBUM", ""),
            track=track,
            tracktotal=parse_number(get("TRACKTOTAL") or get("TOTALTRACKS"))[0] or ttotal,  # "12", "12/12"
            disc=disc,
            disctotal=parse_number(get("DISCTOTAL") or get("TOTALDISCS"))[0] or dtotal,
            date=get("DATE") or get("YEAR", ""),
            genre=shown("GENRE", audio.tags.get("GENRE", [])),
            mb_release_id=get("MUSICBRAINZ_ALBUMID", ""),
            mb_releasegroup_id=get("MUSICBRAINZ_RELEASEGROUPID", ""),
            source_url=get("IAFLAC_SOURCE", ""),
            mb_recording_id=get("MUSICBRAINZ_TRACKID", ""),
            mb_track_id=get("MUSICBRAINZ_RELEASETRACKID", ""),
            label=get("LABEL") or get("ORGANIZATION", ""),
            catalog=get("CATALOGNUMBER", ""),
            mb_albumartist_id=get("MUSICBRAINZ_ALBUMARTISTID", ""),
            composer=shown("COMPOSER", audio.tags.get("COMPOSER", [])),
            comment=get("COMMENT", ""),
            originaldate=get("ORIGINALDATE", ""),
            compilation=shown("COMPILATION", audio.tags.get("COMPILATION", [])),
            releasetype=get("RELEASETYPE") or get("MUSICBRAINZ_ALBUMTYPE", ""),
        )
    if isinstance(audio, tagfile.FlacFile) and not any(out.get(k) for k in ("title", "artist", "album")):
        # a FLAC tagged only with ID3 (a tagger that doesn't know FLAC wrote it in front): read it, so the album sorts
        # and shows, and say so ("id3_only"), since most players read only Vorbis comments: Health check says re-tag
        try:
            id3 = tagfile.ID3(path) if audio.prefix else None
        except (tagfile.TagError, OSError, ValueError):
            id3 = None
        if id3 is not None and id3.frames:
            has_art = out["has_art"]
            audio = id3
            out["replaygain"] = bool(out.get("replaygain") or _replaygain(id3))
            out["id3_only"] = True
    if isinstance(audio, tagfile.ID3):

        def text(key):
            fr = audio.get(key)
            values = fr.text if fr is not None else []
            if not values:
                return ""
            return _undo_mojibake(values[0]) if fr.body[:1] == b"\x00" else values[0]  # said Latin-1

        def texts(key):
            fr = audio.get(key)
            values = [v for v in (fr.text if fr is not None else []) if v]
            return [_undo_mojibake(v) for v in values] if fr is not None and fr.body[:1] == b"\x00" else values

        track, ttotal = parse_number(text("TRCK"))
        disc, dtotal = parse_number(text("TPOS"))
        out["has_art"] = bool(audio.getall("APIC"))
        out.update(
            title=text("TIT2"),
            artist=text("TPE1"),
            albumartist=text("TPE2"),
            album=text("TALB"),
            track=track,
            tracktotal=ttotal,
            disc=disc,
            disctotal=dtotal,
            date=text("TDRC"),
            genre=SEP.join(texts("TCON")),
            composer=SEP.join(texts("TCOM")),
            originaldate=text("TDOR"),
            compilation=shown("COMPILATION", [text("TCMP")]),
            comment=next((tagfile.comm_text(fr) for fr in audio.getall("COMM:")), ""),
            mb_release_id=text("TXXX:MusicBrainz Album Id"),
            mb_releasegroup_id=text("TXXX:MusicBrainz Release Group Id"),
            source_url=text("TXXX:IAFLAC_SOURCE"),
            mb_recording_id=_ufid(audio) or text("TXXX:MusicBrainz Track Id"),
            mb_track_id=text("TXXX:MusicBrainz Release Track Id"),
            label=text("TPUB"),
            catalog=text("TXXX:CATALOGNUMBER"),
            mb_albumartist_id=text("TXXX:MusicBrainz Album Artist Id"),
            releasetype=text("TXXX:RELEASETYPE") or text("TXXX:MusicBrainz Album Type"),
        )
        if out.get("id3_only"):
            out["has_art"] = out["has_art"] or has_art
    elif suffix in (".wv", ".ape", ".wav", ".aiff", ".aif"):
        try:
            if suffix in (".wv", ".ape"):
                tags = tagfile.apev2_tags(path)
                get = lambda *keys: next((tags[k] for k in keys if tags.get(k)), "")
                track, ttotal = parse_number(get("TRACK"))
                disc, dtotal = parse_number(get("DISC"))
                out.update(
                    title=get("TITLE"),
                    artist=get("ARTIST"),
                    albumartist=get("ALBUM ARTIST", "ALBUMARTIST", "ALBUM_ARTIST"),
                    album=get("ALBUM"),
                    track=track,
                    tracktotal=ttotal,
                    disc=disc,
                    disctotal=dtotal,
                    date=get("YEAR", "DATE"),
                    genre=get("GENRE"),
                    label=get("LABEL"),
                    catalog=get("CATALOGNUMBER"),
                    mb_release_id=get("MUSICBRAINZ_ALBUMID"),
                    mb_recording_id=get("MUSICBRAINZ_TRACKID"),
                )
            else:
                out.update(tagfile.tinytag_tags(path))
        except (tagfile.TagError, OSError, ValueError):
            pass  # the audio reads; tags that don't are just missing
    return out


# the first bytes of each format, to say what a misnamed file really is
MAGIC = (
    (b"fLaC", 0, "FLAC"),
    (b"ID3", 0, "MP3"),
    (b"ftyp", 4, "M4A"),
    (b"OggS", 0, "OGG"),
    (b"WAVE", 8, "WAV"),
    (b"AIFF", 8, "AIFF"),
    (b"MAC ", 0, "APE"),
    (b"wvpk", 0, "WV"),
)


def sniff(head: bytes) -> str:
    """The format a file's first bytes say it is ("MP3", "FLAC", ...), "" when they say nothing known."""
    for magic, at, fmt in MAGIC:
        if head[at : at + len(magic)] == magic:
            return fmt
    if len(head) > 1 and head[0] == 0xFF and head[1] & 0xE0 == 0xE0:  # an MP3 frame with no ID3 tag before it
        return "MP3"
    return ""


def _unreadable(fmt: str, head: bytes, exc: Exception | None = None) -> str:
    """Why a file that can't be read is so, in words: another format under this name, or damaged."""
    real = sniff(head)
    if real and real != fmt and not (fmt in ("M4A", "MP4", "AAC", "ALAC") and real == "M4A"):
        ext = {"OGG": "ogg", "AIFF": "aiff"}.get(real, real.lower())
        return f"really a{'n' if real[0] in 'AMO' else ''} {real} file named .{fmt.lower()} (rename it .{ext})"
    if real == fmt:
        return f"not a readable {fmt} file (damaged or cut short)"
    return f"not a readable {fmt} file ({type(exc).__name__ if exc else 'not audio'})"


def _undo_mojibake(text: str) -> str:
    """An ID3 frame that says Latin-1 but holds UTF-8 bytes (what many old taggers wrote) reads as "CafÃ©": give back
    "Café". Real Latin-1 text almost never decodes as UTF-8, so it is left alone."""
    try:
        return text.encode("latin-1").decode("utf-8")
    except (UnicodeEncodeError, UnicodeDecodeError):
        return text


def _ufid(id3: tagfile.ID3) -> str:
    """The MusicBrainz recording ID Picard stores in an MP3 (UFID frame owned by musicbrainz.org)."""
    frame = id3.get("UFID:http://musicbrainz.org")
    data = frame.data if frame is not None else b""
    return data.decode("ascii", "replace") if data else ""


COVER_STEM = re.compile(r"^(cover|folder|front|albumart.*|album art.*|albumartsmall)$", re.I)
IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".gif", ".bmp")


def cover_files(folder: Path) -> list:
    """The image files beside the tracks that players show as the album's cover: cover.jpg, folder.jpg, front.png,
    Windows Media Player's AlbumArt_{...}_Large.jpg and the like, best first; or a lone image there, whatever its
    name. Scans in subfolders (Artwork/, Scans/) are not covers."""
    try:
        images = [
            p for p in folder.iterdir() if p.is_file() and p.suffix.lower() in IMAGE_EXTS and not p.name.startswith(".")
        ]
    except OSError:
        return []
    named = [p for p in images if COVER_STEM.match(p.stem)]
    if not named:
        return images if len(images) == 1 else []
    order = {n: i for i, n in enumerate(COVER_NAMES)}
    return sorted(
        named, key=lambda p: (order.get(p.name.lower(), len(order)), "small" in p.name.lower(), p.name.lower())
    )


def folder_cover(folder: Path) -> Path | None:
    """The album's cover file (cover_files' best), None when it has none."""
    return next(iter(cover_files(folder)), None)


def validate(folder: Path, files: list | None = None, known: dict | None = None) -> list:
    """What a player would trip over in an album folder, as plain sentences (empty list: all good). `files` are the
    album's audio files when the caller knows them (library_index.album_files), else every one below the folder;
    `known` holds tracks already read (read_track), by path, so they are not read again."""
    if files is None:
        files = sorted(p for p in folder.rglob("*") if p.is_file() and not is_hidden(p, folder))
    files = [p for p in files if p.suffix.lower() in AUDIO_EXTS]
    if not files:
        return ["no FLAC, MP3 or M4A files"]
    known = known or {}
    return check_tags(folder, [known.get(str(p)) or read_track(p) for p in files])


def _has_cue(folder: Path) -> bool:
    """A .cue sheet in the album folder or a disc folder just below it (not deeper: those are other albums, and in the
    music folder itself that would be the whole library)."""
    try:
        here = [p for p in folder.iterdir() if not p.name.startswith(".")]
        below = [
            c for d in here if d.is_dir() and not d.is_symlink() for c in d.iterdir() if not c.name.startswith(".")
        ]
    except OSError:
        return False
    return any(p.suffix.lower() == ".cue" and p.is_file() for p in here + below)


VARIOUS = {"various artists", "various", "va", "v.a.", "varios artistas", "verschiedene interpreten"}


def check_tags(folder: Path, tracks: list, others: bool = True) -> list:
    """validate's sentences for tracks already read (read_track). With others=False, leave out what the Health Check
    reports under another kind: unreadable files, no cover art and gaps in the track numbers."""
    issues = []
    for t in tracks:
        if t.get("error") and others:
            issues.append(f"{Path(t['path']).name}: {t['error']}")
    tracks = [t for t in tracks if not t.get("error")]
    # one line per count: "4 songs with no title, album or track number", not three lines of "4 songs with no …"
    lacking: dict = {}
    for key, label in (("title", "title"), ("album", "album"), ("track", "track number")):
        n = sum(1 for t in tracks if not t.get(key))
        if n:
            lacking.setdefault(n, []).append(label)
    for n, labels in lacking.items():
        what = labels[0] if len(labels) == 1 else ", ".join(labels[:-1]) + " or " + labels[-1]
        issues.append(f"{n} song{'s' if n > 1 else ''} with no {what}")
    if not any(t.get("albumartist") for t in tracks) and len({t.get("artist") for t in tracks}) > 1:
        issues.append("no album artist, and the track artists differ")
    # one artist's album tagged as a compilation: it is listed under Various Artists, not under its artist
    artists = {t.get("artist") for t in tracks}
    if (
        len(tracks) >= 3
        and len(artists) == 1
        and None not in artists
        and "" not in artists
        and all(str(t.get("albumartist") or "").strip().casefold() in VARIOUS for t in tracks)
        and str(next(iter(artists))).strip().casefold() not in VARIOUS
    ):
        issues.append(f"album artist is Various Artists, but every song is by {next(iter(artists))}")
    for key, label in (("album", "album"), ("albumartist", "album artist"), ("date", "date")):
        values = {t.get(key) for t in tracks if t.get(key)}
        if len(values) > 1 and len({" ".join(str(v).split()).casefold() for v in values}) == 1:
            # the same words but for spaces or capitals ("Spirit of Eden " / "Spirit of Eden"): say that, as they look alike
            issues.append(f"songs differ on the {label}: spaces or capitals in “{' '.join(str(min(values)).split())}”")
        elif len(values) > 1:
            issues.append(f"songs differ on the {label}: " + " / ".join(sorted(values)[:3]))
    for disc in sorted({t.get("disc") or 1 for t in tracks}):
        numbers = sorted(t["track"] for t in tracks if (t.get("disc") or 1) == disc and t.get("track"))
        if len(numbers) != len(set(numbers)):
            issues.append(f"disc {disc}: track numbers repeat")
        elif others and numbers and numbers != list(range(1, numbers[-1] + 1)):
            gaps = sorted(set(range(1, numbers[-1] + 1)) - set(numbers))
            issues.append(f"disc {disc}: no track {', '.join(map(str, gaps[:6]))}")
    if len({t.get("disc") or 1 for t in tracks}) > 1 and not all(t.get("disctotal") for t in tracks):
        issues.append("some tracks have no disc total")
    if others and not any(t.get("has_art") for t in tracks) and folder_cover(folder) is None:
        issues.append("no cover")
    if _has_cue(folder):
        issues.append("has a .cue sheet")
    return issues


# ---- comparing ---------------------------------------------------------------------------------------------------

ALBUM_FIELDS = ("albumartist", "album", "date", "originaldate", "genre", "compilation", "label", "catalog", "comment")
TRACK_FIELDS = ("title", "track", "disc", "artist", "composer")


def diff(old: AlbumMeta, new: AlbumMeta) -> list:
    """[{"scope": "album"|"track", "source", "field", "old", "new"}] for every value that changes. Tracks are paired by
    their archive file (`source`)."""
    out = []
    for f in ALBUM_FIELDS:
        a, b = getattr(old, f), getattr(new, f)
        if (a or "") != (b or ""):
            out.append({"scope": "album", "source": "", "field": f, "old": a, "new": b})
    for k, b in (new.custom or {}).items():  # a custom tag: only those the new album sets
        a = (old.custom or {}).get(k, "")
        if (a or "") != (b or ""):
            out.append({"scope": "album", "source": "", "field": f"custom:{k}", "old": a, "new": b})
    olds = {t.source: t for t in old.tracks}
    for t in new.tracks:
        o = olds.get(t.source)
        for f in TRACK_FIELDS:
            a, b = (getattr(o, f) if o else ""), getattr(t, f)
            if (a or "") != (b or ""):
                out.append({"scope": "track", "source": t.source, "field": f, "old": a, "new": b})
    return out


def flac_test(path: Path) -> tuple:
    """(ok, message) from `flac -t` on one file: (True, "") when it decodes and its audio MD5 matches, (None, why)
    when flac is not installed. Pass it to apply() as `verify`."""
    import subprocess
    from . import binaries

    flac = binaries.flac()
    if not flac:
        return None, "flac not installed, decode test skipped"
    proc = subprocess.run([flac, "-t", "-s", str(path)], capture_output=True, **binaries.NO_WINDOW)
    if proc.returncode == 0:
        return True, ""
    msg = next(
        (ln.strip() for ln in proc.stderr.decode("utf-8", "replace").splitlines() if ln.strip()), "flac -t failed"
    )
    return False, msg
