import time


class CircuitBreaker:
    """Per-agent circuit breaker state machine (CLOSED -> OPEN -> HALF_OPEN).

    Protects agents from cascade failures and permits self-healing cooling-off periods.
    """

    def __init__(self, failure_threshold: int = 5, recovery_timeout: float = 30.0):
        """Initializes the CircuitBreaker.

        Args:
            failure_threshold: Maximum consecutive failures allowed before tripping open.
            recovery_timeout: Time in seconds to wait in OPEN state before attempting recovery.
        """
        self.failure_threshold = failure_threshold
        self.recovery_timeout = recovery_timeout
        self.failure_count = 0
        self.last_failure_time = 0.0
        self._state = "CLOSED"

    @property
    def state(self) -> str:
        """Returns the current state of the circuit breaker."""
        return self._state

    def record_failure(self) -> None:
        """Records a operational failure.

        If successive failures meet or exceed the failure threshold, the circuit trips to OPEN
        and captures the failure timestamp.
        """
        self.failure_count += 1
        if self.failure_count >= self.failure_threshold:
            self._state = "OPEN"
            self.last_failure_time = time.time()

    def record_success(self) -> None:
        """Records a successful operation.

        Resets successive failure counts to 0 and restores state to CLOSED.
        """
        self.failure_count = 0
        self._state = "CLOSED"

    def allow_request(self) -> bool:
        """Checks if a new request is permitted to proceed.

        Returns:
            True if request is allowed, False otherwise.
        """
        if self._state == "CLOSED":
            return True

        if self._state == "OPEN":
            # Check if recovery cooldown period has passed
            if (time.time() - self.last_failure_time) > self.recovery_timeout:
                self._state = "HALF_OPEN"
                return True
            return False

        if self._state == "HALF_OPEN":
            return True

        return False

    def force_reset(self) -> None:
        """Immediately sets state to CLOSED and resets failure_count to 0."""
        self._state = "CLOSED"
        self.failure_count = 0

    def half_open(self) -> None:
        """Manually sets the state to HALF_OPEN to allow a test request."""
        self._state = "HALF_OPEN"

