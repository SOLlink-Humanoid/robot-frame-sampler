"""Read JPEG frames from a robot camera HTTP URL at a fixed interval.

Two kinds of URL are supported:

- MJPEG stream  (``Content-Type: multipart/x-mixed-replace``): one long-lived
  connection; frames between two sampling points are read and dropped.
- Snapshot      (one JPEG per request): the URL is polled once per interval.
"""

from __future__ import annotations

import logging
import time
from typing import Iterable, Iterator

import requests

from config import SourceConfig

log = logging.getLogger(__name__)

JPEG_START = b"\xff\xd8"
JPEG_END = b"\xff\xd9"

# Kept well below the size of any JPEG frame: on a stream sent without chunked
# transfer encoding a read blocks until this many bytes have arrived, so a
# large value would hold frames back and deliver them in bursts.
READ_CHUNK_BYTES = 1024
# Wait between reconnect attempts: doubles after each failure up to the
# maximum, so a robot that is switched off does not flood the log.
RECONNECT_DELAY_SEC = 1.0
MAX_RECONNECT_DELAY_SEC = 30.0
# A stream that never sends the next boundary must not grow the buffer forever.
MAX_FRAME_BYTES = 64 * 1024 * 1024


def parse_multipart_boundary(content_type: str) -> str | None:
    for part in content_type.split(";"):
        part = part.strip()
        if part.lower().startswith("boundary="):
            value = part.split("=", 1)[1].strip()
            if value.startswith('"') and value.endswith('"'):
                value = value[1:-1]
            return value or None
    return None


def ensure_jpeg(data: bytes) -> bytes:
    if not data.startswith(JPEG_START):
        raise ValueError(f"response is not a JPEG ({len(data)} bytes)")
    return data


def iter_mjpeg_frames(chunks: Iterable[bytes], boundary: str) -> Iterator[bytes]:
    """Yield each JPEG of a ``multipart/x-mixed-replace`` body.

    A frame is yielded once the boundary that follows it has arrived. Returns
    when the body ends.
    """
    # Some cameras declare "boundary=--name" yet still send "--name" between
    # parts, so match on the name without its leading dashes.
    delimiter = b"--" + boundary.lstrip("-").encode("ascii")
    # A delimiter split across two chunks leaves at most this many bytes behind.
    overlap = len(delimiter) - 1

    buf = bytearray()
    in_body = False  # True: buf starts at the first byte of a part's body
    scan_from = 0  # in a body: no delimiter starts before this offset

    for chunk in chunks:
        buf.extend(chunk)
        if len(buf) > MAX_FRAME_BYTES:
            raise ValueError(f"no complete frame within {MAX_FRAME_BYTES} bytes")

        while True:
            if not in_body:
                start = buf.find(delimiter)
                if start == -1:
                    del buf[: max(0, len(buf) - overlap)]
                    break
                del buf[:start]

                if buf[len(delimiter) : len(delimiter) + 2] == b"--":
                    return
                header_end = buf.find(b"\r\n\r\n", len(delimiter))
                if header_end == -1:
                    break
                del buf[: header_end + 4]
                in_body = True
                scan_from = 0

            end = buf.find(delimiter, scan_from)
            if end == -1:
                scan_from = max(0, len(buf) - overlap)
                break

            # Cut at the JPEG end marker: what follows it up to the boundary is
            # only line breaks (and dashes, for the cameras noted above).
            jpeg_end = buf.rfind(JPEG_END, 0, end)
            if jpeg_end == -1:
                raise ValueError(f"stream part is not a JPEG ({end} bytes)")
            yield ensure_jpeg(bytes(buf[: jpeg_end + len(JPEG_END)]))
            del buf[:end]
            in_body = False


def _mjpeg_boundary(response: requests.Response, mode: str) -> str | None:
    """Return the multipart boundary for a stream response, None for a snapshot."""
    content_type = response.headers.get("Content-Type", "")
    is_multipart = "multipart/x-mixed-replace" in content_type.lower()

    if mode == "snapshot" or (mode == "auto" and not is_multipart):
        return None

    boundary = parse_multipart_boundary(content_type) if is_multipart else None
    if boundary is None:
        raise ValueError(f"expected an MJPEG stream, got Content-Type {content_type!r}")
    return boundary


def sample_frames(
    source: SourceConfig,
    interval_sec: float,
    *,
    deadline: float | None = None,
) -> Iterator[bytes]:
    """Yield one JPEG about every ``interval_sec`` seconds until ``deadline`` (monotonic).

    Connection errors and broken streams are logged and retried, so the caller
    only ever sees frames.
    """
    last_yield = float("-inf")
    retry_delay = RECONNECT_DELAY_SEC

    while deadline is None or time.monotonic() < deadline:
        started = time.monotonic()
        problem = None
        try:
            with requests.get(
                source.url,
                stream=True,
                timeout=source.timeout_sec,
                headers={"Cache-Control": "no-cache"},
            ) as response:
                response.raise_for_status()
                boundary = _mjpeg_boundary(response, source.mode)

                if boundary is None:
                    jpeg = ensure_jpeg(response.content)
                    retry_delay = RECONNECT_DELAY_SEC
                    yield jpeg
                else:
                    log.info("connected to MJPEG stream")
                    chunks = response.iter_content(chunk_size=READ_CHUNK_BYTES)
                    for jpeg in iter_mjpeg_frames(chunks, boundary):
                        retry_delay = RECONNECT_DELAY_SEC
                        now = time.monotonic()
                        if now - last_yield >= interval_sec:
                            last_yield = now
                            yield jpeg
                    problem = "stream closed by the server"
        except (requests.RequestException, ValueError) as exc:
            problem = str(exc)

        if problem is None:
            # A snapshot was taken: wait out the rest of the interval.
            pause = interval_sec - (time.monotonic() - started)
        else:
            pause = retry_delay
            retry_delay = min(retry_delay * 2, MAX_RECONNECT_DELAY_SEC)
            log.warning("cannot read camera source: %s; retrying in %.0fs", problem, pause)

        if deadline is not None and time.monotonic() >= deadline:
            return
        if pause > 0:
            if deadline is not None:
                pause = min(pause, max(0.0, deadline - time.monotonic()))
            if pause > 0:
                time.sleep(pause)
