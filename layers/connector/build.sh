#!/bin/bash
# Build script for consolidated Connector Lambda Layer
#
# Packages all native binaries and Python packages needed by the
# connector classification engine into a single Lambda layer:
#   - ffprobe static binary (media container/codec detection)
#   - libmagic shared library + magic database + python-magic (MIME detection)
#   - pymediainfo, whose wheel bundles libmediainfo (rich media metadata)
#   - pikepdf, whose wheel bundles qpdf (PDF metadata and page count)
#
# lib/ holds libmagic.so.1 only. A missing library fails the build.
#
# Usage: ARCHITECTURE=arm64 PYTHON_VERSION=3.13 ./build.sh
#
# Must be run on Amazon Linux 2023 (or in a CodeBuild environment
# with the al2023 image) to get the correct shared libraries.

set -euo pipefail

ARCHITECTURE="${ARCHITECTURE:-arm64}"
PYTHON_VERSION="${PYTHON_VERSION:-3.13}"
OUTPUT_DIR="${OUTPUT_DIR:-/tmp/connector-layer}"
# Pin the ffprobe MAJOR version only. Minor and patch releases are accepted, a new
# major (changed output or flags) fails the build instead of reaching the Lambda.
FFMPEG_MAJOR="7"

echo "=== Building consolidated connector layer for ${ARCHITECTURE} ==="

# Clean and create output directory
rm -rf "$OUTPUT_DIR"
mkdir -p "$OUTPUT_DIR/bin"
mkdir -p "$OUTPUT_DIR/lib"
mkdir -p "$OUTPUT_DIR/share/misc"
mkdir -p "$OUTPUT_DIR/python"

# ─────────────────────────────────────────────────────────────
# 1. ffprobe static binary
# ─────────────────────────────────────────────────────────────
echo "--- [1/4] ffprobe ---"

case "$ARCHITECTURE" in
  arm64|aarch64)
    FFMPEG_ARCH="arm64"
    FALLBACK_ARCH="arm64"
    ;;
  x86_64)
    FFMPEG_ARCH="amd64"
    FALLBACK_ARCH="x64"
    ;;
  *)
    echo "ERROR: Unsupported architecture: $ARCHITECTURE"
    exit 1
    ;;
esac

DOWNLOAD_URL="https://johnvansickle.com/ffmpeg/releases/ffmpeg-release-${FFMPEG_ARCH}-static.tar.xz"
# johnvansickle.com is a single unmirrored host and has taken this build down
# before (a bare `curl -sL` there failed a whole deploy with SSL exit 35). Try
# it with retries, then fall back to the GitHub-hosted static build, which
# ships ffprobe as a gzipped standalone binary rather than a tarball.
FALLBACK_URL="https://github.com/eugeneware/ffmpeg-static/releases/latest/download/ffprobe-linux-${FALLBACK_ARCH}.gz"

FFPROBE_OUT="$OUTPUT_DIR/bin/ffprobe"
download_ok=""

# Downloads and the extracted archive live in a directory of this run's own. Fixed
# names in /tmp were shared by every run on the host, so two builds at once read and
# deleted each other's files. Removed on any exit.
work_dir=$(mktemp -d)
trap 'rm -rf "$work_dir"' EXIT
archive="$work_dir/ffmpeg-static.tar.xz"
fallback_gz="$work_dir/ffprobe.gz"

