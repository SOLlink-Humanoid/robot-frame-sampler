"""Upload adapter interface for label-store backends.

Capture and scheduling live elsewhere; each storage (Roboflow, custom, …) subclasses
:class:`FrameUploader` and registers a URI scheme. See README and ``roboflow_uploader``
for the bundled reference implementation.
"""

from __future__ import annotations

import logging
import os
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

log = logging.getLogger(__name__)


class UploadError(Exception):
    """Backend rejected an upload or the transfer failed."""

    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class UploadStats:
    uploaded: int = 0
    rejected: int = 0


@dataclass(frozen=True)
class UploadBehavior:
    """Retry and local file handling shared by all backends."""

    keep_local_copy: bool
    retry_delay_sec: float


class FrameUploader(ABC):
    """Upload captured JPEG files to a labeling dataset / storage backend."""

    def __init__(self, behavior: UploadBehavior) -> None:
        self._behavior = behavior

    @abstractmethod
    def backend_name(self) -> str:
        """Short id for logs (e.g. ``roboflow``)."""

    @abstractmethod
    def describe_target(self) -> str:
        """Human-readable destination (safe to log; no secrets)."""

    @abstractmethod
    def upload_file(self, path: Path) -> None:
        """Send one file. Raise :class:`UploadError` on failure."""

    def upload_with_retries(self, path: Path) -> bool:
        import time

        while True:
            try:
                self.upload_file(path)
            except UploadError as exc:
                if not exc.retryable:
                    log.error("%s rejected %s: %s", self.backend_name(), path.name, exc)
                    return False
                log.warning(
                    "%s upload of %s failed, retrying in %.0fs: %s",
                    self.backend_name(),
                    path.name,
                    self._behavior.retry_delay_sec,
                    exc,
                )
                time.sleep(self._behavior.retry_delay_sec)
                continue
            except OSError as exc:
                log.error("cannot read %s: %s", path, exc)
                return False
            log.info(
                "uploaded %s to %s (%s)",
                path.name,
                self.backend_name(),
                self.describe_target(),
            )
            return True

    def drain_pending(
        self,
        paths: Iterable[Path],
        *,
        uploaded_dir: Path,
        failed_dir: Path,
        stats: UploadStats,
    ) -> None:
        for path in paths:
            if not path.is_file():
                continue
            if self.upload_with_retries(path):
                stats.uploaded += 1
                if self._behavior.keep_local_copy:
                    os.replace(path, uploaded_dir / path.name)
                else:
                    path.unlink()
            else:
                stats.rejected += 1
                os.replace(path, failed_dir / path.name)