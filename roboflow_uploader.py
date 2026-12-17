"""Upload adapter for Roboflow datasets.

Implements :class:`upload_base.FrameUploader`. This module is both the **reference
example** for new backends and the **supported built-in** path for Roboflow users
(configure ``roboflow://…``; no extra code required).
"""

from __future__ import annotations

import logging
from pathlib import Path

import requests

from config import Config, RoboflowConfig
from upload_base import FrameUploader, UploadBehavior, UploadError

log = logging.getLogger(__name__)

ROBOFLOW_UPLOAD_URL = "https://api.roboflow.com/dataset/{project}/upload"
RETRYABLE_STATUSES = frozenset({408, 425, 429})


class RoboflowUploader(FrameUploader):
    def __init__(
        self,
        config: RoboflowConfig,
        *,
        batch_name: str,
        behavior: UploadBehavior,
    ) -> None:
        super().__init__(behavior)
        self._config = config
        self._batch_name = batch_name
        self._session = requests.Session()
        self._session.headers.setdefault("User-Agent", "robot-frame-sampler/1.0")
        self._endpoint = ROBOFLOW_UPLOAD_URL.format(project=config.project)

    @property
    def batch_name(self) -> str:
        return self._batch_name

    def backend_name(self) -> str:
        return "roboflow"

    def describe_target(self) -> str:
        return (
            f"workspace={self._config.workspace} project={self._config.project} "
            f"batch={self._batch_name!r} split={self._config.split}"
        )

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
        params = [("api_key", self._config.api_key), *self._params(path)]
        try:
            response = self._session.post(
                self._endpoint,
                params=params,
                files={"file": (path.name, data, "image/jpeg")},
                timeout=self._config.timeout_sec,
                allow_redirects=False,
            )
        except requests.RequestException as exc:
            raise UploadError(str(exc), retryable=True) from exc

        if 200 <= response.status_code < 300:
            return

        detail = " ".join(response.text[:200].split())
        message = (
            f"HTTP {response.status_code} {response.reason}: {detail}"
            if detail
            else f"HTTP {response.status_code} {response.reason}"
        )
        raise UploadError(
            message,
            retryable=response.status_code >= 500 or response.status_code in RETRYABLE_STATUSES,
        )


def build_roboflow_uploader(
    config: Config, session_start: str, behavior: UploadBehavior
) -> FrameUploader:
    template = config.roboflow.batch_name_template
    batch_name = template.replace("{session_start}", session_start)
    return RoboflowUploader(config.roboflow, batch_name=batch_name, behavior=behavior)