echo "Downloading ffprobe from: $DOWNLOAD_URL"
if curl -fsSL --retry 3 --retry-delay 5 --retry-connrefused \
     --connect-timeout 20 --max-time 300 \
     "$DOWNLOAD_URL" -o "$archive" \
   && [ -s "$archive" ] \
   && tar -tf "$archive" >/dev/null 2>&1; then
  echo "Extracting ffprobe binary..."
  # The archive's top directory is ffmpeg-<version>-<arch>-static.
  # sed, not head: head exits after one line, tar then dies of SIGPIPE, and
  # pipefail ends the script with status 141. sed reads the whole listing.
  archive_top=$(tar -tf "$archive" | sed -n 1p)
  archive_major=$(echo "$archive_top" | sed -n 's/^ffmpeg-\([0-9]*\)\..*/\1/p')
  if [ "$archive_major" != "$FFMPEG_MAJOR" ]; then
    echo "ERROR: primary archive is ffmpeg major '${archive_major:-unknown}' ($archive_top); this layer pins major ${FFMPEG_MAJOR}"
    exit 1
  fi
  # Extract into the private directory and search only there. Searching all of /tmp
  # made find exit 1 on any directory it cannot read (systemd's private ones), which
  # pipefail turned into a failed build, and could pick up an unrelated ffprobe.
  extract_dir="$work_dir/extract"
  mkdir -p "$extract_dir"
  tar -xf "$archive" -C "$extract_dir"
  FFPROBE_BIN=$(find "$extract_dir" -name ffprobe -type f | sed -n 1p)
  if [ -n "$FFPROBE_BIN" ]; then
    cp "$FFPROBE_BIN" "$FFPROBE_OUT"
    download_ok="primary"
  else
    echo "WARNING: ffprobe not found in archive; contents were:"
    tar -tf "$archive" | sed -n 1,20p
  fi
else
  echo "WARNING: primary ffprobe download failed or returned a bad archive."
fi

if [ -z "$download_ok" ]; then
  echo "Falling back to: $FALLBACK_URL"
  curl -fsSL --retry 3 --retry-delay 5 --retry-connrefused \
    --connect-timeout 20 --max-time 300 \
    "$FALLBACK_URL" -o "$fallback_gz"
  if [ ! -s "$fallback_gz" ]; then
    echo "ERROR: fallback ffprobe download failed (empty file)"
    exit 1
  fi
  gunzip -c "$fallback_gz" > "$FFPROBE_OUT"
  download_ok="fallback"
fi

if [ ! -s "$FFPROBE_OUT" ]; then
  echo "ERROR: ffprobe binary missing or empty after download ($download_ok)"
  exit 1
fi
chmod +x "$FFPROBE_OUT"
# Enforce the major pin on the binary itself (also covers the floating fallback).
ffprobe_banner=$("$FFPROBE_OUT" -version 2>/dev/null | head -1 || true)
ffprobe_major=$(echo "$ffprobe_banner" | sed -n 's/^ffprobe version [^0-9]*\([0-9]*\)\..*/\1/p')
if [ "$ffprobe_major" != "$FFMPEG_MAJOR" ]; then
  echo "ERROR: ffprobe major '${ffprobe_major:-unknown}' ($ffprobe_banner) does not match pinned major ${FFMPEG_MAJOR}"
  exit 1
fi
echo "ffprobe obtained via: $download_ok"

echo "ffprobe binary size: $(stat -f%z "$OUTPUT_DIR/bin/ffprobe" 2>/dev/null || stat -c%s "$OUTPUT_DIR/bin/ffprobe") bytes"

# ─────────────────────────────────────────────────────────────
# 2. libmagic + python-magic
# ─────────────────────────────────────────────────────────────
# libmagic is the only shared library this layer ships: python-magic is a pure
# Python ctypes binding and needs it from the system. A missing library or magic
# database fails the build; the copy loops used to skip a missing file silently.
echo "--- [2/4] libmagic + python-magic ---"

LIB_DIRS="${LIB_DIRS:-/usr/lib64 /usr/lib/aarch64-linux-gnu /usr/lib/x86_64-linux-gnu /usr/lib}"
MAGIC_DB_PATHS="${MAGIC_DB_PATHS:-/usr/share/misc/magic.mgc /usr/share/file/magic.mgc}"

# copy_first <description> <destination dir> <candidate path>...
copy_first() {
  local what="$1" dest="$2"
  shift 2
  for candidate in "$@"; do
    if [ -f "$candidate" ]; then
      cp "$candidate" "$dest/"
      echo "Copied $what from $candidate"
      return 0
    fi
  done
  echo "ERROR: $what not found (looked in: $*)"
  exit 1
}

