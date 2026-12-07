"""Load and validate the pipeline config file (YAML).

Secrets never live in the config file. The file only names the environment
variable that holds the upload token; the value is read from the environment
when the config is loaded.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

SOURCE_MODES = ("auto", "stream", "snapshot")
UPLOAD_METHODS = ("POST", "PUT")
UPLOAD_BODIES = ("multipart", "raw")
UPLOAD_DELIVERY = ("sequential", "multipart_batch")


class ConfigError(ValueError):
    """The config file is missing, malformed, or holds an invalid value."""


@dataclass(frozen=True)
class SourceConfig:
    url: str
    mode: str
    timeout_sec: float


@dataclass(frozen=True)
class CaptureConfig:
    interval_sec: float
    output_dir: Path
    filename_prefix: str


@dataclass(frozen=True)
class UploadConfig:
    enabled: bool
    url: str
    method: str
    body: str
    file_field: str
    fields: dict[str, str]
    headers: dict[str, str]
    timeout_sec: float
    retry_delay_sec: float
    keep_uploaded: bool
    delivery: str
    batch_id_template: str
    # Holds the resolved token, so it is kept out of repr() and logs.
    auth_headers: dict[str, str] = field(default_factory=dict, repr=False)


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    capture: CaptureConfig
    upload: UploadConfig


class _Section:
    """Typed access to one mapping of the config, with errors that name the key."""

    def __init__(self, values: Any, name: str = "") -> None:
        """``name`` is the dotted path of this mapping; empty for the file's top level."""
        if values is None:
            values = {}
        if not isinstance(values, dict):
            what = f"'{name}'" if name else "the config file"
            raise ConfigError(f"{what} must be a mapping of keys to values")
        self._values = values
        self._name = name
        self._known: set[str] = set()

    def _get(self, key: str) -> Any:
        self._known.add(key)
        return self._values.get(key)

    def _where(self, key: str) -> str:
        return f"{self._name}.{key}" if self._name else key

    def text(self, key: str, default: str | None = None, allow_empty: bool = False) -> str:
        value = self._get(key)
        if value is None:
            if default is None:
                raise ConfigError(f"'{self._where(key)}' is required")
            return default
        if not isinstance(value, str):
            # YAML reads bare words such as off, no or 123 as non-strings.
            raise ConfigError(f"'{self._where(key)}' must be a string (put the value in quotes)")
        if not value and not allow_empty:
            raise ConfigError(f"'{self._where(key)}' must not be empty")
        return value

    def url(self, key: str) -> str:
        value = self.text(key)
        parts = urlsplit(value)
        if parts.scheme not in ("http", "https") or not parts.netloc:
            raise ConfigError(
                f"'{self._where(key)}' must be an http:// or https:// URL, got {value!r}"
            )
        return value

    def positive_number(self, key: str, default: float | None = None) -> float:
        value = self._get(key)
        if value is None:
            if default is None:
                raise ConfigError(f"'{self._where(key)}' is required")
            return default
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ConfigError(f"'{self._where(key)}' must be a number")
        if value <= 0:
            raise ConfigError(f"'{self._where(key)}' must be greater than 0")
        return float(value)

    def flag(self, key: str, default: bool) -> bool:
        value = self._get(key)
        if value is None:
            return default
        if not isinstance(value, bool):
            raise ConfigError(f"'{self._where(key)}' must be true or false")
        return value

    def choice(self, key: str, choices: tuple[str, ...], default: str) -> str:
        value = self.text(key, default)
        for candidate in choices:
            if value.lower() == candidate.lower():
                return candidate
        raise ConfigError(
            f"'{self._where(key)}' must be one of {', '.join(choices)}, got {value!r}"
        )

    def string_map(self, key: str) -> dict[str, str]:
        value = self._get(key)
        if value is None:
            return {}
        if not isinstance(value, dict):
            raise ConfigError(f"'{self._where(key)}' must be a mapping of keys to values")
        return {str(name): str(item) for name, item in value.items()}

    def section(self, key: str) -> "_Section":
        return _Section(self._get(key), self._where(key))

    def reject_unknown_keys(self) -> None:
        unknown = sorted(str(key) for key in set(self._values) - self._known)
        if unknown:
            where = f"in '{self._name}'" if self._name else "at the top level"
            raise ConfigError(f"unknown key(s) {where}: {', '.join(unknown)}")


