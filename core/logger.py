"""Cross-platform rotating file logger for FOSScol."""

from __future__ import annotations

import logging
import os
from logging.handlers import RotatingFileHandler
from pathlib import Path

DEFAULT_LOG_MAX_BYTES = 5 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 3
_LEVEL_MAP = {
    "debug": logging.DEBUG,
    "info": logging.INFO,
    "system": logging.INFO,
    "success": logging.INFO,
    "warning": logging.WARNING,
    "error": logging.ERROR,
    "critical": logging.CRITICAL,
}


def default_data_dir(project_root: Path | None = None) -> Path:
    """Return the cross-platform base directory for logs and browser profiles."""

    override = os.environ.get("FOSSCOL_DATA_DIR", "").strip()
    if override:
        return Path(override).expanduser().resolve()
    if project_root is not None:
        return Path(project_root).expanduser().resolve()
    return Path(__file__).resolve().parent.parent


def configure_file_logging(
    project_root: Path | None = None,
    *,
    filename: str = "fosscol.log",
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
) -> Path:
    """Attach a UTF-8 rotating file handler to the ``fosscol`` logger once."""

    log_dir = default_data_dir(project_root) / "logs"
    log_dir.mkdir(parents=True, exist_ok=True)
    log_path = (log_dir / filename).resolve()

    logger = logging.getLogger("fosscol")
    logger.setLevel(logging.DEBUG)

    for handler in logger.handlers:
        if isinstance(handler, RotatingFileHandler) and Path(handler.baseFilename).resolve() == log_path:
            return log_path

    handler = RotatingFileHandler(
        log_path,
        maxBytes=max_bytes,
        backupCount=backup_count,
        encoding="utf-8",
    )
    handler.setLevel(logging.DEBUG)
    handler.setFormatter(
        logging.Formatter(
            "%(asctime)s [%(levelname)s] [%(threadName)s] %(name)s: %(message)s",
            datefmt="%Y-%m-%d %H:%M:%S",
        )
    )
    logger.addHandler(handler)
    return log_path


def get_logger(name: str = "fosscol") -> logging.Logger:
    """Return a logger under the ``fosscol`` namespace, ensuring file output."""

    logger = logging.getLogger(name)
    root_logger = logging.getLogger("fosscol")
    if not any(isinstance(h, RotatingFileHandler) for h in root_logger.handlers):
        configure_file_logging()
    return logger


def log_engine_message(level: str, message: str, *, campaign_name: str = "") -> None:
    """Write an engine log event to the rotating disk log."""

    logger = get_logger("fosscol.engine")
    py_level = _LEVEL_MAP.get((level or "info").strip().lower(), logging.INFO)
    prefix = f"[{campaign_name}] " if campaign_name else ""
    tag = (level or "info").strip().lower()
    if tag in {"system", "success"}:
        prefix = f"[{tag.upper()}] {prefix}"
    logger.log(py_level, "%s%s", prefix, message)
