"""Upload JPEG frames to a Roboflow dataset (one image per HTTP request)."""

from __future__ import annotations

import logging
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

import requests

from config import RoboflowConfig

log = logging.getLogger(__name__)

ROBOFLOW_UPLOAD_URL = "https://api.roboflow.com/{workspace}/{project}/upload"
RETRYABLE_STATUSES = frozenset({408, 425, 429})


class RoboflowUploadError(Exception):
    def __init__(self, message: str, *, retryable: bool) -> None:
        super().__init__(message)
        self.retryable = retryable


@dataclass
class UploadStats:
    uploaded: int = 0
    rejected: int = 0


class RoboflowUploader:
    def __init__(self, config: RoboflowConfig, *, batch_name: str) -> None:
        self._config = config
        self._batch_name = batch_name
        self._session = requests.Session()
        self._session.headers.setdefault("User-Agent", "robot-frame-sampler/1.0")
        self._endpoint = ROBOFLOW_UPLOAD_URL.format(
            workspace=config.workspace,
            project=config.project,
        )

    @property
    def batch_name(self) -> str:
        return self._batch_name

    def _params(self, path: Path) -> list[tuple[str, str]]:
        params: list[tuple[str, str]] = [
            ("batch", self._batch_name),
            ("split", self._config.split),
            ("name", path.name),
        ]
        if self._config.notes:
            params.append(("notes", self._config.notes))
        for tag in self._config.tags:
            params.append(("tag", tag))
        return params

    def upload_file(self, path: Path) -> None:
        data = path.read_bytes()
        params = self._params(path)
        headers = {"Authorization": f"Bearer {self._config.api_key}"}
        try:
            response = self._session.post(
                self._endpoint,
                params=params,
                headers=headers,
                files={"file": (path.name, data, "image/jpeg")},
                timeout=self._config.timeout_sec,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise RoboflowUploadError(str(exc), retryable=True) from exc

        if response.status_code == 401:
            params = [("api_key", self._config.api_key), *params]
            try:
                response = self._session.post(
                    self._endpoint,
                    params=params,
                    files={"file": (path.name, data, "image/jpeg")},
                    timeout=self._config.timeout_sec,
                    allow_redirects=False,
                )
            except requests.RequestException as exc:
                raise RoboflowUploadError(str(exc), retryable=True) from exc

        if 200 <= response.status_code < 300:
            return

        detail = " ".join(response.text[:200].split())
        message = (
            f"HTTP {response.status_code} {response.reason}: {detail}"
            if detail
            else f"HTTP {response.status_code} {response.reason}"
        )
        raise RoboflowUploadError(
            message,
            retryable=response.status_code >= 500 or response.status_code in RETRYABLE_STATUSES,
        )

    def upload_with_retries(self, path: Path) -> bool:
        while True:
            try:
                self.upload_file(path)
            except RoboflowUploadError as exc:
                if not exc.retryable:
                    log.error("Roboflow rejected %s: %s", path.name, exc)
                    return False
                log.warning(
                    "Roboflow upload of %s failed, retrying in %.0fs: %s",
                    path.name,
                    self._config.retry_delay_sec,
                    exc,
                )
                time.sleep(self._config.retry_delay_sec)
                continue
            except OSError as exc:
                log.error("cannot read %s: %s", path, exc)
                return False
            log.info("uploaded %s to Roboflow batch %r", path.name, self._batch_name)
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
                if self._config.keep_local_copy:
                    os.replace(path, uploaded_dir / path.name)
                else:
                    path.unlink()
            else:
                stats.rejected += 1
                os.replace(path, failed_dir / path.name)