echo "Installing file/libmagic..."
dnf install -y file-libs file 2>/dev/null || yum install -y file-libs file 2>/dev/null || \
  echo "WARNING: could not install file-libs; using the host's copy if it has one"

libmagic_candidates=()
for dir in $LIB_DIRS; do
  libmagic_candidates+=("$dir/libmagic.so.1")
done
# shellcheck disable=SC2086 # MAGIC_DB_PATHS is a space-separated list
copy_first "libmagic.so.1" "$OUTPUT_DIR/lib" "${libmagic_candidates[@]}"
# shellcheck disable=SC2086
copy_first "magic.mgc" "$OUTPUT_DIR/share/misc" $MAGIC_DB_PATHS

echo "Installing python-magic bindings..."
pip install python-magic --target "$OUTPUT_DIR/python" --quiet --no-cache-dir

# ─────────────────────────────────────────────────────────────
# 3. pymediainfo (wheel bundles libmediainfo)
# ─────────────────────────────────────────────────────────────
# AL2023 has no libmediainfo / libzen package. The manylinux pymediainfo wheel
# ships libmediainfo inside the package and loads it from there, so nothing is
# copied to lib/. Fail if the wheel did not bring it (an sdist install would not).
echo "--- [3/4] pymediainfo ---"
pip install pymediainfo --target "$OUTPUT_DIR/python" --quiet --no-cache-dir --only-binary=:all:
if ! compgen -G "$OUTPUT_DIR/python/pymediainfo/libmediainfo.so*" >/dev/null; then
  echo "ERROR: the pymediainfo wheel did not bundle libmediainfo (python/pymediainfo/libmediainfo.so*)"
  exit 1
fi

# ─────────────────────────────────────────────────────────────
# 4. pikepdf (wheel bundles qpdf)
# ─────────────────────────────────────────────────────────────
# AL2023's qpdf-libs is 10.x (libqpdf.so.28), not the libqpdf pikepdf links
# against. The manylinux pikepdf wheel vendors its own libqpdf in pikepdf.libs/.
echo "--- [4/4] pikepdf ---"
pip install pikepdf --target "$OUTPUT_DIR/python" --quiet --no-cache-dir --only-binary=:all:
if ! compgen -G "$OUTPUT_DIR/python/pikepdf.libs/libqpdf*.so*" >/dev/null; then
  echo "ERROR: the pikepdf wheel did not bundle qpdf (python/pikepdf.libs/libqpdf*.so*)"
  exit 1
fi

# ─────────────────────────────────────────────────────────────
# Cleanup and package
# ─────────────────────────────────────────────────────────────
echo "--- Cleanup ---"
find "$OUTPUT_DIR/python" -type d -name '__pycache__' -exec rm -rf {} + 2>/dev/null || true
find "$OUTPUT_DIR/python" -type d -name '*.dist-info' -exec rm -rf {} + 2>/dev/null || true
find "$OUTPUT_DIR/python" -type d -name 'tests' -exec rm -rf {} + 2>/dev/null || true

echo "Creating layer ZIP..."
cd "$OUTPUT_DIR"
zip -r /tmp/connector-layer.zip bin/ lib/ share/ python/ -q
LAYER_SIZE=$(stat -f%z /tmp/connector-layer.zip 2>/dev/null || stat -c%s /tmp/connector-layer.zip)
echo "Layer ZIP size: $((LAYER_SIZE / 1024 / 1024))MB ($LAYER_SIZE bytes)"

# Validate size (Lambda layer limit: 250MB unzipped)
MAX_SIZE=$((250 * 1024 * 1024))
if [ "$LAYER_SIZE" -gt "$MAX_SIZE" ]; then
  echo "ERROR: Layer ZIP exceeds 250MB limit"
  exit 1
fi

echo "=== Connector layer build complete ==="
echo "Output: /tmp/connector-layer.zip"
