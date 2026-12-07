#!/usr/bin/env python3
"""Sample frames from a robot camera HTTP stream and upload them.

Every ``capture.interval_sec`` seconds one JPEG is taken from ``source.url`` and
stored under ``capture.output_dir/pending``. Nothing is sent to the upload
endpoint until you stop the pipeline (Ctrl+C or SIGTERM); then every pending
file is uploaded in one batch (see ``upload.delivery`` and ``upload.batch_id_template``).

Setup:
    pip install -r requirements.txt
    cp config.example.yaml config.yaml      # then edit the URLs and interval

Run:
    python run_pipeline.py [--config PATH]

Files under ``capture.output_dir``:
    pending/    captured, waiting for the next shutdown flush
    uploaded/   accepted by the endpoint (only if ``upload.keep_uploaded``)
    failed/     rejected by the endpoint; move back to pending/ to retry
"""

from __future__ import annotations

import argparse
import logging
import os
import signal
import sys
from datetime import datetime, timezone
from pathlib import Path

from config import Config, ConfigError, load_config, redact_url
from frame_source import sample_frames
from uploader import BatchContext, Uploader

log = logging.getLogger("pipeline")

DEFAULT_CONFIG_PATH = Path(__file__).resolve().parent / "config.yaml"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=DEFAULT_CONFIG_PATH,
        help=f"path to the YAML config (default: {DEFAULT_CONFIG_PATH})",
    )
    return parser.parse_args()


def save_frame(jpeg: bytes, pending_dir: Path, prefix: str) -> Path:
    """Write ``jpeg`` into ``pending_dir`` under a UTC-timestamped name."""
    now = datetime.now(timezone.utc)
    name = f"{prefix}_{now:%Y%m%dT%H%M%S}_{now.microsecond // 1000:03d}Z.jpg"
    path = pending_dir / name
    partial = pending_dir / f"{name}.part"
    partial.write_bytes(jpeg)
    os.replace(partial, path)
    return path


def _session_start_label(when: datetime) -> str:
    return when.strftime("%Y%m%dT%H%M%SZ")


def _make_batch_id(template: str, session_start: str, frame_count: int) -> str:
    if not template:
        return session_start
    return (
        template.replace("{session_start}", session_start).replace(
            "{frame_count}", str(frame_count)
        )
    )


def _raise_keyboard_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def _pending_count(pending_dir: Path) -> int:
    return len(list(pending_dir.glob("*.jpg")))


def run(config: Config) -> None:
    pending_dir = config.capture.output_dir / "pending"
    uploaded_dir = config.capture.output_dir / "uploaded"
    failed_dir = config.capture.output_dir / "failed"
    pending_dir.mkdir(parents=True, exist_ok=True)

    session_started = datetime.now(timezone.utc)
    session_start = _session_start_label(session_started)

    log.info("source:   %s (mode: %s)", redact_url(config.source.url), config.source.mode)
    log.info("interval: %gs", config.capture.interval_sec)
    log.info("output:   %s", config.capture.output_dir)

    backlog = _pending_count(pending_dir)
    if backlog:
        log.info(
            "%d frame(s) in pending from an earlier run; they will join the batch on shutdown",
            backlog,
        )

    if config.upload.enabled:
        uploaded_dir.mkdir(exist_ok=True)
        failed_dir.mkdir(exist_ok=True)
        log.info(
            "upload:   %s %s on shutdown (%s)",
            config.upload.method,
            redact_url(config.upload.url),
            config.upload.delivery,
        )
    else:
        log.info("upload:   disabled, frames stay in %s until upload is enabled", pending_dir)

    log.info("Ctrl+C to stop and upload the collected batch")

    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)

    captured = 0
    try:
        for jpeg in sample_frames(config.source, config.capture.interval_sec):
            path = save_frame(jpeg, pending_dir, config.capture.filename_prefix)
            captured += 1
            log.info("captured %s (%d bytes)", path.name, len(jpeg))
    except KeyboardInterrupt:
        log.info("stopping capture")

    pending_total = _pending_count(pending_dir)
    if not config.upload.enabled or pending_total == 0:
        log.info("captured %d frame(s)%s", captured, "" if pending_total else ", nothing to upload")
        return

    batch_id = _make_batch_id(
        config.upload.batch_id_template, session_start, pending_total
    )
    log.info(
        "uploading %d frame(s) as batch %r (%s)",
        pending_total,
        batch_id,
        config.upload.delivery,
    )

    uploader = Uploader(config.upload)
    batch = BatchContext(
        batch_id=batch_id,
        session_start=session_start,
        frame_count=pending_total,
    )
    try:
        outcome = uploader.upload_pending_batch(pending_dir, uploaded_dir, failed_dir, batch)
    except KeyboardInterrupt:
        log.info("upload interrupted; pending frames were left on disk")
        return

    log.info(
        "captured %d this run, uploaded %d, rejected %d, still pending %d",
        captured,
        outcome.uploaded,
        outcome.rejected,
        outcome.pending_left,
    )


def main() -> int:
    args = parse_args()
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(message)s",
        datefmt="%Y-%m-%d %H:%M:%S",
    )
    try:
        config = load_config(args.config)
    except ConfigError as exc:
        log.error("%s", exc)
        return 2
    run(config)
    return 0


if __name__ == "__main__":
    sys.exit(main())