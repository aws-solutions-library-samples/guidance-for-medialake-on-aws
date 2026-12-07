#!/bin/sh
# Build-time installer for REDline inside the red-raw-mezzanine node image.
#
# Usage: install-redline.sh <build-assets-dir>
#
# Looks for exactly one REDline Makeself installer (REDline_Build_*_Installer.sh,
# as downloaded from RED) in <build-assets-dir>. When found it is verified,
# extracted WITHOUT running RED's embedded post-extract script (which only
# `cp`s files into /usr/local and insists on root), and its contents are placed
# where REDline's R3D SDK probes for them:
#
#   bin/REDline            -> /usr/local/bin/REDline
#   libs/*.so*             -> /usr/local/lib/
#
# The SDK loader looks for REDR3D-x64.so in exactly three places — the CWD,
# /usr/local/lib, and the directory holding the binary (verified with strace
# against 65.0.22); LD_LIBRARY_PATH alone is NOT enough, so /usr/local/lib it is.
#
# When nothing is staged the script records NOT_INSTALLED and exits 0: the
# image must still build for deployments without RED content (see Dockerfile).
# The handler reads $REDLINE_INSTALL_STATE and fails fast with the reason.
#
# Environment:
#   REDLINE_INSTALLER_MD5   optional; when non-empty the Makeself header's
#                           embedded MD5 must equal it, else the build fails.
set -eu

ASSETS_DIR="${1:?usage: install-redline.sh <build-assets-dir>}"
STATE_FILE="/opt/red/INSTALL_STATE"
PREFIX="/usr/local"
mkdir -p /opt/red "$PREFIX/bin" "$PREFIX/lib"

installer=""
count=0
for f in "$ASSETS_DIR"/REDline_Build_*_Installer.sh "$ASSETS_DIR"/REDline*.sh; do
    [ -f "$f" ] || continue
    case "$installer" in "$f") continue ;; esac
    installer="$f"
    count=$((count + 1))
done

if [ "$count" -eq 0 ]; then
    cat > "$STATE_FILE" <<'EOF'
NOT_INSTALLED
REDline was not staged when this image was built. RED's Software License
Agreement does not allow Media Lake to redistribute REDline, so the deploying
customer downloads it (https://www.red.com/downloads, accepting RED's licence),
uploads it to S3 under a key prefix of node-build-assets/, and publishes that
s3:// URI at SSM parameter
  {SSM_PREFIX}/pipeline-nodes/red-raw-mezzanine/build-assets/redline-installer-uri
then re-runs the pipeline-node image build. See the node README.
EOF
    echo "install-redline.sh: no REDline installer in $ASSETS_DIR — recording NOT_INSTALLED"
    exit 0
fi
if [ "$count" -gt 1 ]; then
    echo "install-redline.sh: ERROR — more than one REDline installer in $ASSETS_DIR; stage exactly one" >&2
    exit 1
fi

echo "install-redline.sh: installing from $installer"

# The Makeself header carries the archive's own MD5 (`MD5="..."`) and label.
embedded_md5=$(head -n 60 "$installer" | sed -n 's/^MD5="\([0-9a-f]*\)".*/\1/p' | head -n 1)
label=$(head -n 60 "$installer" | sed -n 's/^label="\(.*\)".*/\1/p' | head -n 1)
if [ -n "${REDLINE_INSTALLER_MD5:-}" ]; then
    if [ "$embedded_md5" != "$REDLINE_INSTALLER_MD5" ]; then
        echo "install-redline.sh: ERROR — installer MD5 '$embedded_md5' does not match REDLINE_INSTALLER_MD5 '$REDLINE_INSTALLER_MD5'" >&2
        exit 1
    fi
fi

work=$(mktemp -d)
# --noexec: do NOT run RED's ./REDline-install (needs root, only copies files).
# --check first so a truncated S3 download fails here, loudly, not at run time.
sh "$installer" --check
sh "$installer" --noexec --keep --target "$work/REDline"

if [ ! -x "$work/REDline/bin/REDline" ]; then
    echo "install-redline.sh: ERROR — archive did not contain bin/REDline" >&2
    exit 1
fi
if [ ! -f "$work/REDline/libs/REDR3D-x64.so" ]; then
    echo "install-redline.sh: ERROR — archive did not contain libs/REDR3D-x64.so" >&2
    exit 1
fi

# -d preserves the libmpg123.so -> libmpg123.so.0 symlink RED ships.
cp -df "$work/REDline/libs/"* "$PREFIX/lib/"
cp -f "$work/REDline/bin/REDline" "$PREFIX/bin/REDline"
chmod 0755 "$PREFIX/bin/REDline"
# The binary links libQt5*.so.5 but the archive ships libQt5*.so.5.3.2 with
# no SONAME symlinks. Create them explicitly — the Lambda base image has
# ldconfig only under /sbin (glibc-utils) and not on sh's PATH, so relying on
# it silently produced an image whose REDline could not load Qt.
for lib in "$PREFIX/lib"/libQt5*.so.5.*; do
    [ -f "$lib" ] || continue
    soname="${lib%%.so.5.*}.so.5"
    ln -sf "$(basename "$lib")" "$soname"
done
for lc in ldconfig /sbin/ldconfig /usr/sbin/ldconfig; do
    if command -v "$lc" >/dev/null 2>&1; then "$lc" || true; break; fi
done
rm -rf "$work"

# Smoke test: --help exits 1 by design but must print usage and must NOT print
# the SDK-initialisation failure (that is what a missing REDR3D-x64.so looks like).
# Run from the lib dir: the SDK also probes the CWD, so this passes wherever
# PREFIX is; at run time /usr/local/lib is probed regardless of CWD.
out=$(cd "$PREFIX/lib" && LD_LIBRARY_PATH="$PREFIX/lib${LD_LIBRARY_PATH:+:$LD_LIBRARY_PATH}" "$PREFIX/bin/REDline" --help 2>&1 || true)
case "$out" in
    *"R3DSDK Initialization failed"*)
        echo "install-redline.sh: ERROR — REDline cannot initialise the R3D SDK:" >&2
        echo "$out" | head -n 5 >&2
        exit 1 ;;
    *"--format"*) ;;
    *)
        echo "install-redline.sh: ERROR — REDline --help produced no usage text:" >&2
        echo "$out" | head -n 20 >&2
        exit 1 ;;
esac

sdk=$(echo "$out" | sed -n 's/.*Using R3DSDK version \(.*\)/\1/p' | head -n 1)
{
    echo "INSTALLED"
    echo "label=${label}"
    echo "installer_md5=${embedded_md5}"
    echo "r3dsdk=${sdk}"
} > "$STATE_FILE"
echo "install-redline.sh: installed ${label} (${embedded_md5}); SDK: ${sdk}"
