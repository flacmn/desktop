"""Tidy tags (Health check › Clean up): small fixes across the whole library, each seen before it's written.

The fixes taggers such as Mp3tag's actions and beets' plugins (ftintitle, zero, scrub) make, as rules:

  encoding  accents saved in one encoding and read in another ("BonfÃ¡", "Donâ€™t") -> "Bonfá", "Don’t"
  feat      "Song (feat. Drake)" -> the title "Song", the song's artist "Kendrick Lamar feat. Drake"
  numbers   "01 - Song" -> "Song", when 01 is the song's own track number (a ripper put it in the title)
  spaces    spaces at either end of a name, or two in a row
  caps      an album whose every title is in CAPITALS (an old CD database's habit) -> Title Case; never an album
            matched to MusicBrainz, whose capitals are the release's own
  spelling  one spelling of an artist across the library ("Bjork" and "Björk"): the one most of their songs carry
  junk      comments that are only a ripper's or a site's mark ("Ripped by...", a web address), ENCODEDBY, and tags
            with nothing in them
  sort      sort names: "The Beatles" sorted as "Beatles, The", and, for an artist matched to MusicBrainz, the sort
            name MusicBrainz gives ("Davis, Miles")

`scan` lists every change as {"rule", "album", "path", "key", "old", "new"} (`new` None deletes the tag); `apply` writes
the chosen ones, each only if the tag still holds what was seen, after writing the old values to a journal so `undo`
can put them back. Only the tags named change (rawtags.write): the cover, the audio and every other tag are kept.
"""

from __future__ import annotations

import json
import os
import re
import time
from collections import Counter, defaultdict
from pathlib import Path
from collections.abc import Callable

from . import matching, paths, rawtags
from .events import CancelCheck

RULES = ("encoding", "feat", "numbers", "spaces", "caps", "spelling", "junk", "sort")
LABEL = {
    "encoding": "Garbled accents",
    "feat": "Guests out of song titles",
    "numbers": "Track numbers in titles",
    "spaces": "Extra spaces",
    "caps": "Titles in capitals",
    "spelling": "One spelling per artist",
    "junk": "Ripper and website notes",
    "sort": "Sort names",
}
ABOUT = {
    "encoding": '"BonfÃ¡" becomes "Bonfá": accents saved in one encoding and read in another.',
    "feat": '"Song (feat. Drake)" becomes "Song", with Drake added to the song\'s artist.',
    "numbers": '"01 - Song" becomes "Song" when 01 is the song\'s own track number.',
    "spaces": "Spaces at either end of a name, or two in a row.",
    "caps": "All-caps titles (albums matched to MusicBrainz are skipped).",
    "spelling": "Two spellings of one artist (Bjork and Björk): the one most of their songs use.",
    "junk": "Ripper and website comments, the encoded-by tag, empty tags.",
    "sort": 'Sort names: "The Beatles" under B.',
}

NAMES = ("TITLE", "ARTIST", "ALBUMARTIST", "ALBUM", "GENRE", "COMPOSER")
FEAT = re.compile(
    r"\s*[(\[]\s*(?:feat\.?|ft\.?|featuring|with)\s+([^)\]]+?)\s*[)\]]\s*$|"
    r"\s+(?:feat\.|ft\.|featuring)\s+(.+?)\s*$",
    re.I,
)
ARTIST_FEAT = re.compile(r"\b(?:feat\.?|ft\.?|featuring)\s", re.I)
JUNK_TEXT = re.compile(
    r"https?://|www\.|\.(?:com|net|org|ru|to)\b|ripped|rip by|encoded|exact audio copy|\beac\b|"
    r"\bxld\b|torrent|uploaded|downloaded from|\bkbps\b|\bvbr\b|\blame\b|scene release|"
    r"\bfree download\b|\bpromo only\b",
    re.I,
)
JUNK_KEYS = {"ENCODEDBY", "ENCODED-BY", "ENCODED BY", "RIPPER", "RIPPING TOOL", "WWW", "URL", "WWWAUDIOFILE"}
COMMENTS = {"COMMENT", "DESCRIPTION"}
# tags never touched, whatever they hold: the numbers, the IDs, ReplayGain and the iTunes gapless and level data
KEEP = re.compile(r"^(MUSICBRAINZ_|REPLAYGAIN_|R128_|ITUN|TRACK|DISC|TOTAL|ACOUSTID)", re.I)
SMALL = {
    "a",
    "an",
    "and",
    "as",
    "at",
    "but",
    "by",
    "for",
    "from",
    "in",
    "into",
    "nor",
    "of",
    "on",
    "or",
    "the",
    "to",
    "vs",
    "vs.",
    "via",
    "with",
    "de",
    "la",
    "le",
    "et",
}
ROMAN = re.compile(r"^(?=[MDCLXVI])M*(C[MD]|D?C{0,3})(X[CL]|L?X{0,3})(I[XV]|V?I{0,3})$")


