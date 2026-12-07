"""Upload captured JPEG files to an HTTP endpoint.

Frames wait on disk in a ``pending`` directory until the endpoint accepts
them, so a network outage or a restart never drops a captured frame.
"""

from __future__ import annotations

import logging
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

import requests

from config import UploadConfig

log = logging.getLogger(__name__)

IDLE_POLL_SEC = 5.0
# Statuses worth retrying; any other 3xx/4xx will fail the same way next time.
RETRYABLE_STATUSES = frozenset({408, 425, 429})


class UploadError(Exception):
    """An upload did not succeed. ``retryable`` tells whether trying again can help."""

    def __init__(self, message: str, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


def _fill(template: str, values: dict[str, str]) -> str:
    for name, value in values.items():
        template = template.replace("{" + name + "}", value)
    return template


class Uploader:
    """Sends one JPEG file per request, as described by the ``upload`` config."""

    def __init__(self, config: UploadConfig) -> None:
        self._config = config
        self._session = requests.Session()

    def upload(self, path: Path) -> None:
        """Upload ``path``; raise UploadError unless the server answers 2xx."""
        config = self._config
        data = path.read_bytes()
        captured_at = datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc)
        values = {
            "filename": path.name,
            "captured_at": captured_at.isoformat(timespec="milliseconds"),
        }

        headers = {name: _fill(value, values) for name, value in config.headers.items()}
        headers.update(config.auth_headers)
        request = {
            "method": config.method,
            "url": _fill(config.url, values),
            "timeout": config.timeout_sec,
            # A followed redirect would turn the upload into a GET and report
            # that GET's status, so redirects are surfaced as errors instead.
            "allow_redirects": False,
        }
        if config.body == "multipart":
            request["data"] = {name: _fill(value, values) for name, value in config.fields.items()}
            request["files"] = {config.file_field: (path.name, data, "image/jpeg")}
        else:
            headers.setdefault("Content-Type", "image/jpeg")
            request["data"] = data

        try:
            response = self._session.request(headers=headers, **request)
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


class UploadWorker(threading.Thread):
    """Uploads the files in ``pending_dir``, oldest first, in the background.

    - success          -> moved to ``uploaded_dir`` (or deleted)
    - retryable error  -> stays pending, retried after ``retry_delay_sec``
    - rejected (4xx)   -> moved to ``failed_dir`` so it cannot block the queue
    """

    def __init__(
        self,
        uploader: Uploader,
        config: UploadConfig,
        pending_dir: Path,
        uploaded_dir: Path,
        failed_dir: Path,
    ) -> None:
        super().__init__(name="upload-worker", daemon=True)
        self._uploader = uploader
        self._config = config
        self._pending_dir = pending_dir
        self._uploaded_dir = uploaded_dir
        self._failed_dir = failed_dir
        self._wake = threading.Event()
        self._stopping = threading.Event()
        self.uploaded = 0
        self.rejected = 0

    def notify(self) -> None:
        """Tell the worker a new file is pending."""
        self._wake.set()

    def stop(self) -> None:
        """Ask the worker to finish: it drains what it can, then exits."""
        self._stopping.set()
        self._wake.set()

    def pending_count(self) -> int:
        return len(self._pending_files())

    def run(self) -> None:
        while not self._stopping.is_set():
            outcome = self._upload_oldest()
            if outcome is None:
                self._wake.wait(IDLE_POLL_SEC)
                self._wake.clear()
            elif outcome is False:
                self._stopping.wait(self._config.retry_delay_sec)

        # Shutting down: upload what is left, but stop at the first failure
        # instead of waiting out retries. The rest is picked up on next start.
        while self._upload_oldest():
            pass

    def _pending_files(self) -> list[Path]:
        return sorted(self._pending_dir.glob("*.jpg"))

    def _upload_oldest(self) -> bool | None:
        """Upload one file. True = handled, False = must retry, None = nothing pending."""
        pending = self._pending_files()
        if not pending:
            return None
        path = pending[0]

        try:
            try:
                self._uploader.upload(path)
            except UploadError as exc:
                if exc.retryable:
                    log.warning(
                        "upload of %s failed, will retry (%d frame(s) pending): %s",
                        path.name, len(pending), exc,
                    )
                    return False
                os.replace(path, self._failed_dir / path.name)
                self.rejected += 1
                log.error("upload of %s rejected: %s; moved to %s", path.name, exc, self._failed_dir)
                return True

            if self._config.keep_uploaded:
                os.replace(path, self._uploaded_dir / path.name)
            else:
                path.unlink()
        except OSError as exc:
            log.error("file error on %s: %s", path, exc)
            return False

        self.uploaded += 1
        log.info("uploaded %s", path.name)
        return True
