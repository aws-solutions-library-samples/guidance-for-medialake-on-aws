"""Turn an S3 multipart upload that is still arriving into a readable, growing byte stream.

S3 GetPart reads one part of an in-progress upload. Parts land in any order
and their number fixes their position, so this module keeps:

* ``parts/<n>`` — every part fetched, in whatever order it arrived;
* ``spool.bin`` — the CONTIGUOUS PREFIX of the object: parts 1..N appended strictly in
  order, so it never has a hole a reader could mistake for real bytes.

:class:`UploadSpool` advances the prefix from ListParts + GetPart. :class:`SpoolServer`
serves ``spool.bin`` over loopback HTTP with byte ranges; a read beyond the bytes received
BLOCKS until they arrive (or the upload ends), which is what lets one ffmpeg decode a file
that is still being uploaded, seeks included.

Pure stdlib + an injected S3 client, so the spike, the node and the tests share it.
"""

from __future__ import annotations

import hashlib
import http.server
import logging
import os
import threading
import time
from dataclasses import dataclass, field
from functools import partial
from pathlib import Path
from typing import Any

log = logging.getLogger(__name__)

#: How long one blocked read waits for new bytes before re-checking the upload state.
_WAIT_SLICE_SECONDS = 1.0


class UploadAborted(RuntimeError):
    """The upload ended without an object: there is nothing more to read."""


@dataclass(frozen=True)
class FedPart:
    """One part as it was read into the prefix: what the completion check compares."""

    number: int
    size: int
    etag: str
    offset: int


@dataclass
class SpoolState:
    """What the spool knows, shared with the HTTP server under ``cond``."""

    frontier: int = 0  # bytes of the contiguous prefix in spool.bin
    done: bool = False  # no more bytes will ever be appended
    total: int | None = None  # object size, known once the upload completed
    aborted: bool = False
    fed: list[FedPart] = field(default_factory=list)
    cond: threading.Condition = field(default_factory=threading.Condition)


def composite_etag(part_etags: list[str]) -> str:
    """The ETag S3 gives a multipart object: MD5 of the binary part MD5s, then ``-<count>``."""
    digest = hashlib.md5(usedforsecurity=False)
    for etag in part_etags:
        digest.update(bytes.fromhex(etag.strip('"').split("-")[0]))
    return f"{digest.hexdigest()}-{len(part_etags)}"


