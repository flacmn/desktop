"""Any tag of any file flacmn tags, by its Vorbis comment name: read every tag a file has, and change a few.

tagging.py writes the album's own fields (titles, numbers, the MusicBrainz IDs) and nothing else. The cleaning tools
need the rest too: ReplayGain (loudness.py), sort names, comments and other junk (tidy.py). Each format keeps its own
spelling, and here every tag goes by the name a FLAC file would give it ("REPLAYGAIN_ALBUM_GAIN", "ARTISTSORT"):

  FLAC, Ogg, Opus  Vorbis comments, as they are
  MP3              the usual ID3 frame where there is one (TIT2, TSOP...), else a TXXX frame named for the tag
  M4A              the usual iTunes atom where there is one (©nam, soar...), else a "----:com.apple.iTunes:" item

`write` changes only the tags it's given (None deletes one), and keeps every other tag, the cover and the audio as
they were.
"""

from __future__ import annotations

from pathlib import Path

from . import tagfile

TAGGED = (".flac", ".ogg", ".opus", ".mp3", ".m4a")

# Vorbis name -> ID3 frame, for the frames tag tools agree on
ID3_FRAMES = {
    "TITLE": "TIT2",
    "ARTIST": "TPE1",
    "ALBUMARTIST": "TPE2",
    "ALBUM": "TALB",
    "DATE": "TDRC",
    "GENRE": "TCON",
    "COMPOSER": "TCOM",
    "LABEL": "TPUB",
    "ENCODEDBY": "TENC",
    "COPYRIGHT": "TCOP",
    "ARTISTSORT": "TSOP",
    "ALBUMARTISTSORT": "TSO2",
    "ALBUMSORT": "TSOA",
    "TITLESORT": "TSOT",
    "ISRC": "TSRC",
    "BPM": "TBPM",
    "CONDUCTOR": "TPE3",
    "REMIXER": "TPE4",
    "LYRICIST": "TEXT",
    "ORIGINALDATE": "TDOR",
    "MEDIA": "TMED",
    "GROUPING": "TIT1",
    "SUBTITLE": "TIT3",
    "LANGUAGE": "TLAN",
    "TRACKNUMBER": "TRCK",
    "DISCNUMBER": "TPOS",
}
# TXXX descriptions Picard writes for the MusicBrainz IDs (the rest are the tag's own name)
ID3_TXXX = {
    "MUSICBRAINZ_ALBUMID": "MusicBrainz Album Id",
    "MUSICBRAINZ_RELEASEGROUPID": "MusicBrainz Release Group Id",
    "MUSICBRAINZ_ALBUMARTISTID": "MusicBrainz Album Artist Id",
    "MUSICBRAINZ_ARTISTID": "MusicBrainz Artist Id",
    "MUSICBRAINZ_RELEASETRACKID": "MusicBrainz Release Track Id",
    "CATALOGNUMBER": "CATALOGNUMBER",
}
# Vorbis name -> iTunes atom
MP4_ATOMS = {
    "TITLE": "\xa9nam",
    "ARTIST": "\xa9ART",
    "ALBUMARTIST": "aART",
    "ALBUM": "\xa9alb",
    "DATE": "\xa9day",
    "GENRE": "\xa9gen",
    "COMPOSER": "\xa9wrt",
    "COMMENT": "\xa9cmt",
    "ENCODEDBY": "\xa9too",
    "COPYRIGHT": "cprt",
    "ARTISTSORT": "soar",
    "ALBUMARTISTSORT": "soaa",
    "ALBUMSORT": "soal",
    "TITLESORT": "sonm",
    "COMPOSERSORT": "soco",
    "GROUPING": "\xa9grp",
    "LYRICS": "\xa9lyr",
}
MP4_FREE = {
    "MUSICBRAINZ_ALBUMID": "MusicBrainz Album Id",
    "MUSICBRAINZ_RELEASEGROUPID": "MusicBrainz Release Group Id",
    "MUSICBRAINZ_ALBUMARTISTID": "MusicBrainz Album Artist Id",
    "MUSICBRAINZ_TRACKID": "MusicBrainz Track Id",
    "MUSICBRAINZ_RELEASETRACKID": "MusicBrainz Release Track Id",
}
FREE = "----:com.apple.iTunes:"
# keys this module never writes: tagging.py owns the numbers and pictures, and these are how they are stored
NOT_HERE = {
    "METADATA_BLOCK_PICTURE",
    "TRACKNUMBER",
    "DISCNUMBER",
    "TRACKTOTAL",
    "DISCTOTAL",
    "TOTALTRACKS",
    "TOTALDISCS",
}


class RawTagError(ValueError):
    pass


def _comm_text(frame) -> str:
    """A COMM frame's text (after its language and description)."""
    b = frame.body
    if len(b) < 4:
        return ""
    enc = b[0]
    _desc, text = tagfile._split(b[4:], enc)
    return tagfile._decode(text, enc).rstrip("\x00")


