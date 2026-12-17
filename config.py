"""Load ``local/config.yaml`` and ``local/credentials.yaml``.

``label_source.url`` picks the upload backend by URI scheme (e.g. ``roboflow://…``).
Credentials for each backend live in ``local/credentials.yaml`` (never committed).
Roboflow URLs match yolo-train-publish:
``roboflow://<workspace>/<project>/<version|latest>`` with ``label_source.token``.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

import yaml

from roboflow_target import parse as parse_roboflow_url

SOURCE_MODES = ("auto", "stream", "snapshot")
ROBOFLOW_SPLITS = ("train", "valid", "test")
REPO_ROOT = Path(__file__).resolve().parent
LOCAL_DIR = REPO_ROOT / "local"
DEFAULT_CONFIG_PATH = LOCAL_DIR / "config.yaml"
DEFAULT_CREDENTIALS_PATH = LOCAL_DIR / "credentials.yaml"
PLACEHOLDER_TOKENS = frozenset({"", "YOUR_ROBOFLOW_API_KEY", "REPLACE_WITH_YOUR_ROBOFLOW_API_KEY"})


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
    duration_sec: float
    output_dir: Path
    filename_prefix: str


@dataclass(frozen=True)
class LabelSourceConfig:
    url: str
    auth: str


@dataclass(frozen=True)
class UploadConfig:
    """Backend-agnostic upload settings."""

    enabled: bool
    keep_local_copy: bool
    retry_delay_sec: float


@dataclass(frozen=True)
class RoboflowConfig:
    workspace: str
    project: str
    version: str
    split: str
    batch_name_template: str
    tags: tuple[str, ...]
    notes: str
    timeout_sec: float
    api_key: str = field(default="", repr=False)


@dataclass(frozen=True)
class Config:
    source: SourceConfig
    capture: CaptureConfig
    label_source: LabelSourceConfig
    upload: UploadConfig
    roboflow: RoboflowConfig


class _Section:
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

    def url_http(self, key: str) -> str:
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


def _read_yaml(path: Path, *, missing_hint: str) -> dict:
    path = path.expanduser().resolve()
    try:
        text = path.read_text(encoding="utf-8")
    except FileNotFoundError:
        raise ConfigError(f"file not found: {path} ({missing_hint})") from None
    except OSError as exc:
        raise ConfigError(f"cannot read {path}: {exc}") from None
    try:
        raw = yaml.safe_load(text)
    except yaml.YAMLError as exc:
        raise ConfigError(f"{path.name} is not valid YAML: {exc}") from None
    if not isinstance(raw, dict):
        raise ConfigError(f"{path.name} must be a YAML mapping at the top level")
    return raw


def _credential(creds: dict, section: str, key: str) -> str:
    block = creds.get(section)
    if not isinstance(block, dict):
        return ""
    value = block.get(key)
    return value.strip() if isinstance(value, str) else ""


def _load_source(root: _Section) -> SourceConfig:
    section = root.section("source")
    config = SourceConfig(
        url=section.url_http("url"),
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
        duration_sec=section.positive_number("duration_sec"),
        output_dir=output_dir,
        filename_prefix=prefix,
    )
    section.reject_unknown_keys()
    return config


def _load_label_source(root: _Section) -> LabelSourceConfig:
    section = root.section("label_source")
    config = LabelSourceConfig(
        url=section.text("url"),
        auth=section.text("auth", "none"),
    )
    section.reject_unknown_keys()
    return config


def _load_upload(root: _Section) -> UploadConfig:
    section = root.section("upload")
    if section._get("enabled") is None and "upload" not in root._values:
        roboflow = root.section("roboflow")
        enabled = roboflow.flag("enabled", True)
        keep_local_copy = roboflow.flag("keep_local_copy", True)
        retry_delay_sec = roboflow.positive_number("retry_delay_sec", 10.0)
        return UploadConfig(
            enabled=enabled,
            keep_local_copy=keep_local_copy,
            retry_delay_sec=retry_delay_sec,
        )

    roboflow = root.section("roboflow")
    enabled = section.flag("enabled", roboflow.flag("enabled", True))
    keep_local_copy = section.flag(
        "keep_local_copy", roboflow.flag("keep_local_copy", True)
    )
    retry_delay_sec = section.positive_number(
        "retry_delay_sec", roboflow.positive_number("retry_delay_sec", 10.0)
    )
    config = UploadConfig(
        enabled=enabled,
        keep_local_copy=keep_local_copy,
        retry_delay_sec=retry_delay_sec,
    )
    section.reject_unknown_keys()
    return config


def _load_roboflow(
    root: _Section,
    label_source: LabelSourceConfig,
    creds: dict,
    *,
    upload_enabled: bool,
) -> RoboflowConfig:
    from urllib.parse import urlsplit

    section = root.section("roboflow")
    workspace, project, version = "", "", ""
    api_key = ""

    scheme = urlsplit(label_source.url).scheme.lower()
    if upload_enabled and scheme == "roboflow":
        try:
            workspace, project, version = parse_roboflow_url(label_source.url)
        except ValueError as exc:
            raise ConfigError(
                "label_source.url must be "
                "roboflow://<workspace>/<project>/<version|latest> "
                f"({exc})"
            ) from exc
        if label_source.auth not in ("none", ""):
            raise ConfigError(
                "label_source.auth must be 'none' for roboflow:// URLs; "
                "put the API key in local/credentials.yaml label_source.token"
            )
        api_key = _credential(creds, "label_source", "token")
        if api_key in PLACEHOLDER_TOKENS or api_key.startswith("REPLACE_"):
            raise ConfigError(
                "local/credentials.yaml label_source.token is missing or still a placeholder; "
                "paste your Roboflow Private API Key"
            )

    for legacy_key, reader in (
        ("enabled", lambda: section.flag("enabled", True)),
        ("keep_local_copy", lambda: section.flag("keep_local_copy", True)),
        ("retry_delay_sec", lambda: section.positive_number("retry_delay_sec", 10.0)),
    ):
        if section._get(legacy_key) is not None:
            reader()

    config = RoboflowConfig(
        workspace=workspace,
        project=project,
        version=version,
        split=section.choice("split", ROBOFLOW_SPLITS, "train"),
        batch_name_template=section.text("batch_name_template", "robot-capture-{session_start}"),
        tags=section.string_list("tags"),
        notes=section.text("notes", "", allow_empty=True),
        timeout_sec=section.positive_number("timeout_sec", 30.0),
        api_key=api_key,
    )
    section.reject_unknown_keys()
    return config


def load_config(
    path: Path | None = None,
    credentials_path: Path | None = None,
) -> Config:
    config_path = Path(path or DEFAULT_CONFIG_PATH).expanduser()
    creds_path = Path(credentials_path or DEFAULT_CREDENTIALS_PATH).expanduser()
    missing_cfg = f"cp {LOCAL_DIR / 'config.example.yaml'} {config_path}"
    missing_cred = f"cp {LOCAL_DIR / 'credentials.example.yaml'} {creds_path}"
    root = _Section(_read_yaml(config_path, missing_hint=missing_cfg))
    creds = _read_yaml(creds_path, missing_hint=missing_cred)
    label_source = _load_label_source(root)
    upload = _load_upload(root)
    config = Config(
        source=_load_source(root),
        capture=_load_capture(root, REPO_ROOT),
        label_source=label_source,
        upload=upload,
        roboflow=_load_roboflow(
            root, label_source, creds, upload_enabled=upload.enabled
        ),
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