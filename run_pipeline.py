#!/usr/bin/env python3
"""Sample frames from a robot HTTP camera stream and upload to Roboflow.

Each ``capture.interval_sec`` one JPEG is taken until ``capture.duration_sec``
elapses (Ctrl+C or SIGTERM still ends the run early). When Roboflow upload is
on, every frame is sent to the project named in ``label_source.url``
(``roboflow://…``) using ``label_source.token`` from ``local/credentials.yaml``.

Setup:
    pip install -r requirements.txt
    cp local/config.example.yaml local/config.yaml
    cp local/credentials.example.yaml local/credentials.yaml

Run:
    python run_pipeline.py [--config PATH] [--credentials PATH]
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

from config import (
    DEFAULT_CONFIG_PATH,
    DEFAULT_CREDENTIALS_PATH,
    Config,
    ConfigError,
    load_config,
    redact_url,
)
from frame_source import sample_frames
from roboflow_uploader import RoboflowUploader, UploadStats

log = logging.getLogger("pipeline")


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"path to YAML config (default: {DEFAULT_CONFIG_PATH})",
    )
    parser.add_argument(
        "--credentials",
        type=Path,
        default=DEFAULT_CREDENTIALS_PATH,
        help=f"path to credentials YAML (default: {DEFAULT_CREDENTIALS_PATH})",
    )
    return parser.parse_args()


def save_frame(jpeg: bytes, pending_dir: Path, prefix: str) -> Path:
    now = datetime.now(timezone.utc)
    name = f"{prefix}_{now:%Y%m%dT%H%M%S}_{now.microsecond // 1000:03d}Z.jpg"
    path = pending_dir / name
    partial = pending_dir / f"{name}.part"
    partial.write_bytes(jpeg)
    os.replace(partial, path)
    return path


def _session_start_label(when: datetime) -> str:
    return when.strftime("%Y%m%dT%H%M%SZ")


def _batch_name(template: str, session_start: str) -> str:
    return template.replace("{session_start}", session_start)


def _raise_keyboard_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _sorted_pending(pending_dir: Path) -> list[Path]:
    return sorted(pending_dir.glob("*.jpg"))


def run(config: Config) -> None:
    pending_dir = config.capture.output_dir / "pending"
    uploaded_dir = config.capture.output_dir / "uploaded"
    failed_dir = config.capture.output_dir / "failed"
    pending_dir.mkdir(parents=True, exist_ok=True)

    session_start = _session_start_label(datetime.now(timezone.utc))

    log.info("source:   %s (mode: %s)", redact_url(config.source.url), config.source.mode)
    log.info("interval: %gs", config.capture.interval_sec)
    log.info("duration: %gs", config.capture.duration_sec)
    log.info("output:   %s", config.capture.output_dir)

    uploader: RoboflowUploader | None = None
    stats = UploadStats()

    if config.roboflow.enabled:
        uploaded_dir.mkdir(exist_ok=True)
        failed_dir.mkdir(exist_ok=True)
        batch_name = _batch_name(config.roboflow.batch_name_template, session_start)
        uploader = RoboflowUploader(config.roboflow, batch_name=batch_name)
        log.info(
            "roboflow: %s workspace=%s project=%s batch=%r split=%s",
            config.label_source.url,
            config.roboflow.workspace,
            config.roboflow.project,
            batch_name,
            config.roboflow.split,
        )
        backlog = _sorted_pending(pending_dir)
        if backlog:
            log.info(
                "%d pending frame(s) from an earlier run; uploading to this session batch",
                len(backlog),
            )
            uploader.drain_pending(backlog, uploaded_dir=uploaded_dir, failed_dir=failed_dir, stats=stats)
    else:
        log.info("roboflow: disabled, frames stay in %s", pending_dir)

    log.info("collecting for %.0fs (Ctrl+C to stop early)", config.capture.duration_sec)

    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)

    captured = 0
    deadline = time.monotonic() + config.capture.duration_sec
    try:
        for jpeg in sample_frames(
            config.source, config.capture.interval_sec, deadline=deadline
        ):
            if time.monotonic() >= deadline:
                log.info("capture duration reached (%.0fs)", config.capture.duration_sec)
                break
            path = save_frame(jpeg, pending_dir, config.capture.filename_prefix)
            captured += 1
            log.info("captured %s (%d bytes)", path.name, len(jpeg))
            if uploader is not None:
                uploader.drain_pending(
                    [path],
                    uploaded_dir=uploaded_dir,
                    failed_dir=failed_dir,
                    stats=stats,
                )
            if time.monotonic() >= deadline:
                log.info("capture duration reached (%.0fs)", config.capture.duration_sec)
                break
    except KeyboardInterrupt:
        log.info("stopped early")

    pending_left = len(_sorted_pending(pending_dir))
    if uploader is None:
        log.info("captured %d frame(s)", captured)
        return

    log.info(
        "captured %d, uploaded %d, rejected %d, still pending %d",
        captured,
        stats.uploaded,
        stats.rejected,
        pending_left,
    )


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        config = load_config(args.config, args.credentials)
    except ConfigError as exc:
        log.error("%s", exc)
        return 2
    run(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())