def _load_source(root: _Section) -> SourceConfig:
    section = root.section("source")
    config = SourceConfig(
        url=section.url("url"),
        mode=section.choice("mode", SOURCE_MODES, "auto"),
        timeout_sec=section.positive_number("timeout_sec", 10.0),
    )
    section.reject_unknown_keys()
    return config


def _load_capture(root: _Section, base_dir: Path) -> CaptureConfig:
    section = root.section("capture")
    output_dir = Path(section.text("output_dir", "frames")).expanduser()
    if not output_dir.is_absolute():
        output_dir = base_dir / output_dir
    prefix = section.text("filename_prefix", "frame")
    if "/" in prefix or "\\" in prefix:
        raise ConfigError("'capture.filename_prefix' must not contain path separators")
    config = CaptureConfig(
        interval_sec=section.positive_number("interval_sec"),
        output_dir=output_dir,
        filename_prefix=prefix,
    )
    section.reject_unknown_keys()
    return config


def _load_auth_headers(section: _Section, env: dict[str, str]) -> dict[str, str]:
    token_env = section.text("token_env", "", allow_empty=True)
    header = section.text("header", "Authorization")
    # An empty scheme sends the bare token, e.g. for an "X-API-Key" header.
    scheme = section.text("scheme", "Bearer", allow_empty=True)
    section.reject_unknown_keys()
    if not token_env:
        return {}
    token = env.get(token_env, "")
    if not token:
        raise ConfigError(
            f"environment variable {token_env} (named by 'upload.auth.token_env') is not set"
        )
    return {header: f"{scheme} {token}" if scheme else token}


def _load_upload(root: _Section, env: dict[str, str]) -> UploadConfig:
    section = root.section("upload")
    enabled = section.flag("enabled", True)
    auth = section.section("auth")
    config = UploadConfig(
        enabled=enabled,
        # The URL is only needed, and only validated, when uploading is on.
        url=section.url("url") if enabled else section.text("url", "", allow_empty=True),
        method=section.choice("method", UPLOAD_METHODS, "POST"),
        body=section.choice("body", UPLOAD_BODIES, "multipart"),
        file_field=section.text("file_field", "file"),
        fields=section.string_map("fields"),
        headers=section.string_map("headers"),
        timeout_sec=section.positive_number("timeout_sec", 30.0),
        retry_delay_sec=section.positive_number("retry_delay_sec", 10.0),
        keep_uploaded=section.flag("keep_uploaded", True),
        delivery=section.choice("delivery", UPLOAD_DELIVERY, "sequential"),
        batch_id_template=section.text(
            "batch_id_template", "capture-{session_start}", allow_empty=True
        ),
        auth_headers=_load_auth_headers(auth, env) if enabled else {},
    )
    section.reject_unknown_keys()
    return config


def load_config(path: Path, env: dict[str, str] | None = None) -> Config:
    """Read ``path`` and return the validated config.

    Relative ``capture.output_dir`` values resolve against the config file's
    directory, so the pipeline behaves the same from any working directory.
    """
    path = Path(path).expanduser().resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(
            f"config file not found: {path} "
            "(copy config.example.yaml to config.yaml and edit it)"
        ) from None
    except OSError as exc:
        raise ConfigError(f"cannot read config file {path}: {exc}") from None

    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"config file {path} is not valid YAML: {exc}") from None

    root = _Section(raw)
    config = Config(
        source=_load_source(root),
        capture=_load_capture(root, path.parent),
        upload=_load_upload(root, dict(os.environ) if env is None else env),
    )
    root.reject_unknown_keys()
    return config


def redact_url(url: str) -> str:
    """Drop credentials and the query string so a URL is safe to log."""
    parts = urlsplit(url)
    host = parts.hostname or ""
    if parts.port:
        host = f"{host}:{parts.port}"
    return f"{parts.scheme}://{host}{parts.path}"
