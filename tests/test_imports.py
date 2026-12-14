import tempfile
import unittest
import zipfile
from pathlib import Path

from libmn import binaries, library_index
from libmn.capture import imports
from tests.test_integrity import make_flac


def tag(path: Path, **tags):
    from mutagen.flac import FLAC

    f = FLAC(path)
    for k, v in tags.items():
        f[k] = v
    f.save()


@unittest.skipUnless(binaries.ffmpeg(), "ffmpeg not installed")
class Import(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.library = self.tmp / "Music"
        self.library.mkdir()
        self.dl = self.tmp / "Downloads" / "Nina Simone - Pastel Blues"
        for n in (1, 2):
            make_flac(self.dl / f"0{n} Song.flac", seconds=0.5)
            tag(
                self.dl / f"0{n} Song.flac",
                artist="Nina Simone",
                albumartist="Nina Simone",
                album="Pastel Blues",
                date="1965",
                title=f"Song {n}",
                tracknumber=str(n),
            )
        (self.dl / "cover.jpg").write_bytes(b"\xff\xd8\xff")
        from unittest import mock

        self.data = mock.patch("libmn.paths.data_dir", return_value=self.tmp / "data")
        self.data.start()
        self.addCleanup(self.data.stop)

    def test_a_folder_is_filed_by_its_tags_and_copied(self):
        plan = imports.plan(self.dl.parent, self.library)
        self.assertEqual(len(plan), 1)
        self.assertEqual(plan[0]["target"], "Nina Simone/Pastel Blues (1965)")
        self.assertEqual(plan[0]["have"], "")
        done = imports.import_album(plan[0], self.library)
        self.assertEqual(done, {"folder": "Nina Simone/Pastel Blues (1965)", "files": 3, "damaged": []})
        self.assertTrue((self.library / done["folder"] / "cover.jpg").is_file())
        self.assertTrue((self.dl / "01 Song.flac").is_file())  # copied, not moved
        again = imports.import_album(plan[0], self.library)  # never written over
        self.assertEqual(again["folder"], "Nina Simone/Pastel Blues (1965) (2)")

    def test_an_album_the_library_has_is_pointed_out(self):
        imports.import_album(imports.plan(self.dl.parent, self.library)[0], self.library)
        index = library_index.scan(self.library)
        self.assertEqual(
            imports.plan(self.dl.parent, self.library, index)[0]["have"], "Nina Simone/Pastel Blues (1965)"
        )

    def test_a_zip_and_a_damaged_file(self):
        data = bytearray((self.dl / "02 Song.flac").read_bytes())
        data[-200] ^= 0xFF  # in the audio, past the tags' padding
        (self.dl / "02 Song.flac").write_bytes(bytes(data))
        z = self.tmp / "album.zip"
        with zipfile.ZipFile(z, "w") as out:
            for p in self.dl.iterdir():
                out.write(p, f"Pastel Blues/{p.name}")
            out.writestr("../evil.flac", b"x")
            out.writestr("__MACOSX/._01 Song.flac", b"x")
        plan = imports.plan(z, self.library)
        self.assertEqual(len(plan), 1)
        done = imports.import_album(plan[0], self.library)
        self.assertEqual([d["file"] for d in done["damaged"]], ["02 Song.flac"])
        self.assertFalse((self.tmp / "data" / "evil.flac").exists())

    def test_a_loose_song_beside_an_album_takes_only_itself(self):
        # Downloads/ with a single in it and an album's folder beside it: two albums, neither inside the other
        make_flac(self.dl.parent / "Single.flac", seconds=0.5)
        tag(self.dl.parent / "Single.flac", artist="Fred", albumartist="Fred", album="Delilah", title="Delilah")
        plan = {p["target"]: p for p in imports.plan(self.dl.parent, self.library)}
        self.assertEqual(set(plan), {"Fred/Delilah", "Nina Simone/Pastel Blues (1965)"})
        got = imports.import_album(plan["Fred/Delilah"], self.library)
        copied = sorted(
            p.relative_to(self.library).as_posix() for p in (self.library / got["folder"]).rglob("*") if p.is_file()
        )
        self.assertEqual(copied, ["Fred/Delilah/Single.flac"], "the album beside it isn't copied into the single")

    def test_not_a_folder(self):
        with self.assertRaises(imports.ImportProblem):
            imports.plan(self.tmp / "nothing", self.library)