class UploadSpool:
    """Fill ``spool.bin`` with the contiguous prefix of one in-progress multipart upload."""

    def __init__(
        self,
        s3: Any,
        bucket: str,
        key: str,
        upload_id: str,
        workdir: Path,
        *,
        poll_seconds: float = 2.0,
        max_bytes: int | None = None,
    ) -> None:
        self.s3, self.bucket, self.key, self.upload_id = s3, bucket, key, upload_id
        self.workdir = Path(workdir)
        self.parts_dir = self.workdir / "parts"
        self.parts_dir.mkdir(parents=True, exist_ok=True)
        self.path = self.workdir / "spool.bin"
        self.path.touch()
        self.poll_seconds = poll_seconds
        self.max_bytes = max_bytes
        self.state = SpoolState()
        self._have: dict[int, tuple[int, str]] = {}  # part -> (size, etag) on disk
        self._next = 1
        #: Parts read from the COMPLETED object rather than the in-progress upload.
        self._from_object: set[int] = set()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self.error: BaseException | None = None

    # -- S3 ---------------------------------------------------------------------------

    def list_parts(self) -> list[dict[str, Any]] | None:
        """Every uploaded part, or ``None`` once the upload no longer exists."""
        parts: list[dict[str, Any]] = []
        kwargs: dict[str, Any] = {
            "Bucket": self.bucket,
            "Key": self.key,
            "UploadId": self.upload_id,
        }
        while True:
            try:
                resp = self.s3.list_parts(**kwargs)
            except self.s3.exceptions.NoSuchUpload:
                return None
            parts.extend(resp.get("Parts") or [])
            if not resp.get("IsTruncated"):
                return parts
            kwargs["PartNumberMarker"] = resp["NextPartNumberMarker"]

    def _fetch(self, number: int, etag: str) -> int:
        resp = self.s3.get_part(
            Bucket=self.bucket, Key=self.key, UploadId=self.upload_id, PartNumber=number
        )
        tmp = self.parts_dir / f"{number}.tmp"
        size = 0
        with tmp.open("wb") as out:
            for chunk in iter(partial(resp["Body"].read, 1 << 20), b""):
                out.write(chunk)
                size += len(chunk)
        tmp.replace(self.parts_dir / str(number))
        self._have[number] = (size, etag)
        return size

    # -- prefix -----------------------------------------------------------------------

    def _advance(self) -> None:
        """Append parts ``_next``.. in order for as long as they are on disk."""
        while self._next in self._have:
            size, etag = self._have[self._next]
            src = self.parts_dir / str(self._next)
            with self.path.open("ab") as out, src.open("rb") as inp:
                for chunk in iter(partial(inp.read, 1 << 20), b""):
                    out.write(chunk)
            src.unlink()
            with self.state.cond:
                self.state.fed.append(FedPart(self._next, size, etag, offset=self.state.frontier))
                self.state.frontier += size
                self.state.cond.notify_all()
            log.info("spool advanced", extra={"part": self._next, "frontier": self.state.frontier})
            self._next += 1
            if self.max_bytes is not None and self.state.frontier > self.max_bytes:
                raise RuntimeError(
                    f"source exceeds the spool limit of {self.max_bytes} bytes; not streamed"
                )

    def poll_once(self) -> bool:
        """One ListParts + GetPart round. Returns False once the upload has ended."""
        parts = self.list_parts()
        if parts is None:
            return False
        for part in sorted(parts, key=lambda p: p["PartNumber"]):
            number = int(part["PartNumber"])
            if number < self._next or number in self._have:
                continue
            self._fetch(number, str(part["ETag"]))
        self._advance()
        return True

    def _finish(self) -> None:
        """The upload is gone: completed (object exists) or aborted (it does not)."""
        try:
            head = self.s3.head_object(Bucket=self.bucket, Key=self.key, PartNumber=1)
        except Exception:  # noqa: BLE001 - no object means the upload was aborted
            with self.state.cond:
                self.state.aborted = True
                self.state.done = True
                self.state.cond.notify_all()
            return
        parts_count = int(head.get("PartsCount") or 1)
        self.multipart = "PartsCount" in head
        self.final_etag = str(head.get("ETag") or "").strip('"')
        # Parts that landed between our last poll and the completion were never listed.
        # Read them from the completed OBJECT by part number: `GetObject(PartNumber=n)`
        # returns exactly that part's bytes, and their MD5 is the part's ETag (for
        # unencrypted / SSE-S3 objects), so the completion check below covers them too.
        while self._next <= parts_count:
            resp = self.s3.get_object(Bucket=self.bucket, Key=self.key, PartNumber=self._next)
            digest = hashlib.md5(usedforsecurity=False)
            dest = self.parts_dir / str(self._next)
            size = 0
            with dest.open("wb") as out:
                for chunk in iter(partial(resp["Body"].read, 1 << 20), b""):
                    out.write(chunk)
                    digest.update(chunk)
                    size += len(chunk)
            self._have[self._next] = (size, digest.hexdigest())
            self._from_object.add(self._next)
            self._advance()
        total = int(self.s3.head_object(Bucket=self.bucket, Key=self.key)["ContentLength"])
        with self.state.cond:
            self.state.total = total
            self.state.done = True
            self.state.cond.notify_all()

    final_etag = ""
    multipart = True

    def run(self) -> None:
        try:
            while not self._stop.is_set():
                if not self.poll_once():
                    self._finish()
                    return
                self._stop.wait(self.poll_seconds)
        except BaseException as exc:  # noqa: BLE001 - surfaced to the caller via .error
            self.error = exc
            with self.state.cond:
                self.state.done = True
                self.state.cond.notify_all()

    def start(self) -> None:
        self._thread = threading.Thread(target=self.run, name="spool", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=30)

    def join(self, timeout: float | None = None) -> None:
        if self._thread:
            self._thread.join(timeout)

    def read(self, offset: int, size: int) -> bytes:
        """``size`` bytes at ``offset`` of the object, waiting until they have arrived.

        Returns fewer bytes when the upload ends first (short object, or aborted).
        """
        st = self.state
        with st.cond:
            while st.frontier < offset + size and not st.done:
                st.cond.wait(_WAIT_SLICE_SECONDS)
            limit = min(offset + size, st.frontier)
        if limit <= offset:
            return b""
        with self.path.open("rb") as src:
            src.seek(offset)
            return src.read(limit - offset)

    # -- completion check ---------------------------------------------------------------

    def verify(self) -> tuple[bool, str]:
        """Whether the bytes encoded are exactly the completed object's bytes.

        A multipart object's ETag is the MD5 of its parts' binary MD5s plus ``-<count>``,
        so recomputing it from the parts we fed proves the object holds exactly those parts
        in that order: a re-uploaded part, a part left out of the completion, or a different
        part list all change it. Sizes are checked as well.
        """
        st = self.state
        if st.aborted:
            return False, "upload aborted"
        if st.total is None:
            return False, "upload not complete"
        fed = sum(p.size for p in st.fed)
        if fed != st.total:
            return False, f"fed {fed} bytes, object has {st.total}"
        if all(p.number in self._from_object for p in st.fed):
            # Every byte came from the completed object itself: right by construction.
            # (Their MD5s are not ETags on an SSE-KMS bucket, so they are not compared.)
            return True, "read from the completed object"
        if not self.multipart:
            expected = st.fed[0].etag.strip('"') if len(st.fed) == 1 else "<several parts>"
            if self.final_etag != expected:
                return False, f"object ETag {self.final_etag} != part fed {expected}"
            return True, "parts match the completed object"
        expected = composite_etag([p.etag for p in st.fed])
        if self.final_etag != expected:
            return False, f"object ETag {self.final_etag} != parts fed {expected}"
        return True, "parts match the completed object"


