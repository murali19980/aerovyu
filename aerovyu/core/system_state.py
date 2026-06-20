"""Module-level health state manager for AeroVyu."""

_healthy = True
telegram_agent = None  # Reference to the live TelegramAgent
agents = {}  # Global in-memory agent registry


def is_first_run() -> bool:
    """Returns True if this is the first execution (flag missing)."""
    import os
    return not os.path.exists("config/recovery_key_printed.flag")


def acknowledge_first_run() -> None:
    """Sets the recovery key printed flag, suppressing future first-run modals."""
    import os
    os.makedirs("config", exist_ok=True)
    with open("config/recovery_key_printed.flag", "w", encoding="utf-8") as f:
        f.write("printed")


def mark_healthy() -> None:
    """Sets system state to healthy."""
    global _healthy
    _healthy = True


def mark_degraded() -> None:
    """Sets system state to degraded."""
    global _healthy
    _healthy = False


def is_healthy() -> bool:
    """Returns True if the system is healthy, False if degraded."""
    global _healthy
    return _healthy
