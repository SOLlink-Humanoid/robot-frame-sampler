"""Upload captured JPEG files to an HTTP endpoint as one batch.

Frames are saved under ``pending/`` while the pipeline runs. When capture
stops (Ctrl+C or SIGTERM), every file in ``pending/`` is sent in a single
flush. For services such as Roboflow that accept one image per request, use
``delivery: sequential`` and put ``batch={batch_id}`` in the upload URL so every
image in the flush lands in the same project batch.
"""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

import requests

from config import UploadConfig

log = logging.getLogger(__name__)

RETRYABLE_STATUSES = frozenset({408, 425, 429})


class UploadError(Exception):
    """An upload did not succeed. ``retryable`` tells whether trying again can help."""

    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass(frozen=True)
class BatchContext:
    """Values shared by every file in one flush (placeholders in url / fields)."""

    batch_id: str
    session_start: str
    frame_count: int


@dataclass
class BatchUploadResult:
    uploaded: int = 0
    rejected: int = 0
    pending_left: int = 0


def _fill(template: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


def _file_context(path: Path) -> dict[str, str]:
    captured_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
    return {
        "filename": path.name,
        "captured_at": captured_at.isoformat(timespec="milliseconds"),
    }


class Uploader:
    """Uploads a set of pending JPEGs according to ``upload`` config."""

    def __init__(self, config: UploadConfig) -> None:
        self._config = config
        self._session = requests.Session()

    def upload_pending_batch(
        self,
        pending_dir: Path,
        uploaded_dir: Path,
        failed_dir: Path,
        batch: BatchContext,
    ) -> BatchUploadResult:
        """Send every ``*.jpg`` in ``pending_dir``, oldest first; retry while possible."""
        result = BatchUploadResult()
        while True:
            paths = sorted(pending_dir.glob("*.jpg"))
            if not paths:
                result.pending_left = 0
                return result

            before = len(paths)
            flush_batch = BatchContext(
                batch_id=batch.batch_id,
                session_start=batch.session_start,
                frame_count=len(paths),
            )
            if self._config.delivery == "multipart_batch":
                progressed = self._flush_multipart(
                    paths, uploaded_dir, failed_dir, flush_batch, result
                )
            else:
                progressed = self._flush_sequential(
                    paths, uploaded_dir, failed_dir, flush_batch, result
                )

            paths = sorted(pending_dir.glob("*.jpg"))
            result.pending_left = len(paths)
            if not paths:
                return result
            if not progressed:
                log.warning(
                    "%d frame(s) still pending; retrying batch upload in %.0fs",
                    len(paths),
                    self._config.retry_delay_sec,
                )
                time.sleep(self._config.retry_delay_sec)
            elif len(paths) >= before:
                # Some files were rejected (moved to failed/) but others may remain.
                continue

    def _template_values(self, batch: BatchContext, path: Path | None) -> dict[str, str]:
        values = {
            "batch_id": batch.batch_id,
            "session_start": batch.session_start,
            "frame_count": str(batch.frame_count),
        }
        if path is not None:
            values.update(_file_context(path))
        return values

    def _request(
        self,
        *,
        values: dict[str, str],
        files: list[tuple[str, tuple[str, bytes, str]]] | None,
        raw_body: bytes | None,
    ) -> None:
        config = self._config
        headers = {name: _fill(value, values) for name, value in config.headers.items()}
        headers.update(config.auth_headers)
        request: dict = {
            "method": config.method,
            "url": _fill(config.url, values),
            "timeout": config.timeout_sec,
            "allow_redirects": False,
            "headers": headers,
        }
        if files is not None:
            request["data"] = {name: _fill(value, values) for name, value in config.fields.items()}
            request["files"] = files
        else:
            headers.setdefault("Content-Type", "image/jpeg")
            request["data"] = raw_body

        try:
            response = self._session.request(**request)
        except requests.RequestException as exc:
            raise UploadError(str(exc), retryable=True) from exc

        status = response.status_code
        if 200 <= status < 300:
            return
        detail = " ".join(response.text[:200].split())
        raise UploadError(
            f"HTTP {status} {response.reason}: {detail}" if detail else f"HTTP {status} {response.reason}",
            retryable=status >= 500 or status in RETRYABLE_STATUSES,
        )

    def _move_after_success(self, path: Path, uploaded_dir: Path) -> None:
        if self._config.keep_uploaded:
            os.replace(path, uploaded_dir / path.name)
        else:
            path.unlink()

    def _flush_sequential(
        self,
        paths: list[Path],
        uploaded_dir: Path,
        failed_dir: Path,
        batch: BatchContext,
        result: BatchUploadResult,
    ) -> bool:
        """One HTTP request per file. Returns True if at least one file was uploaded."""
        progressed = False
        for path in paths:
            try:
                self._request(
                    values=self._template_values(batch, path),
                    files=[(self._config.file_field, (path.name, path.read_bytes(), "image/jpeg"))],
                    raw_body=None,
                )
            except UploadError as exc:
                if exc.retryable:
                    log.warning("upload of %s failed (batch %s): %s", path.name, batch.batch_id, exc)
                    return progressed
                os.replace(path, failed_dir / path.name)
                result.rejected += 1
                progressed = True
                log.error("upload of %s rejected: %s; moved to %s", path.name, exc, failed_dir)
                continue
            except OSError as exc:
                log.error("cannot read %s: %s", path, exc)
                return progressed

            self._move_after_success(path, uploaded_dir)
            result.uploaded += 1
            progressed = True
            log.info("uploaded %s (batch %s)", path.name, batch.batch_id)

        return progressed

    def _flush_multipart(
        self,
        paths: list[Path],
        uploaded_dir: Path,
        failed_dir: Path,
        batch: BatchContext,
        result: BatchUploadResult,
    ) -> bool:
        """One HTTP request carrying every file. All paths stay pending if it fails."""
        values = self._template_values(batch, paths[0] if paths else None)
        files: list[tuple[str, tuple[str, bytes, str]]] = []
        try:
            for path in paths:
                files.append((self._config.file_field, (path.name, path.read_bytes(), "image/jpeg")))
        except OSError as exc:
            log.error("cannot read pending files: %s", exc)
            return False

        try:
            self._request(values=values, files=files, raw_body=None)
        except UploadError as exc:
            log.warning(
                "batch upload of %d frame(s) failed (batch %s): %s",
                len(paths),
                batch.batch_id,
                exc,
            )
            return False

        for path in paths:
            try:
                self._move_after_success(path, uploaded_dir)
            except OSError as exc:
                log.error("cannot move %s after upload: %s", path, exc)
                return True
            result.uploaded += 1

        log.info("uploaded %d frame(s) in one request (batch %s)", len(paths), batch.batch_id)
        return True