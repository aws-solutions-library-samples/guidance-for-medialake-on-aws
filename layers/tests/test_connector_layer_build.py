"""layers/connector/build.sh fails loudly on a missing library.

On AL2023 the old script asked dnf for libmediainfo, libzen and qpdf-libs, none of
which exist there in a usable form, and its copy loops skipped every missing file in
silence: the layer shipped lib/libmagic.so.1 only while the README described three
more libraries. pymediainfo's and pikepdf's wheels bundle those libraries, so the
script now relies on the wheels, checks they did bundle them, and fails when
libmagic, the magic database or a bundled library is missing.

The script runs for real against stub ``curl`` / ``dnf`` / ``yum`` / ``pip`` / ``zip``
on PATH, with the library search paths pointed at a temporary directory.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tarfile
import uuid
from pathlib import Path

import pytest

BUILD_SH = Path(__file__).resolve().parents[1] / "connector" / "build.sh"

_STUBS = {
    # The primary ffprobe host fails; the fallback serves a gzipped binary.
    "curl": """#!/bin/bash
out=""; url=""
while [ $# -gt 0 ]; do
  case "$1" in
    -o) out="$2"; shift 2 ;;
    http*) url="$1"; shift ;;
    *) shift ;;
  esac
done
[ -n "${STUB_CURL_LOG:-}" ] && echo "$out" >> "$STUB_CURL_LOG"
case "$url" in
  *johnvansickle*)
    [ -n "${STUB_PRIMARY_ARCHIVE:-}" ] && cp "$STUB_PRIMARY_ARCHIVE" "$out" && exit 0
    exit 22 ;;
esac
printf '#!/bin/sh\necho "ffprobe version 7.0.2-static"\n' | gzip -c > "$out"
""",
    "dnf": "#!/bin/bash\nexit 1\n",
    "yum": "#!/bin/bash\nexit 1\n",
    # pip install <pkg> --target <dir> ...: lay down the package, and its bundled
    # native library unless the test says the wheel lacks it.
    "pip": """#!/bin/bash
pkg="$2"; target=""
while [ $# -gt 0 ]; do
  case "$1" in --target) target="$2"; shift 2 ;; *) shift ;; esac
done
mkdir -p "$target"
case "$pkg" in
  python-magic) mkdir -p "$target/magic" ;;
  pymediainfo)
    mkdir -p "$target/pymediainfo"
    [ -z "${STUB_NO_MEDIAINFO:-}" ] && touch "$target/pymediainfo/libmediainfo.so.0" ;;
  pikepdf)
    mkdir -p "$target/pikepdf" "$target/pikepdf.libs"
    [ -z "${STUB_NO_QPDF:-}" ] && touch "$target/pikepdf.libs/libqpdf-dd2c140c.so.30.4.2" ;;
