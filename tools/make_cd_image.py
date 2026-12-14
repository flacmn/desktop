"""Make a CD image (.bin + .cue) from a few audio files, to try the CD screens or the ripper without a drive.

    python tools/make_cd_image.py -o /tmp/disc/disc.cue one.flac two.wav three.flac
    python tools/make_cd_image.py -o disc.cue --pre-emphasis 2 --hidden intro.wav --gap 2 \\
        --isrc 1=USABC2600001 --isrc 2=USABC2600002 --mcn 0602445790124 --title "An Album" --performer "Someone" *.flac

Each file becomes one track (decoded by ffmpeg to 16-bit/44.1 kHz stereo, padded to a whole sector). CD-Text titles
come from each file's tags unless --no-cdtext. Then run the app on it:

    LIBMN_CD_IMAGE=/tmp/disc/disc.cue python -m libmn.gui --browser
    LIBMN_CD_ERRORS="flaky=3000x2;bad=6000" ...     (a scratched disc: see libmn/cd/drive.py, ReadErrors.parse)
"""

from __future__ import annotations

import argparse
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from libmn import tagging  # noqa: E402
from libmn.cd.image import ImageTrack, decode_pcm, pcm_piece, write_image  # noqa: E402
from libmn.cd.toc import COPY_PERMITTED, PRE_EMPHASIS, SECTOR_BYTES, SECTORS_PER_SECOND, clean_isrc, clean_mcn  # noqa: E402


def numbers(spec: str, count: int) -> set:
    if not spec:
        return set()
    if spec == "all":
        return set(range(1, count + 1))
    return {int(x) for x in spec.split(",") if x.strip()}


def main(argv=None) -> int:
    p = argparse.ArgumentParser(description="Make a .bin/.cue CD image from audio files")
    p.add_argument("files", nargs="+", type=Path, help="audio files, one per track, in order")
    p.add_argument("-o", "--out", type=Path, required=True, help="the .cue to write (the .bin goes beside it)")
    p.add_argument("--pre-emphasis", default="", help="tracks flagged PRE: '2', '1,3' or 'all'")
    p.add_argument("--copy", default="", help="tracks flagged DCP (digital copy permitted)")
    p.add_argument("--hidden", type=Path, help="audio for a hidden track before track 1 (in track 1's pregap)")
    p.add_argument(
        "--gap", type=float, default=0.0, help="seconds of silence before each track after the first (INDEX 00)"
    )
    p.add_argument("--isrc", action="append", default=[], help="N=ISRC, e.g. 1=USABC2600001 (repeatable)")
    p.add_argument("--mcn", default="", help="the disc's catalogue number (13 digits)")
    p.add_argument("--title", default="", help="CD-Text album title")
    p.add_argument("--performer", default="", help="CD-Text album performer")
    p.add_argument("--no-cdtext", action="store_true", help="no CD-Text track titles")
    args = p.parse_args(argv)

    isrcs = {}
    for item in args.isrc:
        n, _, code = item.partition("=")
        if not clean_isrc(code):
            p.error(f"not an ISRC: {code}")
        isrcs[int(n)] = clean_isrc(code)
    pre, dcp = numbers(args.pre_emphasis, len(args.files)), numbers(args.copy, len(args.files))
    gap = bytes(int(round(args.gap * SECTORS_PER_SECOND)) * SECTOR_BYTES)
    args.out.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=args.out.parent) as tmp:
        tracks = []
        for n, src in enumerate(args.files, 1):
            raw = decode_pcm(src, Path(tmp) / f"{n:02d}.raw")
            tags = {} if args.no_cdtext else tagging.read_track(src)
            control = (PRE_EMPHASIS if n in pre else 0) | (COPY_PERMITTED if n in dcp else 0)
            tracks.append(
                ImageTrack(
                    [pcm_piece(raw)],
                    [gap] if n > 1 and gap else [],
                    control,
                    isrcs.get(n, ""),
                    tags.get("title") or "",
                    tags.get("artist") or "",
                )
            )
            if n == 1 and not args.title and tags.get("album"):
                args.title, args.performer = (
                    tags["album"],
                    args.performer or tags.get("albumartist") or tags.get("artist") or "",
                )
        if args.hidden:
            raw = decode_pcm(args.hidden, Path(tmp) / "00.raw")
            data = raw.read_bytes()
            tracks[0].pregap = [data + bytes(-len(data) % SECTOR_BYTES)]
        cue = write_image(args.out, tracks, args.title, args.performer, clean_mcn(args.mcn))
    print(cue)
    return 0


if __name__ == "__main__":
    sys.exit(main())
