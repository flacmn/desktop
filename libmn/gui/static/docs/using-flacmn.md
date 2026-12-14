# Using flacmn

flacmn keeps a music collection in order: it shows your albums, checks that they're complete, tagged and what they claim to be, adds new music, and sends it to your phone, a Deck, a CD or another folder. It works on your files where they are; nothing is uploaded.

## Setting up

1. **Choose your music folder** in Settings › Music folders (or on first start). flacmn reads every album in it.
   **Add folder…** reads another folder too (a second drive, a NAS). flacmn never moves or renames files in added folders; new music goes to the first folder.
2. **Albums are folders named Artist/Album** (disc folders inside an album are fine). Anything else (loose songs, downloads, "Artist - Album [FLAC]" folders) is sorted with Tools › Organize files.
3. Choose **Light or dark** in Settings › Appearance, or follow the system.

flacmn needs `flac` and `ffmpeg`. They come with the app; Settings shows a Tools card only if one is missing.

## Browsing and playing

- **Albums** and **Artists** are grids of covers, A to Z. Search in the top bar finds albums by any tag, or artists by name. Arrow keys move between cards.
- An **album's page** shows its cover, details (quality, format, size, year, label, catalogue number) and songs. Each album's page is shown in a colour from its cover; choose another under the cover.
- **Play** plays the album. A song's **…** menu has Play Next, Add to Queue, Add to Playlist… and Like. The **heart** likes a song; liked songs are a playlist of their own in **Playlists**.
- A playlist's **Export** saves it as an M3U8 file other players read, or into the music folder's Playlists folder. **Import…** in Playlists makes a playlist from an M3U or M3U8 file; songs it can't find are shown as not found.
- **Now playing** is at the top bar's right. Its card has the Queue, the heart, and **×** to stop and clear what's playing.

## Fixing an album

On an album's page:

- **Edit tags** searches MusicBrainz for the release and shows every change before it's saved. *Keep mine* keeps a field as it is; *Only fill what's empty* never overwrites; *I have this album* takes a MusicBrainz release link. **Undo tag changes** puts the last save back.
- **Audio report** shows what Scan audio found: damaged songs, and with Settings' **Quality check** on each song's call, the chosen song's highest frequency over time and its measured analysis (see *How the file checks work*). An album not scanned yet says so, with **Scan this album**.
- **Find covers** looks up covers for the release; **Upload cover** uses an image of your own. The old cover goes to the Trash.

## Tools

The **Tools** tab has five, each a card: Check library, Scan audio, Clean tags, Even loudness and Organize files.

**Check library** reads every album's tags and files (quick: no song is decoded). A bar under its title shows the albums that must be fixed (red), are worth fixing (amber) and are fine (green). Under it is one line per problem, with how many:

- Red, must fix: **Damaged files**, **Wrong file extension** (an MP3 named .flac) and **Files that can't be read**.
- Amber, worth fixing: **Two copies of one album**, **Missing songs**, **Not the quality the files claim** (Quality check on: made from an MP3, AAC or Vorbis file, or upscaled from 16-bit), **Tags missing or disagreeing**, **No cover** and **Small cover**.
- Green when Scan audio's damage check found nothing; a ring for a note: **Not matched to MusicBrainz** and **Low quality**.

A line's button fixes all of it, each change shown before it's saved: **Rename to .mp3** (the audio isn't changed; Undo names them back), **Merge all** (each pair's plan, ticked, then merged), **Find covers for all** (the cover found for each album, ticked, with ‹ › for the others, then **Use**), **Check these files again** (tests only the listed files once more: one that passes leaves the list), and **Review all** for MusicBrainz matches. Tags and missing songs need each album's own fix; a quality line's album opens its **Audio report**.

Opening a line lists its albums. An album with two problems is on both lines. Each row's **Details** says what the problem means and what fixes it; a damaged file also says where it's damaged and the seconds affected.

**Check library again** runs it again. **Ignore** takes an album out of the lists (with **Ignore all** for a line); the foot says how many are ignored and shows them again.

The other cards:

- **Scan audio**: every song of every album, is it damaged? Each FLAC is checked against its checksum. With Settings' **Quality check** on (off by default) it also calls an album upscaled from 16-bit or made from an MP3, AAC or Vorbis file, and only when it's sure. Each album's result is its **Audio report**, on its page; this card lists the albums where something was found. Slow on a large library: it says how long first, and **Stop** keeps the albums done. Scanning again asks **What changed** (only albums whose files changed; seconds when none did) or **Everything**.
- **Clean tags**: "feat." moved from titles to the artist, stray spaces, all-capitals titles, one spelling of an artist, rippers' junk comments, sort names; each change shown first, and *Undo last tidy*.
- **Even loudness**: ReplayGain tags, so albums play at a similar level; the audio isn't changed.
- **Organize files**: **Sort by tags** lists the albums songs would go into (**Details** shows each song) and the files that stay where they are, with **Put in an album…** for those. Untick an album to leave it. Nothing moves until you press **Move**; *Undo the last sort* puts everything back.
- **Settings › Naming** chooses how Organize files and filing name albums (Artist/Album (Year), Artist/Year - Album or Artist/Album) and songs (01 - Title, 01 Title or Artist - 01 - Title), and whether singles and EPs get [Single] or [EP].

## Adding music

**Add Music** has two parts:

- **Files**: a folder or a .zip of downloaded albums. Tick the albums found and press **Next**: each is matched to MusicBrainz and checked, then *File* names and tags it and moves it into your library, *File as it is* keeps its tags. If you already have the album, it says so, and offers *Replace* when the new copy is better. The originals stay where they are.
- **CD**: rips a CD with a CD drive. Every track is read twice and compared, sectors that differ are read again, and the rip is tagged from MusicBrainz with a rip log beside it.

## Sending music

**Send Music** has:

- **Phone**: pair the flacmn phone app on the same Wi-Fi, pick albums and a size: *Small* (AAC 256 kbps), *Medium* (FLAC 16 bit 44.1 kHz) or *Large* (FLAC up to 24 bit 48 kHz). A size that won't fit says how much room is missing.
- **Deck**: sends albums to a flacmn Deck. Set one up in Settings › Deck (it writes the Deck's SD card); once paired, *Tune your room* measures your room with a microphone.
- **Burn a CD**: an audio CD, with CD-Text and the gap between songs you choose.
- **Copy to a folder**: albums copied as they are to another folder or drive, laid out Artist/Album. Nothing there is written over.

## Long jobs

Check library, Scan audio, Clean tags, Even loudness, Organize files and the like run one at a time. Before a long one starts, flacmn says how long it should take on your library. The strip under the top bar shows what's running, how far it is and the time left; **Stop** ends it and keeps what's done ("Stopping…" while it finishes the song or file it is on).

## Your files

flacmn changes files only when you ask: saving tags, renaming, moving, filing new albums, a fix in an Audio report. Every change says what it will do first. Tag saves, sorts and tidies can be undone; replaced files and covers go to the Trash.
