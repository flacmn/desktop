"""Set up a deck (libmn/deck): the guard on which disks may be written, the boot partition edits, the download's
checks and writing a card (a file standing in for one). The FAT edits are checked with dosfstools and mtools when
they're installed (fsck.fat, mtype)."""

import hashlib
import io
import json
import lzma
import os
import shutil
import subprocess
import tarfile
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from libmn.deck import cards, flash, images, writer
from libmn.deck.card import DeckOptions, Overlay, boot_partition, customise, partitions
from libmn.deck.fat import FatError, short_name

TOOLS = all(shutil.which(t) for t in ("sfdisk", "mkfs.vfat", "mcopy", "mtype", "fsck.fat"))
CMDLINE = b"console=serial0,115200 console=tty1 root=PARTUUID=abcd-02 rootfstype=ext4 fsck.repair=yes rootwait\n"
FIRSTRUN = b"#!/bin/sh\necho first start\n"


def bundle_bytes() -> bytes:
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w:gz") as tar:
        for name, data in (
            ("deploy/firstrun.sh", FIRSTRUN),
            ("BUNDLE.json", b'{"name": "flacmn deck", "version": "0.1.0"}'),
        ):
            t = tarfile.TarInfo(name)
            t.size = len(data)
            tar.addfile(t, io.BytesIO(data))
    return raw.getvalue()


def make_image(path: Path, fat: int = 32, size_mb: int = 80) -> None:
    """A Raspberry Pi OS-like image: an MBR, a FAT boot partition at 4 MB holding cmdline.txt and config.txt (and a
    long name), then a Linux partition."""
    with open(path, "wb") as f:
        f.truncate(size_mb << 20)
    boot = 48 if fat == 32 else 24
    layout = f"label: dos\nstart=8192, size={boot << 11}, type={'c' if fat == 32 else 'e'}\ntype=83\n"
    subprocess.run(["sfdisk", "-q", str(path)], input=layout.encode(), check=True, capture_output=True)
    subprocess.run(
        ["mkfs.vfat", "-F", str(fat), "-n", "bootfs", "--offset", "8192", str(path), str(boot << 10)],
        check=True,
        capture_output=True,
    )
    src = path.parent / "src"
    src.mkdir(exist_ok=True)
    (src / "cmdline.txt").write_bytes(CMDLINE)
    (src / "config.txt").write_bytes(b"dtparam=audio=on\n")
    (src / "issue-from-the-image.txt").write_bytes(b"Raspberry Pi reference\n")
    for name in ("cmdline.txt", "config.txt", "issue-from-the-image.txt"):
        subprocess.run(["mcopy", "-i", f"{path}@@4M", str(src / name), f"::{name}"], check=True, capture_output=True)


def materialise(image: Overlay, out: Path) -> None:
    with open(out, "wb") as f:
        for off in range(0, image.size, 1 << 20):
            f.write(image.pread(off, min(1 << 20, image.size - off)))


class ShortNameTest(unittest.TestCase):
    def test_names(self):
        self.assertEqual(short_name("firstrun.sh"), (b"FIRSTRUNSH ", 0x18))
        self.assertEqual(short_name("CONFIG.TXT"), (b"CONFIG  TXT", 0))
        self.assertEqual(short_name("flacmn.tgz")[1], 0x18)
        for bad in ("toolongname.txt", "a.b.c", "Mixed.txt", "sp ace.sh", "x.long"):
            with self.assertRaises(FatError):
                short_name(bad)


