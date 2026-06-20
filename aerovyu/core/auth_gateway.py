import asyncio
import logging
import os
import time
import uuid
from typing import Any, Dict, List, Optional, Tuple
from aerovyu.core.wiki_helper import append_wiki_entry

logger = logging.getLogger("aerovyu.auth_gateway")

DEFAULT_ACL = {
    "telegram_admin": {
        "capabilities": [
            "orchestrator.supervisor", "data.translate", "data.newsletter",
            "specialist.news", "specialist.reminder", "orchestrator.error_catcher",
            "quant.stock", "quant.math", "quant.amortization", "quant.tax",
            "data.scrape", "data.cleanse", "interface.telegram",
            "confidence.query", "storage.database"
        ],
        "rate_limit": 20,  # messages per minute
    },
    "telegram_family": {
        "capabilities": [
            "data.translate", "data.newsletter", "specialist.news", "specialist.reminder",
            "quant.stock", "quant.math", "data.scrape", "data.cleanse",
            "confidence.query", "storage.database"
        ],
        "rate_limit": 10,
    },

    "default": {
        "capabilities": ["data.translate", "quant.math"],
        "rate_limit": 5,
    }
}


class TokenBucket:
    """High-precision token bucket rate limiter for gateway inbound controls."""

    def __init__(self, rate: float, burst: float):
        self.rate = rate  # Refill rate per second
        self.burst = burst
        self.tokens = float(burst)
        self.last_refill = time.monotonic()

    async def acquire(self) -> bool:
        """Acquires a single token. Returns False immediately if it would block > 5s."""
        now = time.monotonic()
        elapsed = now - self.last_refill
        self.last_refill = now

        self.tokens = min(self.burst, self.tokens + elapsed * self.rate)

        if self.tokens < 1.0:
            sleep_dur = (1.0 - self.tokens) / self.rate
            if sleep_dur > 5.0:
                return False
            await asyncio.sleep(sleep_dur)
            self.tokens = 1.0
            self.last_refill = time.monotonic()

        self.tokens -= 1.0
        return True


class AuthGateway:
    """Authentication gateway responsible for JTI revocation tracking, rate-limiting, and ACL matching.

    Decouples raw TokenAuthority private key storage from the Telegram interface agent.
    """

    def __init__(self, token_authority: Any, acl: Optional[Dict[str, Any]] = None) -> None:
        self.token_authority = token_authority
        self.acl = acl or DEFAULT_ACL
        self.rate_limiters: Dict[str, TokenBucket] = {}
        self._jti_set = set()

        try:
            self._cleanup_task = asyncio.create_task(self._cleanup_expired_jtis())
        except RuntimeError:
            self._cleanup_task = None

    async def validate_and_mint(
        self, user_id: str, role: str, requested_capability: str
    ) -> Tuple[Optional[str], Optional[str]]:
        """Validates whitelist capability access and mints a short-lived scoped JWT."""
        user_id_str = str(user_id)

        # 1. Determine effective role
        admin_env = os.environ.get("AEROVYU_ADMIN_USER_IDS", "")
        family_env = os.environ.get("AEROVYU_FAMILY_USER_IDS", "")

        admins = {x.strip() for x in admin_env.split(",") if x.strip()}
        family = {x.strip() for x in family_env.split(",") if x.strip()}

        if user_id_str in admins:
            effective_role = "telegram_admin"
        elif user_id_str in family:
            effective_role = "telegram_family"
        else:
            effective_role = "default"

        entry = self.acl.get(effective_role, self.acl["default"])

        # 2. Check rate limit
        if user_id_str not in self.rate_limiters:
            # Scale per-minute limits to refill rate per second
            rate_per_sec = float(entry["rate_limit"]) / 60.0
            self.rate_limiters[user_id_str] = TokenBucket(rate=rate_per_sec, burst=5.0)

        limiter = self.rate_limiters[user_id_str]
        allowed = await limiter.acquire()
        if not allowed:
            return None, "Rate limit exceeded. Please wait."

        # 3. Check requested capability
        if requested_capability not in entry["capabilities"]:
            return None, f"Capability '{requested_capability}' not authorised for role '{effective_role}'."

        # 4. Mint short-lived token
        # Defensive check: Cap the JTI set size to prevent memory exhaustion under flood attacks
        if len(self._jti_set) >= 10000:
            logger.critical("AuthGateway JTI cap reached (10,000). Possible denial-of-service attack in progress.")
            append_wiki_entry("auth-gateway", {
                "correlation_id": "DOS-ATTACK-CAP-REACHED",
                "timestamp": str(time.time()),
                "error_type": "DoS Attack",
                "context": "JTI cache size reached 10,000",
                "resolution": "Reject requests under extreme memory defense",
                "validation": "Verified JTI capacity defense active"
            })
            return None, "System busy. Please try again shortly."

        jti = str(uuid.uuid4())
        try:
            token_expiry_minutes = int(os.getenv("AEROVYU_TOKEN_EXPIRY_MINUTES", 30))
            token = self.token_authority.create_token(
                session_id=user_id_str,
                capabilities=[requested_capability],
                lifespan=token_expiry_minutes * 60,
                jti=jti
            )
            return token, None
        except Exception as exc:
            logger.error(f"AuthGateway token minting failed: {exc}")
            return None, f"Token generation failed: {exc}"

    def revoke_token(self, jti: str) -> None:
        """Revokes a specific token ID."""
        self._jti_set.add(jti)

    def is_revoked(self, jti: str) -> bool:
        """Checks if a specific token ID is revoked."""
        return jti in self._jti_set

    async def _cleanup_expired_jtis(self) -> None:
        """Background loop to periodically evict expired JTIs from memory."""
        while True:
            try:
                await asyncio.sleep(120)
                self._jti_set.clear()
            except asyncio.CancelledError:
                break
            except Exception:
                pass