class TidyError(ValueError):
    pass


# ---- the rules -----------------------------------------------------------------------------------------------------

# UTF-8 read as Windows-1252 or Latin-1 leaves a lead byte before a character that stands for a continuation byte
# (0x80-0xBF, or the Windows-1252 letters and marks in that range)
_LEAD = "".join(map(chr, [*range(0xC2, 0xE0), *range(0xE2, 0xF0)]))
_CONT = "".join(
    map(
        chr,
        [
            *range(0x80, 0xC0),
            0x152,
            0x153,
            0x160,
            0x161,
            0x178,
            0x17D,
            0x17E,
            0x192,
            0x2C6,
            0x2DC,
            0x2013,
            0x2014,
            *range(0x2018, 0x201F),
            0x2020,
            0x2021,
            0x2022,
            0x2026,
            0x2030,
            0x2039,
            0x203A,
            0x20AC,
            0x2122,
        ],
    )
)
MANGLED = re.compile(f"[{re.escape(_LEAD)}][{re.escape(_CONT)}]")


def unmangle(text: str) -> str:
    """The text as it was saved, when it's UTF-8 that was read as Windows-1252 or Latin-1 ("BonfÃ¡" -> "Bonfá");
    "" when it doesn't look mangled or doesn't come back whole."""
    if not text or not MANGLED.search(text):
        return ""
    for enc in ("cp1252", "latin-1"):
        try:
            fixed = text.encode(enc).decode("utf-8")
        except (UnicodeEncodeError, UnicodeDecodeError):
            continue
        if fixed != text:
            return fixed
    return ""


NUMBERED = re.compile(r"^\s*0*(\d{1,3})\s*(?:-|–|\.|\)|_|:)\s*(\S.*)$")


def unnumbered(title: str, track) -> str:
    """The title without its own track number in front ("01 - Song", "1. Song", "01_Song" on track 1 -> "Song");
    "" when it has none, or the number in front isn't this song's ("1979 - Live" stays)."""
    m = NUMBERED.match(title or "")
    try:
        n = int(str(track or "").split("/")[0].strip() or 0)
    except ValueError:
        return ""
    if not m or not n or int(m.group(1)) != n:
        return ""
    return m.group(2).strip()


def strip_feat(title: str) -> tuple:
    """(title without its guest, the guest) for "Song (feat. Drake)", "Song [ft. A & B]", "Song feat. Drake";
    (title, "") when it names none."""
    m = FEAT.search(title or "")
    if not m:
        return title, ""
    guest = (m.group(1) or m.group(2) or "").strip()
    rest = title[: m.start()].rstrip(" -")
    return (rest, guest) if rest and guest else (title, "")


def with_guest(artist: str, guest: str) -> str:
    """The song's artist with its guest added, unless they're named in it already."""
    if not artist:
        return ""
    if matching.normalize(guest) and matching.normalize(guest) in matching.normalize(artist):
        return artist
    return f"{artist} feat. {guest}"


def _cap_word(word: str, first: bool, last: bool) -> str:
    core = word.strip("([{\"'")
    lead = word[: len(word) - len(word.lstrip("([{\"'"))]
    if not core:
        return word
    plain = core.rstrip(".,:;!?)]}\"'")
    if ROMAN.match(plain) and len(plain) > 1:
        return word  # "Part II" stays
    if any(c.isdigit() for c in core):
        return lead + core.lower()  # "1st", "4ever"
    if "-" in core.strip("-"):
        return lead + "-".join(_cap_word(p, True, True) if p else p for p in core.split("-"))
    low = core.lower()
    if not first and not last and not lead and low.rstrip(".,:;") in SMALL:
        return low
    return lead + low[:1].upper() + low[1:]


def title_case(text: str) -> str:
    """A name in capitals as titles are usually written: "THE END OF THE WORLD" -> "The End of the World"."""
    words = text.split(" ")
    out = []
    for i, w in enumerate(words):
        after_break = i > 0 and words[i - 1][-1:] in (":", "-", "(", "/")
        out.append(_cap_word(w, i == 0 or after_break, i == len(words) - 1))
    return " ".join(out)