esac
exit 0
""",
    "zip": "#!/bin/bash\necho stub > /tmp/connector-layer.zip\n",
}


@pytest.fixture
def build_env(tmp_path):
    if shutil.which("gzip") is None or shutil.which("bash") is None:
        pytest.skip("needs bash and gzip")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    for name, body in _STUBS.items():
        path = bin_dir / name
        path.write_text(body)
        path.chmod(0o755)
    libs = tmp_path / "syslib"
    libs.mkdir()
    (libs / "libmagic.so.1").write_bytes(b"\x7fELF")
    magic_db = tmp_path / "magic.mgc"
    magic_db.write_bytes(b"magic")
    env = {
        **os.environ,
        "PATH": f"{bin_dir}:{os.environ['PATH']}",
        "OUTPUT_DIR": str(tmp_path / "out"),
        "LIB_DIRS": str(libs),
        "MAGIC_DB_PATHS": str(magic_db),
        "ARCHITECTURE": "arm64",
    }
    return tmp_path, env, libs, magic_db


def _run(env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(
        ["bash", str(BUILD_SH)], env=env, capture_output=True, text=True, timeout=120
    )


def test_the_layer_ships_libmagic_and_the_wheels_bundled_libraries(build_env):
    tmp_path, env, _, _ = build_env
    result = _run(env)
    assert result.returncode == 0, result.stdout + result.stderr
    out = tmp_path / "out"
    assert sorted(p.name for p in (out / "lib").iterdir()) == ["libmagic.so.1"]
    assert (out / "share/misc/magic.mgc").is_file()
    assert (out / "python/pymediainfo/libmediainfo.so.0").is_file()
    assert list((out / "python/pikepdf.libs").glob("libqpdf*.so*"))


def test_a_missing_libmagic_fails_the_build(build_env):
    _, env, libs, _ = build_env
    (libs / "libmagic.so.1").unlink()
    result = _run(env)
    assert result.returncode != 0
    assert "libmagic.so.1 not found" in result.stdout


def test_a_missing_magic_database_fails_the_build(build_env):
    _, env, _, magic_db = build_env
    magic_db.unlink()
    result = _run(env)
    assert result.returncode != 0
    assert "magic.mgc not found" in result.stdout


@pytest.mark.parametrize(
    ("flag", "message"),
    [("STUB_NO_MEDIAINFO", "did not bundle libmediainfo"), ("STUB_NO_QPDF", "did not bundle qpdf")],
)
def test_a_wheel_without_its_bundled_library_fails_the_build(build_env, flag, message):
    _, env, _, _ = build_env
    result = _run({**env, flag: "1"})
    assert result.returncode != 0
    assert message in result.stdout


def test_a_large_primary_archive_is_read_without_a_broken_pipe(build_env):
    """Reading the archive's first entry must not end the script with SIGPIPE.

    Under ``set -o pipefail``, ``tar -tf ... | head -1`` fails with status 141 when
    head exits before tar has written its whole listing. A listing larger than a
    pipe buffer makes that happen on every run.
    """
    if shutil.which("xz") is None:
        pytest.skip("needs xz")
    tmp_path, env, _, _ = build_env
    top = f"ffmpeg-7.0.2-arm64-static-{uuid.uuid4().hex}"
    src = tmp_path / "src" / top
    src.mkdir(parents=True)
    (src / "ffprobe").write_text('#!/bin/sh\necho "ffprobe version 7.0.2-static"\n')
    (src / "ffprobe").chmod(0o755)
    filler = src / "filler"
    filler.mkdir()
    for i in range(3000):
        (filler / f"{i:05d}-{'x' * 60}").write_bytes(b"")
    archive = tmp_path / "primary.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        tar.add(src, arcname=top)
    try:
        result = _run({**env, "STUB_PRIMARY_ARCHIVE": str(archive)})
    finally:
        shutil.rmtree(Path("/tmp") / top, ignore_errors=True)
    assert result.returncode == 0, result.stdout + result.stderr
    assert "Extracting ffprobe binary" in result.stdout


def test_an_unreadable_directory_in_tmp_does_not_fail_the_build(build_env):
    """The ffprobe search must not walk /tmp: find exits 1 on a directory it cannot read.

    Hosts running systemd keep root-only ``/tmp/systemd-private-*`` directories. A
    search over all of /tmp then ended the script under ``set -e -o pipefail``.
    """
    if shutil.which("xz") is None:
        pytest.skip("needs xz")
    if os.geteuid() == 0:
        pytest.skip("root can read any directory, so none is unreadable")
    tmp_path, env, _, _ = build_env
    top = f"ffmpeg-7.0.2-arm64-static-{uuid.uuid4().hex}"
    src = tmp_path / "src" / top
    src.mkdir(parents=True)
    (src / "ffprobe").write_text('#!/bin/sh\necho "ffprobe version 7.0.2-static"\n')
    (src / "ffprobe").chmod(0o755)
    archive = tmp_path / "primary.tar.xz"
    with tarfile.open(archive, "w:xz") as tar:
        tar.add(src, arcname=top)
    locked = Path("/tmp") / f"unreadable-{uuid.uuid4().hex}"
    locked.mkdir()
    locked.chmod(0)
    try:
        result = _run({**env, "STUB_PRIMARY_ARCHIVE": str(archive)})
    finally:
        locked.chmod(0o700)
        locked.rmdir()
    assert result.returncode == 0, result.stdout + result.stderr
    assert "ffprobe obtained via: primary" in result.stdout


def test_downloads_go_to_a_private_directory_not_a_shared_tmp_name(build_env):
    """Two builds at once must not share a download path.

    The script used to download to the fixed names ``/tmp/ffmpeg-static.tar.xz`` and
    ``/tmp/ffprobe.gz``. Two runs at the same time (these tests under pytest-xdist)
    then read and deleted each other's files: one run's ``gunzip`` found no file.
    """
    tmp_path, env, _, _ = build_env
    log = tmp_path / "curl-outputs.log"
    result = _run({**env, "STUB_CURL_LOG": str(log)})
    assert result.returncode == 0, result.stdout + result.stderr
    outputs = [Path(line) for line in log.read_text().splitlines() if line]
    assert len(outputs) == 2, outputs  # the primary try, then the fallback
    for out in outputs:
        assert out.parent != Path("/tmp"), f"{out} is a shared name in /tmp"
    assert len({out.parent for out in outputs}) == 1, "one private directory per run"
    assert not outputs[0].parent.exists(), "the private directory is removed at the end"


def test_builds_running_at_the_same_time_do_not_disturb_each_other(build_env):
    """Eight builds at once, each with its own output directory, all succeed."""
    from concurrent.futures import ThreadPoolExecutor

    tmp_path, env, _, _ = build_env
    envs = [{**env, "OUTPUT_DIR": str(tmp_path / f"out-{i}")} for i in range(8)]
    with ThreadPoolExecutor(max_workers=len(envs)) as pool:
        results = list(pool.map(_run, envs))
    failed = [r.stdout + r.stderr for r in results if r.returncode != 0]
    assert not failed, f"{len(failed)} of {len(results)} failed; first:\n{failed[0]}"
    for r in results:
        assert "ffprobe obtained via: fallback" in r.stdout