def read(path) -> dict:
    """{KEY: [values]} for every tag the file has, keys upper-cased as Vorbis comments name them. A file that can't
    be read gives {}."""
    path = Path(path)
    suffix = path.suffix.lower()
    out: dict = {}
    try:
        if suffix in (".flac", ".ogg", ".opus"):
            f = tagfile.FlacFile(path) if suffix == ".flac" else tagfile.OggFile(path)
            return {k: v for k, v in f.tags.items() if k != "METADATA_BLOCK_PICTURE"}
        if suffix == ".mp3":
            id3 = tagfile.ID3(path)
            by_frame = {v: k for k, v in ID3_FRAMES.items()}
            by_desc = {v.casefold(): k for k, v in ID3_TXXX.items()}
            for fr in id3.frames:
                if fr.id == "TXXX":
                    desc = fr.desc
                    key = by_desc.get(desc.casefold(), desc.upper())
                    values = fr.text
                elif fr.id == "COMM":
                    if fr.desc:  # iTunes' own (iTunNORM, iTunSMPB...): data, not a comment
                        continue
                    key, values = "COMMENT", [_comm_text(fr)]
                elif fr.id in by_frame:
                    key, values = by_frame[fr.id], fr.text
                else:
                    continue
                if values:
                    out.setdefault(key, []).extend(values)
            return out
        if suffix == ".m4a":
            mp4 = tagfile.Mp4File(path)
            by_atom = {v: k for k, v in MP4_ATOMS.items()}
            by_free = {v.casefold(): k for k, v in MP4_FREE.items()}
            for item in mp4.items:
                if item.key.startswith(FREE):
                    name = item.key[len(FREE) :]
                    key = by_free.get(name.casefold(), name.upper())
                elif item.key in by_atom:
                    key = by_atom[item.key]
                else:
                    continue
                values = [p.decode("utf-8", "replace") for kind, p in item.values if kind == 1]
                if values:
                    out.setdefault(key, []).extend(values)
            return out
    except (tagfile.TagError, OSError, ValueError):
        return {}
    return {}


def _values(value) -> list:
    if value is None:
        return []
    return [value] if isinstance(value, str) else [str(v) for v in value]


def write(path, changes: dict) -> None:
    """Set each tag in `changes` to its value (a string or a list of them), or delete it (None, or an empty list).
    Every other tag, the cover and the audio are kept."""
    path = Path(path)
    suffix = path.suffix.lower()
    changes = {k.upper(): v for k, v in changes.items()}
    bad = set(changes) & NOT_HERE
    if bad:
        raise RawTagError(f"{', '.join(sorted(bad))} can't be changed here")
    if suffix not in TAGGED:
        raise RawTagError(f"{path.name}: only FLAC, Ogg, Opus, MP3 and M4A files can be tagged")
    if suffix in (".flac", ".ogg", ".opus"):
        f = tagfile.FlacFile(path) if suffix == ".flac" else tagfile.OggFile(path)
        for key, value in changes.items():
            values = _values(value)
            if values:
                f[key] = values
            else:
                del f[key]
        f.save()
        return
    if suffix == ".mp3":
        id3 = tagfile.ID3(path)
        for key, value in changes.items():
            values = _values(value)
            if key == "COMMENT":  # the comment players show; iTunes' own COMM frames are kept
                id3.delall("COMM:")
                if values:
                    id3.add(tagfile.comm_frame("\n".join(values)))
                continue
            if key in ID3_FRAMES:
                id3.delall(ID3_FRAMES[key])
                if values:
                    id3.add(tagfile.text_frame(ID3_FRAMES[key], values))
                continue
            desc = ID3_TXXX.get(key, key)
            # a TXXX of any case ("replaygain_track_gain", as some tools write it) is the same tag
            id3.frames = [fr for fr in id3.frames if not (fr.id == "TXXX" and fr.desc.casefold() == desc.casefold())]
            if values:
                id3.frames.append(
                    tagfile.Frame(
                        "TXXX", b"\x03" + desc.encode("utf-8") + b"\x00" + "\x00".join(values).encode("utf-8")
                    )
                )
        id3.save(path)
        return
    mp4 = tagfile.Mp4File(path)
    for key, value in changes.items():
        values = _values(value)
        atom = MP4_ATOMS.get(key)
        if atom is None:
            name = MP4_FREE.get(key, key)
            mp4.items = [
                i
                for i in mp4.items
                if not (i.key.startswith(FREE) and i.key[len(FREE) :].casefold() == name.casefold())
            ]
            atom = FREE + name
        else:
            mp4.remove(atom)
        if values:
            mp4.set_text(atom, values)  # several values, several data atoms: never joined into one
    mp4.save()


def first(tags: dict, key: str) -> str:
    values = tags.get(key.upper()) or []
    return values[0] if values else ""


def changed(path, changes: dict) -> dict | None:
    """The tags `changes` would change in this file, as {KEY: (old values, new values)}; None when the file can't be
    read."""
    tags = read(path)
    if not tags and not Path(path).is_file():
        return None
    out = {}
    for key, value in changes.items():
        old, new = tags.get(key.upper(), []), _values(value)
        if old != new:
            out[key.upper()] = (old, new)
    return out