def shouting(text: str) -> bool:
    letters = [c for c in text or "" if c.isalpha()]
    return len(letters) >= 3 and all(c.isupper() for c in letters if c.lower() != c.upper())


def sort_name(name: str) -> str:
    """ "The Beatles" -> "Beatles, The"; "" when the name sorts as it is."""
    m = re.match(r"^(the|a|an)\s+(.+)$", name or "", re.I)
    if not m or name.casefold().startswith(("a tribe", "a-ha")):
        return ""
    return f"{m.group(2)}, {m.group(1)}"


def _spelling_score(s: str) -> tuple:
    """Which of two spellings with as many songs wins: the one with accents, then with capitals."""
    return (sum(1 for c in s if ord(c) > 127), sum(1 for c in s if c.isupper()), s)


# ---- reading the library -------------------------------------------------------------------------------------------


def _albums(root: Path, folders: list | None) -> list:
    from .organize import layout

    if folders is None:
        folders = [f"{a['name']}/{n}" for a in layout(root) for n in a["albums"]]
    return folders


def read_library(
    root: Path,
    folders: list | None = None,
    *,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> list:
    """[(album "Artist/Album", [(song path relative to the music folder, {KEY: [values]})])]. Cancelled, it stops and
    gives the albums read so far."""
    from .library_index import album_files

    root = Path(root)
    out = []
    folders = _albums(root, folders)
    for i, rel in enumerate(folders, 1):
        if cancel is not None and cancel():
            break
        if progress is not None:
            progress({"stage": "tidy", "index": i, "total": len(folders), "folder": rel})
        songs = []
        for p in album_files(root / rel):
            if p.suffix.lower() in rawtags.TAGGED:
                songs.append((p.relative_to(root).as_posix(), rawtags.read(p)))
        out.append((rel, songs))
    return out


def scan(
    root: Path,
    folders: list | None = None,
    *,
    mb_client=None,
    library: list | None = None,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """Every change the rules would make: {"changes": [...], "rules": [{"rule", "label", "about", "count"}],
    "songs", "albums"}. `mb_client` (optional) gives MusicBrainz's sort names; without it only "The ..." names get
    one."""
    total = len(_albums(Path(root), folders)) if library is None else len(library)
    lib = library if library is not None else read_library(root, folders, progress=progress, cancel=cancel)
    stopped = len(lib) < total  # cancelled while reading: the rules run over the albums read
    changes: list = []
    first = rawtags.first

    def change(rule, album, path, key, old, new, **extra):
        changes.append(
            {
                "rule": rule,
                "album": album,
                "path": path,
                "key": key,
                "old": list(old),
                "new": None if new is None else ([new] if isinstance(new, str) else list(new)),
                **extra,
            }
        )

    # spelling: one per artist, counted over the whole library
    spellings: dict = defaultdict(Counter)
    for _album, songs in lib:
        for _path, tags in songs:
            for key in ("ALBUMARTIST", "ARTIST"):
                for v in tags.get(key, []):
                    v = " ".join(v.split())
                    if matching.normalize(v):
                        spellings[matching.normalize(v)][v] += 1
    best = {}
    for norm, counts in spellings.items():
        if len(counts) > 1:
            best[norm] = max(counts, key=lambda s: (counts[s],) + _spelling_score(s))

    # Each rule looks at the tags as they are, on its own: the user ticks the rules wanted, and `apply` runs the
    # ticked ones on a tag one after another, in RULES' order.
    mb_sort: dict = {}
    for i, (album, songs) in enumerate(lib, 1):
        # said album by album: the sort names asked of MusicBrainz (one artist a second) are the slow part, and with no
        # word from here the activity strip sat on the last album read for a minute
        if progress is not None:
            progress({"stage": "tidy", "step": "rules", "index": i, "total": len(lib), "folder": album})
        matched = any(first(t, "MUSICBRAINZ_ALBUMID") or first(t, "MUSICBRAINZ_TRACKID") for _p, t in songs)
        titles = [first(t, "TITLE") for _p, t in songs if first(t, "TITLE")]
        album_shouts = not matched and len(titles) >= 2 and all(shouting(x) for x in titles)
        for path, tags in songs:
            if not stopped and cancel is not None and cancel():
                stopped = True  # no more MusicBrainz sort names; the quick rules still finish the albums read
                mb_client = None
            # encoding
            for key in NAMES:
                old = tags.get(key, [])
                new = [unmangle(v) or v for v in old]
                if new != old:
                    change("encoding", album, path, key, old, new)
            # feat
            title = first(tags, "TITLE")
            rest, guest = strip_feat(title)
            if guest:
                artist = first(tags, "ARTIST") or first(tags, "ALBUMARTIST")
                new_artist = with_guest(artist, guest)
                if new_artist:
                    change("feat", album, path, "TITLE", tags.get("TITLE", []), rest)
                    if new_artist != first(tags, "ARTIST"):
                        # the first artist gets the guest; a second ARTIST value stays
                        change(
                            "feat",
                            album,
                            path,
                            "ARTIST",
                            tags.get("ARTIST", []),
                            [new_artist] + tags.get("ARTIST", [])[1:],
                        )
            # numbers
            bare = unnumbered(first(tags, "TITLE"), first(tags, "TRACKNUMBER"))
            if bare:
                change("numbers", album, path, "TITLE", tags.get("TITLE", []), bare, track=first(tags, "TRACKNUMBER"))
            # spaces
            for key in NAMES:
                old = tags.get(key, [])
                new = [" ".join(v.split()) for v in old]
                if new != old:
                    change("spaces", album, path, key, old, new)
            # caps
            if album_shouts:
                for key in ("TITLE", "ALBUM"):
                    old = tags.get(key, [])
                    new = [title_case(v) if shouting(v) else v for v in old]
                    if new != old:
                        change("caps", album, path, key, old, new)
            # spelling
            for key in ("ALBUMARTIST", "ARTIST"):
                old = tags.get(key, [])
                mapping = {
                    v: best[matching.normalize(v)]
                    for v in old
                    if matching.normalize(v) in best and best[matching.normalize(v)] != " ".join(v.split())
                }
                if mapping:
                    change("spelling", album, path, key, old, [mapping.get(v, v) for v in old], map=mapping)
            # junk
            for key, values in tags.items():
                if KEEP.match(key):
                    continue
                if (
                    key in JUNK_KEYS
                    or (key in COMMENTS and values and all(JUNK_TEXT.search(v) or not v.strip() for v in values))
                    or values
                    and not any(v.strip() for v in values)
                ):
                    change("junk", album, path, key, values, None)
            # sort
            album_artist = " ".join((tags.get("ALBUMARTIST") or tags.get("ARTIST") or [""])[0].split())
            album_artist = best.get(matching.normalize(album_artist), album_artist)
            if album_artist and not tags.get("ALBUMARTISTSORT"):
                sort = ""
                artist_id = first(tags, "MUSICBRAINZ_ALBUMARTISTID")
                if mb_client is not None and artist_id and not ARTIST_FEAT.search(album_artist):
                    if artist_id not in mb_sort:
                        try:
                            mb_sort[artist_id] = (mb_client.artist(artist_id) or {}).get("sort-name", "")
                        except Exception:
                            mb_sort[artist_id] = ""
                    sort = mb_sort[artist_id]
                sort = sort or sort_name(album_artist)
                if sort and sort != album_artist:
                    change("sort", album, path, "ALBUMARTISTSORT", [], sort)
    counts = Counter(c["rule"] for c in changes)
    return {
        "changes": changes,
        "songs": sum(len(s) for _a, s in lib),
        "albums": len(lib),
        "total": total,
        "stopped": stopped,
        "rules": [{"rule": r, "label": LABEL[r], "about": ABOUT[r], "count": counts.get(r, 0)} for r in RULES],
    }


# ---- writing, and putting back -------------------------------------------------------------------------------------


def journal_dir() -> Path:
    return paths.data_dir() / "tidy"


def _write_json(path: Path, data: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(path.name + ".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=1), encoding="utf-8")
    os.replace(tmp, path)


def _inside(root: Path, rel: str) -> Path:
    p = (root / rel).resolve()
    if p.is_relative_to(root.resolve()) and not p.exists():
        raise TidyError("moved or renamed since the look")
    if not p.is_relative_to(root.resolve()) or not p.is_file():
        raise TidyError(f"{rel} is not a song in the music folder")
    return p


def apply(
    root: Path,
    changes: list,
    *,
    journal: Path | None = None,
    progress: Callable[[dict], None] | None = None,
    cancel: CancelCheck | None = None,
) -> dict:
    """Write `changes` (as `scan` gave them). A change is skipped when its tag no longer holds what was seen.
    Returns {"journal", "written": songs changed, "changes": tags changed, "problems": [{"path", "reason"}],
    "stopped"}. Cancelled, it stops between songs: what was written stays, in the journal, so Undo puts it back."""
    root = Path(root)
    by_file: dict = defaultdict(list)
    for c in changes:
        by_file[c["path"]].append(c)
    journal = journal or journal_dir() / f"{time.strftime('%Y%m%d-%H%M%S')}.json"
    record = {"root": str(root), "at": time.time(), "files": {}, "done": False}
    problems, written, count, stopped = [], 0, 0, False
    _write_json(journal, record)
    for i, (rel, items) in enumerate(by_file.items(), 1):
        if cancel is not None and cancel():
            stopped = True
            break
        if progress is not None:
            progress({"stage": "tidy-write", "index": i, "total": len(by_file), "folder": rel})
        try:
            path = _inside(root, rel)
        except TidyError as exc:
            problems.append({"path": rel, "reason": str(exc)})
            continue
        tags = rawtags.read(path)
        todo, old = {}, {}
        for key, group in _by_key(items).items():
            if tags.get(key, []) != group[0]["old"]:
                problems.append({"path": rel, "reason": f"its {key.lower()} changed since the look"})
                continue
            values = tags.get(key, [])
            for c in group:
                values = redo(c, values)
            old[key] = tags.get(key, [])
            todo[key] = values
        if not todo:
            continue
        record["files"][rel] = old
        _write_json(journal, record)
        try:
            rawtags.write(path, todo)
        except (rawtags.RawTagError, OSError, ValueError) as exc:
            problems.append({"path": rel, "reason": f"not written ({exc})"})
            record["files"].pop(rel, None)
            continue
        written += 1
        count += len(todo)
    record["done"] = True
    _write_json(journal, record)
    return {"journal": journal.name, "written": written, "changes": count, "problems": problems, "stopped": stopped}


def _by_key(items: list) -> dict:
    out: dict = defaultdict(list)
    for c in sorted(items, key=lambda c: RULES.index(c["rule"]) if c["rule"] in RULES else len(RULES)):
        out[c["key"].upper()].append(c)
    return out


def redo(c: dict, values: list | None) -> list | None:
    """A change's rule run on a tag's values (which an earlier rule may have changed already). None: the tag goes."""
    if values is None:
        return None
    rule, key = c["rule"], c["key"].upper()
    if rule == "junk":
        return None
    if rule == "encoding":
        return [unmangle(v) or v for v in values]
    if rule == "numbers" and key == "TITLE":
        return [unnumbered(v, c.get("track")) or v for v in values]
    if rule == "spaces":
        return [" ".join(v.split()) for v in values]
    if rule == "caps":
        return [title_case(v) if shouting(v) else v for v in values]
    if rule == "spelling":
        mapping = c.get("map") or {}
        return [mapping.get(v, mapping.get(" ".join(v.split()), v)) for v in values]
    if rule == "feat" and key == "TITLE":
        return [strip_feat(v)[0] for v in values]
    return c["new"]


def history(root: Path) -> list:
    """The tidies written in this music folder, newest first: [{"journal", "at", "songs", "undone"}]."""
    out = []
    for p in sorted(journal_dir().glob("*.json"), reverse=True):
        try:
            data = json.loads(p.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if data.get("root") == str(root):
            out.append(
                {
                    "journal": p.name,
                    "at": data.get("at", 0),
                    "songs": len(data.get("files", {})),
                    "undone": bool(data.get("undone")),
                }
            )
    return out


def undo(root: Path, name: str) -> dict:
    """Put back every tag a tidy changed. Returns {"written", "problems"}."""
    root = Path(root)
    if "/" in name or "\\" in name or not name.endswith(".json"):
        raise TidyError(f"no tidy {name!r}")
    path = journal_dir() / name
    try:
        record = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        raise TidyError(f"no tidy {name!r}") from None
    if record.get("undone"):
        raise TidyError("that tidy was undone already")
    if record.get("root") != str(root):
        raise TidyError("that tidy was in another music folder")
    written, problems = 0, []
    for rel, old in record.get("files", {}).items():
        try:
            rawtags.write(_inside(root, rel), {k: (v or None) for k, v in old.items()})
            written += 1
        except (TidyError, rawtags.RawTagError, OSError, ValueError) as exc:
            problems.append({"path": rel, "reason": str(exc)})
    record["undone"] = True
    _write_json(path, record)
    return {"written": written, "problems": problems}
