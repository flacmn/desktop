#!/usr/bin/env bash
# Build a static flac and a small LGPL-only ffmpeg into packaging/bin for the macOS bundle.
#   packaging/tools/build_macos.sh            (on the Mac whose architecture you are building for)
# Homebrew's builds can't be bundled as they are: they link shared libraries from /opt/homebrew, and its ffmpeg is
# GPL. This ffmpeg has only what libmn uses: audio decoders and demuxers, the spectrum picture filter and PNG output,
# and for Send to phone the FLAC and ALAC encoders, Apple's own AAC encoder (AudioToolbox, part of macOS: no AAC
# encoder is shipped), LAME (LGPL) for MP3, the FLAC/M4A/MP3 muxers, and PCM formats and filters used by
# the audio tools.
set -euo pipefail

FLAC_VERSION=1.5.0
LAME_VERSION=3.100
FFMPEG_VERSION=8.0
export MACOSX_DEPLOYMENT_TARGET=11.0

ROOT="$(cd "$(dirname "$0")/../.." && pwd)"
BIN="$ROOT/packaging/bin"
WORK="$(mktemp -d)"
JOBS="$(sysctl -n hw.ncpu)"
mkdir -p "$BIN"
trap 'rm -rf "$WORK"' EXIT

fetch() {  # url out
  echo "fetching $1"
  curl -fsSL "$1" -o "$2"
  echo "  sha256 $(shasum -a 256 "$2" | cut -d' ' -f1)"
  printf '%s\n  sha256 %s\n' "$1" "$(shasum -a 256 "$2" | cut -d' ' -f1)" >> "$BIN/SOURCES.txt"
}

printf 'Third-party tools bundled with libmn (built from source on %s)\n\n' "$(uname -m)" > "$BIN/SOURCES.txt"

# ---- flac --------------------------------------------------------------------------------------------------------
fetch "https://github.com/xiph/flac/releases/download/$FLAC_VERSION/flac-$FLAC_VERSION.tar.xz" "$WORK/flac.tar.xz"
tar -xf "$WORK/flac.tar.xz" -C "$WORK"
cmake -S "$WORK/flac-$FLAC_VERSION" -B "$WORK/flac-build" -DCMAKE_BUILD_TYPE=Release -DBUILD_SHARED_LIBS=OFF \
  -DWITH_OGG=OFF -DCMAKE_DISABLE_FIND_PACKAGE_Intl=ON -DBUILD_DOCS=OFF -DBUILD_EXAMPLES=OFF -DBUILD_TESTING=OFF -DINSTALL_MANPAGES=OFF -DBUILD_CXXLIBS=OFF \
  -DCMAKE_OSX_DEPLOYMENT_TARGET="$MACOSX_DEPLOYMENT_TARGET" >/dev/null
cmake --build "$WORK/flac-build" -j "$JOBS" --target flacapp >/dev/null
cp "$(find "$WORK/flac-build" -type f -name flac -perm -u+x | head -1)" "$BIN/flac"
# the flac program is GPL-2.0-or-later (only libFLAC inside it is BSD): it ships as a separate program with both
# licences, and its source goes up with every release (release.yml)
cp "$WORK/flac-$FLAC_VERSION/COPYING.GPL" "$BIN/FLAC-LICENSE.txt"
cp "$WORK/flac-$FLAC_VERSION/COPYING.Xiph" "$BIN/LIBFLAC-LICENSE.txt"

# ---- lame (LGPL), linked into ffmpeg for MP3 -------------------------------------------------------------------
fetch "https://downloads.sourceforge.net/project/lame/lame/$LAME_VERSION/lame-$LAME_VERSION.tar.gz" "$WORK/lame.tar.gz"
tar -xzf "$WORK/lame.tar.gz" -C "$WORK"
cd "$WORK/lame-$LAME_VERSION"
sed -i '' '/^lame_init_old$/d' include/libmp3lame.sym    # 3.100 lists a symbol it doesn't define
./configure --prefix="$WORK/lame-out" --enable-static --disable-shared --disable-frontend --disable-decoder \
  --disable-dependency-tracking >/dev/null
make -j "$JOBS" install >/dev/null
cp COPYING "$BIN/LAME-LICENSE.txt"

# ---- ffmpeg (LGPL, audio only) -----------------------------------------------------------------------------------
fetch "https://ffmpeg.org/releases/ffmpeg-$FFMPEG_VERSION.tar.xz" "$WORK/ffmpeg.tar.xz"
tar -xf "$WORK/ffmpeg.tar.xz" -C "$WORK"
cd "$WORK/ffmpeg-$FFMPEG_VERSION"
# Intel: ffmpeg's SIMD needs nasm (the FLAC encode is ~65% slower without it); without nasm, build without it as before.
# Apple Silicon: the flag is harmless (NEON is separate) and kept.
X86ASM="--disable-x86asm"
if [ "$(uname -m)" = "x86_64" ] && command -v nasm >/dev/null; then X86ASM=""; fi
./configure --prefix="$WORK/ffmpeg-out" --enable-static --disable-shared --disable-autodetect --disable-doc \
  --disable-network --disable-ffplay --disable-ffprobe --disable-everything $X86ASM \
  --enable-protocol=file,pipe \
  --enable-demuxer=flac,mp3,wav,ogg,mov,aiff,ape,wv,aac,image2,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le \
  --enable-decoder=mjpeg,png,flac,mp3,mp3float,mp2,pcm_s16le,pcm_s24le,pcm_s32le,pcm_f32le,pcm_s16be,pcm_s24be,pcm_u8,aac,alac,vorbis,opus,ape,wavpack \
  --enable-parser=flac,mpegaudio,aac,vorbis,opus \
  --enable-encoder=pcm_f32le,pcm_s16le,pcm_s24le,pcm_s32le,png,flac,alac,aac_at,alac_at,mjpeg,libmp3lame \
  --enable-audiotoolbox --enable-libmp3lame \
  --extra-cflags="-I$WORK/lame-out/include" --extra-ldflags="-L$WORK/lame-out/lib" \
  --enable-muxer=pcm_f32le,pcm_s16le,pcm_s24le,pcm_s32le,wav,image2,null,flac,ipod,mp4,mp3 \
  --enable-filter=showspectrumpic,ebur128,hdcd,aresample,aformat,anull,format,scale,null,anullsink,nullsink \
  --enable-swresample --enable-swscale --enable-zlib >/dev/null
make -j "$JOBS" >/dev/null
cp ffmpeg "$BIN/"
cp COPYING.LGPLv2.1 "$BIN/FFMPEG-LICENSE.txt"

strip "$BIN/flac" "$BIN/ffmpeg"
"$BIN/flac" --version
"$BIN/ffmpeg" -hide_banner -version | head -1
if "$BIN/ffmpeg" -hide_banner -buildconf | grep -q -- "--enable-gpl"; then echo "GPL build: refusing" >&2; exit 1; fi
for tool in flac ffmpeg; do       # nothing may link outside the system
  if otool -L "$BIN/$tool" | tail -n +2 | grep -vqE '/usr/lib/|/System/Library/'; then
    echo "$tool links non-system libraries:" >&2; otool -L "$BIN/$tool" >&2; exit 1
  fi
done
bash "$ROOT/packaging/macos/syscapture/build.sh"                                                   # This Mac's sound
echo "tools ready in $BIN"
