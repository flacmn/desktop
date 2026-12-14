"""libmn on the command line: list a library's albums and what a player would trip over.

    libmn scan ~/Music        every album, with its format and tag problems
    libmn matrix ~/Music      the listening matrix Send to phone offers the phone

The desktop app is `libmn-gui` (or `python -m libmn.gui`).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import library_index


def say(msg: str) -> None:
    print(msg, file=sys.stderr, flush=True)


def cmd_scan(args) -> int:
    root = Path(args.library).expanduser()
    try:
        index = library_index.scan(root, use_cache=not args.fresh)
    except FileNotFoundError as exc:
        say(f"error: {exc}")
        return 2
    problems = 0
    for a in index.albums:
        if args.issues_only and not a.issues:
            continue
        print(
            f"{a.artist} / {a.album}" + (f" ({a.year})" if a.year else "") + f"  [{a.format_label}, {a.tracks} tracks]"
        )
        for issue in a.issues:
            print(f"    - {issue}")
        problems += bool(a.issues)
    print(f"{len(index.albums)} albums, {problems} with problems")
    return 0


def cmd_matrix(args) -> int:
    """Build the listening matrix the phone downloads: the library's albums and everyone credited on them, from
    MusicBrainz, with a few more albums by the people on two or more of yours, ranked by ListenBrainz."""
    from . import credits, matrix
    from .listenbrainz import LBClient
    from .musicbrainz import MBClient

    library = Path(args.library).expanduser()
    if not library.is_dir():
        say(f"error: {library} is not a folder")
        return 2
    say(f"Reading {library}")
    index = library_index.scan(library)
    tagged = sum(1 for a in index.albums if a.mb_release_id or a.mb_releasegroup_id)
    say(
        f"{len(index.albums)} albums, {tagged} with MusicBrainz tags. Looking them up (about a second a request, "
        "cached afterwards; the first build of a big library takes a while)"
    )

    def progress(e):
        if e.get("step") in ("albums", "people", "expanding", "nearest") and (
            e["index"] == e["total"] or e["index"] % 25 == 0
        ):
            say(f"  {e['step']}: {e['index']}/{e['total']}")

    emb = credits.load()
    data = matrix.build(index, MBClient(), LBClient(), progress=progress, emb=emb)
    path = matrix.write(credits.attach(data, emb), Path(args.out) if args.out else None)
    st = data["stats"]
    print(
        f"Wrote {path} ({path.stat().st_size // 1024} KB): {st['owned']} of your albums, {st['faint']} you don't own, "
        f"{st['people']} people and labels, {st['credits']} credits. Send to phone offers it to the phone."
    )
    if st["unlinked"]:
        print(f"{st['unlinked']} albums have no MusicBrainz tags, so they aren't in it: match them in the Library.")
    if st["failed"]:
        print(f"{st['failed']} lookups failed; run it again to retry them.")
    return 0


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(prog="libmn", description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("scan", help="list every album in a library folder with its format and tag problems")
    s.add_argument("library", help="the library folder (<library>/<Artist>/<Album>)")
    s.add_argument("--issues-only", action="store_true", help="only albums with problems")
    s.add_argument("--fresh", action="store_true", help="read every album again instead of using the cache")
    m = sub.add_parser("matrix", help="build the listening matrix for the phone (albums linked by who made them)")
    m.add_argument("library", help="the library folder (<library>/<Artist>/<Album>)")
    m.add_argument("--out", help="where to write it (default: matrix.json.gz in the app's data folder)")

    args = ap.parse_args(argv)
    return {"scan": cmd_scan, "matrix": cmd_matrix}[args.cmd](args)


if __name__ == "__main__":
    sys.exit(main())
