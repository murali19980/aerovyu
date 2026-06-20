import sys
import json
import logging
from datetime import datetime, timezone
from typing import Any, Dict, Optional


class JSONFormatter(logging.Formatter):
    """Custom formatter to output logs in JSON lines format."""

    def format(self, record: logging.LogRecord) -> str:
        # Extract default attributes
        log_data: Dict[str, Any] = {
            "timestamp": datetime.fromtimestamp(record.created, timezone.utc).isoformat(),
            "level": record.levelname,
            "message": record.getMessage(),
            "logger": record.name,
        }

        # Inject extra attributes if provided (e.g. correlation_id)
        for key in ["correlation_id", "sender", "receiver", "agent_id", "capability"]:
            if hasattr(record, key):
                log_data[key] = getattr(record, key)

        # Include exception trace if exists
        if record.exc_info:
            log_data["exception"] = self.formatException(record.exc_info)

        return json.dumps(log_data)


def setup_logger(name: str = "aerovyu", log_level: str = "INFO", log_file: Optional[str] = None) -> logging.Logger:
    """Sets up the global logger for the AeroVyu system."""
    logger = logging.getLogger(name)
    logger.setLevel(getattr(logging, log_level.upper(), logging.INFO))

    # Avoid duplicate handlers
    if logger.handlers:
        return logger

    # JSON Formatter
    formatter = JSONFormatter()

    # Console Handler (STDOUT)
    stdout_handler = logging.StreamHandler(sys.stdout)
    stdout_handler.setFormatter(formatter)
    logger.addHandler(stdout_handler)

    # Optional File Handler
    if log_file:
        try:
            from pathlib import Path

            log_path = Path(log_file)
            log_path.parent.mkdir(parents=True, exist_ok=True)

            file_handler = logging.FileHandler(log_path, encoding="utf-8")
            file_handler.setFormatter(formatter)
            logger.addHandler(file_handler)
        except Exception as e:
            # Fallback prints if file logging fails
            print(f"Warning: Failed to setup file logger at {log_file}: {e}", file=sys.stderr)

    return logger
