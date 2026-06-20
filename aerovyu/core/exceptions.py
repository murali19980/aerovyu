class AeroVyuError(Exception):
    """Base exception for all AeroVyu system errors."""
    pass


class BusRoutingError(AeroVyuError):
    """Raised when a message cannot be routed or delivered on the MessageBus."""
    pass


class UnauthorizedMessage(AeroVyuError):
    """Raised when an unauthorized message is detected (e.g. invalid or missing token)."""
    pass


class AgentNotFound(AeroVyuError):
    """Raised when an agent lookup fails in the registry."""
    pass


class CapabilityNotFound(AeroVyuError):
    """Raised when a requested capability is not found or registered."""
    pass


class AgentDegraded(AeroVyuError):
    """Raised when an operation is attempted on a degraded or failed agent."""
    pass


class ConfigurationError(AeroVyuError):
    """Raised when there is an issue with config files or environment variables."""
    pass


class TokenExpired(AeroVyuError):
    """Raised when a security token has expired."""
    pass


class InvalidToken(AeroVyuError):
    """Raised when a security token signature, format, or verification fails."""
    pass
