"""Custom tags (owner, 2026-12-09): categories made in Settings, each with its options, chosen per album in Edit tags,
written to every song as a tag of that name in each format, put back by Undo, and sent to the phone with the album."""

import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from libmn import customtags, retag, tagging
from libmn.gui.settings import Settings

FFMPEG = shutil.which("ffmpeg")


class Categories(unittest.TestCase):
    def test_cleaned_named_and_reserved_left_out(self):
        got = customtags.clean(
            [
                {"name": "  Bpm  range ", "options": ["Slow", "slow", " Fast ", ""]},
                {"name": "Genre", "options": ["x"]},  # a tag flacmn writes already
                {"name": "BPM RANGE", "options": []},  # the same tag again
                {"name": "ReplayGain_x", "options": []},
                {"name": "Mood", "options": "not a list"},
            ]
        )
        self.assertEqual(
            got,
            [
                {"name": "Bpm range", "key": "BPM RANGE", "options": ["Slow", "Fast"]},
                {"name": "Mood", "key": "MOOD", "options": []},
            ],
        )
        self.assertIsNone(customtags.clean("BPM"))
        self.assertEqual(customtags.problem("genre", []), "GENRE is a tag flacmn already uses")
        self.assertEqual(customtags.problem("mood", [{"name": "Mood"}]), "There's already a mood")

    def test_settings_take_them_cleaned_and_refuse_garbage(self):
        s = Settings()
        self.assertEqual(s.update({"custom_tags": [{"name": "BPM", "options": ["Under 90", "90-120"]}]}), [])
        self.assertEqual(s.custom_tags, [{"name": "BPM", "key": "BPM", "options": ["Under 90", "90-120"]}])
        self.assertEqual(s.update({"custom_tags": "BPM"}), ["custom_tags"])
        self.assertEqual(len(s.custom_tags), 1, "kept as it was")


@unittest.skipUnless(FFMPEG, "needs ffmpeg")
class Writing(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.dir, ignore_errors=True)
        # .ogg twice: Ogg Vorbis and Ogg FLAC (ffmpeg's -c:a flac into an .ogg) are different files with the same name
        # ffmpeg's own Vorbis encoder: Homebrew's ffmpeg has no libvorbis
        vorbis = ["-c:a", "vorbis", "-strict", "experimental", "-ac", "2"]
        kinds = (("flac", []), ("mp3", []), ("m4a", []), ("ogg", vorbis), ("ogg", ["-c:a", "flac"]))
        for n, (ext, codec) in enumerate(kinds, 1):
            subprocess.run(
                [
                    FFMPEG,
                    "-v",
                    "error",
                    "-f",
                    "lavfi",
                    "-i",
                    "sine=d=0.5",
                    "-metadata",
                    f"title=Song {n}",
                    "-metadata",
                    "album=Album",
                    "-metadata",
                    "artist=Ann",
                    "-metadata",
                    f"track={n}",
                    *codec,
                    str(self.dir / f"0{n} Song.{ext}"),
                ],
                check=True,
            )
        tagging.set_custom(["BPM", "MOOD"])
        self.addCleanup(tagging.set_custom, ())

    def test_written_to_every_format_and_read_back(self):
        old, _ = retag.read_album(self.dir)
        self.assertEqual(old.custom, {"BPM": "", "MOOD": ""})
        new = retag.meta_from_dict(old.to_dict())
        new.custom = {"BPM": "90-120", "MOOD": "Calm"}
        rows = retag.preview(old, new)
        self.assertEqual({(x["field"], x["new"]) for x in rows}, {("custom:BPM", "90-120"), ("custom:MOOD", "Calm")})
        side = {x["field"] for x in retag.unlisted(self.dir, old, new, rows)}
        self.assertFalse(side & {"files:BPM", "files:MOOD"}, "the album's rows say them")
        result = retag.write(self.dir, new)
        self.assertEqual((len(result["written"]), result["failures"]), (5, []))
        self.assertEqual(retag.read_album(self.dir)[1], [], "no file skipped")
        self.assertEqual(retag.read_album(self.dir)[0].custom, {"BPM": "90-120", "MOOD": "Calm"})
        import mutagen

        # Some Mutagen tag types iterate over pairs, so read their keys explicitly.
        frames = {}
        for p in self.dir.iterdir():
            f = mutagen.File(p)
            tags = f.tags or {}
            frames[p.suffix if p.suffix != ".ogg" else type(f).__name__] = {str(k).upper() for k in tags.keys()}  # noqa: SIM118
        self.assertIn("TXXX:BPM", frames[".mp3"])
        self.assertIn("----:COM.APPLE.ITUNES:BPM", frames[".m4a"])
        self.assertIn("BPM", frames[".flac"])
        self.assertIn("BPM", frames["OggVorbis"])
        self.assertIn("BPM", frames["OggFLAC"])
        self.assertIn("MOOD", frames["OggFLAC"])

    def test_a_save_without_them_leaves_them_and_undo_puts_them_back(self):
        meta, _ = retag.read_album(self.dir)
        meta.custom = {"BPM": "Fast"}
        retag.write(self.dir, meta)
        other = retag.meta_from_dict(meta.to_dict())
        other.custom, other.genre = {}, "Jazz"  # a save that says nothing of them (a MusicBrainz match)
        retag.write(self.dir, other)
        self.assertEqual(retag.read_album(self.dir)[0].custom["BPM"], "Fast")
        base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, base, ignore_errors=True)
        before = {t.source: retag.snapshot(self.dir / t.source) for t in meta.tracks}
        meta.custom = {"BPM": "Slow"}
        result = retag.write(self.dir, meta)
        retag.keep_for_undo(self.dir, before, result, base, "test")
        self.assertEqual(retag.read_album(self.dir)[0].custom["BPM"], "Slow")
        retag.undo(self.dir, base)
        self.assertEqual(retag.read_album(self.dir)[0].custom["BPM"], "Fast")

    def test_keep_mine(self):
        old, _ = retag.read_album(self.dir)
        new = retag.meta_from_dict(old.to_dict())
        new.custom = {"BPM": "Fast", "MOOD": "Calm"}
        kept = retag.keep_fields(old, new, ["custom:BPM"])
        self.assertEqual(kept.custom, {"BPM": "", "MOOD": "Calm"})


if __name__ == "__main__":
    unittest.main()
