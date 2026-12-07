"""Load and validate the pipeline config file (YAML).

Roboflow credentials live in ``config.yaml`` (git-ignored). Only
``config.example.yaml`` is tracked, with placeholders instead of real keys.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

SOURCE_MODES = ("auto", "stream", "snapshot")
ROBOFLOW_SPLITS = ("train", "valid", "test")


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
class RoboflowConfig:
    enabled: bool
    workspace: str
    project: str
    split: str
    batch_name_template: str
    tags: tuple[str, ...]
    notes: str
    timeout_sec: float
    retry_delay_sec: float
    keep_local_copy: bool
    api_key: str = field(default="", repr=False)


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    capture: CaptureConfig
    roboflow: RoboflowConfig


class _Section:
    """Typed access to one mapping of the config, with errors that name the key."""

    def __init__(self, values: Any, name: str = "") -> None:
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

    def string_list(self, key: str) -> tuple[str, ...]:
        value = self._get(key)
        if value is None:
            return ()
        if not isinstance(value, list):
            raise ConfigError(f"'{self._where(key)}' must be a list of strings")
        items = []
        for index, item in enumerate(value):
            if not isinstance(item, str) or not item:
                raise ConfigError(f"'{self._where(key)}[{index}]' must be a non-empty string")
            items.append(item)
        return tuple(items)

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


def _load_roboflow(root: _Section) -> RoboflowConfig:
    section = root.section("roboflow")
    enabled = section.flag("enabled", True)
    api_key = ""
    if enabled:
        api_key = section.text("api_key")
        if api_key.startswith("REPLACE_") or api_key == "YOUR_ROBOFLOW_API_KEY":
            raise ConfigError(
                f"'{section._where('api_key')}' still has the example placeholder; "
                "paste your private key in config.yaml"
            )
    else:
        section.text("api_key", "", allow_empty=True)

    config = RoboflowConfig(
        enabled=enabled,
        workspace=section.text("workspace") if enabled else section.text("workspace", "", allow_empty=True),
        project=section.text("project") if enabled else section.text("project", "", allow_empty=True),
        split=section.choice("split", ROBOFLOW_SPLITS, "train"),
        batch_name_template=section.text("batch_name_template", "robot-capture-{session_start}"),
        tags=section.string_list("tags"),
        notes=section.text("notes", "", allow_empty=True),
        timeout_sec=section.positive_number("timeout_sec", 30.0),
        retry_delay_sec=section.positive_number("retry_delay_sec", 10.0),
        keep_local_copy=section.flag("keep_local_copy", True),
        api_key=api_key,
    )
    section.reject_unknown_keys()
    return config


def load_config(path: Path) -> Config:
    """Read ``path`` and return the validated config."""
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
        roboflow=_load_roboflow(root),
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