class OverlayTest(unittest.TestCase):
    def test_reads_through_replaced_pages(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "img"
            p.write_bytes(bytes(range(256)) * 64)  # 16 KB
            o = Overlay(p)
            o.pwrite(4090, b"ABCDEFGHIJ")  # across a page boundary
            self.assertEqual(o.pread(4088, 14), bytes([248, 249]) + b"ABCDEFGHIJ" + bytes([4, 5]))
            self.assertEqual(o.pread(0, 4), bytes([0, 1, 2, 3]))
            self.assertEqual(p.read_bytes()[4090:4100], bytes(range(250, 256)) + bytes(range(4)))  # the file untouched
            o.save_pages(Path(d) / "pages")
            o2 = Overlay(p)
            o2.load_pages(Path(d) / "pages")
            self.assertEqual(o2.pread(0, 16384), o.pread(0, 16384))
            o.close(), o2.close()


@unittest.skipUnless(TOOLS, "needs sfdisk, dosfstools and mtools")
class BootPartitionTest(unittest.TestCase):
    def check_fat(self, fat_bits):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            img = d / "pi.img"
            make_image(img, fat_bits)
            before = hashlib.sha256(img.read_bytes()).hexdigest()
            o = Overlay(img)
            self.assertEqual([k for k, _, _ in partitions(o)], [0x0C if fat_bits == 32 else 0x0E, 0x83])
            opts = DeckOptions.from_dict(
                {
                    "hostname": "Kitchen",
                    "wifi_ssid": "Home",
                    "wifi_password": "secret123",
                    "wifi_country": "gb",
                    "model": "streamer",
                }
            )
            big = os.urandom(300_000)  # many clusters
            made = customise(o, opts, bundle_bytes())
            boot_partition(o).write_file("flacmn.tgz", big)  # replacing a file frees its old clusters
            self.assertTrue(
                made["cmdline"].endswith(
                    " cfg80211.ieee80211_regdom=GB systemd.run=/boot/firstrun.sh "
                    "systemd.run_success_action=reboot "
                    "systemd.unit=kernel-command-line.target"
                )
            )
            out = d / "out.img"
            materialise(o, out)
            o.close()
            self.assertEqual(hashlib.sha256(img.read_bytes()).hexdigest(), before)  # the kept image is unchanged

            part = d / "boot.fat"
            with open(out, "rb") as f, open(part, "wb") as p:
                f.seek(4 << 20)
                p.write(f.read((48 if fat_bits == 32 else 24) << 20))
            fsck = subprocess.run(["fsck.fat", "-n", "-v", str(part)], capture_output=True, text=True)
            self.assertEqual(fsck.returncode, 0, fsck.stdout + fsck.stderr)
            mtype = lambda n: (
                subprocess.run(["mtype", "-i", str(part), f"::{n}"], capture_output=True, check=True).stdout
            )
            self.assertEqual(mtype("cmdline.txt"), (made["cmdline"] + "\n").encode())
            self.assertEqual(mtype("firstrun.sh"), FIRSTRUN)
            self.assertEqual(mtype("flacmn.tgz"), big)
            self.assertIn(b"FLACMN_HOSTNAME='kitchen'", mtype("flacmn.env"))
            self.assertEqual(mtype("issue-from-the-image.txt"), b"Raspberry Pi reference\n")
            listing = subprocess.run(["mdir", "-b", "-i", str(part), "::"], capture_output=True, text=True).stdout
            self.assertIn("::/firstrun.sh", listing)  # lower case, as Linux will show it

            # read back by this module too, and customised again (a card written twice): one systemd.run
            o = Overlay(out)
            customise(o, opts, bundle_bytes())
            self.assertEqual(boot_partition(o).read_file("cmdline.txt").count(b"systemd.run="), 1)
            o.close()

    def test_fat32(self):
        self.check_fat(32)

    def test_fat16(self):
        self.check_fat(16)

    def test_not_a_pi_image(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "x.img"
            p.write_bytes(bytes(1 << 20))
            o = Overlay(p)
            with self.assertRaises(ValueError):
                customise(o, DeckOptions(), bundle_bytes())
            o.close()


class OptionsTest(unittest.TestCase):
    def test_checks(self):
        ok = {"wifi_ssid": "Home", "wifi_password": "12345678", "wifi_country": "GB"}
        DeckOptions.from_dict(ok)
        for bad in (
            {"hostname": "-x"},
            {"hostname": "a b"},
            {"model": "pro-max"},
            {**ok, "wifi_password": "short"},
            {**ok, "wifi_country": ""},
            {"wifi_ssid": "x" * 33, "wifi_country": "GB"},
            {"ssh_key": "hello"},
        ):
            with self.assertRaises(ValueError, msg=bad):
                DeckOptions.from_dict(bad)

    def test_env_reads_back_in_a_shell(self):
        o = DeckOptions.from_dict(
            {
                "wifi_ssid": 'Café\'s "net" $HOME `x`',
                "wifi_password": "p'a$s\\w;rd",
                "wifi_country": "fr",
                "ssh_key": "ssh-ed25519 AAAA me@mac",
            }
        )
        if not shutil.which("sh"):
            self.skipTest("no sh")
        with tempfile.TemporaryDirectory() as d:  # a file, not stdin: Git for Windows' sh has no /dev/stdin
            env = Path(d) / "flacmn.env"
            env.write_bytes(o.env().encode("utf-8"))
            out = subprocess.run(
                [
                    "sh",
                    "-c",
                    '. "$1"; printf "%s\\n%s\\n%s\\n%s" "$FLACMN_WIFI_SSID" '
                    '"$FLACMN_WIFI_PASSWORD" "$FLACMN_WIFI_COUNTRY" "$FLACMN_SSH_KEY"',
                    "sh",
                    env.as_posix(),
                ],
                capture_output=True,
                check=True,
            ).stdout.decode("utf-8")
        self.assertEqual(out, "Café's \"net\" $HOME `x`\np'a$s\\w;rd\nFR\nssh-ed25519 AAAA me@mac")


class GuardTest(unittest.TestCase):
    def card(self, **kw):
        return cards.Card(**{"id": "disk4", "device": "/dev/disk4", "name": "SD Card", "size": 32 * cards.GB, **kw})

    def test_refuse(self):
        self.assertEqual(cards.refuse(self.card()), "")
        self.assertIn("runs from", cards.refuse(self.card(system=True)))
        self.assertIn("inside", cards.refuse(self.card(internal=True)))
        self.assertIn("over", cards.refuse(self.card(size=1000 * cards.GB)))
        self.assertIn("under", cards.refuse(self.card(size=2 * cards.GB)))
        music = self.card(mounts=["/Volumes/MUSIC"])
        self.assertIn("music folder", cards.refuse(music, "/Volumes/MUSIC/Library"))
        self.assertEqual(cards.refuse(music, "/Volumes/MUSIC 2/Library"), "")
        # a music folder chosen before (not the one now) keeps its disk out too
        self.assertIn("music folder you used", cards.refuse(music, ["/Users/me/Music", "/Volumes/MUSIC/Old"]))

    def test_music_on_a_card_this_app_never_used(self):
        # audit 2026-12-03: a music stick that wasn't this app's music folder was offered for erasing
        with tempfile.TemporaryDirectory() as d:
            vol = Path(d) / "ALBUMS"
            (vol / "Artist" / "Album" / "Disc 1").mkdir(parents=True)
            for i in range(3):
                (vol / "Artist" / "Album" / "Disc 1" / f"{i:02d}.flac").write_bytes(b"x")
            (vol / "notes.txt").write_text("hi")
            stick = self.card(name="USB Flash Drive", size=62 * cards.GB, mounts=[str(vol)], volumes=["ALBUMS"])
            why = cards.refuse(stick, "/Users/me/Music")
            self.assertEqual(why, "it has 3 songs on it")
            self.assertEqual(stick.title, "ALBUMS on USB Flash Drive, 62 GB")
            self.assertEqual(stick.to_dict()["has"], "Has 3 songs")
            # a card with files but no songs may be written; what's on it is said
            blank = Path(d) / "NO NAME"
            (blank / ".Spotlight-V100").mkdir(parents=True)
            (blank / "DCIM").mkdir()
            (blank / "DCIM" / "a.jpg").write_bytes(b"x")
            card = self.card(mounts=[str(blank)], volumes=["NO NAME"], size=8 * cards.GB)
            self.assertEqual(cards.refuse(card), "")
            self.assertTrue(card.to_dict()["has"].startswith("Has 1 file"))
            # the walk is bounded: deep songs aren't looked for, and a big drive stops at the limit
            deep = Path(d) / "DEEP" / "a" / "b" / "c" / "d" / "e"
            deep.mkdir(parents=True)
            (deep / "x.mp3").write_bytes(b"x")
            self.assertEqual(cards.look([str(Path(d) / "DEEP")])["songs"], 0)
            self.assertFalse(cards.look([str(vol)], limit=2)["complete"])
        self.assertEqual(self.card(size=8 * cards.GB).title, "SD Card, 8.0 GB")

    def test_windows_listing(self):
        text = json.dumps(
            [
                {
                    "Number": 0,
                    "Name": "NVMe SSD",
                    "Serial": "A1",
                    "Bus": "NVMe",
                    "Size": 512 * cards.GB,
                    "Boot": True,
                    "System": True,
                    "Letters": ["C:\\"],
                },
                {
                    "Number": 2,
                    "Name": "Generic SD Card",
                    "Serial": "",
                    "Bus": 12,
                    "Size": 31_914_983_424,
                    "Boot": False,
                    "System": False,
                    "Letters": ["E:\\"],
                },
                {
                    "Number": 3,
                    "Name": "SanDisk Portable SSD",
                    "Serial": "S",
                    "Bus": "USB",
                    "Size": 1000 * cards.GB,
                    "Boot": False,
                    "System": False,
                    "Letters": ["F:\\"],
                },
            ]
        )
        found = {c.id: c for c in cards.windows_disks(text)}
        self.assertEqual(found["2"].bus, "SD")
        self.assertEqual(found["2"].device, r"\\.\PhysicalDrive2")
        self.assertEqual(cards.refuse(found["2"]), "")
        self.assertTrue(cards.refuse(found["0"]))
        self.assertIn("over", cards.refuse(found["3"]))  # the music drive


class MacListingTest(unittest.TestCase):
    def test_built_in_slot_usb_stick_and_external_boot_disk(self):
        disks = {
            "/": {"ParentWholeDisk": "disk3", "APFSPhysicalStores": [{"APFSPhysicalStore": "disk5s2"}]},
            "disk5s2": {"ParentWholeDisk": "disk5"},
            "disk0": {
                "MediaName": "APPLE SSD",
                "TotalSize": 500 * cards.GB,
                "Internal": True,
                "BusProtocol": "Apple Fabric",
            },
            "disk4": {
                "MediaName": "SDXC Reader",
                "TotalSize": 32 * cards.GB,
                "Internal": True,
                "RemovableMedia": True,
                "BusProtocol": "Secure Digital",
            },
            "disk5": {"MediaName": "Samsung T7", "TotalSize": 500 * cards.GB, "Internal": False, "BusProtocol": "USB"},
            "disk6": {
                "MediaName": "SanDisk Ultra",
                "TotalSize": 64 * cards.GB,
                "Internal": False,
                "Ejectable": True,
                "BusProtocol": "USB",
            },
        }
        listing = {
            "WholeDisks": ["disk0", "disk4", "disk5", "disk6"],
            "AllDisksAndPartitions": [{"DeviceIdentifier": "disk6", "Partitions": [{"MountPoint": "/Volumes/MUSIC"}]}],
        }

        def plist(cmd):
            return listing if cmd[1] == "list" else disks.get(cmd[-1], {})

        with (
            mock.patch.object(cards, "_plist", plist),
            mock.patch.object(cards.sys, "platform", "darwin"),
            mock.patch.dict(os.environ, {"LIBMN_DECK_CARD": ""}),
        ):
            found = {c.id: c for c in cards.cards("/Volumes/MUSIC/Library")}
        self.assertNotIn("disk0", found)  # the Mac's own SSD isn't offered
        self.assertEqual(found["disk4"].why_not, "")  # the Mac's SD slot is
        self.assertIn("runs from", found["disk5"].why_not)  # booted from an external SSD
        self.assertIn("music folder", found["disk6"].why_not)


class ImagesTest(unittest.TestCase):
    OS_LIST = {
        "os_list": [
            {"name": "Raspberry Pi OS (64-bit)", "url": "https://x/raspios_arm64/a.img.xz"},
            {
                "name": "Raspberry Pi OS (other)",
                "subitems": [
                    {
                        "name": "Raspberry Pi OS Lite (64-bit)",
                        "url": "https://x/raspios_lite_arm64/images/2025-05-13-lite.img.xz",
                        "release_date": "2025-05-13",
                    },
                    {
                        "name": "Raspberry Pi OS Lite (64-bit)",
                        "url": "https://x/raspios_lite_arm64/images/2025-11-24-lite.img.xz",
                        "release_date": "2025-11-24",
                        "extract_sha256": "e" * 64,
                        "image_download_sha256": "d" * 64,
                        "extract_size": 3,
                        "image_download_size": 2,
                        "init_format": "cloudinit-rpi",
                    },
                    {"name": "Raspberry Pi OS Lite (32-bit)", "url": "https://x/raspios_lite_armhf/b.img.xz"},
                ],
            },
        ]
    }

    def test_pick(self):
        it = images.pick(self.OS_LIST)
        self.assertEqual(it["release"], "2025-11-24")
        self.assertEqual(it["extract_sha256"], "e" * 64)

    def test_download_checked_and_kept(self):
        raw = os.urandom(200_000)
        xz = lzma.compress(raw)

        class Response:
            def __init__(self, body, status=200):
                self.body, self.status_code, self.headers = body, status, {"content-length": str(len(body))}

            def raise_for_status(self):
                pass

            def iter_content(self, n):
                return [self.body[i : i + n] for i in range(0, len(self.body), n)]

            def __enter__(self):
                return self

            def __exit__(self, *a):
                pass

        class Session:
            def get(self, url, **kw):
                return Response(xz)

        info = {
            "url": "https://x/raspios_lite_arm64/images/2025-11-24-lite.img.xz",
            "release": "2025-11-24",
            "download_sha256": hashlib.sha256(xz).hexdigest(),
            "extract_sha256": hashlib.sha256(raw).hexdigest(),
            "extract_size": len(raw),
            "name": "Raspberry Pi OS Lite (64-bit)",
        }
        with tempfile.TemporaryDirectory() as d, mock.patch.dict(os.environ, {"LIBMN_CACHE": d}):
            got = images.ensure(session=Session(), source=info)
            self.assertEqual(Path(got["path"]).read_bytes(), raw)
            self.assertEqual(images.kept()["path"], got["path"])
            self.assertFalse(list(Path(d, "deck").glob("*.xz")))  # only the unpacked image is kept
            bad = {**info, "url": info["url"].replace("11-24", "12-01"), "download_sha256": "0" * 64}
            with self.assertRaisesRegex(RuntimeError, "damaged"):
                images.ensure(session=Session(), source=bad)
            self.assertEqual(images.kept()["path"], got["path"])  # the good one stays


@unittest.skipUnless(TOOLS, "needs sfdisk, dosfstools and mtools")
class FlashTest(unittest.TestCase):
    def test_whole_flow_onto_a_file_card(self):
        with tempfile.TemporaryDirectory() as d:
            d = Path(d)
            make_image(d / "pi.img")
            (d / "deck.tar.gz").write_bytes(bundle_bytes())
            env = {
                "LIBMN_DECK_CARD": str(d / "card.img"),
                "LIBMN_DECK_IMAGE": str(d / "pi.img"),
                "LIBMN_DECK_BUNDLE": str(d / "deck.tar.gz"),
                "LIBMN_CACHE": str(d / "cache"),
            }
            with mock.patch.dict(os.environ, env):
                listed = flash.info()
                card = listed["cards"][0]
                self.assertTrue(card["ok"] and card["id"].startswith("file:"))
                self.assertEqual(listed["bundle"]["name"], "flacmn deck")
                events = []
                result = flash.flash(card["id"], {"hostname": "den", "model": "jack"}, progress=events.append)
            self.assertEqual(result["hostname"], "den")
            stages = [e["stage"] for e in events]
            self.assertLess(stages.index("write"), stages.index("verify"))
            written = (d / "card.img").read_bytes()
            self.assertEqual(len(written), cards.FAKE_SIZE)
            o = Overlay(d / "card.img")
            fat = boot_partition(o)
            self.assertIn(b"FLACMN_MODEL='jack'", fat.read_file("flacmn.env"))
            self.assertNotIn(b"WIFI_COUNTRY='", fat.read_file("cmdline.txt"))
            self.assertEqual(fat.read_file("firstrun.sh"), FIRSTRUN)
            o.close()

    def test_write_order_and_a_bad_card(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "img"
            p.write_bytes(os.urandom(9 << 20))
            image = Overlay(p)
            order = writer._order(image.size)
            self.assertEqual(order[-1][0], 0)  # the head last
            self.assertEqual(sum(n for _, n in order), image.size)
            store = bytearray(image.size)

            def pwrite(off, data):
                store[off : off + len(data)] = data

            flaky = lambda off, n: bytes(store[off : off + n]) if off else b"\0" * n
            with self.assertRaisesRegex(writer.WriteError, "read back"):
                writer.write_and_verify(pwrite, flaky, lambda: None, image, lambda e: None, lambda: False)
            image.close()


if __name__ == "__main__":
    unittest.main()
