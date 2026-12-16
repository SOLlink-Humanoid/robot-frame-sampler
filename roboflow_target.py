"""Parse roboflow:// workspace/project URLs (same scheme as yolo-train-publish)."""

from __future__ import annotations

import re

ROBOFLOW_SCHEME = re.compile(
    r"^roboflow://(?P<workspace>[^/?#]+)/(?P<project>[^/?#]+)(?:/(?P<version>[^/?#]+))?/?$",
    re.IGNORECASE,
)


def parse(url: str) -> tuple[str, str, str]:
    """Return workspace, project, version (or ``latest``). Raises ValueError if not roboflow://."""
    m = ROBOFLOW_SCHEME.match((url or "").strip())
    if not m:
        raise ValueError(f"not a roboflow:// URL: {url!r}")
    version = (m.group("version") or "latest").strip().lower()
    return m.group("workspace"), m.group("project"), version