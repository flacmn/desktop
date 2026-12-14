# How the file checks work

**Scan audio** (Tools) decodes every song and asks one thing: does each file still decode to the audio it was saved with? That is the **damage check**. Each album's answer is its **Audio report**, on its page. It changes no file.

Settings has a **Quality check**, off by default. On, Scan audio also makes two calls it is sure of: **Upscaled from 16-bit** and **Made from an MP3, AAC or Vorbis file**. A song with neither call shows no quality verdict.

Scanning again asks: **What changed** scans only albums whose audio files changed since their report (an unchanged album keeps its report and its damage check's answer), **Everything** scans every album. **Scan this album** always scans it. Turning the Quality check on scans albums again for it.

## The damage check

FLAC stores a checksum (MD5) of the audio it holds. The damage check asks the reference `flac` decoder to decode every file and compare. Scan audio tests each album's files as it scans the album; only files in no album are tested afterwards. A file that fails is decoded once more, as a read that went wrong on a busy or ageing drive often passes the second time, and then by FFmpeg, whose decode is compared with the file's own checksum. Only a file that fails all three is called damaged, and it says why and where: "corrupt audio at 7:58", "file cut short at 0:36" or "audio doesn't match its checksum". A damaged file is then measured: where each damaged stretch starts (flac decoding through its errors) and the seconds affected (the damaged frames, or the samples FFmpeg can't decode, whichever is more). A file whose audio decodes cleanly but differs from its checksum can't be placed. Data after the last frame, such as an ID3v1 tag, stops flac but isn't damage: the checksum decides. A player skips a broken frame, so a damaged song can sound fine apart from a skip of a fraction of a second; the only fix is another copy of the file.

## The quality check

A FLAC file can hold audio that was once an MP3 or an AAC: converting it to FLAC keeps what the MP3 threw away thrown away. A 24-bit file can hold 16-bit audio. The check looks at the sound itself, not the file's label. A false alarm about a real album costs more trust than a missed copy, so it makes a call only on a trace a real recording can't leave. Where the sound stops, and moments where the top band drops out, prove nothing alone (FM radio, a mastering filter and a resampler stop the sound as sharply as an encoder), so they make no call.

Each song is measured in three 12-second excerpts, a third, halfway and four fifths of the way through.

### The codec's frame grid (AAC and Vorbis)

AAC and Vorbis code audio in overlapping blocks of 2,048 samples, every 1,024 samples, through a transform called the MDCT. They save bits by rounding many of its values to exactly zero. When the decoded audio is transformed again at exactly the encoder's block positions, those zeros come back; one sample off, they smear into small values. The check tries all 1,024 positions and looks for one where a sharp share of values is near zero. The shape of the block window that fits names the codec: AAC or Vorbis.

On the test set, real recordings scored at most 1.04 on this measure (the best position against the typical one), AAC at 256 kbps a median of 23 and Vorbis q6 a median of 44. The call needs 4, or 2.5 in two excerpts. The idea is that of the "inverse decoder" (Herre and Schug, 2000; Moehrs, Herre and Geiger, 2002) and of Derrien's AAC detector (2019), which reported no false positives on 1,576 files.

### MP3's frame grid

MP3 codes audio in granules of 576 samples through a hybrid filterbank: 32 polyphase bands, each split again by an MDCT. Like AAC, it rounds many values to exactly zero. The check runs the decoder's own filterbank backwards (ported from minimp3, which is public domain) at all 576 positions, over 12 granules in the band 2–15 kHz, and looks for one position where a sharp share of values is under a thousandth of their granule's mean. On the test set real recordings, AAC, Vorbis and Opus scored at most 1.41 on this measure, and MP3 at its own sample rate from 15 to 210 (108 of 120 copies, 128 kbps to 320 kbps and V0); on a 427-song library real songs scored at most 1.97. The call needs 5. Resampling after decoding breaks the grid, as it does AAC's.

### 16-bit audio in a 24-bit file

A 24-bit file whose lowest 8 bits are always zero holds 16-bit audio: **Upscaled from 16-bit**. This is read from 20 seconds in the middle of the song.

## What each result means

| Result | Means |
|---|---|
| Made from an MP3 file | MP3's frame grid found in the audio |
| Made from an AAC file | AAC's frame grid found in the audio |
| Made from an Ogg Vorbis file | Vorbis's frame grid found |
| Upscaled from 16-bit | A 24-bit file with 16-bit audio |
| Compressed | The files themselves are MP3, AAC, Ogg or Opus (their own format, no check) |

An album takes the worst call among its songs: one song made from a compressed file makes the album so, then 16-bit padding. The headline adds "· 6 of 12 songs" when not every song carries the call. The calls reach Albums, the album's page, Check library (its line Not the quality the files claim) and the phone. With the check off none of them is shown, and Send to phone picks formats from the files alone.

## What it can't see

- An MP3 or an AAC file decoded and then resampled (to 48 kHz, say): resampling breaks the frame grid.
- Opus, whose frames are a different size and shape.
- Audio upscaled from a lower sample rate: no call is made.

## How accurate it is

Measured on a test set of 580 files: 60-second clips of 20 CD rips across five decades, each copied 29 ways with a known answer (`tools/quality_corpus.py`).

| Should be | Right | No call | Wrong |
|---|---|---|---|
| Real recordings (200: CDs, resamples, FM radio, tape, steep filters) | 200 | 0 | 0 |
| 16-bit in 24 (20) | 20 | 0 | 0 |

No real recording was called made from a compressed file. The grid calls' own numbers are above: AAC and Vorbis, MP3.

## What an Audio report says

An album's Audio report gives each damaged song with where and how much is lost (and Check library's missing songs). With the Quality check on it also gives the call, and under each song's plot of each moment's highest frequency (time across, frequency up to the file's Nyquist frequency) its analysis: the format, the highest frequency, and the call's basis against its threshold (the AAC/Vorbis MDCT grid and MP3 filterbank grid contrast, the bits in use).

## References

- Herre and Schug: the inverse decoder for MPEG-2/4 AAC, recovering coding parameters from decoded audio. AES 109th Convention, 2000. <https://aes.org/publications/elibrary-page/?id=9082>
- Moehrs, Herre and Geiger: a working inverse decoder. AES 112th Convention, Munich, 2002, preprint 5576. <https://aes.org/publications/elibrary-page/?id=11346>
- Derrien. "Detection of Genuine Lossless Audio Files: Application to the MPEG-AAC Codec." Journal of the AES 67(3), 2019, pp. 116–123. <https://aes2.org/publications/elibrary-page/?id=19892>
- Lacroix, Prime, Remy and Derrien: Lossless Audio Checker, detecting upscaling, upsampling and AAC transcoding in lossless tracks. AES Convention, 2015. <https://aes2.org/publications/elibrary-page/?id=17972>
- Koops, Micchi and Quinton. "Robust lossy audio compression identification." ISMIR 2024, pp. 807–813. <https://arxiv.org/html/2407.21545v1>
- Seichter, Cuccovillo and Aichroth: AAC encoding detection and bitrate estimation with a convolutional neural network. ICASSP 2016, pp. 2069–2073. <https://publica.fraunhofer.de/handle/publica/391986>
- Kim and Rafii. "Lossy audio compression identification." EUSIPCO 2018, pp. 2459–2463. <https://new.eurasip.org/Proceedings/Eusipco/Eusipco2018/papers/1570436395.pdf>
- minimp3 (lieff), a public-domain (CC0) MP3 decoder: the synthesis window and filterbank ported in `mp3_grid.py`. <https://github.com/lieff/minimp3>
- Hydrogenaudio: MP3 scalefactor band 21 and LAME's lowpass. <https://hydrogenaudio.org/index.php?msg=661780>
- Xiph.Org: the FLAC format, including the audio MD5 in STREAMINFO. <https://xiph.org/flac/format.html>
