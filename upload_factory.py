"""Select a :class:`FrameUploader` from ``label_source.url`` (URI scheme)."""

from __future__ import annotations

from collections.abc import Callable
from urllib.parse import urlsplit

from config import Config, ConfigError
from upload_base import FrameUploader, UploadBehavior

UploaderFactory = Callable[[Config, str, UploadBehavior], FrameUploader]

_REGISTRY: dict[str, UploaderFactory] = {}


def register_uploader(scheme: str, factory: UploaderFactory) -> None:
    """Register a backend. Third-party code can call this before :func:`create_uploader`."""
    key = scheme.lower().strip()
    if not key:
        raise ValueError("scheme must not be empty")
    _REGISTRY[key] = factory


def supported_schemes() -> tuple[str, ...]:
    return tuple(sorted(_REGISTRY))


def _scheme(url: str) -> str:
    scheme = urlsplit(url).scheme.lower()
    if not scheme:
        raise ConfigError(
            f"label_source.url must use a scheme (e.g. roboflow://…), got {url!r}"
        )
    return scheme


def create_uploader(config: Config, *, session_start: str) -> FrameUploader | None:
    """Build an uploader for the configured label store, or ``None`` if upload is off."""
    if not config.upload.enabled:
        return None

    scheme = _scheme(config.label_source.url)
    factory = _REGISTRY.get(scheme)
    if factory is None:
        schemes = ", ".join(supported_schemes()) or "(none registered)"
        raise ConfigError(
            f"no upload backend for label_source.url scheme {scheme!r}; "
            f"supported: {schemes}. "
            f"Implement FrameUploader and register_uploader({scheme!r}, …)."
        )

    behavior = UploadBehavior(
        keep_local_copy=config.upload.keep_local_copy,
        retry_delay_sec=config.upload.retry_delay_sec,
    )
    return factory(config, session_start, behavior)


def _register_builtin_backends() -> None:
    """First-party adapters (Roboflow = reference example + usable as-is)."""
    from roboflow_uploader import build_roboflow_uploader

    register_uploader("roboflow", build_roboflow_uploader)


def _load_local_plugins() -> None:
    """Import ``local/plugins.py`` if present (gitignored) to register custom backends."""
    from pathlib import Path
    import importlib.util

    plugin_path = Path(__file__).resolve().parent / "local" / "plugins.py"
    if not plugin_path.is_file():
        return
    spec = importlib.util.spec_from_file_location(
        "robot_frame_sampler_local_plugins", plugin_path
    )
    if spec is None or spec.loader is None:
        return
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)


_register_builtin_backends()
_load_local_plugins()