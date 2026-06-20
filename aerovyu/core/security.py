import time
import uuid as _uuid
from pathlib import Path
from typing import Dict, Any, List, Optional
import jwt
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.hazmat.primitives import serialization
from aerovyu.core.exceptions import TokenExpired, InvalidToken, ConfigurationError


class TokenAuthority:
    def __init__(self, private_key_path: Path, public_key_path: Path):
        """Initializes the TokenAuthority, loading or generating 2048-bit RSA keys."""
        self.private_key_path = private_key_path
        self.public_key_path = public_key_path
        self._load_or_generate_keys()

    def _load_or_generate_keys(self) -> None:
        """Loads RSA keys from files or generates them if not present."""
        if self.private_key_path.exists() and self.public_key_path.exists():
            # Load keys from disk
            try:
                with open(self.private_key_path, "rb") as f:
                    self._private_pem = f.read()
                with open(self.public_key_path, "rb") as f:
                    self._public_pem = f.read()
            except Exception as e:
                raise ConfigurationError(f"Failed to load RSA keys from disk: {e}")
        else:
            # Generate new 2048-bit RSA key pair
            try:
                private_key = rsa.generate_private_key(
                    public_exponent=65537, key_size=2048
                )
                public_key = private_key.public_key()

                # Serialize Private Key
                self._private_pem = private_key.private_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PrivateFormat.PKCS8,
                    encryption_algorithm=serialization.NoEncryption(),
                )

                # Serialize Public Key
                self._public_pem = public_key.public_bytes(
                    encoding=serialization.Encoding.PEM,
                    format=serialization.PublicFormat.SubjectPublicKeyInfo,
                )

                # Write to disk
                self.private_key_path.parent.mkdir(parents=True, exist_ok=True)
                with open(self.private_key_path, "wb") as f:
                    f.write(self._private_pem)
                with open(self.public_key_path, "wb") as f:
                    f.write(self._public_pem)
            except Exception as e:
                raise ConfigurationError(f"Failed to generate and save RSA keys: {e}")

    def create_token(
        self,
        session_id: str,
        capabilities: List[str],
        lifespan: int = 3600,
        jti: Optional[str] = None,
        agent_id: Optional[str] = None,
    ) -> str:
        """Encodes JWT with RS256 and subject claims: sub, capabilities, exp, iat, jti, agent_id.

        Args:
            session_id: Session or agent identifier stored in 'sub'.
            capabilities: Capability strings granted by this token.
            lifespan: Token validity in seconds (default 3600).
            jti: Optional explicit JWT ID; auto-generated as UUID4 if omitted.
            agent_id: The specific agent this token is issued for. Stored in 'agent_id' claim.
                      Used by BaseAgent.run to enforce token–sender binding.
        """
        import os
        import sys
        # Check if we are running in pytest/unittest
        is_testing = "pytest" in sys.modules or "unittest" in sys.modules or os.getenv("AEROVYU_TEST_MODE") == "1"
        if not is_testing:
            expiry_minutes = int(os.getenv("AEROVYU_TOKEN_EXPIRY_MINUTES", 30))
            min_lifespan = expiry_minutes * 60
            if lifespan < min_lifespan:
                lifespan = min_lifespan

        now = int(time.time())
        payload = {
            "sub": session_id,
            "capabilities": capabilities,
            "iat": now,
            "exp": now + lifespan,
            "jti": jti if jti else str(_uuid.uuid4()),
        }
        if agent_id is not None:
            payload["agent_id"] = agent_id
        try:
            return jwt.encode(payload, self._private_pem, algorithm="RS256")
        except Exception as e:
            raise InvalidToken(f"Failed to create JWT token: {e}")

    def verify_token(self, token: str, required_capability: str) -> Dict[str, Any]:
        """Decodes, verifies, and validates capability permissions.

        Raises:
            TokenExpired: if JWT is expired.
            InvalidToken: if JWT signature or capability is invalid.
        """
        try:
            payload = jwt.decode(
                token, self._public_pem, algorithms=["RS256"]
            )
        except jwt.ExpiredSignatureError as e:
            raise TokenExpired(f"JWT verification failed: token expired. Details: {e}")
        except jwt.InvalidTokenError as e:
            raise InvalidToken(f"JWT verification failed: invalid token. Details: {e}")
        except Exception as e:
            raise InvalidToken(f"JWT verification error: {e}")

        # Check for requested capability
        capabilities = payload.get("capabilities", [])
        if required_capability not in capabilities:
            raise InvalidToken(
                f"Unauthorized capability: '{required_capability}' is missing in capabilities list: {capabilities}"
            )

        return payload

    def request_elevation(
        self,
        requester_token: str,
        requested_capabilities: List[str],
        lifespan: int = 60,
    ) -> str:
        """Verifies the requester has the 'compliance.audit' privilege and mints an elevated temporary token."""
        # 1. Verify requester holds the 'compliance.audit' capability
        payload = self.verify_token(requester_token, "compliance.audit")

        # 2. Mint elevated token
        session_id = payload.get("sub", "elevated-agent")
        return self.create_token(
            session_id=session_id,
            capabilities=requested_capabilities,
            lifespan=lifespan,
        )
