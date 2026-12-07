#!/usr/bin/env python3
"""Sample frames from a robot camera HTTP stream and upload them.

Every ``capture.interval_sec`` seconds one JPEG is taken from the camera URL
(``source.url``) and sent to the upload endpoint (``upload.url``), e.g. a
labeling or dataset server collecting YOLO training images. Runs until Ctrl+C.

Setup:
    pip install -r requirements.txt
    cp config.example.yaml config.yaml      # then edit the URLs and interval

Run:
    python run_pipeline.py [--config PATH]

Files under ``capture.output_dir``:
    pending/    captured, not uploaded yet (retried, also after a restart)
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
from uploader import Uploader, UploadWorker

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
    # Write under another name first: the upload worker picks up *.jpg and
    # must never see a half-written file.
    partial = pending_dir / f"{name}.part"
    partial.write_bytes(jpeg)
    os.replace(partial, path)
    return path


def _raise_keyboard_interrupt(signum: int, frame: object) -> None:
    raise KeyboardInterrupt


def run(config: Config) -> None:
    pending_dir = config.capture.output_dir / "pending"
    uploaded_dir = config.capture.output_dir / "uploaded"
    failed_dir = config.capture.output_dir / "failed"
    pending_dir.mkdir(parents=True, exist_ok=True)

    log.info("source:   %s (mode: %s)", redact_url(config.source.url), config.source.mode)
    log.info("interval: %gs", config.capture.interval_sec)
    log.info("output:   %s", config.capture.output_dir)

    worker = None
    if config.upload.enabled:
        uploaded_dir.mkdir(exist_ok=True)
        failed_dir.mkdir(exist_ok=True)
        worker = UploadWorker(
            Uploader(config.upload), config.upload, pending_dir, uploaded_dir, failed_dir
        )
        log.info("upload:   %s %s", config.upload.method, redact_url(config.upload.url))
        backlog = worker.pending_count()
        if backlog:
            log.info("%d frame(s) left pending by an earlier run will be uploaded first", backlog)
        worker.start()
    else:
        log.info("upload:   disabled, frames are kept in %s", pending_dir)
    log.info("Ctrl+C to stop")

    # Stop the same way on SIGTERM (systemd, docker stop) as on Ctrl+C.
    signal.signal(signal.SIGTERM, _raise_keyboard_interrupt)

    captured = 0
    try:
        for jpeg in sample_frames(config.source, config.capture.interval_sec):
            path = save_frame(jpeg, pending_dir, config.capture.filename_prefix)
            captured += 1
            log.info("captured %s (%d bytes)", path.name, len(jpeg))
            if worker is not None:
                worker.notify()
    except KeyboardInterrupt:
        log.info("stopping")

    if worker is None:
        log.info("captured %d frame(s)", captured)
        return

    try:
        worker.stop()
        worker.join()
    except KeyboardInterrupt:
        pass
    log.info(
        "captured %d, uploaded %d, rejected %d, still pending %d",
        captured, worker.uploaded, worker.rejected, worker.pending_count(),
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
