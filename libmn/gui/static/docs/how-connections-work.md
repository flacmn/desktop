# How Connections works

Connections finds albums linked to yours by the people who made them: artists, producers, writers, musicians, engineers and labels. It never uses what albums sound like, listening data or genres. It's on the computer only, never on the phone or the Deck.

## Your albums

Connections is your music folder, the one in Settings. Each time it opens it compares the folder with the albums it has: albums new to the folder are looked up on MusicBrainz, by the MusicBrainz IDs in their tags, with everyone credited on them and on each of their songs, and albums gone from the folder are taken out. A line over your albums says so while it works. An album without MusicBrainz IDs is counted, not added: **Edit tags** matches it.

Every answer is saved, so only what's new is asked, at one request a second.

Each album you own also gets its credits saved beside it, in a hidden `.flacmn-credits.json` in its folder, which the album page's **Credits** button shows. Send Music, the Deck and Copy to a folder never send that file.

## The rules

- Never an album by the same artist (a member's solo album still counts).
- Studio albums only: no live albums, compilations, mixtapes, remixes, EPs or reissues.
- No album twice: an album listed under one heading isn't listed under another.

## Shared Credits

The albums that share at least one person with the one you picked, most people shared first. Ties go to the roles that say most about how a record sounds: artist, then producer, then writer and musician, then engineer, then label.

Each row says why in one line, such as "Mike Dean produced both" or "Kid Cudi: musician here, artist there"; choose its title for everyone the two share. Each name is underlined: choosing it searches Wikipedia for that name in your browser (nothing is looked up in flacmn). The roles menu (Artist, Producer, Writer, Musician, Engineer, Label) shows only the albums linked through that role. The **Nodes** tab draws the same links as a map: the album in the middle, the people it shares on either side, the albums they lead to outside them; a person's name there searches Wikipedia too.

## Discover

Albums you don't own that share **no one** with the one you picked, but sit near it in the **credit embeddings**.

The credit embeddings give each of about 4 million albums 64 numbers, from who made it (see "The machine learning" below). Two albums made by overlapping circles of people (the same producers' collaborators, the same session players' bands) end up near each other even when no one worked on both.

Discover walks the nearest 100,000, nearest first, and splits what it finds in two:

- **Through People**: a path of people leads there in two albums at most, such as "The Life of Pablo → Ye (producer) → Blonde → Pharrell Williams (producer) → KAYTRAMINÉ". Each role is the person's on the album to its right. A writer credit alone doesn't count as a step: it's often a cover.
- **Similar Circles**: the nearest with no such path. Nothing but the embeddings puts them there.

Both lists are in order of nearness.

Each list shows 10, then **Generate more** for 10 more, going on from where the last look stopped. With `album-credits.sqlite` (every album's credits, from the same source as the embeddings) the paths are found without MusicBrainz; without it, Discover asks MusicBrainz.

## Where to get an album

Every album you don't own has **Find** beside its title: a small menu of the shops MusicBrainz lists for it (Bandcamp, Qobuz, 7digital, HDtracks, Apple Music, Tidal, Spotify, Deezer, SoundCloud, YouTube, Discogs, in that order), and a Bandcamp search. The links are looked up in the background for every result, Through People first, and saved once found. When MusicBrainz is busy, flacmn waits 30 s, then 1, 2, 4 and 5 minutes, and tries again.

## The machine learning

The credit embeddings are flacmn's own model, made by flacmn's research code (the music-embeddings project, written for a paper), not a service or anyone else's model. It learns where albums sit from who made them, and from nothing else: no audio, genres, tags, reviews or listening data go in.

1. **The graph.** Every album group in MusicBrainz is a point, compilations left out, and so is everyone credited on them: artists, producers, writers, musicians, engineers, and the labels. Each credit is a line between an album and its contributor; a credit on some of an album's songs is rolled up to the album. Someone credited on only one album is left out: they link nothing. That's millions of points and tens of millions of lines.
2. **Windowed ProNE.** Random walks along the lines (50 from every point) note which points turn up within 10 steps of each other. That table is factorised into 64 numbers for each point (a randomised singular value decomposition), and the numbers are then smoothed along the graph (spectral propagation, Zhang and colleagues, IJCAI 2019), so albums a few steps apart end up near each other. A walk from one album reaches its producer's other albums, their musicians, those musicians' bands: what the numbers keep is the shape of the circles of people, not any one link.
3. **What ships.** 3,982,309 albums × 64 numbers, kept as 16-bit numbers in `credit-embeddings.npz` in the data folder (about 580 MB). Reading it takes about a minute.
4. **In flacmn.** For the album you pick, flacmn compares its 64 numbers with every album's in the file, about 4 million comparisons (cosine similarity, an exact scan, no index or approximation), sorts them, and reads the credits of the nearest to split them into Through People and Similar Circles. Nothing is trained or sent anywhere on your computer.

The research tests it on things the model never saw: credits hidden before it was built (are the hidden person's other albums near?), and Wikidata's "influenced by" links (are influenced artists' albums nearer than chance?).

## What it can't do

- It only knows the credits MusicBrainz has. A sparsely credited album has few connections, however influential.
- Nearness in the embeddings is about who made the music, not how it sounds: two albums near each other can sound unalike.
- The embeddings are a snapshot: an album added to MusicBrainz after they were built isn't in them, and has nothing in Discover.
