"""Cross-platform logging setup (Linux syslog/journald, Windows Event Log/file, and console)."""

import logging
import logging.handlers
import os
import sys

import dais_config

VALID_LOG_LEVELS = ("DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL")


def parse_log_level(level: str) -> int:
    """Converts a log level name to a logging module constant, defaulting to INFO."""
    name = str(level).strip().upper()
    if name not in VALID_LOG_LEVELS:
        return logging.INFO
    return getattr(logging, name, logging.INFO)


def _create_system_handler() -> logging.Handler | None:
    """Creates a platform-appropriate syslog/journal or Event Log/file handler."""
    if sys.platform != "win32":
        try:
            from systemd.journal import JournalHandler  # type: ignore[import-not-found]

            handler: logging.Handler = JournalHandler(SYSLOG_IDENTIFIER="dais")
            handler.setFormatter(logging.Formatter("%(levelname)s %(message)s"))
            return handler
        except Exception:
            pass

        if os.path.exists("/dev/log"):
            try:
                handler = logging.handlers.SysLogHandler(address="/dev/log")
                handler.setFormatter(
                    logging.Formatter("dais[%(process)d]: %(levelname)s %(message)s")
                )
                return handler
            except OSError:
                pass
    else:
        try:
            return logging.handlers.NTEventLogHandler("DAIS")
        except Exception:
            pass

    # Fallback rotating file handler when system log socket/service is unavailable
    try:
        log_path = dais_config.get_config_dir() / "dais.log"
        log_path.parent.mkdir(parents=True, exist_ok=True)
        handler = logging.handlers.RotatingFileHandler(
            log_path, maxBytes=1_000_000, backupCount=3, encoding="utf-8"
        )
        handler.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")
        )
        return handler
    except OSError:
        return None


def setup_logging(level: str = "INFO") -> logging.Logger:
    """Configures the 'dais' logger once and applies the requested level."""
    logger = logging.getLogger("dais")
    numeric_level = parse_log_level(level)
    logger.setLevel(numeric_level)
    logger.propagate = False

    if not logger.handlers:
        console = logging.StreamHandler()
        console.setFormatter(
            logging.Formatter("%(asctime)s [%(levelname)s] %(message)s", datefmt="%H:%M:%S")
        )
        logger.addHandler(console)

        sys_handler = _create_system_handler()
        if sys_handler is not None:
            logger.addHandler(sys_handler)

    for handler in logger.handlers:
        handler.setLevel(numeric_level)

    return logger


def set_log_level(level: str) -> None:
    """Updates the log level on the 'dais' logger and all attached handlers."""
    logger = setup_logging(level)
    numeric_level = parse_log_level(level)
    logger.setLevel(numeric_level)
    for handler in logger.handlers:
        handler.setLevel(numeric_level)