class SpoolServer:
    """Loopback HTTP server over ``spool.bin``; reads past the frontier block.

    The static ffmpeg in the node image cannot resolve DNS, so it reads a numeric loopback
    URL (same reason as audio-proxy's ``S3RangeProxy``). The object's size is unknown until
    the upload completes, so responses stream with chunked encoding and carry a total only
    once it is known.
    """

    def __init__(self, spool: UploadSpool) -> None:
        self.spool = spool
        self._server: http.server.ThreadingHTTPServer | None = None
        self._thread: threading.Thread | None = None
        self.requests: list[tuple[int, int | None]] = []

    def __enter__(self) -> str:
        spool, st, requests = self.spool, self.spool.state, self.requests

        class _Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args: Any) -> None:
                pass

            def handle_one_request(self) -> None:
                try:
                    super().handle_one_request()
                except (BrokenPipeError, ConnectionResetError):
                    self.close_connection = True

            def _range(self) -> tuple[int, int | None]:
                value = (self.headers.get("Range") or "").replace("bytes=", "")
                if not value:
                    return 0, None
                start, _, end = value.partition("-")
                return int(start or 0), (int(end) if end else None)

            def do_HEAD(self) -> None:  # noqa: N802
                self.send_response(200)
                self.send_header("Accept-Ranges", "bytes")
                if st.total is not None:
                    self.send_header("Content-Length", str(st.total))
                self.end_headers()

            def do_GET(self) -> None:  # noqa: N802
                start, end = self._range()
                requests.append((start, end))
                # Wait for the first requested byte (or the end of the upload).
                with st.cond:
                    while st.frontier <= start and not st.done:
                        st.cond.wait(_WAIT_SLICE_SECONDS)
                    if st.aborted or (st.done and start >= st.frontier):
                        self.send_response(416)
                        self.send_header("Content-Length", "0")
                        self.end_headers()
                        return
                    total = st.total
                self.send_response(206 if self.headers.get("Range") else 200)
                self.send_header("Accept-Ranges", "bytes")
                if total is not None:
                    last = total - 1 if end is None else min(end, total - 1)
                    self.send_header("Content-Range", f"bytes {start}-{last}/{total}")
                    self.send_header("Content-Length", str(last - start + 1))
                    chunked = False
                else:
                    self.send_header("Transfer-Encoding", "chunked")
                    chunked = True
                self.end_headers()
                pos, stop = start, (None if end is None else end + 1)
                with spool.path.open("rb") as src:
                    while stop is None or pos < stop:
                        with st.cond:
                            while st.frontier <= pos and not st.done:
                                st.cond.wait(_WAIT_SLICE_SECONDS)
                            limit = st.frontier
                        if pos >= limit:
                            break  # upload ended: no more bytes
                        want = min(limit, stop) - pos if stop is not None else limit - pos
                        src.seek(pos)
                        data = src.read(min(want, 1 << 20))
                        if not data:
                            break
                        if chunked:
                            self.wfile.write(f"{len(data):x}\r\n".encode() + data + b"\r\n")
                        else:
                            self.wfile.write(data)
                        pos += len(data)
                if chunked:
                    self.wfile.write(b"0\r\n\r\n")

        self._server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
        self._server.daemon_threads = True
        self._thread = threading.Thread(target=self._server.serve_forever, daemon=True)
        self._thread.start()
        return f"http://127.0.0.1:{self._server.server_address[1]}/source"

    def __exit__(self, *exc: Any) -> None:
        if self._server:
            self._server.shutdown()
            self._server.server_close()


def wait_until(predicate, timeout: float, interval: float = 0.5) -> bool:
    """Poll ``predicate`` until true or ``timeout`` seconds pass."""
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(interval)
    return predicate()


def env_int(name: str, default: int) -> int:
    try:
        return int(os.environ.get(name, default))
    except ValueError:
        return default
