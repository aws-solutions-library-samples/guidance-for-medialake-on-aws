# Connector Lambda Layer

Consolidated native binary and Python package layer for the connector
classification engine. Combines all external dependencies needed for
MIME detection, media metadata extraction, and PDF analysis.

## Layer Contents

```
bin/
└── ffprobe              # Static ffprobe binary (~30 MB)
lib/
└── libmagic.so.1        # libmagic shared library (~2 MB), the only one in lib/
share/
└── misc/
    └── magic.mgc        # Compiled magic database (~8 MB)
python/
├── magic/               # python-magic bindings (ctypes, loads /opt/lib/libmagic.so.1)
├── pymediainfo/         # pymediainfo, with the wheel's bundled libmediainfo.so.0
├── pikepdf/             # pikepdf bindings
└── pikepdf.libs/        # libqpdf and its dependencies, bundled by the pikepdf wheel
```

Amazon Linux 2023 has no libmediainfo or libzen package, and its qpdf-libs
(libqpdf.so.28) is not the libqpdf pikepdf links against. The pymediainfo and
pikepdf manylinux wheels bundle their own copies, so the build installs them as
wheels only (`--only-binary=:all:`) and does not copy those libraries to `lib/`.

## Components

| Component | Purpose |
|-----------|---------|
| ffprobe | Container/codec detection from partial media reads |
| libmagic + python-magic | MIME type detection from file header bytes |
| pymediainfo + libmediainfo | Rich media metadata (duration, bitrate, tracks) |
| pikepdf + qpdf | PDF metadata and page count extraction |

## Build

The layer is built via CodeBuild using the `build-native-layer.yml` buildspec.
It installs `file-libs` from the Amazon Linux 2023 repos for libmagic and downloads
the static ffprobe binary from John Van Sickle's builds (GitHub-hosted fallback).
Only the ffprobe major version is pinned (`FFMPEG_MAJOR` in `build.sh`); minor and patch
releases flow through, and a different major fails the build.

The build fails when libmagic, the magic database, or a library a wheel should
have bundled is missing. `LIB_DIRS` and `MAGIC_DB_PATHS` override where it looks
for libmagic and the magic database (`layers/tests/test_connector_layer_build.py`
uses them).

```bash
# Local build (must be on Amazon Linux 2023)
ARCHITECTURE=arm64 PYTHON_VERSION=3.13 ./build.sh
```

## Usage

When attached to a Lambda function, binaries and libraries are available at:

| Path | Description |
|------|-------------|
| `/opt/bin/ffprobe` | ffprobe binary |
| `/opt/lib/libmagic.so.1` | libmagic shared library |
| `/opt/python/pymediainfo/libmediainfo.so.0` | MediaInfo, loaded by pymediainfo |
| `/opt/python/pikepdf.libs/libqpdf-*.so.*` | QPDF, loaded by pikepdf |
| `/opt/share/misc/magic.mgc` | Magic database |

Environment variables to set:
- `MAGIC=/opt/share/misc/magic.mgc`
- `LD_LIBRARY_PATH=/opt/lib:$LD_LIBRARY_PATH`
- `PATH=/opt/bin:$PATH`

Python packages are importable directly (`import magic`, `import pymediainfo`,
`import pikepdf`).

## Architecture

- **arm64** (Graviton) — matches the per-connector Lambda architecture
- Compatible with Python 3.13 runtime on Amazon Linux 2023
